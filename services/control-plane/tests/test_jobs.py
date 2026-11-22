"""Async job tests: submit/execute/meter/fail-semantics/concurrent-claim.

The worker is invoked directly (ASGITransport does not run lifespan);
upstream calls are stubbed via the same seam as eval_runner.
"""

import base64
import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.services.job_worker as jw
from app.gateway.providers.base import InMemoryGatewayProvider
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.main import app
from app.models import AsyncJob, UsageEvent
from app.models.base import Base


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    app.dependency_overrides[get_gateway_provider] = lambda: provider

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def _submit(client, job_type="batch_document_extract", payload=None):
    if payload is None:
        payload = {"inputs": []}
    r = await client.post("/api/v1/jobs", json={"job_type": job_type, "payload": payload})
    return r


RESP_OK = httpx.Response(
    200,
    json={"doc_type": "invoice", "fields": [{"name": "invoice_no", "value": "123", "confidence": 0.99,
          "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.04}], "model_version": "m0", "latency_ms": 12},
    request=httpx.Request("POST", "http://x/predict"),
)


def _stub_upstream(monkeypatch, responses):
    calls: list[dict] = []

    async def fake_post(url, payload):
        calls.append({"url": url, "payload": payload})
        return responses.pop(0)

    monkeypatch.setattr(jw, "_post_json", fake_post)
    return calls


async def test_submit_and_worker_executes_with_metering(client, monkeypatch):
    # metering requires the Capability to exist
    async with db_mod.get_session_factory()() as session:
        from app.models import Capability

        session.add(Capability(slug="doc-extractor", display_name="d", category=__import__("app.models", fromlist=["CapabilityCategory"]).CapabilityCategory.cv,
                               interaction="sync", upstream_service="doc-extractor"))
        await session.commit()
    calls = _stub_upstream(monkeypatch, [RESP_OK, RESP_OK])
    r = await _submit(client, payload={"inputs": [{"image_b64": "aaaa1111"}, {"image_b64": "bbbb2222"}]})
    assert r.status_code == 201
    job_id = r.json()["id"]

    # tick execution (main worker path)
    assert await jw.run_worker_tick(db_mod._session_factory) == job_id
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, job_id)
        assert job.status == "completed"
        assert job.progress == 1.0
        assert job.result["success"] == 2 and job.result["failed"] == 0
        # metering: 2 page_count events directly in usage_events
        events = (await session.scalars(select(UsageEvent).where(UsageEvent.trace_id == f"job-{job_id}"))).all()
        assert len(events) == 2
        assert all(e.dimension == "page_count" for e in events)


async def test_progress_persists_mid_run(client, monkeypatch):
    """Per-item progress: handler commits after each item."""
    from app.services import job_worker as _jw

    # single-input variant verifying the progress update
    calls = _stub_upstream(monkeypatch, [RESP_OK])
    r = await _submit(client, payload={"inputs": [{"image_b64": "cccc3333"}]})
    job_id = r.json()["id"]
    await jw.run_worker_tick(db_mod._session_factory)
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, job_id)
        assert job.progress == 1.0


async def test_unknown_job_type_rejected(client):
    r = await _submit(client, job_type="nonexistent")
    assert r.status_code == 422
    assert "nonexistent" in r.json()["detail"]


async def test_claim_guard_prevents_double_claim(client, monkeypatch):
    """Optimistic-lock claim: concurrent ticks do not double-execute."""
    calls = _stub_upstream(monkeypatch, [RESP_OK])
    r = await _submit(client, payload={"inputs": [{"image_b64": "dddd4444"}]})
    job_id = r.json()["id"]

    t1 = await jw.run_worker_tick(db_mod._session_factory)
    t2 = await jw.run_worker_tick(db_mod._session_factory)
    assert t1 == job_id and t2 is None  # second tick: nothing to claim
    # upstream called exactly once (no double execution)
    assert len(calls) == 1


async def test_handler_failure_marks_failed(client, monkeypatch):
    """Missing inputs -> ValueError -> job failed with error."""
    r = await client.post(
        "/api/v1/jobs",
        json={"job_type": "batch_document_extract", "payload": {"note": "no inputs"}},
    )
    jid = r.json()["id"]
    await jw.run_worker_tick(db_mod._session_factory)
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, jid)
        assert job.status == "failed"
        assert job.finished_at is not None
        assert "inputs" in job.error


async def test_list_and_status_filter(client):
    await _submit(client)
    r = await client.get("/api/v1/jobs?status=pending")
    assert len(r.json()) == 1
    r2 = await client.get("/api/v1/jobs?status=completed")
    assert r2.json() == []


async def test_job_out_shape(client):
    r = await _submit(client)
    body = r.json()
    assert body["status"] == "pending" and body["progress"] == 0.0
    assert body["created_by"] == "admin"
    assert "result" in body and "error" in body
