"""Subscription endpoints - admin operations, fully audited."""

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_gateway_provider, require_admin
from app.config import get_settings
from app.gateway.providers.base import GatewayProvider
from app.models import AuditLog, SlaTier, Subscription, SubscriptionStatus
from app.services.keys import KeyCipher
from app.usage.reconcile import resync_workspace_keys

router = APIRouter(prefix="/api/v1/subscriptions", tags=["subscriptions"], dependencies=[Depends(require_admin)])


class SubscriptionCreate(BaseModel):
    workspace_id: int
    capability_id: int
    sla_tier: SlaTier = SlaTier.standard
    quota_rpm: int = Field(default=60, ge=1)
    quota_concurrency: int = Field(default=8, ge=1)
    quota_daily: dict[str, Any] = Field(default_factory=dict)
    budget_monthly: float = Field(default=0, ge=0)
    effective_from: date | None = None
    effective_to: date | None = None


class SubscriptionPatch(BaseModel):
    sla_tier: SlaTier | None = None
    quota_rpm: int | None = Field(default=None, ge=1)
    quota_concurrency: int | None = Field(default=None, ge=1)
    quota_daily: dict[str, Any] | None = None
    budget_monthly: float | None = Field(default=None, ge=0)
    status: SubscriptionStatus | None = None


class SubscriptionOut(SubscriptionCreate):
    id: int
    status: SubscriptionStatus

    model_config = {"from_attributes": True}


async def _audit(db: AsyncSession, action: str, sub: Subscription, changes: dict) -> None:
    db.add(
        AuditLog(
            actor="admin",
            action=action,
            target_type="subscription",
            target_id=str(sub.id),
            detail={
                "workspace_id": sub.workspace_id,
                "capability_id": sub.capability_id,
                **changes,
            },
        )
    )


@router.post("", response_model=SubscriptionOut, status_code=201)
async def create_subscription(
    body: SubscriptionCreate,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> SubscriptionOut:
    existing = (
        await db.scalars(
            select(Subscription).where(
                Subscription.workspace_id == body.workspace_id,
                Subscription.capability_id == body.capability_id,
            )
        )
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="subscription already exists")
    sub = Subscription(**body.model_dump())
    db.add(sub)
    await db.flush()
    await _audit(db, "subscription.create", sub, {"quota": body.quota_daily})
    await db.commit()
    await db.refresh(sub)
    # new subscription changes tightest quotas -> re-push immediately
    cipher = KeyCipher(get_settings().key_encryption_secret)
    await resync_workspace_keys(db, provider, cipher, sub.workspace_id)
    return SubscriptionOut.model_validate(sub)


@router.get("", response_model=list[SubscriptionOut])
async def list_subscriptions(
    workspace_id: int | None = None,
    capability_id: int | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[SubscriptionOut]:
    """List subscriptions; filter by workspace/capability."""
    stmt = select(Subscription).order_by(Subscription.id.desc())
    if workspace_id is not None:
        stmt = stmt.where(Subscription.workspace_id == workspace_id)
    if capability_id is not None:
        stmt = stmt.where(Subscription.capability_id == capability_id)
    subs = (await db.scalars(stmt)).unique().all()
    return [SubscriptionOut.model_validate(s) for s in subs]


@router.patch("/{sub_id}", response_model=SubscriptionOut)
async def patch_subscription(
    sub_id: int,
    body: SubscriptionPatch,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> SubscriptionOut:
    sub = await db.get(Subscription, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="subscription not found")
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    for k, v in changes.items():
        setattr(sub, k, v)
    await db.flush()
    await _audit(db, "subscription.patch", sub, changes)
    await db.commit()
    await db.refresh(sub)
    # quota/status change -> re-push keys immediately
    cipher = KeyCipher(get_settings().key_encryption_secret)
    await resync_workspace_keys(db, provider, cipher, sub.workspace_id)
    return SubscriptionOut.model_validate(sub)
