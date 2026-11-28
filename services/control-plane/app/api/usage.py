"""Usage endpoints: batch ingest (service token) + portal queries."""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import String, case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_day_counter,
    get_db,
    get_gateway_provider,
    get_month_counter,
    require_admin,
    require_service_token,
)
from app.gateway.providers.base import GatewayProvider
from app.models import Capability, UsageDailyRollup, UsageEvent
from app.usage.budget import enforce_daily_budget, realtime_budget_check
from app.usage.ingest import IngestResult, UsageBatchIn, ingest_events
from app.usage.quota import DayCounter

router = APIRouter(prefix="/api/v1/usage", tags=["usage"])

log = logging.getLogger(__name__)


class IngestOut(BaseModel):
    accepted: int
    duplicated: int
    suspended_keys: int = 0  # keys suspended by the L3 daily budget (0 = none)


@router.post("/events", response_model=IngestOut, dependencies=[Depends(require_service_token)])
async def post_usage_events(
    batch: UsageBatchIn,
    db: AsyncSession = Depends(get_db),
    counter: DayCounter = Depends(get_day_counter),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> IngestOut:
    try:
        result: IngestResult = await ingest_events(db, batch)
    except IntegrityError as exc:
        # Events referencing unknown capability/tenant/workspace/key: return 422
        # so the reporter dead-letters instead of retrying forever (a bare 500
        # would stall the whole metering pipeline).
        await db.rollback()
        log.warning("usage ingest rejected (integrity): %s", str(exc.orig).split("\n")[0][:200])
        raise HTTPException(
            status_code=422,
            detail="event references unknown capability/tenant/workspace/key; "
            "check CAP_*_ID env on the capability deployment",
        ) from exc
    # L3 enforcement (near-real-time; degrades on Redis failure)
    suspended = await enforce_daily_budget(db, counter, provider, result.fresh)
    # L4 real-time month aggregation + first-crossing breach audit (degrades open)
    await realtime_budget_check(db, get_month_counter(), result.fresh)
    return IngestOut(
        accepted=result.accepted, duplicated=result.duplicated, suspended_keys=len(suspended)
    )


class UsageSummaryRow(BaseModel):
    group_value: str
    dimension: str
    total_quantity: float
    call_count: int
    error_count: int
    # cost estimate: only for group_by=capability with priced capabilities
    unit_price: float | None = None
    cost: float | None = None


@router.get("/summary", response_model=list[UsageSummaryRow], dependencies=[Depends(require_admin)])
async def usage_summary(
    group_by: Literal["capability", "tenant", "workspace", "dimension", "key"] = "capability",
    since: datetime | None = None,
    until: datetime | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[UsageSummaryRow]:
    """Portal dashboard aggregation (V1: aggregate on events; rollups land in M2)."""
    column = {
        "capability": func.cast(UsageEvent.capability_id, String),
        "tenant": func.cast(UsageEvent.tenant_id, String),
        "workspace": func.cast(UsageEvent.workspace_id, String),
        "dimension": UsageEvent.dimension,
        # per-key view: unattributed events (key_id NULL) group under "none"
        "key": func.coalesce(func.cast(UsageEvent.key_id, String), "none"),
    }[group_by]

    stmt = (
        select(
            column.label("group_value"),
            UsageEvent.dimension,
            func.sum(UsageEvent.quantity).label("total_quantity"),
            func.count().label("call_count"),
            func.sum(case((UsageEvent.status_code >= 400, 1), else_=0)).label("error_count"),
        )
        .group_by(column, UsageEvent.dimension)
        .order_by(func.sum(UsageEvent.quantity).desc())
    )
    if since is not None:
        stmt = stmt.where(UsageEvent.ts >= since)
    if until is not None:
        stmt = stmt.where(UsageEvent.ts < until)

    rows = (await db.execute(stmt)).all()

    # cost estimate: look up unit prices per (capability, dimension)
    pricing_map: dict[int, dict[str, float]] = {}
    if group_by == "capability":
        caps = (await db.scalars(select(Capability))).all()
        pricing_map = {c.id: (c.pricing or {}) for c in caps}

    out: list[UsageSummaryRow] = []
    for r in rows:
        unit_price: float | None = None
        cost: float | None = None
        if group_by == "capability" and r.group_value.isdigit():
            pricing = pricing_map.get(int(r.group_value))
            if pricing and r.dimension in pricing:
                unit_price = float(pricing[r.dimension])
                cost = round(float(r.total_quantity or 0) * unit_price, 4)
        out.append(
            UsageSummaryRow(
                group_value=str(r.group_value),
                dimension=r.dimension,
                total_quantity=float(r.total_quantity or 0),
                call_count=int(r.call_count or 0),
                error_count=int(r.error_count or 0),
                unit_price=unit_price,
                cost=cost,
            )
        )
    return out


class DailyRollupRow(BaseModel):
    day: date
    capability: str  # slug
    total_quantity: float
    call_count: int
    error_count: int
    p99_ms: int
    # daily cost (sum of rollup cost_estimate); 0 when unpriced
    cost: float


@router.get("/daily", response_model=list[DailyRollupRow], dependencies=[Depends(require_admin)])
async def usage_daily(
    days: int = 14,
    db: AsyncSession = Depends(get_db),
) -> list[DailyRollupRow]:
    """Portal chart source: daily aggregated series (rollup, not raw events).

    days clamped 1-90; grouped by (day, capability), ascending; missing
    days are not zero-filled (portal renders the continuous axis).
    """
    days = max(1, min(days, 90))
    # rollup.day is a UTC date; the query window must use UTC too
    # (local date.today() misses the current day across midnight).
    since = datetime.now(UTC).date() - timedelta(days=days - 1)
    rows = (
        await db.execute(
            select(
                UsageDailyRollup.day,
                Capability.slug,
                func.sum(UsageDailyRollup.total_quantity),
                func.sum(UsageDailyRollup.call_count),
                func.sum(UsageDailyRollup.error_count),
                func.max(UsageDailyRollup.p99_ms),
                func.sum(UsageDailyRollup.cost_estimate),
            )
            .join(Capability, Capability.id == UsageDailyRollup.capability_id)
            .where(UsageDailyRollup.day >= since)
            .group_by(UsageDailyRollup.day, Capability.slug)
            .order_by(UsageDailyRollup.day)
        )
    ).all()
    return [
        DailyRollupRow(
            day=r[0],
            capability=r[1],
            total_quantity=float(r[2] or 0),
            call_count=int(r[3] or 0),
            error_count=int(r[4] or 0),
            p99_ms=int(r[5] or 0),
            cost=round(float(r[6] or 0), 4),
        )
        for r in rows
    ]
