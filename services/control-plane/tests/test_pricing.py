"""Pricing tests: capability pricing CRUD + cost in summary/daily/rollup."""

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.models
from app.api.deps import get_gateway_provider, require_service_token, set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import AuditLog, Tenant, Workspace
from app.models.base import Base


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pricing.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    app.dependency_overrides[get_gateway_provider] = lambda: provider
    app.dependency_overrides[require_service_token] = lambda: None

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            ac.provider = provider  # type: ignore[attr-defined]
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def _setup(client, pricing=None):
    body = {
        "slug": "cv-price",
        "display_name": "CV P",
        "category": "cv",
        "upstream_service": "cv-price-svc",
        "upstream_port": 3000,
    }
    if pricing is not None:
        body["pricing"] = pricing
    r = await client.post("/api/v1/capabilities", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _ingest(client, cap_id, quantity=4):
    async with db_mod.get_session_factory()() as session:
        tenant = Tenant(name="t")
        session.add(tenant)
        await session.flush()
        ws = Workspace(tenant_id=tenant.id, name="ws")
        session.add(ws)
        await session.commit()
        tid, wid = tenant.id, ws.id
    r = await client.post(
        "/api/v1/usage/events",
        json={
            "events": [
                {
                    "event_id": f"evt-pricing-{quantity}-{cap_id}",
                    "ts": datetime.now(UTC).isoformat(),
                    "tenant_id": tid,
                    "workspace_id": wid,
                    "capability_id": cap_id,
                    "dimension": "image_count",
                    "quantity": quantity,
                    "latency_ms": 10,
                    "status_code": 200,
                }
            ]
        },
    )
    assert r.status_code == 200, r.text
    return tid, wid


async def test_pricing_at_registration_and_catalog(client):
    cap_id = await _setup(client, pricing={"image_count": 0.05})
    r = await client.get("/api/v1/catalog/capabilities/cv-price")
    assert r.json()["pricing"] == {"image_count": 0.05}
    # unpriced path: no pricing -> catalog returns null
    r2 = await client.post(
        "/api/v1/capabilities",
        json={"slug": "cv-noprice", "display_name": "N", "category": "cv"},
    )
    assert r2.status_code == 201
    r3 = await client.get("/api/v1/catalog/capabilities/cv-noprice")
    assert r3.json()["pricing"] is None


async def test_patch_pricing_with_audit(client):
    await _setup(client)
    r = await client.patch(
        "/api/v1/capabilities/cv-price", json={"pricing": {"image_count": 0.08}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["pricing"] == {"image_count": 0.08}
    # audit recorded
    async with db_mod.get_session_factory()() as session:
        audits = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == "capability.update")
            )
        ).all()
        assert len(audits) == 1
        assert audits[0].detail["pricing"] == {"image_count": 0.08}
    # clear_pricing explicitly clears
    r2 = await client.patch("/api/v1/capabilities/cv-price", json={"clear_pricing": True})
    assert r2.json()["pricing"] is None
    # empty update 422
    r3 = await client.patch("/api/v1/capabilities/cv-price", json={})
    assert r3.status_code == 422


async def test_summary_cost_only_for_capability_grouping(client):
    cap_id = await _setup(client, pricing={"image_count": 0.05})
    await _ingest(client, cap_id, quantity=4)  # 4 x 0.05 = 0.2
    # capability grouping -> unit price + cost
    r = await client.get("/api/v1/usage/summary?group_by=capability")
    row = next(x for x in r.json() if x["group_value"] == str(cap_id))
    assert row["unit_price"] == 0.05
    assert row["cost"] == 0.2
    # tenant grouping -> no cost (cross-capability aggregation)
    r2 = await client.get("/api/v1/usage/summary?group_by=tenant")
    assert all(x["cost"] is None for x in r2.json())


async def test_rollup_cost_estimate_and_daily(client):
    from app.usage.rollup import rollup_day

    cap_id = await _setup(client, pricing={"image_count": 0.05})
    await _ingest(client, cap_id, quantity=4)
    result = await rollup_day(db_mod.get_session_factory()(), datetime.now(UTC).date())
    assert result.total_calls == 1
    r = await client.get("/api/v1/usage/daily?days=1")
    row = next(x for x in r.json() if x["capability"] == "cv-price")
    assert row["cost"] == 0.2
