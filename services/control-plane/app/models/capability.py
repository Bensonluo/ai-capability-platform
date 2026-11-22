"""Capability registry models (§4)."""

import enum
from typing import Any

from sqlalchemy import JSON, Boolean, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


class CapabilityCategory(str, enum.Enum):
    cv = "cv"
    ocr = "ocr"
    asr = "asr"
    llm = "llm"
    rag = "rag"
    data = "data"


class CapabilityStatus(str, enum.Enum):
    dev = "dev"
    canary = "canary"
    ga = "ga"
    deprecated = "deprecated"


class Capability(TimestampMixin, Base):
    __tablename__ = "capabilities"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[CapabilityCategory] = mapped_column(
        Enum(CapabilityCategory, name="capability_category"), nullable=False
    )
    owner_team: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    owner_contact: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Gateway upstream — persisted so routes are rebuildable from the DB alone
    # (reconcile after etcd loss must not depend on the registration request).
    upstream_service: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    upstream_port: Mapped[int] = mapped_column(Integer, default=3000, nullable=False)
    status: Mapped[CapabilityStatus] = mapped_column(
        Enum(CapabilityStatus, name="capability_status"),
        default=CapabilityStatus.dev,
        nullable=False,
    )
    # dimension -> unit price (CNY), e.g. {"image_count": 0.05}; None = unpriced
    pricing: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    # interaction mode: sync / stream (SSE) / async-job
    interaction: Mapped[str] = mapped_column(String(20), default="sync", nullable=False)
    # implementation status: real | mock
    implementation: Mapped[str] = mapped_column(String(20), default="mock", nullable=False)

    versions: Mapped[list["CapabilityVersion"]] = relationship(
        back_populates="capability", cascade="all, delete-orphan"
    )


class VersionStatus(str, enum.Enum):
    dev = "dev"
    staging = "staging"
    canary = "canary"
    ga = "ga"
    # Not in §4's original ENUM — marks a superseded ga version kept as rollback target.
    deprecated = "deprecated"


class CapabilityVersion(TimestampMixin, Base):
    __tablename__ = "capability_versions"
    __table_args__ = (UniqueConstraint("capability_id", "version", name="uq_cap_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    capability_id: Mapped[int] = mapped_column(ForeignKey("capabilities.id"), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    image: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    git_sha: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    # Eval gate baseline: promote to canary/ga requires this to be present (§5).
    eval_baseline: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    # Load-test evidence (rps/p99/error rate); required for GA promotion
    # alongside eval_baseline.
    loadtest_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    # OpenAPI contract or a reference to it (§4).
    contract: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    status: Mapped[VersionStatus] = mapped_column(
        Enum(VersionStatus, name="version_status"), default=VersionStatus.dev, nullable=False
    )

    capability: Mapped[Capability] = relationship(back_populates="versions")


class EvalRun(TimestampMixin, Base):
    """One eval run: live calls against the upstream with expected-field
    comparison, persisted with audit.

    metrics carries per-sample detail; passed = zero errors and all samples
    fully matched (usable as promotion-gate evidence).
    """

    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(
        ForeignKey("capability_versions.id"), nullable=False, index=True
    )
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
