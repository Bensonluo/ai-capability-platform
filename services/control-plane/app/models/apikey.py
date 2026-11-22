"""API key model (§4) — plaintext returned exactly once at creation."""

import enum
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, LargeBinary, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

# JSONB on PostgreSQL, plain JSON elsewhere (sqlite tests).
JSONVariant = JSON().with_variant(JSONB(), "postgresql")


class ApiKeyStatus(str, enum.Enum):
    active = "active"
    revoked = "revoked"
    suspended = "suspended"


class ApiKey(TimestampMixin, Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    # Display prefix (first 8 chars) so operators can identify a without the secret.
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    # SHA-256 of the full key; plaintext is never stored in the clear.
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # Fernet-encrypted plaintext, used only by gateway sync to rebuild ApisixConsumer
    # after etcd loss. Nullable: empty when encryption secret is not configured.
    key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    scopes: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    status: Mapped[ApiKeyStatus] = mapped_column(
        Enum(ApiKeyStatus, name="api_key_status"), default=ApiKeyStatus.active, nullable=False
    )
    created_by: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace: Mapped["Workspace"] = relationship()  # resolved via models registry


if TYPE_CHECKING:  # pragma: no cover — typing only
    from app.models.tenant import Workspace
