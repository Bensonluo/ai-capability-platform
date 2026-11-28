"""Prometheus metrics: queue depth + running counts, refreshed by the worker.

Process-local gauges fed from the DB on every worker tick; scraped via
GET /metrics (ServiceMonitor targets the control-plane Service).
"""

import time
from datetime import UTC

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sqlalchemy import func, select

from app.models import AsyncJob

_REGISTRY = CollectorRegistry()

JOBS_PENDING = Gauge("cap_jobs_pending", "Pending async jobs", ["capability_id"],
                     registry=_REGISTRY)
JOBS_RUNNING = Gauge("cap_jobs_running", "Running async jobs", ["capability_id"],
                     registry=_REGISTRY)
JOBS_OLDEST_PENDING_S = Gauge(
    "cap_jobs_oldest_pending_seconds",
    "Age of the oldest pending job per capability",
    ["capability_id"],
    registry=_REGISTRY,
)


def metrics_response() -> tuple[bytes, str]:
    payload = generate_latest(_REGISTRY)
    return payload, "text/plain; version=0.0.4; charset=utf-8"


async def refresh_job_gauges(session_factory) -> None:
    """Recompute per-capability queue gauges (called each worker tick)."""
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(
                    AsyncJob.capability_id,
                    AsyncJob.status,
                    func.count(),
                    func.min(AsyncJob.created_at),
                )
                .where(AsyncJob.status.in_(("pending", "running")))
                .group_by(AsyncJob.capability_id, AsyncJob.status)
            )
        ).all()
    by_key: dict[tuple, tuple[int, object]] = {}
    for capability_id, status, count, oldest in rows:
        by_key[(capability_id, status)] = (count, oldest)

    # Clear stale label combos before re-setting
    JOBS_PENDING.clear()
    JOBS_RUNNING.clear()
    JOBS_OLDEST_PENDING_S.clear()
    for (capability_id, status), (count, oldest) in by_key.items():
        label = {"capability_id": str(capability_id)}
        if status == "pending":
            JOBS_PENDING.labels(**label).set(count)
            if oldest is not None:
                if oldest.tzinfo is None:  # sqlite returns naive datetimes
                    oldest = oldest.replace(tzinfo=UTC)
                age = max(0.0, time.time() - oldest.timestamp())
                JOBS_OLDEST_PENDING_S.labels(**label).set(age)
        else:
            JOBS_RUNNING.labels(**label).set(count)
