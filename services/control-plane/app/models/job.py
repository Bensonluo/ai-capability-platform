"""Platform async job.

Lifecycle: pending -> (optimistic claim) -> running -> completed | failed.
Handlers update progress; result carries the final output.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB

from app.models.base import Base, TimestampMixin

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


class AsyncJob(TimestampMixin, Base):
    """Platform async job (generic, not business-bound).
    
    Lifecycle: pending -> (optimistic claim) -> running -> completed | failed.
    Handlers update progress; result carries the final output.
    """

    __tablename__ = "async_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(100), default="admin", nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
