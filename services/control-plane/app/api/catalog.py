"""Capability catalog endpoints — read-only, portal-facing."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.models import (
    Capability,
    CapabilityBackend,
    CapabilityStatus,
    CapabilityVersion,
    VersionStatus,
)

router = APIRouter(prefix="/api/v1/catalog", tags=["catalog"])


class VersionOut(BaseModel):
    id: int
    version: str
    status: VersionStatus
    git_sha: str
    created_at: datetime

    model_config = {"from_attributes": True}


class CapabilityOut(BaseModel):
    id: int
    slug: str
    display_name: str
    category: str
    owner_team: str
    owner_contact: str
    description: str
    status: CapabilityStatus
    # dimension -> unit price; None = unpriced
    pricing: dict[str, float] | None = None
    # interaction mode
    interaction: str = "sync"
    # implementation status
    implementation: str = "mock"
    latest_version: str | None = None
    # Compute pool summary (detail only, sanitized: no backend addresses).
    pool: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


@router.get("/capabilities", response_model=list[CapabilityOut])
async def list_capabilities(db: AsyncSession = Depends(get_db)) -> list[CapabilityOut]:
    caps = (
        await db.scalars(select(Capability).order_by(Capability.category, Capability.slug))
    ).all()
    out: list[CapabilityOut] = []
    for cap in caps:
        item = CapabilityOut.model_validate(cap)
        item.category = cap.category.value
        latest = (
            await db.scalars(
                select(CapabilityVersion)
                .where(CapabilityVersion.capability_id == cap.id)
                .order_by(CapabilityVersion.id.desc())
                .limit(1)
            )
        ).first()
        item.latest_version = latest.version if latest else None
        out.append(item)
    return out


@router.get("/capabilities/{slug}", response_model=CapabilityOut)
async def get_capability(slug: str, db: AsyncSession = Depends(get_db)) -> CapabilityOut:
    cap = (
        await db.scalars(select(Capability).where(Capability.slug == slug))
    ).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    item = CapabilityOut.model_validate(cap)
    item.category = cap.category.value
    latest = (
        await db.scalars(
            select(CapabilityVersion)
            .where(CapabilityVersion.capability_id == cap.id)
            .order_by(CapabilityVersion.id.desc())
            .limit(1)
        )
    ).first()
    item.latest_version = latest.version if latest else None
    backends = (
        await db.execute(
            select(
                CapabilityBackend.zone,
                func.count(),
                func.sum(
                    case(
                        (
                            CapabilityBackend.healthy.is_(True)
                            & CapabilityBackend.enabled.is_(True),
                            1,
                        ),
                        else_=0,
                    )
                ),
            )
            .where(CapabilityBackend.capability_id == cap.id)
            .group_by(CapabilityBackend.zone)
        )
    ).all()
    if backends:
        item.pool = {
            "total": sum(int(n or 0) for _, n, _ in backends),
            "healthy": sum(int(h or 0) for _, _, h in backends),
            "zones": {
                (z.value if hasattr(z, "value") else str(z)): {
                    "total": int(n or 0),
                    "healthy": int(h or 0),
                }
                for z, n, h in backends
            },
        }
    return item


@router.get("/capabilities/{slug}/versions", response_model=list[VersionOut])
async def list_capability_versions(
    slug: str, db: AsyncSession = Depends(get_db)
) -> list[VersionOut]:
    """Version history for the capability detail page (newest first, capped)."""
    cap = (
        await db.scalars(select(Capability).where(Capability.slug == slug))
    ).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    versions = (
        await db.scalars(
            select(CapabilityVersion)
            .where(CapabilityVersion.capability_id == cap.id)
            .order_by(CapabilityVersion.id.desc())
            .limit(50)
        )
    ).all()
    return [VersionOut.model_validate(v) for v in versions]


@router.get("/capabilities/{slug}/openapi")
async def get_capability_openapi(slug: str, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Return the stored OpenAPI contract of the latest version that has one."""
    contracts = (
        await db.scalars(
            select(CapabilityVersion)
            .where(CapabilityVersion.capability.has(slug=slug))
            .order_by(CapabilityVersion.id.desc())
        )
    ).all()
    for v in contracts:
        if v.contract:
            return v.contract
    raise HTTPException(status_code=404, detail="no contract published for this capability")
