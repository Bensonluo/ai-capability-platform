"""Admin API tests: subscriptions + capability registry + promote/rollback gates."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.models
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import Tenant, Workspace
from app.models.base import Base


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'admin.db'}")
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


async def _register_capability(client, slug="cv-x") -> int:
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
    return r.json()["id"]


async def _create_version(client, slug, version, with_eval=False) -> int:
    r = await client.post(
        f"/api/v1/capabilities/{slug}/versions",
        json={
            "version": version,
            "image": f"img:{version}",
            "eval_baseline": {"accuracy": 0.97} if with_eval else None,
            "loadtest_evidence": {"rps": 10, "p99_ms": 500, "error_rate": 0.0} if with_eval else None,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_capability_registration_syncs_route(client):
    await _register_capability(client, "cv-route")
    spec = client.provider.routes["cv-route"]
    assert spec.upstream_service == "cv-route-svc" and spec.upstream_port == 3000


async def test_promote_requires_eval_baseline(client):
    await _register_capability(client, "cv-gate")
    vid = await _create_version(client, "cv-gate", "0.1.0", with_eval=False)
    # dev → staging OK without eval
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 200 and r.json()["status"] == "staging"
    # staging → canary blocked without eval_baseline (§5 gate)
    r2 = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r2.status_code == 422


async def test_promote_flow_and_single_ga(client):
    await _register_capability(client, "cv-flow")
    v1 = await _create_version(client, "cv-flow", "0.1.0", with_eval=True)
    v2 = await _create_version(client, "cv-flow", "0.2.0", with_eval=True)

    # v1: dev→staging→canary→ga
    for expected in ("staging", "canary", "ga"):
        r = await client.post(f"/api/v1/versions/{v1}/promote", json={})
        assert r.status_code == 200 and r.json()["status"] == expected
    # ga → promote rejected
    r_ga = await client.post(f"/api/v1/versions/{v1}/promote", json={})
    assert r_ga.status_code == 409

    # v2: promote to ga directly demotes v1 to deprecated
    for _ in range(3):
        await client.post(f"/api/v1/versions/{v2}/promote", json={})
    r2 = await client.get("/api/v1/catalog/capabilities/cv-flow")
    assert r2.status_code == 200

    from sqlalchemy import select

    async with db_mod.get_session_factory()() as session:
        from app.models import CapabilityVersion, VersionStatus

        rows = {
            v.version: v.status
            for v in (
                await session.scalars(
                    select(CapabilityVersion).where(CapabilityVersion.capability_id == 1)
                )
            ).all()
        }
    assert rows["0.2.0"] == VersionStatus.ga
    assert rows["0.1.0"] == VersionStatus.deprecated


async def test_rollback_restores_previous_ga(client):
    await _register_capability(client, "cv-rb")
    v1 = await _create_version(client, "cv-rb", "0.1.0", with_eval=True)
    v2 = await _create_version(client, "cv-rb", "0.2.0", with_eval=True)
    for _ in range(3):
        await client.post(f"/api/v1/versions/{v1}/promote", json={})
    for _ in range(3):
        await client.post(f"/api/v1/versions/{v2}/promote", json={})

    # rollback the ga (v2) → v2 back to canary, v1 restored to ga
    r = await client.post(f"/api/v1/versions/{v2}/rollback", json={})
    assert r.status_code == 200 and r.json()["status"] == "canary"


    async with db_mod.get_session_factory()() as session:
        from app.models import CapabilityVersion, VersionStatus

        v1_row = await session.get(CapabilityVersion, v1)
        assert v1_row.status == VersionStatus.ga


async def test_subscription_create_and_patch(client):
    cap_id = await _register_capability(client, "cv-sub")
    ws_id = 1
    r = await client.post(
        "/api/v1/subscriptions",
        json={
            "workspace_id": ws_id,
            "capability_id": cap_id,
            "quota_daily": {"image_count": 5000},
        },
    )
    assert r.status_code == 201, r.text
    sub_id = r.json()["id"]

    # duplicate → 409
    r2 = await client.post(
        "/api/v1/subscriptions",
        json={"workspace_id": ws_id, "capability_id": cap_id},
    )
    assert r2.status_code == 409

    # quota adjustment
    r3 = await client.patch(
        f"/api/v1/subscriptions/{sub_id}", json={"quota_rpm": 120, "budget_monthly": 800}
    )
    assert r3.status_code == 200
    assert r3.json()["quota_rpm"] == 120 and float(r3.json()["budget_monthly"]) == 800.0

    r4 = await client.patch("/api/v1/subscriptions/999", json={"quota_rpm": 1})
    assert r4.status_code == 404


async def test_register_url_upstream_routes_via_adapter(client):
    """http(s):// upstream = external compute endpoint: accepted, gateway route
    targets the platform adapter, and the URL lives on the primary backend."""
    r = await client.post(
        "/api/v1/capabilities",
        json={
            "slug": "ext-upstream",
            "display_name": "X",
            "category": "cv",
            "upstream_service": "http://cv-gpu.example.com:8000",
            "upstream_port": 3000,
        },
    )
    assert r.status_code == 201
    # gateway route rebuilt from the DB alone points at the adapter
    from app.api.deps import get_gateway_provider

    spec = get_gateway_provider().routes["ext-upstream"]
    assert spec.upstream_service == "cap-adapter-ext-upstream"
    backends = (await client.get("/api/v1/capabilities/ext-upstream/backends")).json()
    assert backends[0]["kind"] == "http_endpoint"
    assert backends[0]["address"] == "http://cv-gpu.example.com:8000"

    # malformed URLs (no host) still 422
    bad = await client.post(
        "/api/v1/capabilities",
        json={
            "slug": "bad-upstream",
            "display_name": "X",
            "category": "cv",
            "upstream_service": "http://",
        },
    )
    assert bad.status_code == 422
