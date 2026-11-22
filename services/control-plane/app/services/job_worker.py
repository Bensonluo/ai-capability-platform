"""Async job executor.

Optimistic-lock claiming (multi-replica safe); handlers register by
job_type. First handler: batch_document_extract.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AsyncJob, Capability, UsageEvent

log = logging.getLogger("job_worker")

# handler signature: async def handler(db, job) -> dict; handlers may update
# job.progress and commit; exceptions mark the job failed
HANDLERS: dict[str, Callable[[AsyncSession, AsyncJob], Awaitable[dict]]] = {}

REQUEST_TIMEOUT_S = 120.0  # async jobs allow long per-item upstream calls


def register_handler(job_type: str, fn) -> None:
    HANDLERS[job_type] = fn


async def _post_json(url: str, payload: dict) -> httpx.Response:
    """Upstream call seam (tests monkeypatch this)."""
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
        return await client.post(url, json=payload)


# ---- Claim (multi-replica optimistic lock) ----

async def claim_next_job(session: AsyncSession) -> AsyncJob | None:
    res = await session.execute(
        select(AsyncJob.id)
        .where(AsyncJob.status == "pending")
        .order_by(AsyncJob.id)
        .limit(1)
    )
    job_id = res.scalar()
    if job_id is None:
        return None
    r = await session.execute(
        update(AsyncJob)
        .where(AsyncJob.id == job_id, AsyncJob.status == "pending")
        .values(status="running")
    )
    await session.commit()
    if r.rowcount == 0:
        return await claim_next_job(session)  # claimed elsewhere; try next
    return await session.get(AsyncJob, job_id)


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

    from app.services.compliance_rules import findings_to_dicts, run_te_checks, TE_SCENARIO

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
            except Exception as e:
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


# ---- Worker skeleton ------

async def run_worker_tick(session_factory) -> int | None:
    """Claim and run one job; None when idle."""
    async with session_factory() as session:
        job = await claim_next_job(session)
        if job is None:
            return None
        job_type = job.job_type
        job_id = job.id

    handler = HANDLERS.get(job_type)
    async with session_factory() as session:
        j = await session.get(AsyncJob, job_id)
        if handler is None:
            j.status = "failed"
            j.error = f"no handler registered for job_type '{job_type}'"
            j.finished_at = datetime.now(UTC)
            await session.commit()
            return job_id
        t0 = time.perf_counter()
        try:
            result = await handler(session, j)
            j.status = "completed"
            j.result = result
            j.progress = 1.0
            j.finished_at = datetime.now(UTC)
            log.info("job %s (%s) completed in %.1fs", job_id, job_type, (time.perf_counter() - t0))
        except Exception as e:  # noqa: BLE001 - job failure recorded, worker continues
            j.status = "failed"
            j.error = str(e)[:2000]
            j.finished_at = datetime.now(UTC)
            log.exception("job %s (%s) failed", job_id, job_type)
        await session.commit()
    return job_id


async def worker_loop(session_factory, interval_s: float = 2.0) -> None:
    """Resident loop (lifespan); one job per tick."""
    while True:
        try:
            await run_worker_tick(session_factory)
        except Exception:  # noqa: BLE001 - loop survives per-tick errors
            log.exception("worker tick error")
        await __import__("asyncio").sleep(interval_s)
