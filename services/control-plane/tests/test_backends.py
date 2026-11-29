"""Backend registry tests: CRUD, URL-capability auto-backend, capacity pick."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
from app.api.deps import set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.models import AsyncJob, BackendKind, Capability, CapabilityBackend, CapabilityCategory
from app.models.base import Base
from app.services.backends import backend_url, pick_backend


@pytest.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'b.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


async def _mk_cap(session, slug="video-compliance", upstream=None) -> Capability:
    cap = Capability(
        slug=slug,
        display_name=slug,
        category=CapabilityCategory.cv,
        upstream_service=upstream or slug,
        upstream_port=3000,
    )
    session.add(cap)
    await session.commit()
    return cap


# ---- ensure_primary_backend ----


async def test_url_upstream_creates_cloud_http_backend(db_session):
    from app.services.backends import ensure_primary_backend

    cap = await _mk_cap(db_session, upstream="http://1.2.3.4:8000")
    backend = await ensure_primary_backend(db_session, cap)
    assert backend.kind == BackendKind.http_endpoint
    assert backend.address == "http://1.2.3.4:8000"
    assert backend.zone == "cloud"
    assert backend.healthy is True


async def test_service_upstream_creates_local_k8s_backend(db_session):
    from app.services.backends import ensure_primary_backend

    cap = await _mk_cap(db_session)
    backend = await ensure_primary_backend(db_session, cap)
    assert backend.kind == BackendKind.k8s_service
    assert backend.address == "video-compliance"
    assert backend.port == 3000


# ---- pick_backend capacity gate ----


async def test_pick_backend_respects_max_concurrency(db_session):
    cap = await _mk_cap(db_session)
    b = CapabilityBackend(capability_id=cap.id, name="gpu-0", kind=BackendKind.k8s_service,
                          address="vc", port=3000, max_concurrency=1, weight=100)
    db_session.add(b)
    await db_session.flush()  # assign b.id before referencing it
    db_session.add(AsyncJob(job_type="capability_call", status="running",
                            payload={}, capability_id=cap.id, backend_id=b.id))
    await db_session.commit()
    # the only backend is at capacity (1 running job, max 1)
    assert await pick_backend(db_session, cap.id) is None
    # completing the job frees the slot; completed jobs don't count
    running_job = (await db_session.scalars(
        select(AsyncJob).where(AsyncJob.status == "running"))).first()
    running_job.status = "completed"
    await db_session.commit()
    picked = await pick_backend(db_session, cap.id)
    assert picked is not None and picked.id == b.id


async def test_pick_backend_weight_order_and_unhealthy_skipped(db_session):
    cap = await _mk_cap(db_session)
    low = CapabilityBackend(capability_id=cap.id, name="cloud-1", kind=BackendKind.http_endpoint,
                            address="http://5.6.7.8:9000", max_concurrency=4, weight=50)
    hi = CapabilityBackend(capability_id=cap.id, name="gpu-0", kind=BackendKind.k8s_service,
                           address="vc", port=3000, max_concurrency=1, weight=100)
    unhealthy = CapabilityBackend(capability_id=cap.id, name="gpu-1", kind=BackendKind.k8s_service,
                                  address="vc2", port=3000, max_concurrency=1, weight=200,
                                  healthy=False)
    db_session.add_all([low, hi, unhealthy])
    await db_session.commit()
    # unhealthy weight-200 backend skipped; healthy weight-100 picked first
    assert (await pick_backend(db_session, cap.id)).id == hi.id


async def test_backend_url_shapes(db_session):
    """The worker must hit the inference endpoint, never the bare Service root."""
    def svc(path="/predict", port=3000):
        return CapabilityBackend(kind=BackendKind.k8s_service, address="svc", port=port,
                                 call_path=path)

    def endpoint(address):
        return CapabilityBackend(kind=BackendKind.http_endpoint, address=address)

    assert backend_url(svc()) == "http://svc:3000/predict"
    assert backend_url(svc(path="/analyze")) == "http://svc:3000/analyze"
    # http_endpoint: verbatim when it already carries a path, call_path otherwise
    assert backend_url(endpoint("http://1.2.3.4:8000")) == "http://1.2.3.4:8000/predict"
    assert backend_url(endpoint("http://1.2.3.4:8000/")) == "http://1.2.3.4:8000/predict"
    assert backend_url(endpoint("http://1.2.3.4:8000/analyze")) == "http://1.2.3.4:8000/analyze"


# ---- HTTP API ----


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    from app.main import app as fastapi_app  # local import after wiring

    try:
        from httpx import ASGITransport, AsyncClient

        async with AsyncClient(transport=ASGITransport(app=fastapi_app),
                               base_url="http://test") as ac:
            yield ac
    finally:
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def test_create_capability_with_url_then_list_backends(client):
    r = await client.post("/api/v1/capabilities", json={
        "slug": "ext-cv", "display_name": "ext", "category": "cv",
        "upstream_service": "http://10.0.0.9:9000",
    })
    assert r.status_code == 201, r.text
    r2 = await client.get("/api/v1/capabilities/ext-cv/backends")
    rows = r2.json()
    assert len(rows) == 1
    assert rows[0]["kind"] == "http_endpoint"
    assert rows[0]["address"] == "http://10.0.0.9:9000"
    assert rows[0]["zone"] == "cloud"


async def test_backend_crud_and_update(client):
    await client.post("/api/v1/capabilities", json={
        "slug": "crud-cv", "display_name": "c", "category": "cv"})
    r = await client.post("/api/v1/capabilities/crud-cv/backends", json={
        "name": "gpu-1", "kind": "k8s_service", "address": "crud-cv", "port": 3000,
        "max_concurrency": 2, "weight": 80})
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    r2 = await client.patch(f"/api/v1/backends/{bid}", json={"enabled": False, "weight": 60})
    assert r2.json()["enabled"] is False and r2.json()["weight"] == 60
    r3 = await client.delete(f"/api/v1/backends/{bid}")
    assert r3.status_code == 204


async def test_backend_create_validates_address(client):
    await client.post("/api/v1/capabilities", json={
        "slug": "val-cv", "display_name": "v", "category": "cv"})
    r = await client.post("/api/v1/capabilities/val-cv/backends", json={
        "name": "bad", "kind": "http_endpoint", "address": "not-a-url"})
    assert r.status_code == 422
    r2 = await client.post("/api/v1/capabilities/val-cv/backends", json={
        "name": "bad2", "kind": "k8s_service", "address": "Bad Service Name!"})
    assert r2.status_code == 422
    r3 = await client.post("/api/v1/capabilities/val-cv/backends", json={
        "name": "badport", "kind": "k8s_service", "address": "val-cv", "port": 0})
    assert r3.status_code == 422
    r4 = await client.post("/api/v1/capabilities/val-cv/backends", json={
        "name": "cloudport", "kind": "http_endpoint", "address": "http://1.2.3.4:8000",
        "port": 7})
    assert r4.status_code == 201 and r4.json()["port"] == 0  # endpoint port normalized
