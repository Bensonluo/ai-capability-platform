"""Tenant & workspace API tests: tree, create, patch, duplicate rejection, workspace group-by."""

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
from app.main import app
from app.models import Capability, Tenant, UsageEvent, Workspace
from app.models.base import Base


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tenants.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        await engine.dispose()


async def test_tenant_crud_roundtrip(client):
    # create
    r = await client.post("/api/v1/tenants", json={"name": "ECARX", "kind": "customer", "contact": "ops@ecarx.example"})
    assert r.status_code == 201
    tid = r.json()["id"]
    assert r.json()["workspaces"] == []

    # duplicate name rejected
    r2 = await client.post("/api/v1/tenants", json={"name": "ECARX"})
    assert r2.status_code == 409

    # add two workspaces
    for name in ("cv-team", "nlp-team"):
        r3 = await client.post(f"/api/v1/tenants/{tid}/workspaces", json={"name": name})
        assert r3.status_code == 201
    # duplicate workspace name within tenant rejected
    r4 = await client.post(f"/api/v1/tenants/{tid}/workspaces", json={"name": "cv-team"})
    assert r4.status_code == 409

    # tree listing includes workspaces
    tree = (await client.get("/api/v1/tenants")).json()
    target = next(t for t in tree if t["id"] == tid)
    assert [w["name"] for w in target["workspaces"]] == ["cv-team", "nlp-team"]

    # patch contact + disable
    r5 = await client.patch(f"/api/v1/tenants/{tid}", json={"contact": "new@ecarx.example", "status": "disabled"})
    assert r5.status_code == 200
    assert r5.json()["status"] == "disabled"

    # 404s
    assert (await client.get("/api/v1/tenants/tree/999")).status_code == 404
    assert (await client.post("/api/v1/tenants/999/workspaces", json={"name": "x"})).status_code == 404


async def test_flat_workspace_listing(client):
    t1 = (await client.post("/api/v1/tenants", json={"name": "t-a"})).json()
    t2 = (await client.post("/api/v1/tenants", json={"name": "t-b"})).json()
    w1 = (await client.post(f"/api/v1/tenants/{t1['id']}/workspaces", json={"name": "ws-a1"})).json()
    await client.post(f"/api/v1/tenants/{t2['id']}/workspaces", json={"name": "ws-b1"})

    all_ws = (await client.get("/api/v1/workspaces")).json()
    assert len(all_ws) == 2
    scoped = (await client.get(f"/api/v1/workspaces?tenant_id={t1['id']}")).json()
    assert [w["id"] for w in scoped] == [w1["id"]]


async def test_usage_summary_group_by_workspace(client):
    # seed: one capability, two workspaces, different quantities
    async with db_mod.get_session_factory()() as session:
        cap = Capability(slug="cv-x", display_name="CV X", category="cv", owner_team="ml", description="")
        session.add(cap)
        t = Tenant(name="t-usage")
        session.add(t)
        await session.flush()
        w1 = Workspace(tenant_id=t.id, name="ws-1")
        w2 = Workspace(tenant_id=t.id, name="ws-2")
        session.add_all([w1, w2])
        await session.flush()
        session.add_all(
            [
                UsageEvent(
                    event_id=f"e{i}",
                    ts=datetime.now(UTC),
                    tenant_id=t.id,
                    workspace_id=ws_id,
                    capability_id=cap.id,
                    dimension="image_count",
                    quantity=qty,
                    status_code=200,
                )
                for i, (ws_id, qty) in enumerate([(w1.id, 3.0), (w1.id, 4.0), (w2.id, 10.0)])
            ]
        )
        await session.commit()
        ws_ids = {str(w1.id), str(w2.id)}

    rows = (await client.get("/api/v1/usage/summary?group_by=workspace")).json()
    got = {r["group_value"]: r for r in rows}
    assert set(got) == ws_ids
    assert got[str(w1.id)]["total_quantity"] == 7.0 and got[str(w1.id)]["call_count"] == 2
    assert got[str(w2.id)]["total_quantity"] == 10.0
