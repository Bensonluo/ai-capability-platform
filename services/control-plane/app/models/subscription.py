"""Workspace-to-capability subscription with quota (§4)."""

import enum
from datetime import date
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


class SlaTier(str, enum.Enum):
    standard = "standard"
    platinum = "platinum"


class SubscriptionStatus(str, enum.Enum):
    active = "active"
    expired = "expired"
    suspended = "suspended"


class Subscription(TimestampMixin, Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "capability_id", name="uq_ws_capability"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    capability_id: Mapped[int] = mapped_column(ForeignKey("capabilities.id"), nullable=False)
    sla_tier: Mapped[SlaTier] = mapped_column(
        Enum(SlaTier, name="sla_tier"), default=SlaTier.standard, nullable=False
    )
    quota_rpm: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    quota_concurrency: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    # Per-dimension daily quota, e.g. {"image_count": 10000}
    quota_daily: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    budget_monthly: Mapped[int] = mapped_column(Numeric(12, 2), default=0, nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[SubscriptionStatus] = mapped_column(
        Enum(SubscriptionStatus, name="subscription_status"),
        default=SubscriptionStatus.active,
        nullable=False,
    )

    workspace: Mapped["Workspace"] = relationship()  # noqa: F821
    capability: Mapped["Capability"] = relationship()  # noqa: F821
