"""BentoML serving shell.

Wraps an inference kernel (kernel/) with production engineering:
concurrency limits, dynamic batching, backpressure, structured JSON logging,
trace-id propagation, usage reporting, and request recording.

The kernel and contract models are selected via environment variables
(see capability.yaml): KERNEL, CAP_REQUEST_MODEL, CAP_RESPONSE_MODEL.
"""
import asyncio
import atexit
import importlib
import json
import logging
import os
import time
from collections.abc import AsyncGenerator
from typing import Any, Callable

import bentoml
from pydantic import BaseModel

from framework.batcher import BackpressureError, DynamicBatcher
from framework.governance import JsonFormatter, Recorder, field_log, new_trace_id, utc_now_iso
from framework.reporter import UsageReporter

log = logging.getLogger("capability")
log.setLevel(os.getenv("CAP_LOG_LEVEL", "INFO"))
_handler = logging.StreamHandler()
_handler.setFormatter(JsonFormatter(os.getenv("CAP_NAME", "cv.detector.demo")))
log.addHandler(_handler)
log.propagate = False


def _resolve_entry(entry: str) -> type:
    module_path, _, cls_name = entry.partition(":")
    return getattr(importlib.import_module(module_path), cls_name)


KERNEL_ENTRY = os.getenv("KERNEL", "kernel.example_detector:ExampleDetector")
REQUEST_MODEL = _resolve_entry(os.getenv("CAP_REQUEST_MODEL", "schemas:DetectRequest"))
RESPONSE_MODEL = _resolve_entry(os.getenv("CAP_RESPONSE_MODEL", "schemas:DetectResponse"))

# Streaming support: enabled when the kernel implements stream_predict().
# Metered per frame via CAP_STREAM_METERING_DIM at end of stream.
STREAM_REQUEST_MODEL_NAME = os.getenv("CAP_STREAM_REQUEST_MODEL", "")

# Metering extractors: dimension -> quantity per request (see capability.yaml).
METERING_EXTRACTORS: dict[str, Callable[[BaseModel, BaseModel], int]] = {
    "image_count": lambda req, resp: 1,
}


class StatusReport(BaseModel):
    ok: bool
    kernel: str
    version: str
    checked_at: str
    health: dict[str, Any] = {}


