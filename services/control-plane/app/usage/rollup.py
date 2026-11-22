"""Daily usage rollup (§3.3) — aggregate usage_events into usage_daily_rollups.

Recompute semantics: delete the day's rollup rows then insert fresh aggregates,
so reruns (cron retry, backfill) are naturally idempotent. V1 aggregates in
Python (p99 = nearest-rank percentile, equals PG percentile_disc); move to a
SQL percentile + partition swap when daily volume makes it worth it.
"""

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Capability, UsageDailyRollup, UsageEvent


@dataclass(frozen=True, slots=True)
class RollupResult:
    day: date
    groups: int
    total_calls: int


def _p99(latencies: list[int]) -> int:
    """Nearest-rank p99: smallest value ≥ 99% of samples."""
    if not latencies:
        return 0
    ordered = sorted(latencies)
    rank = max(1, math.ceil(0.99 * len(ordered)))
    return ordered[rank - 1]


async def rollup_day(session: AsyncSession, day: date | None = None) -> RollupResult:
    """Rebuild one day's rollups in a single transaction."""
    if day is None:
        day = datetime.now(UTC).date()
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    end = start + timedelta(days=1)

    events = (
        (
            await session.scalars(
                select(UsageEvent).where(UsageEvent.ts >= start, UsageEvent.ts < end)
            )
        )
        .unique()
        .all()
    )

    grouped: dict[tuple[int, int, str], list[UsageEvent]] = {}
    for event in events:
        grouped.setdefault((event.tenant_id, event.capability_id, event.dimension), []).append(
            event
        )

    # price table: capability.pricing = {dimension: unit_price}; unpriced -> cost=0
    caps = (await session.scalars(select(Capability))).all()
    pricing_map = {c.id: (c.pricing or {}) for c in caps}

    await session.execute(delete(UsageDailyRollup).where(UsageDailyRollup.day == day))
    for (tenant_id, capability_id, dimension), evs in grouped.items():
        quantity = sum(float(e.quantity) for e in evs)
        price = pricing_map.get(capability_id, {}).get(dimension)
        session.add(
            UsageDailyRollup(
                day=day,
                tenant_id=tenant_id,
                capability_id=capability_id,
                dimension=dimension,
                total_quantity=quantity,
                call_count=len(evs),
                error_count=sum(1 for e in evs if e.status_code >= 400),
                p99_ms=_p99([e.latency_ms for e in evs]),
                cost_estimate=quantity * price if price is not None else 0,
            )
        )
    await session.commit()
    return RollupResult(day=day, groups=len(grouped), total_calls=len(events))
