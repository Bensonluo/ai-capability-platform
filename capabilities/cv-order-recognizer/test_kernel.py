"""cv-order-recognizer kernel tests.

Samples are synthetic receipts from tools/gen_receipts.py with known ground
truth; the low-quality sample is downscaled and noised.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from kernel.order_recognizer import OrderRecognizer
from kernel.preprocess import ImageDecodeError, decode_image

SAMPLES = Path(__file__).resolve().parent / "eval" / "samples"


@pytest.fixture(scope="module")
def kernel() -> OrderRecognizer:
    k = OrderRecognizer()
    k.load()
    return k


def _b64(png: Path) -> str:
    return base64.b64encode(png.read_bytes()).decode()


def _labels() -> list[dict]:
    return json.loads((SAMPLES / "labels.json").read_text(encoding="utf-8"))


def _field_map(resp):
    got = {f.name: f.value for f in resp.fields}
    if resp.order_no:
        got["order_no"] = resp.order_no
    if resp.total_amount:
        got["total_amount"] = f"{resp.total_amount:.2f}"
    return got


class TestReceiptExtraction:
    def test_normal_sample_all_fields(self, kernel, subtests):
        """Normal sample: all four fields hit with sane boxes and scores."""
        rows = [r for r in _labels() if r["fields"]]
        row = rows[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "locale": "zh-CN"}
            )
        )
        got = _field_map(resp)
        for name, want in row["fields"].items():
            with subtests.test(field=name):
                assert name in got, f"field {name} missing (got: {list(got)})"
                if name == "total_amount":
                    assert abs(float(got[name]) - float(want)) <= 0.011
                else:
                    assert got[name] == want, f"{name}: {got[name]!r} != {want!r}"
        # top-level fields
        assert resp.order_no == row["fields"]["order_no"]
        assert abs(resp.total_amount - float(row["fields"]["total_amount"])) <= 0.011
        assert resp.currency == "CNY"
        # one box per matched field, normalized coordinates
        assert len(resp.boxes) == len(row["fields"])
        for b in resp.boxes:
            assert 0 <= b.x <= 1 and 0 <= b.w <= 1 and 0 <= b.y <= 1 and 0 <= b.h <= 1
            assert b.confidence >= 0.5

    def test_box_position_semantics(self, kernel):
        """The order_no box must sit in the upper half (layout fact)."""
        row = _labels()[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "locale": "zh-CN"}
            )
        )
        order_box = next(b for b in resp.boxes if b.label == "order_no")
        assert order_box.y < 0.35

    def test_low_quality_still_extracts_core(self, kernel):
        """Low-quality sample: no crash; order_no still readable."""
        low = _labels()[-1]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / low["image"]), "locale": "zh-CN"}
            )
        )
        assert resp.order_no == low["fields"]["order_no"]

    def test_field_accuracy_baseline(self, kernel):
        """Golden-set field accuracy >= 0.8 (same bar as the eval gate)."""
        rows = [
            r | {"request": {"image_b64": _b64(SAMPLES / r["image"]), "locale": "zh-CN"}}
            for r in _labels()
            if r["fields"]
        ]
        metrics = kernel.evaluate(rows)
        assert metrics["field_accuracy"] >= 0.8, metrics
        assert metrics["latency_p95_ms"] < 5000, metrics


class TestFailureDeclaration:
    def test_non_receipt_declared_empty(self, kernel):
        """Non-receipt input -> empty order_no and zero total (declared semantics)."""
        img = Image.new("RGB", (600, 300), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((50, 100), "这是一份会议通知,请准时参加。", fill=(0, 0, 0))
        import io

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": base64.b64encode(buf.getvalue()).decode()}
            )
        )
        assert resp.order_no == ""
        assert resp.total_amount == 0.0
        assert resp.boxes == []

    def test_invalid_base64_raises(self, kernel):
        with pytest.raises(ImageDecodeError):
            kernel.predict(
                type(kernel).RequestModel.model_validate({"image_b64": "not-base64!!!"})
            )

    def test_redact_never_keeps_image(self, kernel):
        req = type(kernel).RequestModel.model_validate(
            {"image_b64": _b64(SAMPLES / _labels()[0]["image"])}
        )
        resp = kernel.predict(req)
        safe_req, _ = kernel.redact(req, resp)
        assert safe_req.image_b64.startswith("<b64:")


class TestPreprocess:
    def test_decode_rejects_garbage(self):
        with pytest.raises(ImageDecodeError):
            decode_image("gm9vZWxlY3Ryb25pY3M=")

class TestBatchConsistency:
    """Batch consistency (BATCHING.md): batch results must equal sequential."""

    def test_batch_matches_sequential(self, kernel):
        rows = [r for r in _labels() if r["fields"]]
        reqs = [
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / r["image"]),
                 **({"doc_type": r.get("doc_type", "invoice")} if "doc_type" in r else {"locale": "zh-CN"})}
            )
            for r in rows
        ]
        assert len(reqs) >= 3
        batched = kernel.batch_predict(reqs)
        assert len(batched) == len(reqs)  # order preserved, nothing dropped
        for req, batch_resp in zip(reqs, batched):
            solo = kernel.predict(req)
            assert batch_resp.model_version == solo.model_version
            bmap = {f.name: f.value for f in getattr(batch_resp, "fields", [])}
            smap = {f.name: f.value for f in getattr(solo, "fields", [])}
            if hasattr(batch_resp, "order_no"):
                assert batch_resp.order_no == solo.order_no
                assert abs(batch_resp.total_amount - solo.total_amount) <= 1e-9
            else:
                assert bmap == smap, f"batch != sequential: {bmap} vs {smap}"
