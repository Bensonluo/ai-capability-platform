"""Key management endpoints — plaintext returned exactly once."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_gateway_provider, require_admin
from app.config import get_settings
from app.gateway.providers.base import GatewayProvider
from app.models import ApiKey, ApiKeyStatus, AuditLog
from app.services.keys import KeyCipher, generate_api_key
from app.usage.reconcile import effective_quotas

router = APIRouter(prefix="/api/v1/keys", tags=["keys"], dependencies=[Depends(require_admin)])


class KeyCreate(BaseModel):
    workspace_id: int
    name: str = Field(min_length=1, max_length=200)
    scopes: dict[str, Any] = Field(default_factory=dict)
    created_by: str = ""
    expires_at: datetime | None = None


class KeyOut(BaseModel):
    id: int
    workspace_id: int
    key_prefix: str
    name: str
    scopes: dict[str, Any]
    status: ApiKeyStatus
    created_by: str
    expires_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class KeyCreatedOut(KeyOut):
    plaintext: str  # shown once, never retrievable again


async def _audit(db: AsyncSession, action: str, key: ApiKey, actor: str) -> None:
    db.add(
        AuditLog(
            actor=actor or "api",
            action=action,
            target_type="api_key",
            target_id=str(key.id),
            detail={"key_prefix": key.key_prefix, "workspace_id": key.workspace_id},
        )
    )


async def _load_key(db: AsyncSession, key_id: int) -> ApiKey:
    key = await db.get(ApiKey, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail="key not found")
    return key


@router.post("", response_model=KeyCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_key(
    body: KeyCreate,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> KeyCreatedOut:
    cipher = KeyCipher(get_settings().key_encryption_secret)
    gk = generate_api_key(cipher)
    key = ApiKey(
        workspace_id=body.workspace_id,
        key_prefix=gk.key_prefix,
        key_hash=gk.key_hash,
        key_encrypted=gk.key_encrypted,
        name=body.name,
        scopes=body.scopes,
        created_by=body.created_by,
        expires_at=body.expires_at,
    )
    db.add(key)
    await db.flush()
    rpm, conc = await effective_quotas(db, body.workspace_id)
    provider.sync_key(gk.plaintext, gk.key_prefix, quota_rpm=rpm, quota_concurrency=conc)
    await _audit(db, "key.create", key, body.created_by)
    await db.commit()
    await db.refresh(key)
    base = KeyOut.model_validate(key)
    return KeyCreatedOut(**base.model_dump(), plaintext=gk.plaintext)


@router.get("", response_model=list[KeyOut])
async def list_keys(
    workspace_id: int | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[KeyOut]:
    stmt = select(ApiKey).order_by(ApiKey.id.desc())
    if workspace_id is not None:
        stmt = stmt.where(ApiKey.workspace_id == workspace_id)
    keys = (await db.scalars(stmt)).all()
    return [KeyOut.model_validate(k) for k in keys]


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> None:
    key = await _load_key(db, key_id)
    key.status = ApiKeyStatus.revoked
    provider.revoke_key(key.key_prefix)
    await _audit(db, "key.revoke", key, "api")
    await db.commit()


class KeyStatusPatch(BaseModel):
    status: ApiKeyStatus  # active | suspended | revoked


@router.patch("/{key_id}", response_model=KeyOut)
async def patch_key_status(
    key_id: int,
    body: KeyStatusPatch,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> KeyOut:
    """Change key status. suspended->active re-pushes the consumer (seconds-level
    recovery); active->suspended/revoked removes it (requests 401 immediately)."""
    key = await _load_key(db, key_id)
    old = key.status
    key.status = body.status
    if body.status == ApiKeyStatus.active and old != ApiKeyStatus.active:
        # unsuspend: re-push the consumer with current quotas
        plaintext = key.key_encrypted and _decrypt(key)
        if plaintext:
            rpm, conc = await effective_quotas(db, key.workspace_id)
            provider.sync_key(plaintext, key.key_prefix, quota_rpm=rpm, quota_concurrency=conc)
    elif old == ApiKeyStatus.active and body.status != ApiKeyStatus.active:
        provider.revoke_key(key.key_prefix)
    await _audit(db, f"key.patch_status.{body.status.value}", key, "api")
    await db.commit()
    await db.refresh(key)
    return KeyOut.model_validate(key)


def _decrypt(key: ApiKey) -> str | None:
    from app.services.keys import KeyCipher

    cipher = KeyCipher(get_settings().key_encryption_secret)
    return cipher.decrypt(key.key_encrypted) if key.key_encrypted else None


@router.post("/{key_id}/rotate", response_model=KeyCreatedOut)
async def rotate_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> KeyCreatedOut:
    """Revoke the old key and issue a replacement; new plaintext returned once."""
    old = await _load_key(db, key_id)
    old.status = ApiKeyStatus.revoked
    provider.revoke_key(old.key_prefix)
    await _audit(db, "key.rotate_revoke", old, "api")

    cipher = KeyCipher(get_settings().key_encryption_secret)
    gk = generate_api_key(cipher)
    new_key = ApiKey(
        workspace_id=old.workspace_id,
        key_prefix=gk.key_prefix,
        key_hash=gk.key_hash,
        key_encrypted=gk.key_encrypted,
        name=old.name,
        scopes=old.scopes,
        created_by=old.created_by,
        expires_at=old.expires_at,
    )
    db.add(new_key)
    await db.flush()
    rpm, conc = await effective_quotas(db, old.workspace_id)
    provider.sync_key(gk.plaintext, gk.key_prefix, quota_rpm=rpm, quota_concurrency=conc)
    await _audit(db, "key.rotate_create", new_key, "api")
    await db.commit()
    await db.refresh(new_key)
    base = KeyOut.model_validate(new_key)
    return KeyCreatedOut(**base.model_dump(), plaintext=gk.plaintext)
