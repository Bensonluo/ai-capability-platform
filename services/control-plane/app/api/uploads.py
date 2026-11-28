"""Direct-to-object-storage upload signing (API-key authenticated).

The platform hands out presigned PUT URLs; business clients upload large
files (meeting videos) straight to S3-compatible storage and reference the
returned storage_uri in their task request. File bytes never transit the
platform. Unconfigured storage degrades to 503 (the feature is optional).
"""

import re
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.api.tasks import require_api_key
from app.config import get_settings
from app.models import ApiKey
from app.services.objectstore import build_object_key, presign_upload

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])

_SAFE_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    # metadata only; the presigned PUT is UNSIGNED-PAYLOAD
    content_type: str | None = Field(default=None, max_length=100)


class UploadOut(BaseModel):
    object_key: str
    storage_uri: str  # reference this in the task request, e.g. s3://bucket/key
    upload_url: str  # presigned PUT; PUT the file bytes here directly
    expires_in: int


@router.post("", response_model=UploadOut)
async def create_upload(
    body: UploadCreate,
    db: AsyncSession = Depends(get_db),
    key: ApiKey = Depends(require_api_key),
) -> UploadOut:
    settings = get_settings()
    if not (
        settings.object_store_endpoint
        and settings.object_store_bucket
        and settings.object_store_access_key
        and settings.object_store_secret_key
    ):
        raise HTTPException(
            status_code=503,
            detail="object storage not configured "
            "(set CAP_OBJECT_STORE_* env vars; see docs/task-protocol.md)",
        )
    filename = body.filename.strip()
    if not _SAFE_NAME.fullmatch(filename.replace("_", "a").replace("-", "a").replace(".", "a")):
        raise HTTPException(status_code=422, detail="filename: use letters, digits, . _ - only")
    object_key = build_object_key(settings.upload_prefix, key.id, filename)
    url = presign_upload(
        endpoint=settings.object_store_endpoint,
        bucket=settings.object_store_bucket,
        object_key=object_key,
        region=settings.object_store_region,
        access_key=settings.object_store_access_key,
        secret_key=settings.object_store_secret_key,
        ttl_s=settings.upload_url_ttl_s,
        path_style=settings.object_store_path_style,
        when=datetime.now(UTC),
    )
    return UploadOut(
        object_key=object_key,
        storage_uri=f"s3://{settings.object_store_bucket}/{object_key}",
        upload_url=url,
        expires_in=settings.upload_url_ttl_s,
    )
