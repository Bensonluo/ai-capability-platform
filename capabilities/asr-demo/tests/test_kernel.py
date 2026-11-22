"""Kernel tests: determinism, contract validation, batch consistency, redaction, eval, architecture guard."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kernel.example_detector import ExampleDetector
from schemas import DetectRequest, DetectResponse


@pytest.fixture()
def kernel() -> ExampleDetector:
    k = ExampleDetector()
    k.load()
    return k


def _req(i: int = 1) -> DetectRequest:
    import base64
    return DetectRequest(image_b64=base64.b64encode(f"test-frame-{i}".encode()).decode())


def test_deterministic(kernel: ExampleDetector) -> None:
    """Same input -> identical output (prerequisite for replay/eval); latency_ms excluded."""
    a, b = kernel.predict(_req()), kernel.predict(_req())
    assert a.model_dump(exclude={"latency_ms"}) == b.model_dump(exclude={"latency_ms"})


def test_contract_rejects_invalid_threshold() -> None:
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        DetectRequest(image_b64="abcd1234", threshold=1.5)


def test_batch_matches_single(kernel: ExampleDetector) -> None:
    reqs = [_req(i) for i in range(5)]
    batched = kernel.batch_predict(reqs)
    single = [kernel.predict(r) for r in reqs]
    assert [b.model_dump(exclude={"latency_ms"}) for b in batched] == \
           [s.model_dump(exclude={"latency_ms"}) for s in single]


def test_redact_never_persists_raw_image(kernel: ExampleDetector) -> None:
    req, _ = kernel.redact(_req(), kernel.predict(_req()))
    assert "test-frame-1" not in req.image_b64
    assert req.image_b64.startswith("<b64:")


def test_evaluate_full_accuracy(kernel: ExampleDetector) -> None:
    import base64
    rows = []
    for i in range(4):
        request = {"image_b64": base64.b64encode(f"eval-frame-{i}".encode()).decode(), "threshold": 0.5}
        resp = kernel.predict(DetectRequest.model_validate(request))
        rows.append({"request": request, "expect": {"top_label": resp.detections[0].label}})
    m = kernel.evaluate(rows)
    assert m["n"] == 4
    assert m["accuracy"] == 1.0
    assert m["latency_p99_ms"] > 0


def test_kernel_layer_is_bento_free() -> None:
    """Architecture guard: kernel/ must not import serving frameworks."""
    import re
    banned = re.compile(r"^\s*(import|from)\s+(bentoml|fastapi|flask|uvicorn|starlette)\b", re.MULTILINE | re.IGNORECASE)
    for py in (Path(__file__).resolve().parents[1] / "kernel").glob("*.py"):
        src = py.read_text(encoding="utf-8")
        assert not banned.search(src), f"{py.name} imports a serving framework"
