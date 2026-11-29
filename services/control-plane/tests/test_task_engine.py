"""Task engine against a real HTTP backend (no monkeypatched HTTP seam).

Covers the main path end to end at the engine level: inference path, job
budget vs. per-call default, heartbeat vs. reaper, ownership-guarded state
writes, bounded concurrency, shutdown requeue, head-of-line-free claiming.
"""

import asyncio
import time

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.services.job_worker as jw
from app.api.deps import set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.models import AsyncJob, BackendKind, Capability, CapabilityBackend, CapabilityCategory
from app.models.base import Base
from tests.fake_upstream import FakeUpstream


@pytest.fixture
async def upstream():
    up = await FakeUpstream().start()
    try:
        yield up
    finally:
        await up.stop()


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'engine.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    set_gateway_provider(InMemoryGatewayProvider())
    yield db_mod._session_factory
    set_gateway_provider(InMemoryGatewayProvider())
    await db_mod.reset_engine()


async def _seed(session, slug: str, port: int, *, max_concurrency=1, healthy=True):
    cap = Capability(
        slug=slug,
        display_name=slug,
        category=CapabilityCategory.cv,
        interaction="async-job",
        upstream_service=slug,
        upstream_port=3000,
    )
    session.add(cap)
    await session.flush()
    session.add(
        CapabilityBackend(
            capability_id=cap.id,
            name="gpu-0",
            kind=BackendKind.k8s_service,
            address="127.0.0.1",
            port=port,
            call_path="/predict",
            max_concurrency=max_concurrency,
            healthy=healthy,
        )
    )
    await session.commit()
    return cap


def _job(cap, *, timeout_s=30, max_attempts=1) -> AsyncJob:
    return AsyncJob(
        job_type="capability_call",
        status="pending",
        payload={"capability_slug": cap.slug, "request": {"video": "abc"}},
        capability_id=cap.id,
        api_key_prefix="cap_test1",
        max_attempts=max_attempts,
        timeout_s=timeout_s,
    )


async def _row(factory, job_id) -> AsyncJob:
    async with factory() as session:
        return await session.get(AsyncJob, job_id)


async def _add(factory, *jobs) -> list[int]:
    async with factory() as session:
        session.add_all(jobs)
        await session.commit()
        return [j.id for j in jobs]


async def _claim(factory) -> int:
    async with factory() as session:
        return await jw.claim_next_job(session)


async def _wait_until(predicate, timeout=6.0) -> bool:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.02)
    return False


async def _all_completed(factory, ids) -> bool:
    for job_id in ids:
        if (await _row(factory, job_id)).status != "completed":
            return False
    return True


async def _cancel(task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ---- inference path and time budget ----


async def test_call_reaches_inference_path_and_completes(factory, upstream):
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap))

    assert await jw.run_worker_tick(factory) == job_id

    row = await _row(factory, job_id)
    assert row.status == "completed" and row.result["ok"] is True
    assert row.error is None
    assert [r["path"] for r in upstream.requests] == ["/predict"]
    assert upstream.requests[0]["body"] == {"video": "abc"}


async def test_call_budget_follows_the_job_not_the_per_item_default(
    factory, upstream, monkeypatch
):
    """A call longer than REQUEST_TIMEOUT_S must survive when the job allows it."""
    monkeypatch.setattr(jw, "REQUEST_TIMEOUT_S", 0.2)  # the old hard cap, scaled down
    upstream.delay = 0.8
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap, timeout_s=5))

    assert await jw.run_worker_tick(factory) == job_id

    row = await _row(factory, job_id)
    assert row.status == "completed", row.error
    assert row.attempts == 1 and len(upstream.requests) == 1


async def test_job_budget_expiry_dead_letters_with_readable_error(factory, upstream):
    upstream.delay = 5
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap, timeout_s=1, max_attempts=1))

    t0 = time.perf_counter()
    assert await jw.run_worker_tick(factory) == job_id
    assert time.perf_counter() - t0 < 3  # did not wait for the 5s upstream

    row = await _row(factory, job_id)
    assert row.status == "failed"
    assert row.error and "timed out after 1s" in row.error


# ---- heartbeat, reaper, ownership ----


