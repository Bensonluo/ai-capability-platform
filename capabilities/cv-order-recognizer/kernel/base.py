"""Inference kernel base class.

A kernel implements only inference logic: load() loads weights, predict()
runs preprocess -> inference -> postprocess. Web/concurrency/retry/logging
concerns live in the serving shell (service.py). This module does not depend
on BentoML, so kernels remain portable to other runtimes (Triton, KServe, vLLM).

Eval contract: match_expectation() defines per-sample pass criteria
(default always-true; override it), evaluate() computes summary metrics.
"""
from __future__ import annotations

import abc
import statistics
import time
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel

ReqT = TypeVar("ReqT", bound=BaseModel)
RespT = TypeVar("RespT", bound=BaseModel)


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile without a numpy dependency."""
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


class BaseKernel(abc.ABC, Generic[ReqT, RespT]):
    #: Capability name/version; bump on any weight or logic change.
    name: str = "base"
    version: str = "0.0.0"
    #: Request model used by the eval tooling.
    RequestModel: ClassVar[type[BaseModel]] = BaseModel
    #: Set True after implementing batch_predict; the shell enables batching.
    supports_batch: ClassVar[bool] = False

    # ---- Lifecycle --------------------------------------------------------

    def load(self) -> None:
        """Load weights/external resources. Blocking; runs before readiness."""

    def warmup(self, n: int = 2) -> None:
        """Warm up with n dummy inputs to trigger lazy loads/JIT."""
        for req in self.warmup_requests(n):
            self.predict(req)

    def warmup_requests(self, n: int) -> list[ReqT]:
        """Build warmup inputs; defaults to sample_input()."""
        return [self.RequestModel.model_validate(self.sample_input()) for _ in range(n)]

    def sample_input(self) -> dict[str, Any]:
        """Minimal valid input sample; must be overridden."""
        raise NotImplementedError

    # ---- Inference ---------------------------------------------------------

    @abc.abstractmethod
    def predict(self, req: ReqT) -> RespT:
        """Single inference: preprocess -> model -> postprocess."""

    def batch_predict(self, reqs: list[ReqT]) -> list[RespT]:
        """Batch inference (optional). Override and set supports_batch=True."""
        return [self.predict(r) for r in reqs]

    # ---- Hooks (optional) ----------------------------------------------------

    def health_report(self) -> dict[str, Any]:
        """Deep health info (e.g. memory usage); shallow by default."""
        return {"ok": True}

    def redact(self, req: ReqT, resp: RespT) -> tuple[ReqT, RespT]:
        """Redact a (request, response) pair before recording; override for customer data."""
        return req, resp

    # ---- Eval contract --------------------------------------------------

    def request_from_row(self, row: dict) -> ReqT:
        return self.RequestModel.model_validate(row["request"])

    def match_expectation(self, row: dict, resp: RespT) -> bool:
        """Whether one expected sample is satisfied; override for real criteria."""
        return True

    def evaluate(self, rows: list[dict]) -> dict[str, float]:
        """Compute summary metrics over the eval dataset (accuracy + latency)."""
        if not rows:
            raise ValueError("eval dataset is empty; generate it first")
        hits = 0
        latencies: list[float] = []
        for row in rows:
            req = self.request_from_row(row)
            t0 = time.perf_counter()
            resp = self.predict(req)
            latencies.append((time.perf_counter() - t0) * 1000)
            if self.match_expectation(row, resp):
                hits += 1
        return {
            "n": len(rows),
            "accuracy": hits / len(rows),
            "latency_p50_ms": percentile(latencies, 0.50),
            "latency_p95_ms": percentile(latencies, 0.95),
            "latency_p99_ms": percentile(latencies, 0.99),
            "latency_mean_ms": statistics.fmean(latencies),
        }
