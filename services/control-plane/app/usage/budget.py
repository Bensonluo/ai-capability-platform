"""Daily budget enforcement (L3) and tenant monthly budget checks (L4).

L3: after ingest, counters keyed by (workspace, dimension); exceeding a
subscription's quota_daily suspends the workspace's active keys (gateway
consumers revoked -> 401). Near-real-time: bursts may overshoot by at most
one batch window. Recovery via PATCH /keys/{id} status=active.

L4: tenant monthly budget - the month counter (MonthCounter) is incremented
in near real time at usage ingest; task submit rejects new work for tenants
already at/over budget (soft-stop). The post-rollup check remains as the
reconciling source of truth and records audit breaches.
"""

from __future__ import annotations

import datetime as _dt
import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.providers.base import GatewayProvider
from app.models import (
    ApiKey,
    ApiKeyStatus,
    AuditLog,
    Subscription,
    SubscriptionStatus,
    Tenant,
    UsageDailyRollup,
    Workspace,
)
from app.usage.quota import DayCounter, day_key, month_key

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BudgetBreach:
    tenant_id: int
    month: str
    total_quantity: float
    budget: float


@dataclass(frozen=True, slots=True)
class TenantBudgetRow:
    tenant_id: int
    name: str
    total_quantity: float
    budget: float | None  # None = unlimited
    # Real-time month usage from the ingest counter (lagging rollup is
    # total_quantity); None = counter unavailable
    used_realtime: float | None = None


async def tenant_month_budget(
    session: AsyncSession, tenant_id: int
) -> tuple[str, float | None]:
    """(month, tightest active-subscription monthly budget) for one tenant.

    None = unlimited. Used by the task-submit hard gate (real-time check
    against the MonthCounter, not against lagging rollups).
    """
    month = _dt.datetime.now(_dt.UTC).date().replace(day=1).strftime("%Y-%m")
    ws_ids = (
        await session.scalars(select(Workspace.id).where(Workspace.tenant_id == tenant_id))
    ).all()
    if not ws_ids:
        return month, None
    subs = list(
        await session.scalars(
            select(Subscription).where(
                Subscription.workspace_id.in_(ws_ids),
                Subscription.status == SubscriptionStatus.active,
                Subscription.budget_monthly > 0,
            )
        )
    )
    budgets = [float(s.budget_monthly) for s in subs if s.budget_monthly]
    return month, (min(budgets) if budgets else None)


async def _month_sums_and_budgets(
    session: AsyncSession,
) -> tuple[str, dict[int, float], dict[int, float]]:
    """Shared L4 computation: month totals per tenant plus the tightest
    positive budget (0/absent = unlimited). Single source for check and
    overview.
    """
    today = _dt.datetime.now(_dt.UTC).date()
    month_start = today.replace(day=1)
    month = month_start.strftime("%Y-%m")

    rows = (
        await session.execute(
            select(UsageDailyRollup.tenant_id, func.sum(UsageDailyRollup.total_quantity))
            .where(UsageDailyRollup.day >= month_start)
            .group_by(UsageDailyRollup.tenant_id)
        )
    ).all()
    totals = {tid: float(q or 0) for tid, q in rows}

    subs = (
        (
            await session.scalars(
                select(Subscription).where(Subscription.status == SubscriptionStatus.active)
            )
        )
        .unique()
        .all()
    )
    ws_rows = (
        await session.execute(select(Workspace.id, Workspace.tenant_id))
    ).all()
    ws_tenant = {wid: tid for wid, tid in ws_rows}

    budgets: dict[int, list[float]] = {}
    for sub in subs:
        tenant = ws_tenant.get(sub.workspace_id)
        if tenant is None or not sub.budget_monthly or sub.budget_monthly <= 0:
            continue
        budgets.setdefault(tenant, []).append(float(sub.budget_monthly))
    tightest = {tid: min(vals) for tid, vals in budgets.items()}
    return month, totals, tightest