@bentoml.service(
    name=os.getenv("CAP_NAME", "cv-detector-demo"),
    # Resource profile mirrors capability.yaml spec.runtime / spec.sla.
    resources={"cpu": os.getenv("CAP_CPU", "2"), "memory": os.getenv("CAP_MEMORY", "2Gi")},
    traffic={
        "timeout": int(os.getenv("CAP_TIMEOUT_S", "10")),
        "concurrency": int(os.getenv("CAP_TRAFFIC_CONCURRENCY", "64")),
    },
)
class CapabilityService:
    def __init__(self) -> None:
        kernel_cls = _resolve_entry(KERNEL_ENTRY)
        self.kernel = kernel_cls()
        self.kernel.load()   # blocking; service is not ready until loaded
        self.kernel.warmup()
        field_log(log, logging.INFO, "kernel_loaded", kernel=KERNEL_ENTRY, version=self.kernel.version)

        # In-process concurrency cap; requests beyond this queue on the semaphore.
        self._sem = asyncio.Semaphore(int(os.getenv("CAP_MAX_CONCURRENCY", "8")))

        self._batcher: DynamicBatcher | None = None
        if os.getenv("CAP_ENABLE_BATCH", "1") == "1" and self.kernel.supports_batch:
            self._batcher = DynamicBatcher(
                self.kernel.batch_predict,
                max_batch=int(os.getenv("CAP_MAX_BATCH", "16")),
                max_delay_ms=int(os.getenv("CAP_BATCH_DELAY_MS", "50")),
                max_queue=int(os.getenv("CAP_MAX_QUEUE", "256")),
            )

        self._recorder = Recorder(
            sample_rate=float(os.getenv("CAP_RECORD_RATE", "0.1")),
            directory=os.getenv("CAP_RECORD_DIR", "recordings"),
            mode=os.getenv("CAP_RECORD_MODE", "redacted"),  # redacted | faithful
        )

        # Usage reporting (journal-first, at-least-once). No-op when CAP_USAGE_ENDPOINT is empty.
        self._reporter = UsageReporter.from_env().start()
        atexit.register(self._reporter.stop)
        # Platform identity defaults, set at deployment time.
        self._tenant_id = int(os.getenv("CAP_TENANT_ID", "1"))
        self._workspace_id = int(os.getenv("CAP_WORKSPACE_ID", "1"))
        self._capability_id = int(os.getenv("CAP_CAPABILITY_ID", "1"))

    # ---- Main API -------------------------------------------------------

    @bentoml.api(
        input_spec=REQUEST_MODEL,    # request body is the contract model itself
        output_spec=RESPONSE_MODEL,
    )
    async def predict(self, ctx: bentoml.Context, **fields: Any) -> Any:
        req = REQUEST_MODEL.model_validate(fields)
        headers = ctx.request.headers if ctx.request is not None else {}
        trace_id = (headers.get("x-trace-id") or headers.get("X-Trace-Id") or new_trace_id())
        tenant = headers.get("x-tenant-id") or headers.get("X-Tenant-Id") or "anonymous"
        # Consumer identity injected by the gateway; empty when called directly.
        consumer = (headers.get("x-consumer-name") or headers.get("X-Consumer-Name") or "")

        start = time.perf_counter()
        status = "ok"
        try:
            async with self._sem:
                if self._batcher is not None:
                    resp = await self._batcher.submit(req)
                else:
                    resp = await asyncio.to_thread(self.kernel.predict, req)
        except BackpressureError:
            status = "backpressure"
            field_log(log, logging.WARNING, "request", trace_id=trace_id, tenant=tenant, status=status)
            self._report_failure(trace_id, req, status_code=429, consumer_name=consumer)
            raise bentoml.exceptions.TooManyRequests("service overloaded, retry later") from None
        except Exception:
            status = "error"
            field_log(log, logging.ERROR, "request", trace_id=trace_id, tenant=tenant, status=status)
            self._report_failure(trace_id, req, status_code=500, consumer_name=consumer)
            raise
        latency_ms = (time.perf_counter() - start) * 1000

        metering = {k: ext(req, resp) for k, ext in METERING_EXTRACTORS.items()}
        try:
            ctx.response.headers["x-trace-id"] = trace_id
            # Metering response headers; also captured in gateway access logs.
            for dim, qty in metering.items():
                ctx.response.headers[f"x-cap-{dim}"] = str(qty)
            if consumer:
                ctx.response.headers["x-cap-consumer"] = consumer
        except Exception:  # noqa: BLE001 - header write failure must not fail the request
            pass

        field_log(
            log, logging.INFO, "request",
            trace_id=trace_id, tenant=tenant, status=status,
            latency_ms=round(latency_ms, 2), metering=metering,
            model_version=getattr(resp, "model_version", ""),
        )
        self._report_usage(trace_id, req, metering, latency_ms, status_code=200, consumer_name=consumer)
        self._recorder.maybe_record(self.kernel.redact, trace_id, req, resp)
        return resp

    # ---- Streaming API (enabled when the kernel implements stream_predict) --

    @bentoml.api(route="/stream_predict", input_spec=STREAM_REQUEST_MODEL)
    async def stream_predict(self, ctx: bentoml.Context, **fields: Any) -> AsyncGenerator[str]:
        """Stream inference; yields concatenated JSON objects."""
        if not STREAM_REQUEST_MODEL_NAME or not hasattr(self.kernel, "stream_predict"):
            raise bentoml.exceptions.NotFound(
                "streaming not enabled for this capability (kernel lacks stream_predict)"
            )
        stream_req_model = _resolve_entry(STREAM_REQUEST_MODEL_NAME)
        req = stream_req_model.model_validate(fields)
        headers = ctx.request.headers if ctx.request is not None else {}
        trace_id = headers.get("x-trace-id") or headers.get("X-Trace-Id") or new_trace_id()
        consumer = headers.get("x-consumer-name") or headers.get("X-Consumer-Name") or ""
        dim = os.getenv("CAP_STREAM_METERING_DIM", "token_count")

        n_frames = 0
        t0 = time.perf_counter()
        async for chunk in self.kernel.stream_predict(req):
            n_frames += 1
            yield json.dumps({"delta": chunk, "index": n_frames}, ensure_ascii=False)
        # Meter at end of stream (response headers are already sent).
        self._reporter.record(
            tenant_id=int(os.getenv("CAP_TENANT_ID", "1")),
            workspace_id=int(os.getenv("CAP_WORKSPACE_ID", "1")),
            capability_id=int(os.getenv("CAP_CAPABILITY_ID", "1")),
            capability_version=self.kernel.version,
            dimension=dim, quantity=float(n_frames),
            latency_ms=int((time.perf_counter() - t0) * 1000),
            status_code=200, trace_id=trace_id, consumer_name=consumer,
        )
        field_log(
            log, logging.INFO, "stream",
            trace_id=trace_id, status="ok", frames=n_frames, dim=dim,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    # ---- Usage reporting --------------------------------------------------

    def _report_usage(self, trace_id: str, req: BaseModel, metering: dict[str, int],
                      latency_ms: float, status_code: int, consumer_name: str = "") -> None:
        for dimension, quantity in metering.items():
            if quantity <= 0:
                continue
            self._reporter.record(
                tenant_id=self._tenant_id, workspace_id=self._workspace_id,
                capability_id=self._capability_id,
                capability_version=self.kernel.version,
                dimension=dimension, quantity=float(quantity),
                latency_ms=int(latency_ms), status_code=status_code, trace_id=trace_id,
                consumer_name=consumer_name,
            )

    def _report_failure(self, trace_id: str, req: BaseModel, status_code: int,
                        consumer_name: str = "") -> None:
        for dimension in METERING_EXTRACTORS:
            self._reporter.record(
                tenant_id=self._tenant_id, workspace_id=self._workspace_id,
                capability_id=self._capability_id,
                capability_version=self.kernel.version,
                dimension=dimension, quantity=1.0,
                latency_ms=0, status_code=status_code, trace_id=trace_id,
                consumer_name=consumer_name,
            )

    # ---- Ops endpoints ---------------------------------------------------

    @bentoml.api(route="/status")
    def status(self) -> StatusReport:
        """Deep health check for probes and inspection."""
        health = {"ok": True}
        try:
            health = self.kernel.health_report()
        except Exception:  # noqa: BLE001
            health = {"ok": False, "error": "health_report raised"}
        return StatusReport(
            ok=bool(health.get("ok", True)),
            kernel=self.kernel.name,
            version=self.kernel.version,
            checked_at=utc_now_iso(),
            health=health,
        )
