"""Async job API: submit / get / list, behind the admin gate.

Ops-facing; business callers use /api/v1/tasks (API-key protocol) instead.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin
from app.models import AsyncJob
from app.services.job_worker import HANDLERS

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"], dependencies=[Depends(require_admin)])


class JobCreate(BaseModel):
    job_type: str = Field(examples=["batch_document_extract"])
    payload: dict[str, Any] = Field(default_factory=dict)


class JobOut(BaseModel):
    id: int
    job_type: str
    status: str
    progress: float
    payload: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    created_by: str
    created_at: datetime
    finished_at: datetime | None
    # orchestration columns (claim assignment, retry bookkeeping)
    attempts: int = 0
    max_attempts: int = 3
    backend_id: int | None = None
    capability_id: int | None = None
    api_key_prefix: str | None = None
    idempotency_key: str | None = None

    model_config = {"from_attributes": True}


@router.post("", status_code=201, response_model=JobOut)
async def submit_job(body: JobCreate, db: AsyncSession = Depends(get_db)) -> JobOut:
    """Submit a job; job_type must have a registered handler."""
    if body.job_type not in HANDLERS:
        raise HTTPException(
            status_code=422,
            detail=f"unknown job_type '{body.job_type}' (supported: {sorted(HANDLERS)})",
        )
    job = AsyncJob(job_type=body.job_type, status="pending", payload=body.payload)
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return JobOut.model_validate(job)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: int, db: AsyncSession = Depends(get_db)) -> JobOut:
    job = await db.get(AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return JobOut.model_validate(job)


@router.get("", response_model=list[JobOut])
async def list_jobs(
    job_type: str | None = None,
    status: str | None = None,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
) -> list[JobOut]:
    stmt = select(AsyncJob).order_by(AsyncJob.id.desc()).limit(max(1, min(limit, 100)))
    if job_type:
        stmt = stmt.where(AsyncJob.job_type == job_type)
    if status:
        stmt = stmt.where(AsyncJob.status == status)
    rows = (await db.scalars(stmt)).all()
    return [JobOut.model_validate(r) for r in rows]