async def check_monthly_budgets(session: AsyncSession) -> tuple[str, list[BudgetBreach]]:
    """Tenant monthly budget check (L4, T+0): pure check, no side effects.
    Breach recording is handled by record_budget_breaches (idempotent).
    """
    month, totals, budgets = await _month_sums_and_budgets(session)
    if not totals:
        return month, []
    breaches = [
        BudgetBreach(
            tenant_id=tid,
            month=month,
            total_quantity=round(total, 4),
            budget=budgets[tid],
        )
        for tid, total in totals.items()
        if tid in budgets and total > budgets[tid]
    ]
    for b in breaches:
        log.warning(
            "L4 monthly budget exceeded: tenant=%s month=%s total=%.1f > budget=%.1f",
            b.tenant_id, b.month, b.total_quantity, b.budget,
        )
    return month, breaches


async def record_budget_breaches(
    session: AsyncSession, breaches: list[BudgetBreach], month: str
) -> int:
    """Record L4 breaches as audit rows, one per (tenant, month); idempotent
    on reruns. Enforcement/notification stays a manual ops action in V1.
    """
    if not breaches:
        return 0
    prior: set[str] = {
        row.target_id
        for row in await session.scalars(
            select(AuditLog).where(
                AuditLog.action == "budget.breach_l4",
                AuditLog.target_id.in_([str(b.tenant_id) for b in breaches]),
            )
        )
        if row.detail.get("month") == month
    }
    added = 0
    for b in breaches:
        tid = str(b.tenant_id)
        if tid in prior:
            continue
        session.add(
            AuditLog(
                actor="system",
                action="budget.breach_l4",
                target_type="tenant",
                target_id=tid,
                detail={
                    "month": month,
                    "total_quantity": b.total_quantity,
                    "budget": b.budget,
                    "over_pct": round(b.total_quantity / b.budget * 100, 1)
                    if b.budget
                    else None,
                    "notify": "recorded"
                },
            )
        )
        added += 1
        log.info(
            "L4 breach audit recorded: tenant=%s month=%s total=%.1f budget=%.1f",
            b.tenant_id, month, b.total_quantity, b.budget,
        )
    if added:
        await session.commit()  # explicit commit required
    return added


async def realtime_budget_check(
    session: AsyncSession,
    month_counter,  # MonthCounter
    events: list,  # UsageEventIn (fresh, already inserted)
) -> int:
    """Real-time L4 aggregation + crossing audit (called from usage ingest).

    INCRs each fresh event's quantity into the tenant month counter, then
    records an audit breach the first time a tenant crosses its monthly
    budget — without waiting for the daily rollup. Counter failures fail
    open (logged); audit lookup uses the same idempotency as the rollup path.
    Returns the number of NEW breach audit rows.
    """
    if not events:
        return 0
    month = month_key(_dt.datetime.now(_dt.UTC))
    by_tenant: dict[int, float] = {}
    for e in events:
        if e.tenant_id:
            by_tenant[e.tenant_id] = by_tenant.get(e.tenant_id, 0.0) + float(e.quantity)
    if not by_tenant:
        return 0

    crossed: list[BudgetBreach] = []
    for tenant_id, quantity in by_tenant.items():
        try:
            total = await month_counter.incr_month(month, tenant_id, quantity)
        except Exception:  # noqa: BLE001 — metering degrade, never block ingest
            log.warning("month counter unavailable — real-time budget check skipped")
            return 0
        _, budget = await tenant_month_budget(session, tenant_id)
        if budget is not None and total >= budget:
            crossed.append(
                BudgetBreach(tenant_id=tenant_id, month=month,
                             total_quantity=round(total, 4), budget=budget)
            )
            log.warning(
                "L4 real-time budget crossing: tenant=%s month=%s total=%.1f >= budget=%.1f",
                tenant_id, month, total, budget,
            )
    if not crossed:
        return 0
    return await record_budget_breaches(session, crossed, month)


async def monthly_overview(
    session: AsyncSession, month_counter=None
) -> tuple[str, list[TenantBudgetRow]]:
    """L4 overview: month totals and budgets for all tenants.

    Coverage = tenants with a month rollup or a positive budget; budget None
    means unlimited. Breach = total > budget (budget not None). When a
    MonthCounter is passed, used_realtime carries the ingest-time aggregate.
    """
    month, totals, budgets = await _month_sums_and_budgets(session)
    tenant_ids = set(totals) | set(budgets)
    if not tenant_ids:
        return month, []
    names = dict(
        (
            await session.execute(
                select(Tenant.id, Tenant.name).where(Tenant.id.in_(tenant_ids))
            )
        ).all()
    )
    realtime: dict[int, float] = {}
    if month_counter is not None:
        for tid in sorted(tenant_ids):
            try:
                realtime[tid] = await month_counter.get_month(month, tid)
            except Exception:  # noqa: BLE001 — counter degrade: column just stays None
                break
    rows = [
        TenantBudgetRow(
            tenant_id=tid,
            name=names.get(tid, f"tenant-{tid}"),
            total_quantity=round(totals.get(tid, 0.0), 4),
            budget=budgets.get(tid),
            used_realtime=realtime.get(tid),
        )
        for tid in sorted(tenant_ids)
    ]
    return month, rows


