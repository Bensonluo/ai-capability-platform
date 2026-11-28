"""Dashboard API: one-stop operational view for the portal / Grafana.

- /dashboard/overview: per-capability traffic + success + latency over a
  window, joined with registry status, queue depth and backend health
- /dashboard/queue: async task queue depth, wait times and running tasks
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DbSession, require_admin
from app.models import AsyncJob, Capability, CapabilityBackend, UsageEvent

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"],
                   dependencies=[Depends(require_admin)])

_HEALTHY_BACKENDS = case(
    (CapabilityBackend.healthy.is_(True) & CapabilityBackend.enabled.is_(True), 1), else_=0
)


class CapabilityOverviewRow(BaseModel):
    slug: str
    display_name: str
    status: str
    implementation: str
    interaction: str
    calls_window: int
    success_rate: float | None  # None = no traffic in window
    p50_ms: float | None
    p95_ms: float | None
    queue_pending: int
    queue_running: int
    backends_total: int
    backends_healthy: int


class QueueRow(BaseModel):
    capability_id: int | None
    pending: int
    running: int
    oldest_pending_seconds: float | None


class QueueOut(BaseModel):
    total_pending: int
    total_running: int
    rows: list[QueueRow]


class OverviewOut(BaseModel):
    window_hours: int
    capabilities: list[CapabilityOverviewRow]
    queue: QueueOut


def _aware(dt: datetime) -> datetime:
    """SQLite returns naive datetimes; make comparisons against UTC safe."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile on an ascending-sorted list."""
    if not values:
        return None
    idx = max(0, min(len(values) - 1, round(q / 100 * len(values)) - 1))
    return values[idx]


async def _queue_aggregates(db: AsyncSession) -> tuple[dict, dict, dict]:
    """(pending, running, oldest_created) keyed by capability_id."""
    rows = (
        await db.execute(
            select(AsyncJob.capability_id, AsyncJob.status, func.count(),
                   func.min(AsyncJob.created_at))
            .where(AsyncJob.status.in_(("pending", "running")))
            .group_by(AsyncJob.capability_id, AsyncJob.status)
        )
    ).all()
    pending: dict[int | None, int] = {}
    running: dict[int | None, int] = {}
    oldest: dict[int | None, datetime] = {}
    for capability_id, status, count, min_created in rows:
        if status == "pending":
            pending[capability_id] = int(count or 0)
            if min_created is not None:
                oldest[capability_id] = min_created
        else:
            running[capability_id] = int(count or 0)
    return pending, running, oldest


def _queue_out(pending: dict, running: dict, oldest: dict) -> QueueOut:
    now = datetime.now(UTC)
    q_rows = [
        QueueRow(
            capability_id=cid,
            pending=pending.get(cid, 0),
            running=running.get(cid, 0),
            oldest_pending_seconds=(
                max(0.0, (now - _aware(oldest[cid])).total_seconds())
                if cid in oldest
                else None
            ),
        )
        for cid in sorted({*pending.keys(), *running.keys()}, key=lambda v: (v is None, v))
    ]
    return QueueOut(
        total_pending=sum(pending.values()),
        total_running=sum(running.values()),
        rows=q_rows,
    )


@router.get("/overview", response_model=OverviewOut)
async def overview(
    hours: int = 24,
    db: AsyncSession = DbSession,
) -> OverviewOut:
    hours = max(1, min(hours, 168))
    since = datetime.now(UTC) - timedelta(hours=hours)

    caps = (await db.scalars(select(Capability).order_by(Capability.id))).unique().all()

    # Window traffic: rows are fetched raw so percentiles are exact; volume
    # is B2B-scale (per the load profile), not high-frequency web traffic.
    usage_rows = (
        await db.execute(
            select(UsageEvent.capability_id, UsageEvent.status_code, UsageEvent.latency_ms)
            .where(UsageEvent.ts >= since)
        )
    ).all()
    latencies: dict[int, list[float]] = {}
    calls: dict[int, int] = {}
    ok_calls: dict[int, int] = {}
    for capability_id, status_code, latency_ms in usage_rows:
        latencies.setdefault(capability_id, []).append(float(latency_ms or 0))
        calls[capability_id] = calls.get(capability_id, 0) + 1
        if status_code is not None and status_code < 400:
            ok_calls[capability_id] = ok_calls.get(capability_id, 0) + 1
    for values in latencies.values():
        values.sort()

    pending, running, oldest = await _queue_aggregates(db)

    backend_rows = (
        await db.execute(
            select(CapabilityBackend.capability_id, func.count(), func.sum(_HEALTHY_BACKENDS))
            .group_by(CapabilityBackend.capability_id)
        )
    ).all()
    backends_total: dict[int, int] = {}
    backends_healthy: dict[int, int] = {}
    for capability_id, total, healthy in backend_rows:
        backends_total[capability_id] = int(total or 0)
        backends_healthy[capability_id] = int(healthy or 0)

    rows = [
        CapabilityOverviewRow(
            slug=cap.slug,
            display_name=cap.display_name,
            status=cap.status.value if hasattr(cap.status, "value") else str(cap.status),
            implementation=cap.implementation,
            interaction=cap.interaction,
            calls_window=calls.get(cap.id, 0),
            success_rate=(
                ok_calls[cap.id] / calls[cap.id] if calls.get(cap.id) else None
            ),
            p50_ms=_percentile(latencies.get(cap.id, []), 50),
            p95_ms=_percentile(latencies.get(cap.id, []), 95),
            queue_pending=pending.get(cap.id, 0),
            queue_running=running.get(cap.id, 0),
            backends_total=backends_total.get(cap.id, 0),
            backends_healthy=backends_healthy.get(cap.id, 0),
        )
        for cap in caps
    ]
    return OverviewOut(window_hours=hours, capabilities=rows,
                       queue=_queue_out(pending, running, oldest))


@router.get("/queue", response_model=QueueOut)
async def queue(db: AsyncSession = DbSession) -> QueueOut:
    pending, running, oldest = await _queue_aggregates(db)
    return _queue_out(pending, running, oldest)
