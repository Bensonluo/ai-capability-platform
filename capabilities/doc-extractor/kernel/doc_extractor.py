"""doc-extractor kernel: decode/preprocess -> OCR -> doc_type rule table
-> field extraction. CPU-only; models ship in the wheel (offline-capable).

Eval contract: field-level accuracy over expected field instances.
"""
from __future__ import annotations

import base64
import hashlib
import io
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from PIL import Image, ImageDraw

from kernel.base import BaseKernel, percentile
from kernel.field_rules import EXTRACTORS
from kernel.ocr import OcrEngine
from kernel.preprocess import ImageDecodeError, decode_image, preprocess
from schemas import DocExtractRequest, DocExtractResponse, ExtractedField

# money fields compare numerically (1-cent tolerance); others compare exactly
_MONEY_FIELDS = {"total_amount"}


class DocExtractor(BaseKernel[DocExtractRequest, DocExtractResponse]):
    name = "doc-extractor"
    version = "0.2.2"
    RequestModel = DocExtractRequest
    # Batching: shell collects (50ms/8 items) -> thread-pool batch_predict
    supports_batch = True

    # ---- Lifecycle --------------------------------------------------------

    def __init__(self) -> None:
        self._engine = OcrEngine()
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._model_version = "rapidocr-ppocrv4+rules"

    def load(self) -> None:
        self._engine.load()  # blocking; models ship in the wheel

    def sample_input(self) -> dict[str, Any]:
        """Minimal valid sample drawn in-process (no file dependency)."""
        return {"image_b64": _warmup_image_b64(), "doc_type": "invoice", "locale": "zh-CN"}

    def warmup_requests(self, n: int) -> list[DocExtractRequest]:
        return [DocExtractRequest.model_validate(self.sample_input()) for _ in range(n)]

    # ---- Inference --------------------------------------------------------

    def _predict_one(self, req: DocExtractRequest) -> DocExtractResponse:
        t0 = time.perf_counter()
        if req.doc_type not in EXTRACTORS:
            # reject explicitly rather than run the wrong rule table
            raise ImageDecodeError(f"doc_type '{req.doc_type}' not supported (supported: {sorted(EXTRACTORS)})")
        img = preprocess(decode_image(req.image_b64))
        lines = self._engine.recognize(img)
        doc_type, field_dicts = EXTRACTORS[req.doc_type](lines, img.width, img.height)
        fields = [ExtractedField.model_validate(f) for f in field_dicts]
        return DocExtractResponse(
            doc_type=doc_type,
            fields=fields,
            model_version=self._model_version,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    def predict(self, req: DocExtractRequest) -> DocExtractResponse:
        return self._predict_one(req)

    def batch_predict(self, reqs: list[DocExtractRequest]) -> list[DocExtractResponse]:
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
        self, req: DocExtractRequest, resp: DocExtractResponse
    ) -> tuple[DocExtractRequest, DocExtractResponse]:
        """Redaction: never persist the document image; keep a fingerprint."""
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

    def _field_map(self, resp: DocExtractResponse) -> dict[str, str]:
        return {f.name: f.value for f in resp.fields}

    @staticmethod
    def _value_equal(name: str, got: str, want: str) -> bool:
        if name in _MONEY_FIELDS:
            try:
                return abs(float(got) - float(want)) <= 0.011
            except (ValueError, TypeError):
                return False
        return got.strip() == want.strip()

    def match_expectation(self, row: dict, resp: DocExtractResponse) -> bool:
        """Row passes when every expected field matches."""
        expected: dict[str, str] = row.get("fields", {})
        if not expected:
            return resp.doc_type == "unknown" and not resp.fields
        got = self._field_map(resp)
        return all(
            k in got and self._value_equal(k, got[k], v) for k, v in expected.items()
        )

    def evaluate(self, rows: list[dict]) -> dict[str, float]:
        """Field-level accuracy: hit rate over expected field instances."""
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


def _warmup_image_b64() -> str:
    """Draw a minimal invoice sample in-process (no file dependency)."""
    img = Image.new("RGB", (800, 400), (252, 250, 246))
    d = ImageDraw.Draw(img)
    d.text((60, 30), "增值税电子普通发票", fill=(20, 20, 20))
    d.text((60, 90), "发票号码:14432000001234567890", fill=(30, 30, 30))
    d.text((60, 140), "开票日期:2026年11月21日", fill=(30, 30, 30))
    d.text((60, 200), "购买方名称:康泰医药科技有限公司", fill=(30, 30, 30))
    d.text((60, 260), "价税合计(小写):¥267.79", fill=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


# ImageDecodeError from preprocessing means invalid input
__all__ = ["DocExtractor", "ImageDecodeError"]
