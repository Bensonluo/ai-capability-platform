"""Usage events and daily rollups (§4).

usage_events is PARTITION BY RANGE (ts) on PostgreSQL — partitioning lives in the
Alembic migration (PG-only); the ORM maps the table identically on sqlite for tests.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

JSONVariant = JSON().with_variant(JSONB(), "postgresql")
# BigInteger PK: sqlite maps to INTEGER PRIMARY KEY (rowid alias) so tests auto-increment;
# PostgreSQL keeps BIGINT + IDENTITY (BIGSERIAL per §4).
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigIntPK, Identity(always=True), primary_key=True, autoincrement=True)
    # Idempotency key reported by the capability-side reporter (at-least-once + dedupe).
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)
    capability_id: Mapped[int] = mapped_column(ForeignKey("capabilities.id"), nullable=False)
    capability_version: Mapped[str] = mapped_column(String(50), default="", nullable=False)
    # Metering dimension, e.g. image_count / audio_seconds / page_count / token
    dimension: Mapped[str] = mapped_column(String(50), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class UsageDailyRollup(Base):
    __tablename__ = "usage_daily_rollups"
    __table_args__ = (
        UniqueConstraint(
            "day", "tenant_id", "capability_id", "dimension", name="uq_rollup_day_tenant_cap_dim"
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, Identity(always=True), primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    capability_id: Mapped[int] = mapped_column(ForeignKey("capabilities.id"), nullable=False)
    dimension: Mapped[str] = mapped_column(String(50), nullable=False)
    total_quantity: Mapped[float] = mapped_column(Numeric(18, 4), default=0, nullable=False)
    call_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p99_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_estimate: Mapped[float] = mapped_column(Numeric(12, 4), default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
