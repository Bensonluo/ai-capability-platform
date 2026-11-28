"""Generic capability adapter: zero-code onboarding for bare algorithm APIs.

One adapter instance fronts one backend endpoint (a bare FastAPI exposed by
the algorithm team, or a rented cloud GPU HTTP endpoint). It forwards the
caller's request verbatim and pushes one usage event per successful call so
external capabilities keep platform metering without any change on the
algorithm side.

Env:
  ADAPTER_UPSTREAM_URL   full URL of the wrapped backend (required)
  ADAPTER_TIMEOUT_S      upstream timeout, default 300 (long CV/video calls)
  ADAPTER_METERING_DIM   dimension name, e.g. image_count (empty = no metering)
  ADAPTER_METERING_QUANTITY  quantity per call, default 1.0
  CAP_USAGE_ENDPOINT     control-plane usage ingest URL (metering target)
  CAP_SERVICE_TOKEN      usage reporting service token
  CAP_CAPABILITY_ID / CAP_TENANT_ID / CAP_WORKSPACE_ID  metering attribution
"""

import logging
import os
import time

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

log = logging.getLogger("adapter")

UPSTREAM_URL = os.getenv("ADAPTER_UPSTREAM_URL", "").rstrip("/")
UPSTREAM_TIMEOUT_S = float(os.getenv("ADAPTER_TIMEOUT_S", "300"))
METERING_DIM = os.getenv("ADAPTER_METERING_DIM", "").strip()
METERING_QUANTITY = float(os.getenv("ADAPTER_METERING_QUANTITY", "1.0"))
USAGE_ENDPOINT = os.getenv("CAP_USAGE_ENDPOINT", "").rstrip("/")
SERVICE_TOKEN = os.getenv("CAP_SERVICE_TOKEN", "")
CAPABILITY_ID = os.getenv("CAP_CAPABILITY_ID", "")
TENANT_ID = os.getenv("CAP_TENANT_ID", "1")
WORKSPACE_ID = os.getenv("CAP_WORKSPACE_ID", "1")

app = FastAPI(title="CAP Adapter", docs_url=None, redoc_url=None, openapi_url=None)

# headers that must not be forwarded: hop-by-hop + caller credentials.
# APISIX key-auth does not strip X-API-Key, and Authorization/Cookie/
# X-Service-Token must never reach an external endpoint.
_SKIP_HEADERS = {
    "host", "content-length", "transfer-encoding", "connection", "keep-alive",
    "x-api-key", "authorization", "cookie", "x-service-token",
}


def _forward_headers(request: Request) -> dict[str, str]:
    out = {}
    for name, value in request.headers.items():
        if name.lower() not in _SKIP_HEADERS:
            out[name] = value
    return out


async def _report_usage(latency_ms: int, status_code: int) -> None:
    """Push one metering event to the control plane (best effort)."""
    if not (METERING_DIM and USAGE_ENDPOINT and SERVICE_TOKEN and CAPABILITY_ID):
        return
    if status_code >= 400:
        return
    body = {
        "events": [
            {
                "event_id": f"adapter-{time.time_ns()}",
                "capability_id": int(CAPABILITY_ID),
                "dimension": METERING_DIM,
                "quantity": METERING_QUANTITY,
                "latency_ms": latency_ms,
                "status_code": status_code,
                "tenant_id": int(TENANT_ID or 1),
                "workspace_id": int(WORKSPACE_ID or 1),
            }
        ]
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                USAGE_ENDPOINT,
                json=body,
                headers={"X-Service-Token": SERVICE_TOKEN, "Content-Type": "application/json"},
            )
            if resp.status_code >= 400:
                log.warning("usage report rejected: HTTP %d", resp.status_code)
    except httpx.HTTPError:
        log.warning("usage report unreachable", exc_info=True)


@app.get("/adapter/healthz")
async def healthz() -> dict:
    return {"ok": True, "upstream": UPSTREAM_URL or None}


async def _proxy(request: Request) -> Response:
    if not UPSTREAM_URL:
        return JSONResponse(status_code=503, content={"detail": "ADAPTER_UPSTREAM_URL not set"})
    target = f"{UPSTREAM_URL}/{request.url.path.lstrip('/')}"
    if request.url.query:
        target = f"{target}?{request.url.query}"
    body = await request.body()
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT_S) as client:
            resp = await client.request(
                request.method,
                target,
                content=body,
                headers=_forward_headers(request),
            )
    except httpx.HTTPError as e:
        log.warning("upstream %s unreachable: %s", target, e)
        return JSONResponse(status_code=502, content={"detail": f"upstream unreachable: {e}"})
    latency_ms = int((time.perf_counter() - t0) * 1000)
    await _report_usage(latency_ms, resp.status_code)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type"),
    )


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
async def proxy(request: Request, path: str) -> Response:
    return await _proxy(request)
