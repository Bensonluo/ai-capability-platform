"""Order receipt recognition kernel: preprocessing -> RapidOCR -> rule-based
field extraction. When a field is not recognized, order_no is "" and
total_amount is 0.0; fields/boxes carry all matches with normalized
coordinates for front-end overlay.
"""
from __future__ import annotations

import base64
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw

from kernel.base import BaseKernel, percentile
from kernel.ocr import OcrEngine
from kernel.preprocess import ImageDecodeError, decode_image, preprocess
from kernel.receipt_fields import extract_receipt_fields
from schemas import (
    DetectedBox,
    OrderRecognizeRequest,
    OrderRecognizeResponse,
    RecognizedField,
)

_MONEY_FIELDS = {"total_amount"}


class OrderRecognizer(BaseKernel[OrderRecognizeRequest, OrderRecognizeResponse]):
    name = "cv-order-recognizer"
    version = "0.2.3"
    RequestModel = OrderRecognizeRequest
    # Batching: batch_predict runs items in a thread pool (ONNX releases the GIL)
    supports_batch = True

    def __init__(self) -> None:
        self._engine = OcrEngine()
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._model_version = "rapidocr-ppocrv4+receipt-rules"

    # ---- Lifecycle --------------------------------------------------------

    def load(self) -> None:
        self._engine.load()  # blocking; ready only after load

    def sample_input(self) -> dict[str, Any]:
        """Minimal valid sample drawn in-process (no file dependency)."""
        img = Image.new("RGB", (600, 400), (250, 250, 248))
        d = ImageDraw.Draw(img)
        d.text((50, 60), "订单编号:OD202611210001", fill=(30, 30, 30))
        d.text((50, 110), "下单日期:2026年11月21日", fill=(30, 30, 30))
        d.text((50, 170), "商户名称:康泰大药房(旗舰店)", fill=(30, 30, 30))
        d.text((50, 250), "实付金额:¥267.79", fill=(30, 30, 30))
        buf = BytesIO()
        img.save(buf, format="PNG")
        return {"image_b64": base64.b64encode(buf.getvalue()).decode(), "locale": "zh-CN"}

    # ---- Inference --------------------------------------------------------

    def _predict_one(self, req: OrderRecognizeRequest) -> OrderRecognizeResponse:
        t0 = time.perf_counter()
        img = preprocess(decode_image(req.image_b64))
        lines = self._engine.recognize(img)
        hits = extract_receipt_fields(lines, img.width, img.height)
        got = {h.name: h for h in hits}

        order_no = got["order_no"].value if "order_no" in got else ""
        total = float(got["total_amount"].value) if "total_amount" in got else 0.0

        fields: list[RecognizedField] = []
        boxes: list[DetectedBox] = []
        for hit in hits:
            fields.append(
                RecognizedField(name=hit.name, value=hit.value, confidence=round(hit.confidence, 4))
            )
            boxes.append(
                DetectedBox(
                    label=hit.name,
                    x=max(0.0, hit.line.x0 / img.width),
                    y=max(0.0, hit.line.y0 / img.height),
                    w=min(1.0, (hit.line.x1 - hit.line.x0) / img.width),
                    h=min(1.0, (hit.line.y1 - hit.line.y0) / img.height),
                    confidence=round(hit.confidence, 4),
                )
            )

        return OrderRecognizeResponse(
            order_no=order_no,
            total_amount=round(total, 2),
            currency="CNY",
            fields=fields,
            boxes=boxes,
            model_version=self._model_version,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    def predict(self, req: OrderRecognizeRequest) -> OrderRecognizeResponse:
        return self._predict_one(req)

    def batch_predict(self, reqs: list[OrderRecognizeRequest]) -> list[OrderRecognizeResponse]:
        """Batch inference via a thread pool (ONNX sessions are thread-safe)."""
        return list(self._pool.map(self._predict_one, reqs))

    # ---- Hooks ------------------------------------------------------------

    def health_report(self) -> dict[str, Any]:
        return {
            "ok": self._engine.loaded,
            "ocr_backend": "rapidocr-onnxruntime(pp-ocrv4)",
            "device": "cpu",
        }

    def redact(
        self, req: OrderRecognizeRequest, resp: OrderRecognizeResponse
    ) -> tuple[OrderRecognizeRequest, OrderRecognizeResponse]:
        """Redaction: never persist the image; keep a fingerprint only."""
        safe_req = req.model_copy(
            update={
                "image_b64": (
                    f"<b64:{len(req.image_b64)}:"
                    f"{hashlib.md5(req.image_b64.encode()).hexdigest()[:8]}>"
                )
            }
        )
        return safe_req, resp

    # ---- Eval contract: field-level accuracy ------------------------------

    def _field_map(self, resp: OrderRecognizeResponse) -> dict[str, str]:
        got = {f.name: f.value for f in resp.fields}
        if resp.order_no:
            got["order_no"] = resp.order_no
        if resp.total_amount:
            got["total_amount"] = f"{resp.total_amount:.2f}"
        return got

    @staticmethod
    def _value_equal(name: str, got: str, want: str) -> bool:
        if name in _MONEY_FIELDS:
            try:
                return abs(float(got) - float(want)) <= 0.011
            except (ValueError, TypeError):
                return False
        return got.strip() == want.strip()

    def match_expectation(self, row: dict, resp: OrderRecognizeResponse) -> bool:
        expected: dict[str, str] = row.get("fields", {})
        if not expected:
            return not resp.order_no and resp.total_amount == 0.0
        got = self._field_map(resp)
        return all(k in got and self._value_equal(k, got[k], v) for k, v in expected.items())

    def evaluate(self, rows: list[dict]) -> dict[str, float]:
        """Field-level accuracy (top-level order_no/total_amount included)."""
        if not rows:
            raise ValueError("eval dataset is empty; generate it first")
        expected_instances = 0
        matched_instances = 0
        full_rows = 0
        latencies: list[float] = []
        for row in rows:
            req = self.request_from_row(row)
            t0 = time.perf_counter()
            resp = self.predict(req)
            latencies.append((time.perf_counter() - t0) * 1000)
            expected: dict[str, str] = row.get("fields", {})
            got = self._field_map(resp)
            expected_instances += len(expected)
            matched = sum(
                1 for k, v in expected.items() if k in got and self._value_equal(k, got[k], v)
            )
            matched_instances += matched
            if expected and matched == len(expected):
                full_rows += 1
        return {
            "n": len(rows),
            "field_accuracy": matched_instances / expected_instances if expected_instances else 0.0,
            "row_full_match_rate": full_rows / len(rows),
            "fields_expected": float(expected_instances),
            "fields_matched": float(matched_instances),
            "latency_p50_ms": percentile(latencies, 0.50),
            "latency_p95_ms": percentile(latencies, 0.95),
            "latency_p99_ms": percentile(latencies, 0.99),
            "latency_mean_ms": (sum(latencies) / len(latencies)) if latencies else 0.0,
        }


__all__ = ["OrderRecognizer", "ImageDecodeError"]
