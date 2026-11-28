"""Async job executor.

Optimistic-lock claiming (multi-replica safe); handlers register by
job_type. Claim-time backend assignment enforces per-backend concurrency
(a GPU card never exceeds max_concurrency in-flight tasks). Transient
failures retry with exponential backoff; exhausting max_attempts
dead-letters the job (status=failed). Terminal states fire the optional
HMAC-signed callback webhook.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AsyncJob, Capability, UsageEvent
from app.services.backends import backend_url, pick_backend

log = logging.getLogger("job_worker")

# handler signature: async def handler(db, job) -> dict; handlers may update
# job.progress and commit; exceptions mark the job failed (retryable)
HANDLERS: dict[str, Callable[[AsyncSession, AsyncJob], Awaitable[dict]]] = {}

REQUEST_TIMEOUT_S = 120.0  # async jobs allow long per-item upstream calls
DEFAULT_JOB_TIMEOUT_S = 3600  # whole-job budget (video-sized tasks)
BACKOFF_BASE_S = 5.0  # exponential backoff base: 5s, 10s, 20s, ...
RECLAIM_AFTER_S = 1800.0  # running jobs older than this are re-pended (crash recovery)
RESULT_MAX_BYTES = 256_000  # job.result size cap (huge upstream bodies bloat the row)

# Retry only infrastructure/upstream failures; ValueError/TypeError are
# bad-payload (permanent) errors — retrying cannot fix them.
RETRYABLE_EXCEPTIONS = (httpx.HTTPError, RuntimeError, TimeoutError)


def register_handler(job_type: str, fn) -> None:
    HANDLERS[job_type] = fn


def _cap_result(result: dict) -> dict:
    """Size-cap job.result so a huge upstream body cannot bloat the row/callback."""
    try:
        blob = json.dumps(result, default=str)
    except (TypeError, ValueError):
        return {"truncated": True, "note": "unserializable result"}
    if len(blob) <= RESULT_MAX_BYTES:
        return result
    return {"truncated": True, "preview": blob[:RESULT_MAX_BYTES]}


def backoff_delay_s(attempts: int) -> float:
    """Delay before retry N; attempts is the number of attempts already made."""
    return BACKOFF_BASE_S * (2 ** max(attempts - 1, 0))


async def _post_json(url: str, payload: dict, headers: dict | None = None) -> httpx.Response:
    """Upstream call seam (tests monkeypatch this)."""
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
        return await client.post(url, json=payload, headers=headers or {})


# ---- Claim (multi-replica optimistic lock + per-backend gate) ----

async def claim_next_job(session: AsyncSession, now: datetime | None = None) -> int | None:
    """Claim the next runnable job; returns its id (assigned backend stored).

    Candidates are scanned oldest-first; a capability job is claimable only
    when some healthy backend has spare in-flight capacity, so one GPU card
    can never receive more than its max_concurrency concurrent tasks. The
    pick takes a row lock (pick_backend for_update=True) so concurrent
    replicas serialize claims; the job UPDATE is additionally guarded by
    status='pending' (optimistic lock). Admin jobs without capability_id
    bypass the gate.
    """
    now = now or datetime.now(UTC)
    ids = (
        await session.scalars(
            select(AsyncJob.id)
            .where(AsyncJob.status == "pending")
            .where(or_(AsyncJob.next_retry_at.is_(None), AsyncJob.next_retry_at <= now))
            .order_by(AsyncJob.id)
            .limit(200)
        )
    ).all()
    for job_id in ids:
        job = await session.get(AsyncJob, job_id)
        backend_id = None
        if job.capability_id is not None:
            backend = await pick_backend(session, job.capability_id, for_update=True)
            if backend is None:
                continue  # capability at capacity or no healthy backend
            backend_id = backend.id
        r = await session.execute(
            update(AsyncJob)
            .where(AsyncJob.id == job_id, AsyncJob.status == "pending")
            .values(
                status="running",
                attempts=AsyncJob.attempts + 1,
                backend_id=backend_id,
                claimed_at=now,
            )
        )
        await session.commit()
        if r.rowcount == 1:
            return job_id
        # claimed elsewhere; try the next candidate
    return None


async def reclaim_stale_jobs(session: AsyncSession, now: datetime | None = None) -> int:
    """Re-pend running jobs whose claim went stale (worker crash / pod kill).

    Without this, an interrupted job stays 'running' forever and permanently
    consumes its backend's capacity slot. claimed_at guards against stealing
    work that another live replica is still executing.
    """
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(seconds=RECLAIM_AFTER_S)
    r = await session.execute(
        update(AsyncJob)
        .where(
            AsyncJob.status == "running",
            or_(AsyncJob.claimed_at.is_(None), AsyncJob.claimed_at < cutoff),
        )
        .values(status="pending", backend_id=None, claimed_at=None,
                error="reclaimed: running past the recovery window")
    )
    await session.commit()
    if r.rowcount:
        log.warning("reclaimed %d stale running job(s)", r.rowcount)
    return r.rowcount


# ---- Handler: batch_document_extract ----

async def handle_batch_document_extract(db: AsyncSession, job: AsyncJob) -> dict:
    """Batch extraction: call doc-extractor per input, aggregate, meter
    page_count into usage_events.
    """
    payload = job.payload or {}
    inputs = payload.get("inputs") or []
    if not isinstance(inputs, list) or not inputs:
        raise ValueError("payload.inputs must be a non-empty list")
    url = payload.get("service_url", "http://doc-extractor:3000/predict")
    tenant_id = int(payload.get("tenant_id", 1))
    workspace_id = int(payload.get("workspace_id", 1))

    cap = (
        await db.scalars(
            select(Capability).where(Capability.slug == payload.get("capability_slug", "doc-extractor"))
        )
    ).first()

    items: list[dict] = []
    success = failed = 0
    total = len(inputs)

    for i, inp in enumerate(inputs):
        t0 = time.perf_counter()
        try:
            resp = await _post_json(
                url,
                {"image_b64": inp["image_b64"], "doc_type": inp.get("doc_type", "invoice"),
                 "locale": inp.get("locale", "zh-CN")},
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                items.append({"index": i, "ok": False, "error": f"upstream HTTP {resp.status_code}"})
                failed += 1
            else:
                body = resp.json()
                items.append(
                    {"index": i, "ok": True, "doc_type": body.get("doc_type"),
                     "fields": body.get("fields", []), "model_version": body.get("model_version")}
                )
                success += 1
                # meter one page_count per successful call (same dimension as the gateway)
                if cap is not None:
                    db.add(
                        UsageEvent(
                            event_id=f"job-{job.id}-{i}",
                            ts=datetime.now(UTC),
                            tenant_id=tenant_id, workspace_id=workspace_id,
                            capability_id=cap.id, capability_version=str(body.get("model_version", "")),
                            dimension="page_count", quantity=1.0,
                            latency_ms=latency_ms, status_code=200, trace_id=f"job-{job.id}",
                        )
                    )
        except httpx.HTTPError as e:
            items.append({"index": i, "ok": False, "error": f"upstream unreachable: {e}"})
            failed += 1
        except (KeyError, TypeError) as e:
            items.append({"index": i, "ok": False, "error": f"bad input: {e}"})
            failed += 1
        job.progress = round((i + 1) / total, 4)
        await db.commit()  # persist progress

    return {"items": items, "success": success, "failed": failed, "total": total}


register_handler("batch_document_extract", handle_batch_document_extract)

# ---- Business handler: compliance_audit (T&E) ----

async def handle_compliance_audit(db: AsyncSession, job: AsyncJob) -> dict:
    """T&E compliance audit: extract documents, run CP-16/17/18, report."""
    import httpx as _httpx

    from app.services.compliance_rules import TE_SCENARIO, findings_to_dicts, run_te_checks

    payload = job.payload or {}
    materials = payload.get("materials") or []
    if not isinstance(materials, list) or not materials:
        raise ValueError("payload.materials must be a non-empty list")
    url = payload.get("extractor_url", "http://doc-extractor:3000/predict")

    extractions: dict[str, dict | None] = {}
    tenant_id = int(payload.get("tenant_id", 1))
    workspace_id = int(payload.get("workspace_id", 1))
    cap = (await db.scalars(select(Capability).where(Capability.slug == "doc-extractor"))).first()

    async with _httpx.AsyncClient(timeout=30.0) as client:
        for i, mat in enumerate(materials):
            mt = mat.get("material_type", "invoice")
            if mt not in TE_SCENARIO:
                extractions[mt] = {"doc_type": "unknown", "fields": []}
                continue
            try:
                resp = await client.post(url, json={
                    "image_b64": mat["image_b64"], "doc_type": mt, "locale": "zh-CN"})
                body = resp.json()
                if resp.status_code != 200 or body.get("doc_type") == "unknown":
                    extractions[mt] = None
                else:
                    extractions[mt] = body
                if cap is not None and resp.status_code == 200:
                    db.add(UsageEvent(
                        event_id=f"audit-{job.id}-{i}", ts=datetime.now(UTC),
                        tenant_id=tenant_id, workspace_id=workspace_id,
                        capability_id=cap.id, dimension="page_count", quantity=1.0,
                        latency_ms=int(body.get("latency_ms", 0)), status_code=200,
                        trace_id=f"audit-{job.id}"))
            except Exception:  # noqa: BLE001 — per-material failure is not fatal to the audit
                extractions[mt] = None
            job.progress = round((i + 1) / len(materials), 4)
            await db.commit()

    findings = run_te_checks(extractions)
    verdict_summary = {}
    for f in findings:
        verdict_summary[f.verdict] = verdict_summary.get(f.verdict, 0) + 1

    return {
        "scenario": payload.get("scenario", "TE"),
        "extractions": {k: (v.get("doc_type", "unknown") if v else None) for k, v in extractions.items()},
        "findings": findings_to_dicts(findings),
        "verdict_summary": verdict_summary,
    }


register_handler("compliance_audit", handle_compliance_audit)


# ---- Handler: generic capability call (business /tasks protocol) ----

async def handle_capability_call(db: AsyncSession, job: AsyncJob) -> dict:
    """Dispatch one request to the capability's backend pool.

    Backend picked at claim time (job.backend_id); if it was disabled or
    marked unhealthy meanwhile, fall back to a live pick. Consumer
    attribution rides X-Consumer-Name so capability-side metering keeps
    working outside the gateway.
    """
    payload = job.payload or {}
    slug = payload.get("capability_slug")
    request = payload.get("request")
    if not slug or not isinstance(request, dict):
        raise ValueError("payload must carry capability_slug and a dict 'request'")
    cap = (await db.scalars(select(Capability).where(Capability.slug == slug))).first()
    if cap is None:
        raise ValueError(f"unknown capability '{slug}'")

    backend = None
    if job.backend_id is not None:
        from app.models import CapabilityBackend

        backend = await db.get(CapabilityBackend, job.backend_id)
        if backend is not None and (not backend.enabled or not backend.healthy):
            backend = None
    if backend is None:
        backend = await pick_backend(db, cap.id)
    if backend is None:
        raise RuntimeError(f"no healthy backend available for '{slug}'")

    headers = {"X-Consumer-Name": job.api_key_prefix} if job.api_key_prefix else {}
    resp = await _post_json(backend_url(backend), request, headers)
    if resp.status_code >= 500:
        raise RuntimeError(f"upstream HTTP {resp.status_code}")  # retryable
    if resp.status_code >= 400:
        # caller error (bad params) — permanent, retrying only burns attempts
        raise ValueError(f"upstream rejected the request: HTTP {resp.status_code}")
    return resp.json()


register_handler("capability_call", handle_capability_call)


# ---- Worker ----

async def _run_handler(session_factory, job_id: int, handler) -> dict:
    async with session_factory() as session:
        job = await session.get(AsyncJob, job_id)
        return await handler(session, job)


async def _mark_terminal_failure(session_factory, job_id: int, error: str, retryable: bool) -> None:
    """Record a failed attempt; retry (pending + backoff) or dead-letter.

    Dead-lettered jobs (status=failed, error kept) are the V1 dead-letter
    queue; re-drive by admin re-submit or a future retry endpoint.
    """
    async with session_factory() as session:
        job = await session.get(AsyncJob, job_id)
        attempts = job.attempts
        max_attempts = job.max_attempts
        if retryable and attempts < max_attempts:
            delay = backoff_delay_s(attempts)
            job.status = "pending"
            job.error = f"attempt {attempts}/{max_attempts} failed: {error}"
            job.next_retry_at = datetime.now(UTC) + timedelta(seconds=delay)
            job.backend_id = None  # re-pick on the next claim
            job.claimed_at = None
            log.warning(
                "job %s attempt %d/%d failed, retrying in %.0fs: %s",
                job_id, attempts, max_attempts, delay, error,
            )
        else:
            job.status = "failed"
            job.error = error
            job.finished_at = datetime.now(UTC)
            job.next_retry_at = None
            log.error("job %s dead-lettered after %d attempt(s): %s", job_id, attempts, error)
        terminal = job.status == "failed"
        callback_url = job.callback_url
        await session.commit()
    if terminal and callback_url:
        await _fire_callback(session_factory, job_id, callback_url)


async def _fire_callback(session_factory, job_id: int, callback_url: str) -> None:
    """Deliver the terminal-state webhook (best effort; never re-raises).

    Body: {task_id, status, progress, result, error}; signed with
    HMAC-SHA256 over the raw body in the X-CAP-Signature header.
    """
    from app.config import get_settings

    try:
        async with session_factory() as session:
            job = await session.get(AsyncJob, job_id)
            body = json.dumps(
                {
                    "task_id": job.id,
                    "status": job.status,
                    "progress": job.progress,
                    "result": job.result,
                    "error": job.error,
                },
                default=str,
            ).encode()
        secret = get_settings().callback_secret or get_settings().session_secret
        if not secret:
            # dev fallback: signatures are forgeable until a secret is configured
            log.warning("callback_secret/session_secret unset — signing with dev fallback key")
            secret = "insecure-dev-secret"
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "X-CAP-Signature": f"sha256={sig}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(callback_url, content=body, headers=headers)
        log.info("callback delivered for job %s -> %s", job_id, callback_url)
    except Exception:
        log.exception("callback failed for job %s (url=%s)", job_id, callback_url)


async def run_worker_tick(session_factory) -> int | None:
    """Claim and run one job; None when idle. Stale running jobs are reaped first."""
    async with session_factory() as session:
        await reclaim_stale_jobs(session)
        job_id = await claim_next_job(session)
    if job_id is None:
        return None

    async with session_factory() as session:
        job = await session.get(AsyncJob, job_id)
        job_type = job.job_type
        timeout_s = float(job.timeout_s or DEFAULT_JOB_TIMEOUT_S)
        callback_url = job.callback_url
        handler = HANDLERS.get(job_type)

    if handler is None:
        await _mark_terminal_failure(
            session_factory, job_id, f"no handler registered for job_type '{job_type}'",
            retryable=False,
        )
        return job_id

    t0 = time.perf_counter()
    try:
        result = await asyncio.wait_for(
            _run_handler(session_factory, job_id, handler), timeout=timeout_s
        )
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        log.warning("job %s (%s) timed out after %.0fs", job_id, job_type, timeout_s)
        await _mark_terminal_failure(
            session_factory, job_id, f"timed out after {timeout_s:.0f}s", retryable=True
        )
        return job_id
    except Exception as e:
        log.exception("job %s (%s) failed", job_id, job_type)
        retryable = isinstance(e, RETRYABLE_EXCEPTIONS)
        await _mark_terminal_failure(session_factory, job_id, str(e)[:2000], retryable=retryable)
        return job_id

    async with session_factory() as session:
        job = await session.get(AsyncJob, job_id)
        job.status = "completed"
        job.result = _cap_result(result)
        job.progress = 1.0
        job.finished_at = datetime.now(UTC)
        job.next_retry_at = None
        await session.commit()
    log.info("job %s (%s) completed in %.1fs", job_id, job_type, time.perf_counter() - t0)
    if callback_url:
        await _fire_callback(session_factory, job_id, callback_url)
    return job_id


async def worker_loop(session_factory, interval_s: float = 2.0) -> None:
    """Resident loop (lifespan); one job per tick, queue gauges refreshed."""
    while True:
        try:
            await run_worker_tick(session_factory)
            try:
                from app.metrics import refresh_job_gauges

                await refresh_job_gauges(session_factory)
            except ImportError:  # metrics optional
                pass
        except Exception:
            log.exception("worker tick error")
        await asyncio.sleep(interval_s)
