"""Example kernel: deterministic mock CV detector (no GPU, no ML deps).

Serves as a working reference for kernel structure; replace the mock
implementation with real model code.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any

from kernel.base import BaseKernel
from schemas import DetectRequest, DetectResponse, Detection

_LABELS = ["person", "car", "forklift", "helmet"]


class ExampleDetector(BaseKernel[DetectRequest, DetectResponse]):
    name = "cv.detector.demo"
    version = "0.1.0"
    RequestModel = DetectRequest
    supports_batch = True  # batch_predict implemented; shell enables batching

    # ---- Lifecycle --------------------------------------------------------

    def load(self) -> None:
        # Load weights here (blocking; runs before readiness)
        # self._model = torch.jit.load("weights/best.torchscript", map_location="cuda")
        self._model_version = "poc-mock-v1"

    def sample_input(self) -> dict[str, Any]:
        return {"image_b64": "aGVsbG8gZmFjdG9yeQ==", "threshold": 0.5}

    # ---- Inference --------------------------------------------------------

    def preprocess(self, req: DetectRequest) -> bytes:
        # b64 decode / resize / normalize ...
        return hashlib.md5(req.image_b64.encode()).digest()

    def _infer_raw(self, raws: list[bytes], threshold: float) -> list[list[Detection]]:
        # Model forward (mock here: deterministic boxes from the image hash)
        out: list[list[Detection]] = []
        for raw in raws:
            label = _LABELS[raw[0] % len(_LABELS)]
            score = 0.5 + raw[1] / 512.0  # 0.50 ~ 0.998
            box = [float(raw[2]), float(raw[3]), float(raw[2]) + float(raw[4]) + 1.0, float(raw[3]) + float(raw[5]) + 1.0]
            dets = [Detection(label=label, score=round(score, 4), box=[round(v, 2) for v in box])] if score >= threshold else []
            out.append(dets)
        return out

    def postprocess(self, req: DetectRequest, dets: list[Detection], elapsed_ms: float) -> DetectResponse:
        # NMS / map coordinates back to the original image ...
        raw = hashlib.md5(req.image_b64.encode()).digest()
        return DetectResponse(
            detections=dets,
            image_width=256 + raw[6],
            image_height=256 + raw[7],
            model_version=self._model_version,
            latency_ms=round(elapsed_ms, 3),
        )

    def predict(self, req: DetectRequest) -> DetectResponse:
        t0 = time.perf_counter()
        raw = self.preprocess(req)
        (dets,) = self._infer_raw([raw], req.threshold)
        return self.postprocess(req, dets, (time.perf_counter() - t0) * 1000)

    def batch_predict(self, reqs: list[DetectRequest]) -> list[DetectResponse]:
        """Single forward for the whole batch (mock cost model below)."""
        t0 = time.perf_counter()
        raws = [self.preprocess(r) for r in reqs]
        all_dets = self._infer_raw(raws, min(r.threshold for r in reqs))
        elapsed = (time.perf_counter() - t0) * 1000
        # Mock cost: 8ms fixed per image + 2ms per image after batching
        time.sleep((0.008 + 0.002 * len(reqs)) / max(len(reqs), 1) * len(reqs) * 0.001)
        out = []
        for req, dets in zip(reqs, all_dets):
            keep = [d for d in dets if d.score >= req.threshold]
            out.append(self.postprocess(req, keep, elapsed / len(reqs)))
        return out

    # ---- Hooks ------------------------------------------------------------

    def redact(self, req: DetectRequest, resp: DetectResponse) -> tuple[DetectRequest, DetectResponse]:
        """Redaction: drop image content, keep a length+md5 fingerprint."""
        safe_req = req.model_copy(update={"image_b64": f"<b64:{len(req.image_b64)}:{hashlib.md5(req.image_b64.encode()).hexdigest()[:8]}>"})
        return safe_req, resp

    # ---- Eval contract ----------------------------------------------------

    def match_expectation(self, row: dict, resp: DetectResponse) -> bool:
        exp = row.get("expect", {})
        if "top_label" not in exp:
            return True
        return bool(resp.detections) and resp.detections[0].label == exp["top_label"]