async def _daily_limits(session: AsyncSession, workspace_id: int) -> dict[str, float]:
    """Tightest quota_daily per dimension across active subscriptions."""
    subs = list(
        await session.scalars(
            select(Subscription).where(
                Subscription.workspace_id == workspace_id,
                Subscription.status == SubscriptionStatus.active,
            )
        )
    )
    limits: dict[str, list[float]] = {}
    for sub in subs:
        for dim, cap in (sub.quota_daily or {}).items():
            try:
                limits.setdefault(dim, []).append(float(cap))
            except (TypeError, ValueError):
                continue
    return {dim: min(vals) for dim, vals in limits.items() if vals}


async def enforce_daily_budget(
    session: AsyncSession,
    counter: DayCounter,
    provider: GatewayProvider,
    fresh_events: list,
) -> list[int]:
    """Run the L3 check over freshly ingested events; return suspended key ids.

    On Redis failure, log and skip (metering continues; L3 enforcement degrades).
    """
    # aggregate this batch by (workspace, dimension)
    deltas: dict[tuple[int, str], float] = {}
    for e in fresh_events:
        deltas[(e.workspace_id, e.dimension)] = deltas.get((e.workspace_id, e.dimension), 0.0) + float(
            e.quantity
        )

    suspended: list[int] = []
    # per-key attribution: record which keys produced this usage
    attributed = sorted({e.key_id for e in fresh_events if e.key_id})
    for (ws_id, dim), qty in deltas.items():
        try:
            total = await counter.incr_day(day_key(e_ts(fresh_events, ws_id, dim)), ws_id, dim, qty)
        except Exception:  # noqa: BLE001 - Redis failure: skip, do not block metering
            log.warning("L3 counter unavailable — budget enforcement skipped (ws=%s dim=%s)", ws_id, dim)
            return suspended

        limits = await _daily_limits(session, ws_id)
        limit = limits.get(dim)
        if limit is None or total <= limit:
            continue
        log.warning(
            "L3 daily budget exceeded: ws=%s dim=%s total=%.1f > limit=%.1f → suspending keys",
            ws_id, dim, total, limit,
        )
        try:
            keys = (
                (
                    await session.scalars(
                        select(ApiKey).where(
                            ApiKey.workspace_id == ws_id,
                            ApiKey.status == ApiKeyStatus.active,
                        )
                    )
                )
                .unique()
                .all()
            )
            for key in keys:
                key.status = ApiKeyStatus.suspended
                provider.revoke_key(key.key_prefix)
                db_add_audit(session, key, ws_id, dim, total, limit, attributed)
                suspended.append(key.id)
            await session.commit()
        except Exception:
            await session.rollback()
            log.exception(
                "L3 suspension failed (ws=%s dim=%s) — metering kept; run reconcile to heal",
                ws_id, dim,
            )
            return suspended
    return suspended


def e_ts(fresh_events: list, ws_id: int, dim: str):
    """Use any event ts in the group as the counting day (same-day is the norm)."""
    for e in fresh_events:
        if e.workspace_id == ws_id and e.dimension == dim:
            return e.ts
    raise LookupError(f"no event for ws={ws_id} dim={dim}")


def db_add_audit(
    session: AsyncSession,
    key: ApiKey,
    ws_id: int,
    dim: str,
    total: float,
    limit: float,
    attributed: list[int] | None = None,
) -> None:
    detail: dict = {
        "key_prefix": key.key_prefix,
        "workspace_id": ws_id,
        "dimension": dim,
        "total": total,
        "limit": limit,
    }
    if attributed:
        detail["attributed_key_ids"] = attributed  # keys attributed to this batch
    session.add(
        AuditLog(
            actor="system",
            action="key.suspend_l3",
            target_type="api_key",
            target_id=str(key.id),
            detail=detail,
        )
    )
