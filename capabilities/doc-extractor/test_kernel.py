"""doc-extractor kernel tests.

Samples are synthetic documents from tools/gen_*.py with known ground
truth; each type includes one low-quality sample.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from kernel.doc_extractor import DocExtractor
from kernel.preprocess import ImageDecodeError, decode_image

SAMPLES = Path(__file__).resolve().parent / "eval" / "samples"


@pytest.fixture(scope="module")
def kernel() -> DocExtractor:
    k = DocExtractor()
    k.load()
    return k


def _b64(png: Path) -> str:
    return base64.b64encode(png.read_bytes()).decode()


def _labels() -> list[dict]:
    return json.loads((SAMPLES / "labels.json").read_text(encoding="utf-8"))


def _field(resp, name: str):
    for f in resp.fields:
        if f.name == name:
            return f
    return None


class TestInvoiceExtraction:
    def test_normal_sample_all_fields(self, kernel, subtests):
        """Normal sample: all fields hit with sane scores and boxes."""
        rows = [r for r in _labels() if r["fields"]]
        row = rows[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "doc_type": "invoice"}
            )
        )
        assert resp.doc_type == "invoice"
        got = {f.name: f for f in resp.fields}
        for name, want in row["fields"].items():
            with subtests.test(field=name):
                f = got.get(name)
                assert f is not None, f"field {name} missing (got: {list(got)})"
                if name == "total_amount":
                    assert abs(float(f.value) - float(want)) <= 0.011
                else:
                    assert f.value == want, f"{name}: {f.value!r} != {want!r}"
                assert 0.5 <= f.confidence <= 1.0
                assert 0 <= f.x <= 1 and 0 <= f.w <= 1 and 0 <= f.y <= 1 and 0 <= f.h <= 1

    def test_bbox_on_text_position(self, kernel):
        """invoice_no box must sit in the upper half (layout fact)."""
        row = _labels()[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "doc_type": "invoice"}
            )
        )
        f = _field(resp, "invoice_no")
        assert f.y < 0.3 and f.x < 0.6  # layout fact

    def test_low_quality_sample_still_extracts(self, kernel):
        """Low-quality sample: no crash; invoice number still readable."""
        rows = _labels()
        low = rows[-1]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / low["image"]), "doc_type": "invoice"}
            )
        )
        assert resp.doc_type == "invoice"
        f = _field(resp, "invoice_no")
        assert f is not None and f.value == low["fields"]["invoice_no"]

    def test_field_accuracy_baseline(self, kernel):
        """Golden-set accuracy >= 0.8 (same bar as the eval gate)."""
        rows = [r | {"request": {"image_b64": _b64(SAMPLES / r["image"]), "doc_type": "invoice"}}
                for r in _labels() if r["fields"]]
        metrics = kernel.evaluate(rows)
        assert metrics["field_accuracy"] >= 0.8, metrics
        assert metrics["latency_p95_ms"] < 5000, metrics


class TestFailureDeclaration:
    def test_non_invoice_declared_unknown(self, kernel):
        """Non-document input -> unknown with empty fields."""
        img = Image.new("RGB", (600, 300), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((50, 100), "这是一份会议通知,请准时参加。", fill=(0, 0, 0))
        import io
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate({"image_b64": base64.b64encode(buf.getvalue()).decode()})
        )
        assert resp.doc_type == "unknown"
        assert resp.fields == []

    def test_invalid_base64_raises_decode_error(self, kernel):
        with pytest.raises(ImageDecodeError):
            kernel.predict(
                type(kernel).RequestModel.model_validate({"image_b64": "not-base64!!!"})
            )

    def test_bank_slip_extraction(self, kernel):
        """Bank slip sample: all fields hit."""
        labels = json.loads((SAMPLES / "labels_bank_slip.json").read_text(encoding="utf-8"))
        row = labels[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "doc_type": "bank_slip"}
            )
        )
        assert resp.doc_type == "bank_slip"
        got = {f.name: f.value for f in resp.fields}
        for name, want in row["fields"].items():
            if name == "total_amount":
                assert abs(float(got[name]) - float(want)) <= 0.011
            else:
                assert got.get(name) == want, f"{name}: {got.get(name)!r} != {want!r}"

    def test_payment_voucher_extraction(self, kernel):
        """Payment voucher sample: all fields hit."""
        labels = json.loads((SAMPLES / "labels_payment_voucher.json").read_text(encoding="utf-8"))
        row = labels[0]
        resp = kernel.predict(
            type(kernel).RequestModel.model_validate(
                {"image_b64": _b64(SAMPLES / row["image"]), "doc_type": "payment_voucher"}
            )
        )
        assert resp.doc_type == "payment_voucher"
        got = {f.name: f.value for f in resp.fields}
        for name, want in row["fields"].items():
            if name == "total_amount":
                assert abs(float(got[name]) - float(want)) <= 0.011
            else:
                assert got.get(name) == want, f"{name}: {got.get(name)!r} != {want!r}"

    def test_three_type_accuracy_baseline(self, kernel):
        """All-type golden-set accuracy >= 0.8 (same bar as the eval gate)."""
        rows = []
        for labels_file in ["labels.json", "labels_bank_slip.json", "labels_payment_voucher.json"]:
            for r in json.loads((SAMPLES / labels_file).read_text(encoding="utf-8")):
                if r["fields"]:
                    rows.append(
                        r | {"request": {"image_b64": _b64(SAMPLES / r["image"]),
                                         "doc_type": r["doc_type"]}}
                    )
        metrics = kernel.evaluate(rows)
        assert metrics["field_accuracy"] >= 0.8, metrics
        assert metrics["latency_p95_ms"] < 5000, metrics

    def test_redact_never_keeps_image(self, kernel):
        req = type(kernel).RequestModel.model_validate(
            {"image_b64": _b64(SAMPLES / _labels()[0]["image"]), "doc_type": "invoice"}
        )
        resp = kernel.predict(req)
        safe_req, _ = kernel.redact(req, resp)
        assert safe_req.image_b64.startswith("<b64:")
        assert "iVBOR" not in safe_req.image_b64


class TestPreprocess:
    def test_decode_rejects_garbage(self):
        with pytest.raises(ImageDecodeError):
            decode_image("gm9vZWxlY3Ryb25pY3M=")

    def test_decode_strips_data_url(self):
        raw = _b64(SAMPLES / _labels()[0]["image"])
        img = decode_image("data:image/png;base64," + raw)
        assert img.mode == "RGB"

class TestBatchConsistency:
    """Batch consistency (BATCHING.md): batch == sequential."""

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
        assert len(batched) == len(reqs)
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
