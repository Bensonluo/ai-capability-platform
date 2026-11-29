"""Backend scheduling helpers: healthy-backend pick, probe loop, adapter consts.

The pick is the concurrency gate's other half: claim time resolves a job to
a concrete backend only if that backend has spare in-flight capacity, so a
single GPU card never receives more than max_concurrency concurrent tasks.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AsyncJob, BackendKind, CapabilityBackend

log = logging.getLogger("backends")

# External-endpoint capabilities route through per-capability platform adapter
# Services (one adapter instance fronts exactly one backend); the adapter
# forwards to the real backend address stored on the backend row.
ADAPTER_PORT = 8300


def adapter_service_name(slug: str) -> str:
    """Adapter Service for one external capability (`cap-adapter-<slug>`).

    Per-capability naming prevents cross-routing: a shared single Service
    would send every external capability's sync traffic to whichever
    backend the one deployed adapter instance wraps.
    """
    return f"cap-adapter-{slug}"


async def pick_backend(
    session: AsyncSession, capability_id: int, *, for_update: bool = False
) -> CapabilityBackend | None:
    """Highest-weight healthy+enabled backend with spare in-flight capacity.

    Capacity check counts RUNNING jobs already assigned to the backend.
    for_update=True (claim path) takes a row lock on the backend rows so
    concurrent control-plane replicas serialize their claim transactions —
    the count-then-assign pair is atomic under READ COMMITTED on PostgreSQL
    (no-op on SQLite, which tests use). Without the lock, two replicas could
    both read `running < max_concurrency` before either commits, exceeding a
    card's limit.
    """
    stmt = (
        select(CapabilityBackend)
        .where(
            CapabilityBackend.capability_id == capability_id,
            CapabilityBackend.enabled.is_(True),
            CapabilityBackend.healthy.is_(True),
        )
        .order_by(CapabilityBackend.weight.desc(), CapabilityBackend.id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    rows = list((await session.scalars(stmt)).unique().all())
    for backend in rows:
        running = (
            await session.scalar(
                select(func.count())
                .select_from(AsyncJob)
                .where(AsyncJob.backend_id == backend.id, AsyncJob.status == "running")
            )
        ) or 0
        if running < backend.max_concurrency:
            return backend
    return None


async def list_backends(session: AsyncSession, capability_id: int) -> list[CapabilityBackend]:
    return list(
        (
            await session.scalars(
                select(CapabilityBackend)
                .where(CapabilityBackend.capability_id == capability_id)
                .order_by(CapabilityBackend.weight.desc(), CapabilityBackend.id)
            )
        )
        .unique()
        .all()
    )


async def ensure_primary_backend(
    session: AsyncSession, capability: Any, upstream: str | None = None
) -> CapabilityBackend:
    """Create the primary backend row for a capability if it has none.

    Called at capability registration: a K8s Service name yields a local
    k8s_service backend; an http(s) URL yields an external http_endpoint
    backend. `upstream` is the raw registered value — capability.upstream_service
    may already be rewritten to the adapter for URL upstreams.
    """
    existing = await list_backends(session, capability.id)
    if existing:
        return existing[0]
    upstream = upstream or capability.upstream_service or ""
    if upstream.startswith(("http://", "https://")):
        backend = CapabilityBackend(
            capability_id=capability.id,
            name="primary",
            kind=BackendKind.http_endpoint,
            zone="cloud",
            address=upstream,
            port=0,
        )
    else:
        backend = CapabilityBackend(
            capability_id=capability.id,
            name="primary",
            kind=BackendKind.k8s_service,
            zone="local",
            address=capability.upstream_service,
            port=capability.upstream_port,
        )
    session.add(backend)
    await session.flush()
    return backend


def backend_url(backend: CapabilityBackend) -> str:
    """Direct call URL for a backend (worker/prober path, bypassing the gateway).

    k8s_service -> http://<service>:<port><call_path>.
    http_endpoint -> the registered address verbatim when it already carries a
    path; otherwise call_path is appended (a bare origin such as
    http://host:8000 is not an inference endpoint by itself).
    """
    path = backend.call_path or "/predict"
    if backend.kind == BackendKind.http_endpoint:
        if urlsplit(backend.address).path not in ("", "/"):
            return backend.address
        return backend.address.rstrip("/") + path
    return f"http://{backend.address}:{backend.port}{path}"


async def probe_once(backend: CapabilityBackend, timeout_s: float = 5.0) -> bool:
    """Reachability probe: any HTTP response counts as up (a 404 from an API
    root still proves the endpoint is alive); connect errors/timeouts don't."""
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            await client.get(backend_url(backend))
        return True
    except httpx.HTTPError:
        return False


async def probe_backends_once(session: AsyncSession) -> int:
    """Probe all enabled http_endpoint backends, persist health. Returns probed count."""
    rows = (
        (
            await session.scalars(
                select(CapabilityBackend).where(
                    CapabilityBackend.kind == BackendKind.http_endpoint,
                    CapabilityBackend.enabled.is_(True),
                )
            )
        )
        .unique()
        .all()
    )
    now = datetime.now(UTC)
    for backend in rows:
        ok = await probe_once(backend)
        backend.last_check_at = now
        backend.healthy = ok
        if ok:
            backend.last_ok_at = now
    await session.commit()
    return len(rows)


async def backend_prober_loop(session_factory, interval_s: float = 30.0) -> None:
    """Resident health probe for external endpoints (lifespan task).

    Unhealthy backends drop out of the routing pool on the next claim;
    recovery is automatic on the first successful probe (cloud-GPU self-heal).
    """
    while True:
        try:
            async with session_factory() as session:
                n = await probe_backends_once(session)
                if n:
                    log.debug("probed %d http_endpoint backend(s)", n)
        except Exception:
            log.exception("backend probe tick error")
        await asyncio.sleep(interval_s)
