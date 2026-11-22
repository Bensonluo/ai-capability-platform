"""Ops group tests: daily rollup aggregation, gateway reconcile, ops endpoints."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.models
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import Tenant, UsageDailyRollup, UsageEvent, Workspace
from app.models.base import Base

DAY = date(2026, 11, 20)


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ops.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    app.dependency_overrides[get_gateway_provider] = lambda: provider

    async with db_mod.get_session_factory()() as session:
        tenant = Tenant(name="t1")
        session.add(tenant)
        await session.flush()
        session.add(Workspace(tenant_id=tenant.id, name="ws1"))
        await session.commit()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            ac.provider = provider  # type: ignore[attr-defined]
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def _seed_event(session, ts, *, latency=100, status_code=200, quantity=1.0, dim="image_count"):
    session.add(
        UsageEvent(
            event_id=uuid.uuid4().hex,
            ts=ts,
            tenant_id=1,
            workspace_id=1,
            capability_id=1,
            dimension=dim,
            quantity=quantity,
            latency_ms=latency,
            status_code=status_code,
        )
    )


async def _register_capability(client, slug="cv-x") -> None:
    r = await client.post(
        "/api/v1/capabilities",
        json={
            "slug": slug,
            "display_name": "CV X",
            "category": "cv",
            "upstream_service": f"{slug}-svc",
            "upstream_port": 3000,
        },
    )
    assert r.status_code == 201, r.text


async def test_rollup_aggregates_and_is_idempotent(client):
    noon = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    async with db_mod.get_session_factory()() as session:
        for latency, code in [(100, 200), (200, 200), (50, 500)]:
            await _seed_event(session, noon, latency=latency, status_code=code)
        await session.commit()

    for _ in range(2):  # rerun must not double-count
        r = await client.post("/api/v1/ops/rollup", json={"day": DAY.isoformat()})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["groups"] == 1 and body["total_calls"] == 3

    async with db_mod.get_session_factory()() as session:
        rows = (
            (
                await session.scalars(
                    select(UsageDailyRollup).where(UsageDailyRollup.day == DAY)
                )
            )
            .unique()
            .all()
        )
    assert len(rows) == 1
    row = rows[0]
    assert row.call_count == 3 and row.error_count == 1
    assert float(row.total_quantity) == 3.0
    assert row.p99_ms == 200  # nearest-rank p99 of [50, 100, 200]


async def test_rollup_empty_day_returns_zero_groups(client):
    r = await client.post("/api/v1/ops/rollup", json={"day": "2026-01-01"})
    assert r.status_code == 200
    assert r.json()["groups"] == 0 and r.json()["total_calls"] == 0


async def test_reconcile_resyncs_keys_and_routes(client, monkeypatch):
    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    await _register_capability(client, "cv-rc")
    created = await client.post(
        "/api/v1/keys",
        json={"workspace_id": 1, "name": "k1"},
    )
    assert created.status_code == 201, created.text
    key_prefix = created.json()["key_prefix"]

    client.provider.keys.clear()  # simulate etcd loss
    client.provider.routes.clear()

    r = await client.post("/api/v1/ops/reconcile")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"keys_synced": 1, "keys_skipped": 0, "routes_synced": 1}

    assert key_prefix in client.provider.keys
    assert "cv-rc" in client.provider.routes


async def test_reconcile_applies_subscription_quotas_to_keys(client, monkeypatch):
    """Subscription quotas sync to the gateway with the key; reconcile backfills."""
    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    await _register_capability(client, "cv-quota")
    # subscribe first (quota_rpm=5), then create the key
    sub = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": 1, "capability_id": 1, "quota_rpm": 5, "quota_concurrency": 2},
    )
    assert sub.status_code == 201, sub.text
    created = await client.post(
        "/api/v1/keys", json={"workspace_id": 1, "name": "k-quota"}
    )
    assert created.status_code == 201, created.text
    key_prefix = created.json()["key_prefix"]
    assert client.provider.quotas[key_prefix] == (5, 2)  # effective on creation

    client.provider.quotas.clear()  # simulate etcd loss
    r = await client.post("/api/v1/ops/reconcile")
    assert r.status_code == 200, r.text
    assert client.provider.quotas[key_prefix] == (5, 2)  # reconcile restores


async def test_gateway_status_lists_capability_routes(client):
    await _register_capability(client, "cv-st")
    r = await client.get("/api/v1/ops/gateway/status")
    assert r.status_code == 200
    statuses = {s["slug"]: s["ready"] for s in r.json()}
    assert statuses == {"cv-st": True}


async def test_subscription_list_and_patch_immediate_resync(client, monkeypatch):
    """GET list plus PATCH pushes quotas to the gateway immediately."""
    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    await _register_capability(client, "cv-sub")
    created = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": 1, "capability_id": 1, "quota_rpm": 5, "quota_concurrency": 2},
    )
    assert created.status_code == 201, created.text
    sub_id = created.json()["id"]
    key = await client.post("/api/v1/keys", json={"workspace_id": 1, "name": "k-sub"})
    prefix = key.json()["key_prefix"]
    assert client.provider.quotas[prefix] == (5, 2)

    # list: unfiltered and by workspace
    lst = await client.get("/api/v1/subscriptions")
    assert lst.status_code == 200 and len(lst.json()) == 1
    assert lst.json()[0]["id"] == sub_id
    lst2 = await client.get("/api/v1/subscriptions", params={"workspace_id": 1})
    assert len(lst2.json()) == 1
    lst3 = await client.get("/api/v1/subscriptions", params={"workspace_id": 99})
    assert lst3.json() == []

    # patch -> provider.quotas updated immediately (no reconcile)
    p = await client.patch(
        f"/api/v1/subscriptions/{sub_id}", json={"quota_rpm": 10, "quota_concurrency": 3}
    )
    assert p.status_code == 200, p.text
    assert client.provider.quotas[prefix] == (10, 3)


async def test_l3_daily_budget_suspends_and_patch_restores(client, monkeypatch):
    """L3: daily budget breach suspends workspace keys; PATCH active restores."""
    from app.api.deps import set_day_counter
    from app.usage.quota import InMemoryDayCounter

    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    monkeypatch.setenv("CAP_USAGE_SERVICE_TOKENS", "secret-token")
    H = {"X-Service-Token": "secret-token"}
    counter = InMemoryDayCounter()
    set_day_counter(counter)
    await _register_capability(client, "cv-l3")
    # daily budget 3 images; RPM raised to isolate the L3 semantics
    sub = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": 1, "capability_id": 1, "quota_rpm": 100,
              "quota_concurrency": 100, "quota_daily": {"image_count": 3}},
    )
    assert sub.status_code == 201, sub.text
    key = await client.post("/api/v1/keys", json={"workspace_id": 1, "name": "k-l3"})
    assert key.status_code == 201, key.text
    key_id = key.json()["id"]

    def _batch(n, start):
        return {"events": [{
            "event_id": f"l3-evt-{start + i}", "ts": "2026-11-20T12:00:00Z",
            "tenant_id": 1, "workspace_id": 1, "capability_id": 1,
            "dimension": "image_count", "quantity": 1,
        } for i in range(n)]}

    # batch 1: 2 events -> counter 2 <= 3, no suspension
    r1 = await client.post("/api/v1/usage/events", json=_batch(2, 0), headers=H)
    assert r1.json()["suspended_keys"] == 0
    # batch 2: counter 4 > 3 -> 1 key suspended
    r2 = await client.post("/api/v1/usage/events", json=_batch(2, 100), headers=H)
    assert r2.json()["suspended_keys"] == 1
    keys = (await client.get("/api/v1/keys", params={"workspace_id": 1})).json()
    assert keys[0]["status"] == "suspended"

    # PATCH active -> key restored (provider records the consumer re-push)
    p = await client.patch(f"/api/v1/keys/{key_id}", json={"status": "active"})
    assert p.status_code == 200 and p.json()["status"] == "active"
    keys2 = (await client.get("/api/v1/keys", params={"workspace_id": 1})).json()
    assert keys2[0]["status"] == "active"


async def test_l4_monthly_budget_report(client, monkeypatch):
    """L4: monthly total over budget_monthly -> breach reported; 0 -> none."""
    from datetime import UTC as _UTC

    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    await _register_capability(client, "cv-l4")
    # monthly budget 3 (this test produces 4)
    sub = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": 1, "capability_id": 1, "budget_monthly": 3},
    )
    assert sub.status_code == 201, sub.text

    now = datetime.now(_UTC)
    async with db_mod.get_session_factory()() as session:
        for i in range(4):  # 4 quantity > 3 budget
            await _seed_event(session, now, quantity=1.0)
        await session.commit()
    r = await client.post("/api/v1/ops/rollup", json={"day": now.date().isoformat()})
    assert r.status_code == 200, r.text

    b = await client.get("/api/v1/ops/budgets")
    assert b.status_code == 200, b.text
    body = b.json()
    assert body["month"] == now.strftime("%Y-%m")
    assert len(body["breaches"]) == 1
    breach = body["breaches"][0]
    assert breach["tenant_id"] == 1 and breach["budget"] == 3
    assert breach["total_quantity"] >= 4
    # overview: all tenants with this-month rollups, with budgets and names
    assert body["tenants_checked"] == len(body["overview"]) >= 1
    row = next(r for r in body["overview"] if r["tenant_id"] == 1)
    assert row["budget"] == 3 and row["total_quantity"] >= 4 and row["name"]

    # budget back to unlimited -> no breach; overview budget=None
    sid = sub.json()["id"]
    p2 = await client.patch(f"/api/v1/subscriptions/{sid}", json={"budget_monthly": 0})
    assert p2.status_code == 200
    b2 = await client.get("/api/v1/ops/budgets")
    assert b2.json()["breaches"] == []
    row2 = next(r for r in b2.json()["overview"] if r["tenant_id"] == 1)
    assert row2["budget"] is None


async def test_ingest_consumer_name_attributed_to_key(client, monkeypatch):
    """Attribution: consumer_name resolves to key_id; unknown consumers degrade."""
    from app.api.deps import set_day_counter
    from app.gateway.providers.apisix_crd import dns_name
    from app.usage.quota import InMemoryDayCounter

    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    monkeypatch.setenv("CAP_USAGE_SERVICE_TOKENS", "secret-token")
    H = {"X-Service-Token": "secret-token"}
    set_day_counter(InMemoryDayCounter())
    await _register_capability(client, "cv-attr")

    key = await client.post("/api/v1/keys", json={"workspace_id": 1, "name": "k-attr"})
    assert key.status_code == 201, key.text
    prefix = key.json()["key_prefix"]
    kid = key.json()["id"]
    consumer = f"cap-platform_{dns_name(prefix)}"  # AIC format {ns}_{dns_name}

    events = [
        {"event_id": "attr-evt-0001", "ts": "2026-11-20T12:00:00Z", "tenant_id": 1,
         "workspace_id": 1, "capability_id": 1, "dimension": "image_count",
         "quantity": 1, "consumer_name": consumer},
        {"event_id": "attr-evt-0002", "ts": "2026-11-20T12:00:01Z", "tenant_id": 1,
         "workspace_id": 1, "capability_id": 1, "dimension": "image_count",
         "quantity": 1, "consumer_name": "cap-platform_cap-unknown"},
    ]
    r = await client.post("/api/v1/keys".replace("/keys", "/usage/events"), json={"events": events}, headers=H)
    assert r.status_code == 200 and r.json()["accepted"] == 2, r.text

    async with db_mod.get_session_factory()() as session:
        rows = (
            (
                await session.scalars(
                    select(UsageEvent).where(
                        UsageEvent.event_id.in_(["attr-evt-0001", "attr-evt-0002"])
                    )
                )
            )
            .unique()
            .all()
        )
    by_id = {e.event_id: e for e in rows}
    assert by_id["attr-evt-0001"].key_id == kid  # attributed
    assert by_id["attr-evt-0002"].key_id is None  # unknown consumer: accepted, unattributed


async def test_usage_log_check_degrades_when_loki_unconfigured(client, monkeypatch):
    """Dual-source reconciliation: without Loki, degrade (log_count/match=None).

    Push-side window: in-window events counted; status>=400 excluded.
    """
    from app.usage import loki as loki_mod

    await _register_capability(client, "cv-logcheck")

    now = datetime.now(UTC)
    old = now - timedelta(hours=2)
    async with db_mod.get_session_factory()() as session:
        await _seed_event(session, now)  # in-window 2xx: counted
        await _seed_event(session, now)  # in-window 2xx: counted
        await _seed_event(session, now, status_code=500)  # in-window 5xx: excluded
        await _seed_event(session, old)  # out of window: excluded
        await session.commit()

    # 1) not configured -> loki_configured=False, log_count/match=None
    monkeypatch.delenv("CAP_LOKI_URL", raising=False)
    r0 = await client.get("/api/v1/ops/usage-log-check")
    assert r0.status_code == 200, r0.text
    body0 = r0.json()
    assert body0["loki_configured"] is False
    row0 = next(r for r in body0["rows"] if r["slug"] == "cv-logcheck")
    assert row0["push_count"] == 2
    assert row0["log_count"] is None and row0["match"] is None

    # 2) configured + reachable -> match verdict (client monkeypatched)
    async def fake_count(self, path_substring, minutes):
        assert path_substring == "/api/cv-logcheck/" and minutes == 10
        return 2

    monkeypatch.setattr(loki_mod.LokiClient, "count_cap_lines", fake_count)
    monkeypatch.setenv("CAP_LOKI_URL", "http://loki:3100")
    r1 = await client.get("/api/v1/ops/usage-log-check")
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["loki_configured"] is True and body1["window_minutes"] == 10
    row1 = next(r for r in body1["rows"] if r["slug"] == "cv-logcheck")
    assert row1["log_count"] == 2 and row1["push_count"] == 2
    assert row1["match"] is True

    # 3) counts differ -> match=False
    async def fake_count_off(self, path_substring, minutes):
        return 5

    monkeypatch.setattr(loki_mod.LokiClient, "count_cap_lines", fake_count_off)
    r2 = await client.get("/api/v1/ops/usage-log-check")
    row2 = next(r for r in r2.json()["rows"] if r["slug"] == "cv-logcheck")
    assert row2["log_count"] == 5 and row2["match"] is False


async def test_audit_logs_read_endpoint(client):
    """Audit read endpoint: filters, descending order, pagination."""
    # produce audit events: tenant + workspace creation
    r = await client.post("/api/v1/tenants", json={"name": "audit-t1", "kind": "internal"})
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    r = await client.post(f"/api/v1/tenants/{tid}/workspaces", json={"name": "audit-ws"})
    assert r.status_code == 201, r.text

    # full list (default limit 50, newest first)
    r = await client.get("/api/v1/ops/audit-logs")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] >= 2
    actions = [it["action"] for it in body["items"]]
    assert actions[0] == "workspace.create" and "tenant.create" in actions
    ids = [it["id"] for it in body["items"]]
    assert ids == sorted(ids, reverse=True)
    first = body["items"][0]
    assert first["actor"] and first["target_type"] and first["detail"] is not None

    # filter: target_type=workspace
    r = await client.get("/api/v1/ops/audit-logs", params={"target_type": "workspace"})
    assert r.status_code == 200
    wf = r.json()
    assert wf["total"] == 1 and wf["items"][0]["action"] == "workspace.create"

    # filter: unknown action -> empty, no error
    r = await client.get("/api/v1/ops/audit-logs", params={"action": "no.such"})
    assert r.status_code == 200 and r.json()["total"] == 0 and r.json()["items"] == []

    # pagination: limit=1 with offsets
    r0 = await client.get("/api/v1/ops/audit-logs", params={"limit": 1})
    p1 = r0.json()
    r1 = await client.get("/api/v1/ops/audit-logs", params={"limit": 1, "offset": 1})
    p2 = r1.json()
    assert p1["items"][0]["id"] > p2["items"][0]["id"]
    assert p1["total"] == p2["total"] == body["total"]


async def test_l4_breach_records_audit_once(client, monkeypatch):
    """L4 breach audit row appears after rollup; reruns are idempotent."""
    from datetime import UTC as _UTC

    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", Fernet.generate_key().decode())
    await _register_capability(client, "cv-l4b")
    sub = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": 1, "capability_id": 1, "budget_monthly": 2},
    )
    assert sub.status_code == 201, r.text if hasattr(r, "text") else sub.text

    now = datetime.now(_UTC)
    async with db_mod.get_session_factory()() as session:
        for _ in range(3):  # 3 > 2 budget
            await _seed_event(session, now, quantity=1.0)
        await session.commit()

    await client.post("/api/v1/ops/rollup", json={"day": now.date().isoformat()})

    a = await client.get("/api/v1/ops/audit-logs", params={"action": "budget.breach_l4"})
    assert a.status_code == 200, a.text
    rows = a.json()["items"]
    assert a.json()["total"] == 1
    row = rows[0]
    assert row["actor"] == "system" and row["target_type"] == "tenant" and row["target_id"] == "1"
    assert row["detail"]["month"] == now.strftime("%Y-%m")
    assert row["detail"]["budget"] == 2 and row["detail"]["total_quantity"] >= 3

    # idempotent: rerun adds nothing
    await client.post("/api/v1/ops/rollup", json={"day": now.date().isoformat()})
    a2 = await client.get("/api/v1/ops/audit-logs", params={"action": "budget.breach_l4"})
    assert a2.json()["total"] == 1


async def test_usage_daily_series_and_clamp(client):
    """GET /usage/daily: ascending series, slug join, days clamped."""
    await _register_capability(client)
    t0 = datetime.now(UTC)
    yday = t0 - timedelta(days=1)
    async with db_mod.get_session_factory()() as session:
        await _seed_event(session, yday)
        await _seed_event(session, yday)
        for _ in range(3):
            await _seed_event(session, t0)
        await session.commit()
    for d in {t0.date(), yday.date()}:
        r = await client.post("/api/v1/ops/rollup", json={"day": d.isoformat()})
        assert r.status_code == 200, r.text

    r = await client.get("/api/v1/usage/daily?days=7")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [x["day"] for x in rows] == sorted({x["day"] for x in rows})
    assert all(x["capability"] == "cv-x" for x in rows)
    qty = {x["day"]: x["total_quantity"] for x in rows}
    assert qty.get(t0.date().isoformat()) == 3.0
    assert qty.get(yday.date().isoformat()) == 2.0
    for q in ("days=0", "days=999"):  # clamped to [1,90], no 500
        assert (await client.get(f"/api/v1/usage/daily?{q}")).status_code == 200
