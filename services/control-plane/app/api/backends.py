"""Compute backend CRUD (admin): per-capability execution points.

Registering one row = mounting one execution point (local GPU pod via its
K8s Service, or a rented cloud GPU via its HTTP endpoint) into the
capability's routing pool. Async task traffic calls the backend directly
(`call_path` is its inference endpoint); sync gateway traffic only follows
k8s_service backends (APISIX targets in-cluster Services) — http_endpoint
capabilities need the per-capability adapter Service instead. The
control-plane health loop probes http_endpoint backends.
"""

import re
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DbSession, require_admin
from app.models import AuditLog, BackendKind, BackendZone, Capability, CapabilityBackend
from app.services.backends import list_backends

router = APIRouter(
    prefix="/api/v1",
    tags=["backends"],
    dependencies=[Depends(require_admin)],
)

# DNS-1123 label: lowercase alphanumeric plus '-', <=63 chars
_DNS = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# absolute path, no query/fragment/whitespace
_CALL_PATH = re.compile(r"^/[^\s?#]*$")


class BackendCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["k8s_service", "http_endpoint"]
    zone: Literal["local", "cloud"] = "local"
    # k8s_service: Service name; http_endpoint: full URL
    address: str = Field(min_length=1, max_length=300)
    port: int = Field(default=0, ge=0, le=65535)
    max_concurrency: int = Field(default=1, ge=1, le=64)
    weight: int = Field(default=100, ge=0, le=1000)
    enabled: bool = True
    # Request path of the inference endpoint (platform shell convention: /predict)
    call_path: str = Field(default="/predict", min_length=1, max_length=200)

    @field_validator("call_path")
    @classmethod
    def _call_path_is_absolute(cls, v: str) -> str:
        v = v.strip()
        if not _CALL_PATH.fullmatch(v):
            raise ValueError("call_path must be an absolute path without query or fragment")
        return v

    def normalized_address(self) -> str:
        a = self.address.strip()
        if self.kind == "k8s_service":
            name = a.lower().replace("_", "-")
            if not _DNS.fullmatch(name):
                raise ValueError("k8s_service address must be a DNS-1123 Service name")
            return name
        if not a.startswith(("http://", "https://")):
            raise ValueError("http_endpoint address must be an http(s):// URL")
        return a


class BackendOut(BaseModel):
    id: int
    capability_id: int
    name: str
    kind: str
    zone: str
    address: str
    port: int
    max_concurrency: int
    weight: int
    enabled: bool
    healthy: bool
    call_path: str
    last_check_at: datetime | None
    last_ok_at: datetime | None

    model_config = {"from_attributes": True}


class BackendUpdate(BaseModel):
    max_concurrency: int | None = Field(default=None, ge=1, le=64)
    weight: int | None = Field(default=None, ge=0, le=1000)
    enabled: bool | None = None
    # Manual override for ops; the prober overwrites it for http_endpoint
    healthy: bool | None = None
    call_path: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("call_path")
    @classmethod
    def _call_path_is_absolute(cls, v: str) -> str:
        v = v.strip()
        if not _CALL_PATH.fullmatch(v):
            raise ValueError("call_path must be an absolute path without query or fragment")
        return v


async def _load_capability(db: AsyncSession, slug: str) -> Capability:
    cap = (await db.scalars(select(Capability).where(Capability.slug == slug))).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    return cap


@router.get("/capabilities/{slug}/backends", response_model=list[BackendOut])
async def list_capability_backends(slug: str, db: AsyncSession = DbSession) -> list[BackendOut]:
    cap = await _load_capability(db, slug)
    return [BackendOut.model_validate(b) for b in await list_backends(db, cap.id)]


@router.post("/capabilities/{slug}/backends", status_code=201, response_model=BackendOut)
async def create_backend(slug: str, body: BackendCreate, db: AsyncSession = DbSession) -> BackendOut:
    cap = await _load_capability(db, slug)
    try:
        address = body.normalized_address()
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if body.kind == "k8s_service" and body.port < 1:
        raise HTTPException(status_code=422, detail="k8s_service requires a Service port (>=1)")
    port = 0 if body.kind == "http_endpoint" else body.port
    existing = await list_backends(db, cap.id)
    if any(b.name == body.name for b in existing):
        raise HTTPException(status_code=409, detail="backend name already exists for capability")
    backend = CapabilityBackend(
        capability_id=cap.id,
        name=body.name,
        kind=BackendKind(body.kind),
        zone=BackendZone(body.zone),
        address=address,
        port=port,
        max_concurrency=body.max_concurrency,
        weight=body.weight,
        enabled=body.enabled,
        call_path=body.call_path,
    )
    db.add(backend)
    db.add(
        AuditLog(
            actor="admin",
            action="backend.create",
            target_type="capability",
            target_id=str(cap.id),
            detail={"slug": slug, "name": body.name, "kind": body.kind,
                    "zone": body.zone, "address": address},
        )
    )
    try:
        await db.commit()
    except IntegrityError as e:  # concurrent create hit uq_backend_cap_name
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="backend name already exists for capability"
        ) from e
    await db.refresh(backend)
    return BackendOut.model_validate(backend)


async def _load_backend(db: AsyncSession, backend_id: int) -> CapabilityBackend:
    backend = await db.get(CapabilityBackend, backend_id)
    if backend is None:
        raise HTTPException(status_code=404, detail="backend not found")
    return backend


@router.patch("/backends/{backend_id}", response_model=BackendOut)
async def update_backend(
    backend_id: int, body: BackendUpdate, db: AsyncSession = DbSession
) -> BackendOut:
    backend = await _load_backend(db, backend_id)
    changed: dict = {}
    if body.max_concurrency is not None:
        backend.max_concurrency = body.max_concurrency
        changed["max_concurrency"] = body.max_concurrency
    if body.weight is not None:
        backend.weight = body.weight
        changed["weight"] = body.weight
    if body.enabled is not None:
        backend.enabled = body.enabled
        changed["enabled"] = body.enabled
    if body.healthy is not None:
        backend.healthy = body.healthy
        changed["healthy"] = body.healthy
    if body.call_path is not None:
        backend.call_path = body.call_path
        changed["call_path"] = body.call_path
    if not changed:
        raise HTTPException(status_code=422, detail="no fields to update")
    db.add(
        AuditLog(
            actor="admin",
            action="backend.update",
            target_type="backend",
            target_id=str(backend.id),
            detail=changed,
        )
    )
    await db.commit()
    await db.refresh(backend)
    return BackendOut.model_validate(backend)


@router.delete("/backends/{backend_id}", status_code=204)
async def delete_backend(backend_id: int, db: AsyncSession = DbSession) -> None:
    backend = await _load_backend(db, backend_id)
    detail = {"capability_id": backend.capability_id, "name": backend.name}
    await db.delete(backend)
    db.add(
        AuditLog(
            actor="admin",
            action="backend.delete",
            target_type="backend",
            target_id=str(backend_id),
            detail=detail,
        )
    )
    await db.commit()
