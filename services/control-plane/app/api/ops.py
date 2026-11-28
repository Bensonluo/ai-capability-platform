"""Ops API group (§5): gateway status, reconcile trigger, daily rollup trigger.

V1 note: like the other admin groups, this router has no auth of its own —
the control plane is intranet-only; auth lands with the portal (§5).
"""

import logging
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DbSession, Provider, get_month_counter, require_admin
from app.config import get_settings
from app.gateway.providers.base import GatewayProvider
from app.models import AuditLog, Capability, UsageEvent
from app.services.keys import KeyCipher
from app.usage.budget import check_monthly_budgets, monthly_overview, record_budget_breaches
from app.usage.loki import LokiClient
from app.usage.reconcile import reconcile_gateway
from app.usage.rollup import rollup_day

log = logging.getLogger(__name__)


router = APIRouter(prefix="/api/v1/ops", tags=["ops"], dependencies=[Depends(require_admin)])


class RouteStatusOut(BaseModel):
    slug: str
    ready: bool
    detail: str


class ReconcileOut(BaseModel):
    keys_synced: int
    keys_skipped: int
    routes_synced: int


class RollupRequest(BaseModel):
    day: date | None = None  # default: today (UTC)


class RollupOut(BaseModel):
    day: date
    groups: int
    total_calls: int


class BudgetBreachOut(BaseModel):
    tenant_id: int
    month: str
    total_quantity: float
    budget: float


class TenantBudgetOut(BaseModel):
    tenant_id: int
    name: str
    total_quantity: float
    budget: float | None  # None = unlimited
    used_realtime: float | None = None  # ingest-time aggregate; None = counter down


class BudgetsOut(BaseModel):
    month: str
    tenants_checked: int
    breaches: list[BudgetBreachOut]
    overview: list[TenantBudgetOut]


@router.get("/budgets", response_model=BudgetsOut)
async def budgets_report(db: AsyncSession = DbSession) -> BudgetsOut:
    """L4 tenant monthly budget report (pure check, no side effects).

    overview covers tenants with a month rollup or a positive budget;
    breaches derive from overview (total > budget, budget not None).
    """
    month, rows = await monthly_overview(db, month_counter=get_month_counter())
    breaches = [
        BudgetBreachOut(tenant_id=r.tenant_id, month=month,
                        total_quantity=r.total_quantity, budget=r.budget)
        for r in rows
        if r.budget is not None and r.total_quantity > r.budget
    ]
    for b in breaches:
        log.warning(
            "L4 monthly budget exceeded: tenant=%s month=%s total=%.1f > budget=%.1f",
            b.tenant_id, b.month, b.total_quantity, b.budget,
        )
    return BudgetsOut(
        month=month,
        tenants_checked=len(rows),
        breaches=breaches,
        overview=[TenantBudgetOut(tenant_id=r.tenant_id, name=r.name,
                                  total_quantity=r.total_quantity, budget=r.budget,
                                  used_realtime=r.used_realtime)
                  for r in rows],
    )


class AuditLogOut(BaseModel):
    id: int
    ts: datetime
    actor: str
    action: str
    target_type: str
    target_id: str
    detail: dict


class AuditListOut(BaseModel):
    total: int
    items: list[AuditLogOut]


@router.get("/audit-logs", response_model=AuditListOut)
async def list_audit_logs(
    action: str | None = None,
    actor: str | None = None,
    target_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = DbSession,
) -> AuditListOut:
    """Audit log read endpoint (writes happen via _audit / db_add_audit).

    Filters by action/actor/target_type, newest first, limit<=200.
    """
    limit = max(1, min(limit, 200))
    conds = []
    if action:
        conds.append(AuditLog.action == action)
    if actor:
        conds.append(AuditLog.actor == actor)
    if target_type:
        conds.append(AuditLog.target_type == target_type)
    total = (await db.scalar(select(func.count()).select_from(AuditLog).where(*conds))) or 0
    rows = (
        await db.scalars(
            select(AuditLog)
            .where(*conds)
            .order_by(AuditLog.id.desc())
            .limit(limit)
            .offset(max(offset, 0))
        )
    ).all()
    return AuditListOut(
        total=total,
        items=[
            AuditLogOut(
                id=r.id, ts=r.ts, actor=r.actor, action=r.action,
                target_type=r.target_type, target_id=r.target_id, detail=r.detail,
            )
            for r in rows
        ],
    )


