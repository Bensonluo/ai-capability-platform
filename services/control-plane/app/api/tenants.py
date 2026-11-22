"""Tenant & workspace endpoints - multi-tenant management, audited."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_db, require_admin
from app.models import AuditLog, Tenant, TenantKind, TenantStatus, Workspace

router = APIRouter(prefix="/api/v1/tenants", tags=["tenants"], dependencies=[Depends(require_admin)])


class WorkspaceOut(BaseModel):
    id: int
    tenant_id: int
    name: str

    model_config = {"from_attributes": True}


class TenantOut(BaseModel):
    id: int
    name: str
    kind: TenantKind
    contact: str
    status: TenantStatus
    workspaces: list[WorkspaceOut] = []

    model_config = {"from_attributes": True}


class TenantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: TenantKind = TenantKind.internal
    contact: str = Field(default="", max_length=500)


class TenantPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    contact: str | None = Field(default=None, max_length=500)
    status: TenantStatus | None = None


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


def _tenant_out(t: Tenant, workspaces: list[Workspace] | None = None) -> TenantOut:
    """Build TenantOut without touching lazy relationships (async IO trap)."""
    return TenantOut(
        id=t.id,
        name=t.name,
        kind=t.kind,
        contact=t.contact,
        status=t.status,
        workspaces=[WorkspaceOut.model_validate(w) for w in (workspaces or [])],
    )


async def _audit(db: AsyncSession, action: str, target_type: str, target_id: str, detail: dict) -> None:
    db.add(AuditLog(actor="admin", action=action, target_type=target_type, target_id=target_id, detail=detail))


async def _load_tenant(db: AsyncSession, tenant_id: int) -> Tenant:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant not found")
    return tenant


@router.get("", response_model=list[TenantOut])
async def list_tenants(db: AsyncSession = Depends(get_db)) -> list[TenantOut]:
    """Tenant tree for the portal switcher: every tenant with its workspaces."""
    tenants = (
        await db.scalars(select(Tenant).options(selectinload(Tenant.workspaces)).order_by(Tenant.id))
    ).all()
    return [_tenant_out(t, t.workspaces) for t in tenants]


@router.post("", response_model=TenantOut, status_code=201)
async def create_tenant(body: TenantCreate, db: AsyncSession = Depends(get_db)) -> TenantOut:
    dup = (await db.scalars(select(Tenant).where(Tenant.name == body.name))).first()
    if dup is not None:
        raise HTTPException(status_code=409, detail="tenant name already exists")
    tenant = Tenant(name=body.name, kind=body.kind, contact=body.contact)
    db.add(tenant)
    await db.flush()
    await _audit(db, "tenant.create", "tenant", str(tenant.id), {"name": body.name, "kind": body.kind})
    await db.commit()
    await db.refresh(tenant)
    return _tenant_out(tenant)


@router.patch("/{tenant_id}", response_model=TenantOut)
async def patch_tenant(
    tenant_id: int, body: TenantPatch, db: AsyncSession = Depends(get_db)
) -> TenantOut:
    tenant = await _load_tenant(db, tenant_id)
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    for k, v in changes.items():
        setattr(tenant, k, v)
    await db.flush()
    await _audit(db, "tenant.patch", "tenant", str(tenant.id), changes)
    await db.commit()
    await db.refresh(tenant)
    return _tenant_out(tenant)


@router.post("/{tenant_id}/workspaces", response_model=WorkspaceOut, status_code=201)
async def create_workspace(
    tenant_id: int, body: WorkspaceCreate, db: AsyncSession = Depends(get_db)
) -> WorkspaceOut:
    tenant = await _load_tenant(db, tenant_id)
    dup = (
        await db.scalars(
            select(Workspace).where(Workspace.tenant_id == tenant_id, Workspace.name == body.name)
        )
    ).first()
    if dup is not None:
        raise HTTPException(status_code=409, detail="workspace name already exists in tenant")
    ws = Workspace(tenant_id=tenant.id, name=body.name)
    db.add(ws)
    await db.flush()
    await _audit(db, "workspace.create", "workspace", str(ws.id), {"tenant_id": tenant_id, "name": body.name})
    await db.commit()
    await db.refresh(ws)
    return WorkspaceOut.model_validate(ws)


@router.get("/tree/{tenant_id}", response_model=TenantOut)
async def get_tenant(tenant_id: int, db: AsyncSession = Depends(get_db)) -> TenantOut:
    """Single tenant detail with workspaces (catalog switcher deep-link)."""
    tenant = (
        await db.scalars(
            select(Tenant).where(Tenant.id == tenant_id).options(selectinload(Tenant.workspaces))
        )
    ).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant not found")
    return _tenant_out(tenant, tenant.workspaces)


# Flat workspace listing used by usage/workbench filters (cross-tenant admin view).
workspaces_router = APIRouter(prefix="/api/v1/workspaces", tags=["tenants"], dependencies=[Depends(require_admin)])


@workspaces_router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(tenant_id: int | None = None, db: AsyncSession = Depends(get_db)) -> list[WorkspaceOut]:
    stmt = select(Workspace).order_by(Workspace.id)
    if tenant_id is not None:
        stmt = stmt.where(Workspace.tenant_id == tenant_id)
    rows = (await db.scalars(stmt)).all()
    return [WorkspaceOut.model_validate(w) for w in rows]
