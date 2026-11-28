"""Full domain-model roundtrip: tenant → workspace → key → capability →
version → subscription → usage events (idempotent dedupe) → rollup → audit."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ApiKey,
    ApiKeyStatus,
    AuditLog,
    Capability,
    CapabilityCategory,
    CapabilityVersion,
    Subscription,
    Tenant,
    UsageDailyRollup,
    UsageEvent,
    VersionStatus,
    Workspace,
)
from app.services.keys import generate_api_key
from app.usage.ingest import UsageBatchIn, UsageEventIn, ingest_events


@pytest.fixture
async def seeded(db_session: AsyncSession):
    tenant = Tenant(name="acme", contact="ops@acme.test")
    db_session.add(tenant)
    await db_session.flush()

    ws = Workspace(tenant_id=tenant.id, name="default")
    db_session.add(ws)
    await db_session.flush()

    gk = generate_api_key()
    key = ApiKey(
        workspace_id=ws.id,
        key_prefix=gk.key_prefix,
        key_hash=gk.key_hash,
        name="ci-key",
        scopes={"capabilities": ["cv-order-recognizer"]},
    )
    db_session.add(key)

    cap = Capability(
        slug="cv-order-recognizer",
        display_name="Order Amount Recognition",
        category=CapabilityCategory.cv,
        owner_team="cv-team",
    )
    db_session.add(cap)
    await db_session.flush()

    version = CapabilityVersion(
        capability_id=cap.id,
        version="0.1.0",
        image="harbor.local/cv-order-recognizer:0.1.0",
        git_sha="abc1234",
        status=VersionStatus.staging,
    )
    db_session.add(version)

    sub = Subscription(
        workspace_id=ws.id,
        capability_id=cap.id,
        quota_daily={"image_count": 10000},
    )
    db_session.add(sub)
    await db_session.commit()

    return {"tenant": tenant, "ws": ws, "key": key, "cap": cap, "version": version, "sub": sub}


def _event(seed, n: int) -> UsageEventIn:
    return UsageEventIn(
        event_id=f"evt-{n:04d}-abcd",
        ts=datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC),
        tenant_id=seed["tenant"].id,
        workspace_id=seed["ws"].id,
        key_id=seed["key"].id,
        capability_id=seed["cap"].id,
        capability_version="0.1.0",
        dimension="image_count",
        quantity=3.0,
        latency_ms=42,
        trace_id="trace-1",
    )


async def test_full_roundtrip(db_session, seeded):
    seed = seeded
    assert seed["cap"].slug == "cv-order-recognizer"
    assert seed["version"].status == VersionStatus.staging
    assert seed["sub"].quota_daily == {"image_count": 10000}
    assert seed["key"].status == ApiKeyStatus.active
    assert len(seed["key"].key_hash) == 64 and seed["key"].key_prefix.startswith("cap_")


async def test_usage_ingest_idempotent(db_session, seeded):
    batch1 = UsageBatchIn(events=[_event(seeded, i) for i in range(5)])
    r1 = await ingest_events(db_session, batch1)
    assert (r1.accepted, r1.duplicated) == (5, 0)

    # Replay the exact same batch (at-least-once semantics) → all duplicated
    r2 = await ingest_events(db_session, batch1)
    assert (r2.accepted, r2.duplicated) == (0, 5)

    # Partially new batch → only fresh rows inserted
    batch3 = UsageBatchIn(events=[_event(seeded, 0), _event(seeded, 99)])
    r3 = await ingest_events(db_session, batch3)
    assert (r3.accepted, r3.duplicated) == (1, 1)

    total = len((await db_session.scalars(select(UsageEvent))).all())
    assert total == 6


async def test_rollup_and_audit(db_session, seeded):
    db_session.add(
        UsageDailyRollup(
            day=datetime(2026, 11, 20).date(),
            tenant_id=seeded["tenant"].id,
            capability_id=seeded["cap"].id,
            dimension="image_count",
            total_quantity=300.0,
            call_count=100,
            error_count=0,
            p99_ms=78,
        )
    )
    db_session.add(
        AuditLog(
            actor="admin@example.test",
            action="capability.create",
            target_type="capability",
            target_id=str(seeded["cap"].id),
            detail={"slug": seeded["cap"].slug},
        )
    )
    await db_session.commit()

    rollup = (await db_session.scalars(select(UsageDailyRollup))).first()
    assert rollup is not None and rollup.call_count == 100
    audit = (await db_session.scalars(select(AuditLog))).first()
    assert audit is not None and audit.action == "capability.create"


async def test_unique_constraints(db_session, seeded):
    # duplicate capability slug → IntegrityError
    from sqlalchemy.exc import IntegrityError

    dup = Capability(
        slug="cv-order-recognizer",
        display_name="dup",
        category=CapabilityCategory.cv,
    )
    db_session.add(dup)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_realtime_budget_crossing_records_audit_once(db_session, seeded):
    """Ingest-time month aggregation crosses the budget -> audit row recorded
    once (idempotent), and the real-time counter reflects the ingested usage."""
    from datetime import UTC
    from datetime import datetime as dt

    from app.api.deps import set_month_counter
    from app.models import AuditLog
    from app.usage.budget import realtime_budget_check
    from app.usage.quota import InMemoryMonthCounter

    counter = InMemoryMonthCounter()
    set_month_counter(counter)
    try:
        seeded["sub"].budget_monthly = 8
        await db_session.commit()

        batch = UsageBatchIn(events=[_event(seeded, i) for i in range(2)])  # 2 x 3.0 = 6
        result = await ingest_events(db_session, batch)
        assert result.accepted == 2
        added = await realtime_budget_check(db_session, counter, result.fresh)
        assert added == 0  # 6 < 8, not yet crossing

        batch2 = UsageBatchIn(events=[_event(seeded, i) for i in range(10, 12)])  # +6 = 12
        result2 = await ingest_events(db_session, batch2)
        added = await realtime_budget_check(db_session, counter, result2.fresh)
        assert added == 1  # 12 >= 8 -> first crossing audit
        month = dt.now(UTC).strftime("%Y-%m")
        assert counter.counts[(month, seeded["tenant"].id)] == 12.0

        # repeat ingest+check (at-least-once reporter replay): no duplicate audit
        batch3 = UsageBatchIn(events=[_event(seeded, i) for i in range(10, 12)])
        result3 = await ingest_events(db_session, batch3)
        assert result3.duplicated == 2
        added = await realtime_budget_check(db_session, counter, result3.fresh)
        assert added == 0
        audits = (await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "budget.breach_l4"))).all()
        assert len(audits) == 1
    finally:
        set_month_counter(None)
