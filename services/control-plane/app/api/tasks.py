"""Business-facing task protocol: submit / poll / list, API-key authenticated.

The lowest-friction async contract for upstream callers: the same `apikey`
header and API key as the gateway, base URL swap only (X-API-Key is accepted
as an alias). The platform resolves the capability's
backend pool, enforces per-backend concurrency, retries transient failures and
optionally calls back on terminal state. Payload URLs from callers are never
trusted — backend addresses come from the registry.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_month_counter
from app.config import get_settings
from app.models import ApiKey, ApiKeyStatus, AsyncJob, Capability, CapabilityStatus
from app.services.backends import list_backends
from app.services.keys import hash_key
from app.usage.budget import tenant_month_budget

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

TASK_JOB_TYPE = "capability_call"


def validate_callback_url(url: str) -> str:
    """Reject callbacks targeting internal infrastructure (SSRF guard).

    Scheme must be http(s). IP literals are checked against private/loopback/
    link-local/reserved ranges. Hostnames are resolved when possible and any
    resolved private address is rejected (blocks in-cluster service names);
    unresolvable hostnames are allowed (delivery fails harmlessly at send
    time). DNS-rebinding TOCTOU is a known V1 limitation.
    """
    import ipaddress
    import socket
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
    except ValueError as e:
        raise HTTPException(status_code=422, detail="invalid callback_url") from e
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status_code=422, detail="callback_url must be an absolute http(s) URL"
        )
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        return url  # unresolvable: harmless at delivery time
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_unspecified
            or ip.is_multicast
        ):
            raise HTTPException(
                status_code=422,
                detail="callback_url must not target private/internal addresses",
            )
    return url


async def require_api_key(
    apikey: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> ApiKey:
    """Business caller credentials: the `apikey` header the gateway already
    reads, so moving from the sync route to /tasks is a base URL change only.
    X-API-Key is accepted as an alias."""
    presented = apikey or x_api_key
    if not presented:
        raise HTTPException(
            status_code=401,
            detail="apikey header required",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    key = (
        await db.scalars(
            select(ApiKey).where(
                ApiKey.key_hash == hash_key(presented),
                ApiKey.status == ApiKeyStatus.active,
            )
        )
    ).first()
    if key is None:
        raise HTTPException(status_code=401, detail="invalid or revoked API key")
    return key


class TaskCreate(BaseModel):
    capability_slug: str = Field(min_length=1, max_length=100)
    # Free-form request body forwarded verbatim to the capability backend
    request: dict[str, Any] = Field(default_factory=dict)
    callback_url: str | None = Field(default=None, max_length=500)
    max_attempts: int | None = Field(default=None, ge=1, le=5)
    # Whole-job budget in seconds (long video tasks: set generously)
    timeout_s: int | None = Field(default=None, ge=10, le=86400)


class TaskOut(BaseModel):
    task_id: int
    status: str
    capability: str
    progress: float
    attempts: int
    max_attempts: int
    backend_id: int | None = None
    queue_position: int | None = None  # only when pending
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None

    @classmethod
    def from_job(cls, job: AsyncJob, slug: str, queue_position: int | None = None) -> "TaskOut":
        return cls(
            task_id=job.id,
            status=job.status,
            capability=slug,
            progress=job.progress,
            attempts=job.attempts,
            max_attempts=job.max_attempts,
            backend_id=job.backend_id,
            queue_position=queue_position,
            result=job.result,
            error=job.error,
            created_at=job.created_at,
            finished_at=job.finished_at,
        )


async def _queue_position(db: AsyncSession, job: AsyncJob) -> int | None:
    """1-based position among pending tasks of the same capability (its id oldest-first)."""
    if job.status != "pending":
        return None
    ahead = (
        await db.scalar(
            select(func.count())
            .select_from(AsyncJob)
            .where(
                AsyncJob.capability_id == job.capability_id,
                AsyncJob.status == "pending",
                AsyncJob.id < job.id,
            )
        )
    ) or 0
    return ahead + 1


async def _reject_if_over_budget(db: AsyncSession, tenant_id: int | None) -> None:
    """L4 soft-stop: tenants already at/over their monthly budget cannot start
    new tasks. Checked against the real-time MonthCounter (not lagging
    rollups). Counter failure fails OPEN — metering never blocks business
    traffic on infrastructure hiccups.
    """
    if tenant_id is None:
        return
    month, budget = await tenant_month_budget(db, tenant_id)
    if budget is None:
        return
    try:
        used = await get_month_counter().get_month(month, tenant_id)
    except Exception:  # noqa: BLE001 — counter unavailable must not block submits
        return
    if used >= budget:
        raise HTTPException(
            status_code=429,
            detail=f"tenant monthly budget exceeded ({month}: {used:.1f} >= {budget:.1f}) "
            "— new tasks are rejected until the budget is raised",
        )


async def _find_idempotent(db: AsyncSession, api_key_id: int, idempotency_key: str) -> AsyncJob | None:
    return (
        await db.scalars(
            select(AsyncJob).where(
                AsyncJob.job_type == TASK_JOB_TYPE,
                AsyncJob.api_key_id == api_key_id,
                AsyncJob.idempotency_key == idempotency_key,
            )
        )
    ).first()


async def _replay(db: AsyncSession, prior: AsyncJob) -> TaskOut:
    """Return the original task for an idempotent replay."""
    cap = await db.get(Capability, prior.capability_id) if prior.capability_id else None
    slug = cap.slug if cap else (prior.payload or {}).get("capability_slug", "")
    return TaskOut.from_job(prior, slug, queue_position=await _queue_position(db, prior))


@router.post("", status_code=201, response_model=TaskOut)
async def submit_task(
    body: TaskCreate,
    db: AsyncSession = Depends(get_db),
    key: ApiKey = Depends(require_api_key),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                         max_length=100),
) -> TaskOut:
    cap = (await db.scalars(select(Capability).where(Capability.slug == body.capability_slug))).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    if cap.status == CapabilityStatus.deprecated:
        raise HTTPException(status_code=409, detail="capability is deprecated")
    backends = await list_backends(db, cap.id)
    if not backends:
        raise HTTPException(
            status_code=422,
            detail="capability has no registered backend (register one via the backends API)",
        )
    # Plain values up front: a rollback (idempotency race below) expires every
    # object in the session, and touching an expired attribute outside an
    # await raises in async SQLAlchemy.
    api_key_id, key_prefix, workspace_id = key.id, key.key_prefix, key.workspace_id
    # tenant resolved from the key's workspace (keys are workspace-scoped)
    from app.models import Workspace

    ws = await db.get(Workspace, workspace_id)
    tenant_id = ws.tenant_id if ws is not None else None

    # Idempotent submit: same (API key, Idempotency-Key) returns the original
    # task — client retries never double-execute a GPU job.
    if idempotency_key:
        prior = await _find_idempotent(db, api_key_id, idempotency_key)
        if prior is not None:
            return await _replay(db, prior)

    await _reject_if_over_budget(db, tenant_id)
    settings = get_settings()
    job = AsyncJob(
        job_type=TASK_JOB_TYPE,
        status="pending",
        payload={"capability_slug": cap.slug, "request": body.request},
        created_by=f"key:{key_prefix}",
        capability_id=cap.id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        api_key_prefix=key_prefix,
        max_attempts=body.max_attempts or settings.default_task_max_attempts,
        timeout_s=body.timeout_s or settings.default_task_timeout_s,
        callback_url=validate_callback_url(body.callback_url) if body.callback_url else None,
        api_key_id=api_key_id,
        idempotency_key=idempotency_key,
    )
    db.add(job)
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent request carrying the same Idempotency-Key inserted
        # first (unique index); return its task instead of a 500.
        await db.rollback()
        if not idempotency_key:
            raise
        prior = await _find_idempotent(db, api_key_id, idempotency_key)
        if prior is None:
            raise
        return await _replay(db, prior)
    await db.refresh(job)
    return TaskOut.from_job(job, cap.slug, queue_position=await _queue_position(db, job))


async def _load_owned_task(db: AsyncSession, task_id: int, key: ApiKey) -> AsyncJob:
    job = await db.get(AsyncJob, task_id)
    if job is None or job.job_type != TASK_JOB_TYPE:
        raise HTTPException(status_code=404, detail="task not found")
    if job.api_key_id != key.id:
        raise HTTPException(status_code=403, detail="task belongs to another API key")
    return job


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    key: ApiKey = Depends(require_api_key),
) -> TaskOut:
    job = await _load_owned_task(db, task_id, key)
    cap = await db.get(Capability, job.capability_id) if job.capability_id else None
    slug = cap.slug if cap else (job.payload or {}).get("capability_slug", "")
    return TaskOut.from_job(job, slug, queue_position=await _queue_position(db, job))


@router.get("", response_model=list[TaskOut])
async def list_tasks(
    status: str | None = None,
    capability: str | None = None,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    key: ApiKey = Depends(require_api_key),
) -> list[TaskOut]:
    limit = max(1, min(limit, 100))
    stmt = (
        select(AsyncJob)
        .where(AsyncJob.job_type == TASK_JOB_TYPE, AsyncJob.api_key_id == key.id)
        .order_by(AsyncJob.id.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(AsyncJob.status == status)
    if capability:
        cap = (await db.scalars(select(Capability).where(Capability.slug == capability))).first()
        if cap is not None:
            stmt = stmt.where(AsyncJob.capability_id == cap.id)
    rows = (await db.scalars(stmt)).unique().all()
    out = []
    for job in rows:
        cap = await db.get(Capability, job.capability_id) if job.capability_id else None
        slug = cap.slug if cap else (job.payload or {}).get("capability_slug", "")
        out.append(TaskOut.from_job(job, slug))
    return out