async def test_heartbeat_keeps_a_long_job_out_of_the_reaper(factory, upstream, monkeypatch):
    monkeypatch.setattr(jw, "HEARTBEAT_INTERVAL_S", 0.05)
    monkeypatch.setattr(jw, "RECLAIM_AFTER_S", 0.3)  # far below the job's run time
    upstream.delay = 1.0
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap, timeout_s=30))

    job_id = await _claim(factory)
    worker = asyncio.create_task(jw.execute_job(factory, job_id))
    await asyncio.sleep(0.7)  # several reclaim windows have passed
    async with factory() as session:
        assert await jw.reclaim_stale_jobs(session) == 0  # heartbeat kept claimed_at fresh
    assert await worker == job_id

    row = await _row(factory, job_id)
    assert row.status == "completed" and row.attempts == 1
    assert len(upstream.requests) == 1


async def test_silent_job_is_reclaimed_and_zombie_result_discarded(factory, upstream, monkeypatch):
    """No heartbeat (as after a crash): the reaper re-pends the job, another
    worker re-claims it, and the zombie's late result cannot overwrite it."""
    monkeypatch.setattr(jw, "HEARTBEAT_INTERVAL_S", 30)
    monkeypatch.setattr(jw, "RECLAIM_AFTER_S", 0.3)
    upstream.delay = 0.9
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap, timeout_s=30))

    zombie = asyncio.create_task(jw.execute_job(factory, await _claim(factory)))  # attempt 1
    await asyncio.sleep(0.5)
    async with factory() as session:
        assert await jw.reclaim_stale_jobs(session) == 1
    assert await _claim(factory) == job_id  # attempt 2, now owned elsewhere

    assert await zombie == job_id  # zombie finishes; its completion is discarded
    row = await _row(factory, job_id)
    assert row.status == "running" and row.attempts == 2
    assert row.result is None


# ---- concurrency ----


async def test_worker_loop_runs_jobs_concurrently_within_backend_cap(factory, upstream):
    upstream.delay = 0.4
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port, max_concurrency=3)
    ids = await _add(factory, *[_job(cap) for _ in range(3)])

    t0 = time.perf_counter()
    loop = asyncio.create_task(jw.worker_loop(factory, interval_s=0.02, max_inflight=3))

    assert await _wait_until(lambda: _all_completed(factory, ids))
    elapsed = time.perf_counter() - t0
    await _cancel(loop)

    assert elapsed < 1.0, "three 0.4s jobs ran sequentially"
    assert upstream.max_in_flight == 3


async def test_backend_cap_bounds_real_in_flight(factory, upstream):
    """max_concurrency=1 serializes even with plenty of worker slots free."""
    upstream.delay = 0.25
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port, max_concurrency=1)
    ids = await _add(factory, *[_job(cap) for _ in range(3)])
    loop = asyncio.create_task(jw.worker_loop(factory, interval_s=0.02, max_inflight=8))

    assert await _wait_until(lambda: _all_completed(factory, ids))
    await _cancel(loop)

    assert upstream.max_in_flight == 1


async def test_worker_loop_respects_its_own_inflight_limit(factory, upstream):
    upstream.delay = 0.25
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port, max_concurrency=8)
    ids = await _add(factory, *[_job(cap) for _ in range(2)])
    loop = asyncio.create_task(jw.worker_loop(factory, interval_s=0.02, max_inflight=1))

    assert await _wait_until(lambda: _all_completed(factory, ids))
    await _cancel(loop)

    assert upstream.max_in_flight == 1


# ---- shutdown ----


async def test_worker_shutdown_requeues_the_running_job(factory, upstream):
    upstream.gate = asyncio.Event()  # never answers
    async with factory() as session:
        cap = await _seed(session, "svc", upstream.port)
    (job_id,) = await _add(factory, _job(cap, timeout_s=60))
    loop = asyncio.create_task(jw.worker_loop(factory, interval_s=0.02, max_inflight=1))

    async def upstream_started():
        return bool(upstream.requests)

    assert await _wait_until(upstream_started)
    await _cancel(loop)

    row = await _row(factory, job_id)
    assert row.status == "pending" and row.backend_id is None
    assert row.next_retry_at is not None
    assert row.error and "interrupted by worker shutdown" in row.error


# ---- claiming ----


async def test_stuck_capability_does_not_starve_others(factory, upstream):
    """A dead capability with a deep backlog must not hide other capabilities."""
    async with factory() as session:
        dead = await _seed(session, "dead", upstream.port, healthy=False)
        alive = await _seed(session, "alive", upstream.port)
    await _add(factory, *[_job(dead) for _ in range(205)])  # larger than any scan window
    (alive_id,) = await _add(factory, _job(alive))

    assert await _claim(factory) == alive_id
