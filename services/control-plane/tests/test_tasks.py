"""Business /tasks protocol tests: auth, submit, gate, retry, timeout, callback.

The worker runs via run_worker_tick directly (ASGITransport skips lifespan);
upstream calls and callbacks are stubbed at the seams.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.tasks as tasks_module
import app.db as db_mod
import app.services.job_worker as jw
from app.api.deps import set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import (
    ApiKey,
    AsyncJob,
    BackendKind,
    Capability,
    CapabilityBackend,
    CapabilityCategory,
    Tenant,
    Workspace,
)
from app.models.base import Base
from app.services.keys import generate_api_key
from tests.fake_upstream import FakeUpstream

RESP_OK = httpx.Response(
    200,
    json={"risk": "none", "frame": 1, "model_version": "v1"},
    request=httpx.Request("POST", "http://x/predict"),
)


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tasks.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


_seed_seq = 0


async def _seed(session, *, max_concurrency=1) -> tuple[str, str]:
    """Capability + primary backend + an API key; returns (plaintext_key, slug)."""
    global _seed_seq
    _seed_seq += 1
    slug = f"video-compliance-{_seed_seq}"
    tenant = Tenant(name=f"t{_seed_seq}")
    session.add(tenant)
    await session.flush()
    ws = Workspace(tenant_id=tenant.id, name="ws1")
    session.add(ws)
    await session.flush()
    cap = Capability(slug=slug, display_name="vc",
                     category=CapabilityCategory.cv, interaction="async-job",
                     upstream_service=slug, upstream_port=3000)
    session.add(cap)
    await session.flush()
    session.add(CapabilityBackend(capability_id=cap.id, name="gpu-0",
                                  kind=BackendKind.k8s_service, address=slug,
                                  port=3000, max_concurrency=max_concurrency))
    gen = generate_api_key()
    session.add(ApiKey(workspace_id=ws.id, key_prefix=gen.key_prefix, key_hash=gen.key_hash,
                       name="biz", created_by="admin"))
    await session.commit()
    return gen.plaintext, slug


async def _task_submit(client, key, slug="video-compliance", **kwargs):
    body = {"capability_slug": slug, "request": {"video_url": "s3://a/b.mp4"}, **kwargs}
    return await client.post("/api/v1/tasks", json=body, headers={"X-API-Key": key})


# ---- auth ----


async def test_submit_requires_api_key(client):
    r = await client.post("/api/v1/tasks", json={"capability_slug": "x", "request": {}})
    assert r.status_code == 401


async def test_submit_rejects_bad_key(client):
    async with db_mod.get_session_factory()() as session:
        await _seed(session)
    r = await _task_submit(client, "cap_wrongkey")
    assert r.status_code == 401


# ---- submit / execute ----


async def test_submit_and_execute_with_backend_assignment(client, monkeypatch):
    calls: list[dict] = []

    async def fake_post(url, payload, headers=None, timeout_s=None):
        calls.append({"url": url, "headers": headers or {}})
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)

    r = await _task_submit(client, key, slug=slug)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "pending" and body["queue_position"] == 1
    assert body["capability"] == slug
    task_id = body["task_id"]

    assert await jw.run_worker_tick(db_mod._session_factory) == task_id
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, task_id)
        assert job.status == "completed"
        assert job.result == {"risk": "none", "frame": 1, "model_version": "v1"}
        assert job.backend_id is not None
        assert job.tenant_id == 1 and job.workspace_id == 1
        assert job.attempts == 1
    # consumer attribution forwarded upstream
    assert calls[0]["headers"].get("X-Consumer-Name") == key[:8]


async def test_poll_returns_result_and_error_masking(client, monkeypatch):
    async def fake_post(url, payload, headers=None, timeout_s=None):
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    r = await _task_submit(client, key, slug=slug)
    tid = r.json()["task_id"]
    await jw.run_worker_tick(db_mod._session_factory)

    g = await client.get(f"/api/v1/tasks/{tid}", headers={"X-API-Key": key})
    assert g.status_code == 200
    assert g.json()["status"] == "completed" and g.json()["result"]["risk"] == "none"

    # another key must not read someone else's task
    async with db_mod.get_session_factory()() as session:
        key2, _ = await _seed(session, max_concurrency=2)
    # _seed adds a second capability; reuse key1's task with key2's prefix would 403
    # (key2 has its own capability; direct ownership check exercised below)
    forbidden = await client.get(f"/api/v1/tasks/{tid}", headers={"X-API-Key": key2})
    assert forbidden.status_code == 403


async def test_submit_rejects_capability_without_backend(client):
    async with db_mod.get_session_factory()() as session:
        key, _ = await _seed(session)
        cap = Capability(slug="no-backend", display_name="nb",
                         category=CapabilityCategory.cv, upstream_service="no-backend")
        session.add(cap)
        await session.commit()
    r = await _task_submit(client, key, slug="no-backend")
    assert r.status_code == 422
    assert "backend" in r.json()["detail"]


# ---- concurrency gate ----


async def test_gate_blocks_second_task_when_backend_full(client, monkeypatch):
    """max_concurrency=1: a slow running task blocks further claims."""
    released = False

    class SlowResp(httpx.Response):
        pass

    async def fake_post(url, payload, headers=None, timeout_s=None):
        if released:
            return RESP_OK
        await __import__("asyncio").sleep(3600)  # simulated long video inference
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session, max_concurrency=1)

    r1 = await _task_submit(client, key, slug=slug)
    r2 = await _task_submit(client, key, slug=slug)
    t1, t2 = r1.json()["task_id"], r2.json()["task_id"]

    # start tick 1 in the background (long-running)
    import asyncio

    tick1 = asyncio.create_task(jw.run_worker_tick(db_mod._session_factory))
    await asyncio.sleep(0.1)
    async with db_mod.get_session_factory()() as session:
        job1 = await session.get(AsyncJob, t1)
        assert job1.status == "running"
    # tick 2 must not claim t2: sole backend at capacity
    got = await asyncio.wait_for(jw.run_worker_tick(db_mod._session_factory), timeout=1.0)
    assert got is None
    async with db_mod.get_session_factory()() as session:
        job2 = await session.get(AsyncJob, t2)
        assert job2.status == "pending" and job2.backend_id is None
    released = True
    tick1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick1


# ---- retry / backoff / dead-letter ----


async def test_transient_failure_retries_then_succeeds(client, monkeypatch):
    attempts = {"n": 0}

    async def fake_post(url, payload, headers=None, timeout_s=None):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectError("boom")
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)

    tid = (await _task_submit(client, key, slug=slug, max_attempts=3)).json()["task_id"]
    await jw.run_worker_tick(db_mod._session_factory)  # fails, schedules retry
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, tid)
        assert job.status == "pending"
        assert job.next_retry_at is not None
        assert job.attempts == 1
        assert "attempt 1/3" in job.error
        assert job.backend_id is None  # cleared for re-pick
    # backoff not elapsed yet -> not claimable
    assert await jw.run_worker_tick(db_mod._session_factory) is None
    # simulate time passing
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, tid)
        job.next_retry_at = job.next_retry_at.replace(year=2020)
        await session.commit()
    assert await jw.run_worker_tick(db_mod._session_factory) == tid
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, tid)
        assert job.status == "completed" and job.attempts == 2


async def test_bad_payload_dead_letters_immediately(client):
    """ValueError (permanent) -> failed at once, no retry scheduled."""
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
        cap_id = (await session.scalars(
            select(Capability).where(Capability.slug == slug))).first().id
        job = AsyncJob(job_type="capability_call", status="pending",
                       payload={"capability_slug": slug},  # missing dict 'request'
                       capability_id=cap_id, api_key_prefix=key[:8], max_attempts=3,
                       timeout_s=60)
        session.add(job)
        await session.commit()
        jid = job.id
    await jw.run_worker_tick(db_mod._session_factory)
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, jid)
        assert job.status == "failed"
        assert job.attempts == 1
        assert job.finished_at is not None
        assert job.next_retry_at is None
        assert "request" in job.error


async def test_upstream_5xx_dead_letters_after_max_attempts(client, monkeypatch):
    async def fake_post(url, payload, headers=None, timeout_s=None):
        return httpx.Response(500, request=httpx.Request("POST", "http://x"))

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    tid = (await _task_submit(client, key, slug=slug, max_attempts=2)).json()["task_id"]
    for _ in range(3):  # attempt1, retry-blocked, attempt2 -> dead letter
        await jw.run_worker_tick(db_mod._session_factory)
        async with db_mod.get_session_factory()() as session:
            job = await session.get(AsyncJob, tid)
            if job.status == "pending":  # clear backoff for next attempt
                job.next_retry_at = None
                await session.commit()
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, tid)
        assert job.status == "failed"
        assert job.attempts == 2
        assert job.finished_at is not None


# ---- callback ----


def _no_dns(monkeypatch):
    """Deterministic SSRF-guard env: IP literals resolve, hostnames don't.

    (Sandbox DNS may wildcard-resolve anything, including reserved TLDs.)"""
    def fake_getaddrinfo(host, *a, **k):
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise socket.gaierror(8, "unresolvable") from None
        return [(socket.AF_INET, None, None, None, (str(ip), 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


async def test_callback_fired_on_terminal_state(client, monkeypatch):
    callbacks: list[dict] = []

    async def fake_post(url, payload, headers=None, timeout_s=None):
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)

    class FakeCBClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content=None, headers=None):
            callbacks.append({"url": url, "raw": content, "body": json.loads(content), "headers": headers})
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(jw.httpx, "AsyncClient", FakeCBClient)
    _no_dns(monkeypatch)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    tid = (await _task_submit(
        client, key, slug=slug, callback_url="http://cb.example.invalid/hook")).json()["task_id"]
    await jw.run_worker_tick(db_mod._session_factory)
    assert len(callbacks) == 1
    assert callbacks[0]["url"] == "http://cb.example.invalid/hook"
    assert callbacks[0]["body"]["task_id"] == tid
    assert callbacks[0]["body"]["status"] == "completed"
    # signature must be a valid HMAC-SHA256 over the exact raw body
    expected = hmac.new(b"insecure-dev-secret", callbacks[0]["raw"], hashlib.sha256).hexdigest()
    assert callbacks[0]["headers"]["X-CAP-Signature"] == f"sha256={expected}"


async def test_callback_fired_on_dead_letter(client, monkeypatch):
    """Terminal failure also delivers the callback, with status=failed."""
    async def fake_post(url, payload, headers=None, timeout_s=None):
        return httpx.Response(500, request=httpx.Request("POST", "http://x"))

    monkeypatch.setattr(jw, "_post_json", fake_post)

    callbacks: list[dict] = []

    class FakeCBClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content=None, headers=None):
            callbacks.append({"body": json.loads(content), "headers": headers})
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(jw.httpx, "AsyncClient", FakeCBClient)
    _no_dns(monkeypatch)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    (await _task_submit(
        client, key, slug=slug,
        callback_url="http://cb.example.invalid/hook", max_attempts=1)).json()["task_id"]
    await jw.run_worker_tick(db_mod._session_factory)
    assert len(callbacks) == 1
    assert callbacks[0]["body"]["status"] == "failed"
    assert "upstream HTTP 500" in callbacks[0]["body"]["error"]


async def test_callback_url_rejects_internal_targets(client, monkeypatch):
    """SSRF guard: private/loopback/link-local literals and bad schemes -> 422."""
    _no_dns(monkeypatch)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    for bad in (
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8100/api/v1/ops",
        "http://10.0.0.5/hook",
        "ftp://example.com/hook",
        "not-a-url",
    ):
        r = await _task_submit(client, key, slug=slug, callback_url=bad)
        assert r.status_code == 422, f"{bad} should be rejected"


async def test_stale_running_job_reclaimed(client, monkeypatch):
    """Running jobs past the reclaim window re-pend; fresh claims survive."""

    async def fake_post(url, payload, headers=None, timeout_s=None):
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        _, slug = await _seed(session)
        cap_id = (await session.scalars(
            select(Capability).where(Capability.slug == slug))).first().id
        backend_id = (await session.scalars(
            select(CapabilityBackend).where(
                CapabilityBackend.capability_id == cap_id))).first().id
        now = datetime.now(UTC)
        stale = AsyncJob(job_type="capability_call", status="running",
                         payload={"capability_slug": slug, "request": {}},
                         capability_id=cap_id,
                         claimed_at=now - timedelta(seconds=3600), attempts=1)
        fresh = AsyncJob(job_type="capability_call", status="running",
                         payload={"capability_slug": slug, "request": {}},
                         capability_id=cap_id, backend_id=backend_id,
                         claimed_at=now, attempts=1)
        session.add_all([stale, fresh])
        await session.commit()
        stale_id, fresh_id = stale.id, fresh.id
    await jw.run_worker_tick(db_mod._session_factory)
    async with db_mod.get_session_factory()() as session:
        s = await session.get(AsyncJob, stale_id)
        f = await session.get(AsyncJob, fresh_id)
        # stale re-pended (and NOT re-claimed: the fresh job holds the sole slot)
        assert s.status == "pending" and s.backend_id is None
        assert "reclaimed" in s.error
        assert f.status == "running"  # recent claim untouched


async def test_timeout_dead_letters_when_attempts_exhausted(client, monkeypatch):
    """wait_for(timeout_s) cancels the handler; a single-attempt task dead-letters."""
    async def fake_post(url, payload, headers=None, timeout_s=None):
        await __import__("asyncio").sleep(3600)
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
        # direct row: timeout_s=1 keeps the test fast (API minimum is 10s)
        job = AsyncJob(job_type="capability_call", status="pending",
                       payload={"capability_slug": slug, "request": {}},
                       capability_id=(await session.scalars(
                           select(Capability).where(Capability.slug == slug))).first().id,
                       api_key_prefix=key[:8], max_attempts=1, timeout_s=1)
        session.add(job)
        await session.commit()
        tid = job.id
    await jw.run_worker_tick(db_mod._session_factory)
    async with db_mod.get_session_factory()() as session:
        job = await session.get(AsyncJob, tid)
        assert job.status == "failed"
        assert "timed out" in job.error


# ---- idempotent submit ----


async def test_idempotent_submit_returns_original(client, monkeypatch):
    """Same (API key, Idempotency-Key) returns the original task_id; the
    job is stored once — client retries never double-execute a GPU job."""
    async def fake_post(url, payload, headers=None, timeout_s=None):
        return RESP_OK

    monkeypatch.setattr(jw, "_post_json", fake_post)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    headers = {"X-API-Key": key, "Idempotency-Key": "meet-2026-12-01-room3"}
    r1 = await client.post("/api/v1/tasks", json={"capability_slug": slug, "request": {}},
                           headers=headers)
    r2 = await client.post("/api/v1/tasks", json={"capability_slug": slug, "request": {}},
                           headers=headers)
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["task_id"] == r2.json()["task_id"]
    async with db_mod.get_session_factory()() as session:
        from sqlalchemy import func as _f

        n = (await session.scalar(
            select(_f.count()).select_from(AsyncJob))) or 0
        assert n == 1  # one job despite two submits


async def test_idempotency_key_scoped_per_api_key(client, monkeypatch):
    """The same Idempotency-Key from a DIFFERENT API key creates its own task."""
    async with db_mod.get_session_factory()() as session:
        key1, slug1 = await _seed(session)
        key2, slug2 = await _seed(session)
    hdr = {"Idempotency-Key": "same-key"}
    r1 = await client.post("/api/v1/tasks", json={"capability_slug": slug1, "request": {}},
                           headers={"X-API-Key": key1, **hdr})
    r2 = await client.post("/api/v1/tasks", json={"capability_slug": slug2, "request": {}},
                           headers={"X-API-Key": key2, **hdr})
    assert r1.json()["task_id"] != r2.json()["task_id"]


# ---- L4 monthly budget hard gate ----


async def test_budget_gate_blocks_submit_at_limit(client, monkeypatch):
    from app.api.deps import set_month_counter
    from app.models import Subscription
    from app.usage.quota import InMemoryMonthCounter

    counter = InMemoryMonthCounter()
    set_month_counter(counter)
    try:
        async with db_mod.get_session_factory()() as session:
            key, slug = await _seed(session)
            ws_id = (await session.scalars(
                select(Workspace).where(Workspace.name == "ws1"))).first().id
            cap_id = (await session.scalars(
                select(Capability).where(Capability.slug == slug))).first().id
            session.add(Subscription(workspace_id=ws_id, capability_id=cap_id,
                                     quota_daily={"image_count": 1000}, budget_monthly=10))
            await session.commit()

        # under budget -> accepted
        ok = await _task_submit(client, key, slug=slug)
        assert ok.status_code == 201, ok.text

        # month usage reaches the budget -> further submits rejected with 429
        from datetime import UTC as _UTC
        from datetime import datetime as _dt

        month = _dt.now(_UTC).strftime("%Y-%m")
        counter.counts[(month, 1)] = 10.0
        blocked = await _task_submit(client, key, slug=slug)
        assert blocked.status_code == 429
        assert "budget exceeded" in blocked.json()["detail"]

        # budget raised -> unblocked
        counter.counts[(month, 1)] = 9.9
        ok2 = await _task_submit(client, key, slug=slug)
        assert ok2.status_code == 201
    finally:
        set_month_counter(None)


async def test_budget_gate_fails_open_without_counter(client, monkeypatch):
    """Counter unavailable (Redis down) -> submit proceeds, never blocks business."""
    from app.api.deps import set_month_counter
    from app.models import Subscription

    class BrokenCounter:
        async def get_month(self, month, tenant_id):
            raise ConnectionError("redis down")

        async def incr_month(self, month, tenant_id, quantity):
            raise ConnectionError("redis down")

    set_month_counter(BrokenCounter())
    try:
        async with db_mod.get_session_factory()() as session:
            key, slug = await _seed(session)
            ws_id = (await session.scalars(
                select(Workspace).where(Workspace.name == "ws1"))).first().id
            cap_id = (await session.scalars(
                select(Capability).where(Capability.slug == slug))).first().id
            session.add(Subscription(workspace_id=ws_id, capability_id=cap_id,
                                     quota_daily={"image_count": 1000}, budget_monthly=1))
            await session.commit()
        r = await _task_submit(client, key, slug=slug)
        assert r.status_code == 201
    finally:
        set_month_counter(None)


# ---- main path over real HTTP (no stubbed upstream) ----


@pytest.fixture
async def upstream():
    up = await FakeUpstream().start()
    try:
        yield up
    finally:
        await up.stop()


async def _point_backend_at(session, slug: str, port: int) -> None:
    backend = (
        await session.scalars(
            select(CapabilityBackend)
            .join(Capability, Capability.id == CapabilityBackend.capability_id)
            .where(Capability.slug == slug)
        )
    ).first()
    backend.address, backend.port = "127.0.0.1", port
    await session.commit()


async def test_real_http_end_to_end_with_gateway_apikey_header(client, upstream):
    """Submit -> claim -> real HTTP call to the backend's inference path ->
    result, authenticated with the same `apikey` header as the gateway."""
    upstream.delay = 0.3
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
        await _point_backend_at(session, slug, upstream.port)

    r = await client.post(
        "/api/v1/tasks",
        headers={"apikey": key},
        json={"capability_slug": slug, "request": {"video_url": "s3://b/v.mp4"}, "timeout_s": 30},
    )
    assert r.status_code == 201, r.text
    task_id = r.json()["task_id"]
    assert await jw.run_worker_tick(db_mod._session_factory) == task_id

    g = await client.get(f"/api/v1/tasks/{task_id}", headers={"apikey": key})
    assert g.status_code == 200
    assert g.json()["status"] == "completed"
    assert g.json()["result"]["ok"] is True
    assert [q["path"] for q in upstream.requests] == ["/predict"]  # not the Service root
    assert upstream.requests[0]["body"] == {"video_url": "s3://b/v.mp4"}
    assert upstream.requests[0]["consumer"] == key[:8]


async def test_both_key_headers_accepted_unknown_header_rejected(client):
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
    body = {"capability_slug": slug, "request": {}}
    ok_gateway = await client.post("/api/v1/tasks", headers={"apikey": key}, json=body)
    ok_alias = await client.post("/api/v1/tasks", headers={"X-API-Key": key}, json=body)
    assert ok_gateway.status_code == 201 and ok_alias.status_code == 201
    bad = await client.post("/api/v1/tasks", headers={"api-key": key}, json=body)
    assert bad.status_code == 401


async def test_concurrent_submits_same_idempotency_key_return_one_task(client, upstream, monkeypatch):
    """Two simultaneous requests with one Idempotency-Key both get the same
    task (never a 500, never two GPU jobs). A barrier forces the race: both
    pass the lookup before either inserts."""
    both_arrived = asyncio.Barrier(2)

    async def gate(db, tenant_id):
        await both_arrived.wait()

    monkeypatch.setattr(tasks_module, "_reject_if_over_budget", gate)
    async with db_mod.get_session_factory()() as session:
        key, slug = await _seed(session)
        await _point_backend_at(session, slug, upstream.port)

    body = {"capability_slug": slug, "request": {"video_url": "s3://b/v.mp4"}}
    headers = {"apikey": key, "Idempotency-Key": "retry-storm-1"}
    r1, r2 = await asyncio.gather(
        client.post("/api/v1/tasks", json=body, headers=headers),
        client.post("/api/v1/tasks", json=body, headers=headers),
    )
    assert r1.status_code == 201, r1.text
    assert r2.status_code == 201, r2.text
    assert r1.json()["task_id"] == r2.json()["task_id"]

    async with db_mod.get_session_factory()() as session:
        from sqlalchemy import func

        n = await session.scalar(
            select(func.count()).select_from(AsyncJob).where(AsyncJob.api_key_id.is_not(None))
        )
    assert n == 1
    # and the worker executes it exactly once
    await jw.run_worker_tick(db_mod._session_factory)
    assert len(upstream.requests) == 1