class LogCheckRow(BaseModel):
    slug: str
    log_count: int | None  # None = Loki unreachable/unconfigured
    push_count: int
    match: bool | None  # None = cannot reconcile


class LogCheckOut(BaseModel):
    window_minutes: int
    loki_configured: bool
    rows: list[LogCheckRow]


@router.get("/usage-log-check", response_model=LogCheckOut)
async def usage_log_check(
    minutes: int = 10,
    db: AsyncSession = DbSession,
) -> LogCheckOut:
    """Dual-source reconciliation: Loki log counts vs reporter push counts,
    per capability. The log side counts only lines carrying the metering
    header; the push side counts status_code<400 symmetrically. Without
    Loki, log_count/match degrade to None (no 500).
    """
    minutes = max(1, min(minutes, 120))
    since = datetime.now(UTC) - timedelta(minutes=minutes)
    caps = (await db.execute(select(Capability.id, Capability.slug))).all()
    push_counts: dict[int, int] = dict(
        (
            await db.execute(
                select(UsageEvent.capability_id, func.count())
                .where(UsageEvent.ts >= since, UsageEvent.status_code < 400)
                .group_by(UsageEvent.capability_id)
            )
        ).all()
    )
    settings = get_settings()
    loki = LokiClient(settings.loki_url) if settings.loki_url else None
    rows = []
    for cid, slug in caps:
        log_count = await loki.count_cap_lines(f"/api/{slug}/", minutes) if loki else None
        push = push_counts.get(cid, 0)
        rows.append(
            LogCheckRow(
                slug=slug,
                log_count=log_count,
                push_count=push,
                match=(log_count == push) if log_count is not None else None,
            )
        )
    return LogCheckOut(
        window_minutes=minutes, loki_configured=loki is not None, rows=rows
    )


@router.get("/gateway/status", response_model=list[RouteStatusOut])
async def gateway_status(
    db: AsyncSession = DbSession,
    provider: GatewayProvider = Provider,
) -> list[RouteStatusOut]:
    """Per-capability route state as seen by the active gateway provider."""
    slugs = (await db.scalars(select(Capability.slug))).unique().all()
    out = []
    for slug in slugs:
        status = provider.get_route_status(slug)
        out.append(RouteStatusOut(slug=status.slug, ready=status.ready, detail=status.detail))
    return out


@router.post("/reconcile", response_model=ReconcileOut)
async def trigger_reconcile(
    db: AsyncSession = DbSession,
    provider: GatewayProvider = Provider,
) -> ReconcileOut:
    """Re-sync all key consumers + routes to the gateway (etcd-loss recovery)."""
    cipher = KeyCipher(get_settings().key_encryption_secret)
    result = await reconcile_gateway(db, provider, cipher)
    return ReconcileOut(
        keys_synced=result.keys_synced,
        keys_skipped=result.keys_skipped,
        routes_synced=result.routes_synced,
    )


@router.post("/rollup", response_model=RollupOut)
async def trigger_rollup(body: RollupRequest, db: AsyncSession = DbSession) -> RollupOut:
    """Run the daily usage rollup for a day (idempotent recompute)."""
    result = await rollup_day(db, body.day)
    # rollup also runs the L4 check + breach recording
    month, breaches = await check_monthly_budgets(db)
    if breaches:
        added = await record_budget_breaches(db, breaches, month)
        log.warning(
            "L4 budget check after rollup: %d tenant(s) over budget, %d new audit row(s)",
            len(breaches), added,
        )
    return RollupOut(day=result.day, groups=result.groups, total_calls=result.total_calls)
