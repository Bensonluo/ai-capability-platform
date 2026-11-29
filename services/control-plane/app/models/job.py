"""Platform async job / business task.

Lifecycle: pending -> (optimistic claim, backend assigned) -> running ->
completed | failed. Transient failures return to pending with exponential
backoff until max_attempts; a claim assigns a backend only when that
backend has spare in-flight capacity (per-card concurrency gate).
"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


class AsyncJob(TimestampMixin, Base):
    """Platform async job (generic, not business-bound)."""

    __tablename__ = "async_jobs"
    # One live task per (API key, Idempotency-Key); NULL keys never collide.
    __table_args__ = (
        Index("uq_task_idempotency", "api_key_id", "idempotency_key", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(100), default="admin", nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # ---- orchestration columns ----
    # Capability this task targets (None = admin/internal job, no gate).
    # Plain integer, not FK: capability deletion must not orphan-block jobs.
    capability_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Backend actually assigned at claim time (per-card concurrency gate)
    backend_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Caller attribution (business tasks submitted with an API key)
    tenant_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    workspace_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    api_key_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    # Full key identity — ownership checks use this, not the low-entropy prefix
    api_key_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Client-supplied dedup key: resubmitting with the same (key, value)
    # returns the original task instead of double-executing
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Set at claim; stale running jobs past the reclaim window are re-pended
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # attempts incremented on every claim; failed terminal at max_attempts
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    # Not before (exponential backoff after a transient failure)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Whole-job execution budget (seconds); None = worker default
    timeout_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Terminal-state webhook (HMAC-signed POST); None = polling only
    callback_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
