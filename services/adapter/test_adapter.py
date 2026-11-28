"""Adapter proxy tests: forwarding, metering push, upstream failure.

httpx.AsyncClient is patched globally, so fake client classes capture the
real class first to avoid self-recursion.
"""

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import main as am

_RealAsyncClient = httpx.AsyncClient


def _fake_client_factory(transport):
    """Build an AsyncClient stand-in that routes through the given transport."""

    class CtxClient:
        def __init__(self, *a, **k):
            self._client = _RealAsyncClient(transport=transport)

        async def __aenter__(self):
            return self._client

        async def __aexit__(self, *a):
            await self._client.aclose()

    return CtxClient


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(am, "UPSTREAM_URL", "http://bare-api:8000")
    monkeypatch.setattr(am, "METERING_DIM", "image_count")
    monkeypatch.setattr(am, "USAGE_ENDPOINT", "http://control-plane:8100/api/v1/usage/events")
    monkeypatch.setattr(am, "SERVICE_TOKEN", "tok")
    monkeypatch.setattr(am, "CAPABILITY_ID", "3")
    async with AsyncClient(transport=ASGITransport(app=am.app), base_url="http://test") as ac:
        yield ac


async def test_healthz(client):
    r = await client.get("/adapter/healthz")
    assert r.status_code == 200
    assert r.json()["upstream"] == "http://bare-api:8000"


async def test_forwards_request_and_response(client, monkeypatch):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        # usage push hits the control plane, upstream push hits the bare API
        if "control-plane" in str(request.url):
            return httpx.Response(200)
        return httpx.Response(200, json={"result": "ok"})

    monkeypatch.setattr(am.httpx, "AsyncClient", _fake_client_factory(httpx.MockTransport(handler)))

    r = await client.post(
        "/predict?frame=7",
        json={"video_url": "s3://x/y.mp4"},
        headers={"X-API-Key": "cap_secret", "Authorization": "Bearer sess", "X-Consumer-Name": "cap_abc1"},
    )
    assert r.status_code == 200 and r.json() == {"result": "ok"}
    upstream = requests[0]
    assert str(upstream.url) == "http://bare-api:8000/predict?frame=7"
    assert upstream.method == "POST"
    assert b"video_url" in upstream.read()
    # caller credentials must NOT reach the external endpoint; attribution rides
    assert upstream.headers.get("x-api-key") is None
    assert upstream.headers.get("authorization") is None
    assert upstream.headers.get("x-consumer-name") == "cap_abc1"
    # metering event pushed to the control plane with the service token
    usage = requests[1]
    assert str(usage.url).endswith("/api/v1/usage/events")
    assert usage.headers["X-Service-Token"] == "tok"
    body = usage.read()
    assert b"image_count" in body and b"capability_id" in body


async def test_unreachable_upstream_returns_502(client, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if "control-plane" in str(request.url):
            return httpx.Response(200)
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(am.httpx, "AsyncClient", _fake_client_factory(httpx.MockTransport(handler)))
    r = await client.post("/predict", json={})
    assert r.status_code == 502


async def test_successful_call_reports_usage(client, monkeypatch):
    pushed: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        if "control-plane" in str(request.url):
            pushed.append(json.loads(request.read()))
            return httpx.Response(200)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(am.httpx, "AsyncClient", _fake_client_factory(httpx.MockTransport(handler)))
    r = await client.post("/predict", json={})
    assert r.status_code == 200
    assert len(pushed) == 1
    event = pushed[0]["events"][0]
    assert event["dimension"] == "image_count"
    assert event["capability_id"] == 3
    assert event["status_code"] == 200


async def test_usage_report_filters_failures_and_unconfigured(monkeypatch):
    """Real _report_usage: success pushes once; 4xx/5xx and unconfigured push nothing."""
    monkeypatch.setattr(am, "METERING_DIM", "image_count")
    monkeypatch.setattr(am, "USAGE_ENDPOINT", "http://control-plane:8100/api/v1/usage/events")
    monkeypatch.setattr(am, "SERVICE_TOKEN", "tok")
    monkeypatch.setattr(am, "CAPABILITY_ID", "3")
    monkeypatch.setattr(am, "TENANT_ID", "2")
    monkeypatch.setattr(am, "WORKSPACE_ID", "5")
    pushed: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        pushed.append(json.loads(request.read()))
        return httpx.Response(200)

    monkeypatch.setattr(am.httpx, "AsyncClient", _fake_client_factory(httpx.MockTransport(handler)))

    await am._report_usage(latency_ms=12, status_code=200)
    assert len(pushed) == 1

    await am._report_usage(latency_ms=12, status_code=500)
    await am._report_usage(latency_ms=12, status_code=404)
    assert len(pushed) == 1  # failures are not metered

    monkeypatch.setattr(am, "METERING_DIM", "")
    await am._report_usage(latency_ms=12, status_code=200)
    assert len(pushed) == 1  # unconfigured = silent no-op
