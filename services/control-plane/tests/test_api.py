"""API router tests: keys lifecycle + gateway sync + catalog + usage ingest auth.

Reuses the client fixture pattern from test_health (fresh sqlite per test).
"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.models
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import Capability, CapabilityCategory, Tenant, Workspace
from app.models.base import Base


@pytest.fixture
async def client(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)

    # seed one tenant/workspace/capability via the app's own session factory
    async with db_mod.get_session_factory()() as session:
        tenant = Tenant(name="t1")
        session.add(tenant)
        await session.flush()
        ws = Workspace(tenant_id=tenant.id, name="ws1")
        session.add(ws)
        cap = Capability(
            slug="cv-x", display_name="CV", category=CapabilityCategory.cv, id=None
        )
        session.add(cap)
        await session.commit()
        ids = {"tenant": tenant.id, "ws": ws.id, "cap": cap.id}

    app.dependency_overrides[get_gateway_provider] = lambda: provider
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            ac.ids = ids  # type: ignore[attr-defined]
            ac.provider = provider  # type: ignore[attr-defined]
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())  # reset singleton
        await db_mod.reset_engine()


async def test_key_lifecycle_and_gateway_sync(client):
    ids = client.ids
    # create
    r = await client.post(
        "/api/v1/keys", json={"workspace_id": ids["ws"], "name": "k1", "created_by": "tester"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    plaintext, prefix = body["plaintext"], body["key_prefix"]
    assert plaintext.startswith("cap_") and prefix == plaintext[:8]
    # gateway got the key
    assert client.provider.keys[prefix] == plaintext

    # list never exposes plaintext
    r2 = await client.get("/api/v1/keys", params={"workspace_id": ids["ws"]})
    assert r2.status_code == 200
    listed = r2.json()
    assert len(listed) == 1 and "plaintext" not in listed[0]

    # revoke → gateway drops it within the same call
    r3 = await client.delete(f"/api/v1/keys/{body['id']}")
    assert r3.status_code == 204
    assert prefix in client.provider.revoked and prefix not in client.provider.keys

    # rotate issues a fresh plaintext
    r4 = await client.post(f"/api/v1/keys/{body['id']}/rotate")
    assert r4.status_code == 200
    rotated = r4.json()
    assert rotated["plaintext"] != plaintext
    assert client.provider.keys[rotated["key_prefix"]] == rotated["plaintext"]


async def test_key_404(client):
    r = await client.delete("/api/v1/keys/9999")
    assert r.status_code == 404


async def test_catalog_lists_and_details(client):
    r = await client.get("/api/v1/catalog/capabilities")
    assert r.status_code == 200
    caps = r.json()
    assert any(c["slug"] == "cv-x" for c in caps)

    r2 = await client.get("/api/v1/catalog/capabilities/cv-x")
    assert r2.status_code == 200 and r2.json()["display_name"] == "CV"

    r3 = await client.get("/api/v1/catalog/capabilities/missing")
    assert r3.status_code == 404


async def test_usage_ingest_requires_service_token(client, monkeypatch):
    ids = client.ids
    payload = {
        "events": [
            {
                "event_id": "evt-api-0001",
                "ts": "2026-11-20T12:00:00Z",
                "tenant_id": ids["tenant"],
                "workspace_id": ids["ws"],
                "capability_id": ids["cap"],
                "dimension": "image_count",
                "quantity": 2,
            }
        ]
    }
    # tokens not configured → 503 (reporting disabled)
    monkeypatch.delenv("CAP_USAGE_SERVICE_TOKENS", raising=False)
    r = await client.post("/api/v1/usage/events", json=payload)
    assert r.status_code == 503

    # configured + wrong token → 401
    monkeypatch.setenv("CAP_USAGE_SERVICE_TOKENS", "secret-token")
    r2 = await client.post(
        "/api/v1/usage/events", json=payload, headers={"X-Service-Token": "wrong"}
    )
    assert r2.status_code == 401


async def test_usage_ingest_and_summary(client, monkeypatch):
    ids = client.ids
    monkeypatch.setenv("CAP_USAGE_SERVICE_TOKENS", "secret-token")
    from app.config import get_settings

    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    # config reads env at instantiation; get_settings() returns fresh instance
    # (no lru_cache in our implementation, so this just works)

    payload = {
        "events": [
            {
                "event_id": f"evt-api-{i:04d}",
                "ts": "2026-11-20T12:00:00Z",
                "tenant_id": ids["tenant"],
                "workspace_id": ids["ws"],
                "capability_id": ids["cap"],
                "dimension": "image_count",
                "quantity": 5,
                "status_code": 200,
            }
            for i in range(3)
        ]
    }
    r = await client.post(
        "/api/v1/usage/events", json=payload, headers={"X-Service-Token": "secret-token"}
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 3, "duplicated": 0, "suspended_keys": 0}

    # replay → duplicated
    r2 = await client.post(
        "/api/v1/usage/events", json=payload, headers={"X-Service-Token": "secret-token"}
    )
    assert r2.json() == {"accepted": 0, "duplicated": 3, "suspended_keys": 0}

    # summary aggregates
    r3 = await client.get("/api/v1/usage/summary", params={"group_by": "capability"})
    assert r3.status_code == 200
    rows = r3.json()
    assert len(rows) == 1
    assert float(rows[0]["total_quantity"]) == 15.0 and rows[0]["call_count"] == 3
    monkeypatch.delenv("CAP_USAGE_SERVICE_TOKENS", raising=False)


async def test_usage_ingest_integrity_rejection_returns_422(client, monkeypatch):
    """FK violation -> 422 dead-letter, not a bare 500."""
    monkeypatch.setenv("CAP_USAGE_SERVICE_TOKENS", "secret-token")
    from sqlalchemy.exc import IntegrityError

    import app.api.usage as usage_api

    async def boom(session, batch):
        raise IntegrityError("stmt", {}, Exception("ForeignKeyViolation"))

    monkeypatch.setattr(usage_api, "ingest_events", boom)
    r = await client.post(
        "/api/v1/usage/events",
        json={"events": [{
            "event_id": "evt-fk-0001", "ts": "2026-11-20T12:00:00Z",
            "tenant_id": 1, "workspace_id": 1, "capability_id": 99,
            "dimension": "image_count", "quantity": 1,
        }]},
        headers={"X-Service-Token": "secret-token"},
    )
    assert r.status_code == 422
    assert "unknown capability" in r.json()["detail"]
    monkeypatch.delenv("CAP_USAGE_SERVICE_TOKENS", raising=False)


async def test_capability_versions_listing(client):
    # seed two versions for cv-x through the app session factory
    from app.models import CapabilityVersion, VersionStatus

    async with db_mod.get_session_factory()() as session:
        cap = (await session.scalars(select(Capability).where(Capability.slug == "cv-x"))).first()
        session.add_all(
            [
                CapabilityVersion(
                    capability_id=cap.id, version="0.1.0", status=VersionStatus.ga, git_sha="a" * 40
                ),
                CapabilityVersion(
                    capability_id=cap.id, version="0.2.0", status=VersionStatus.canary, git_sha="b" * 40
                ),
            ]
        )
        await session.commit()

    r = await client.get("/api/v1/catalog/capabilities/cv-x/versions")
    assert r.status_code == 200
    versions = r.json()
    assert [v["version"] for v in versions] == ["0.2.0", "0.1.0"]  # newest first
    assert versions[0]["status"] == "canary"

    r2 = await client.get("/api/v1/catalog/capabilities/missing/versions")
    assert r2.status_code == 404


async def test_usage_summary_group_by_key(client, monkeypatch):
    """Per-key view: attributed events grouped by key; unattributed under none."""
    import uuid as _uuid
    from datetime import UTC as _UTC
    from datetime import datetime as _dt

    from cryptography.fernet import Fernet as _F

    monkeypatch.setenv("CAP_KEY_ENCRYPTION_SECRET", _F.generate_key().decode())
    r = await client.post("/api/v1/capabilities", json={
        "slug": "cv-kgroup", "display_name": "CV KG", "category": "cv",
        "upstream_service": "kg-svc", "upstream_port": 3000,
    })
    assert r.status_code == 201, r.text
    k = await client.post("/api/v1/keys", json={"workspace_id": 1, "name": "k-g"})
    kid = k.json()["id"]

    async def _seed(ts, key_id):
        import app.db as db_mod
        from app.models import UsageEvent as UE
        async with db_mod.get_session_factory()() as s:
            s.add(UE(event_id=_uuid.uuid4().hex, ts=ts, tenant_id=1, workspace_id=1,
                     capability_id=1, dimension="image_count", quantity=1,
                     latency_ms=10, status_code=200, key_id=key_id))
            await s.commit()

    now = _dt.now(_UTC)
    await _seed(now, kid)
    await _seed(now, None)

    resp = await client.get("/api/v1/usage/summary", params={"group_by": "key"})
    assert resp.status_code == 200, resp.text
    rows = {(row["group_value"], row["dimension"]): row for row in resp.json()}
    assert rows[(str(kid), "image_count")]["call_count"] == 1  # attributed
    assert rows[("none", "image_count")]["call_count"] == 1  # unattributed
