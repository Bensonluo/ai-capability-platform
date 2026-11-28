"""Async-job orchestration columns: concurrency gate, retry, callback.

- capability_id / backend_id: claim-time assignment so one GPU backend
  never exceeds its max_concurrency in-flight tasks
- attempts / max_attempts / next_retry_at: transient-failure retry with
  exponential backoff; terminal failure = failed (dead-letter state)
- tenant_id / workspace_id / api_key_prefix: caller attribution for the
  business-facing /tasks protocol (API-key authenticated)
- timeout_s / callback_url: whole-job budget and terminal webhook

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("async_jobs", sa.Column("capability_id", sa.Integer(), nullable=True))
    op.add_column("async_jobs", sa.Column("backend_id", sa.Integer(), nullable=True))
    op.add_column("async_jobs", sa.Column("tenant_id", sa.Integer(), nullable=True))
    op.add_column("async_jobs", sa.Column("workspace_id", sa.Integer(), nullable=True))
    op.add_column("async_jobs", sa.Column("api_key_prefix", sa.String(16), nullable=True))
    # full key identity for ownership checks (prefix alone has ~24 bits of entropy)
    op.add_column("async_jobs", sa.Column("api_key_id", sa.Integer(), nullable=True))
    # client-supplied dedup key (Idempotency-Key); unique per API key
    op.add_column("async_jobs", sa.Column("idempotency_key", sa.String(100), nullable=True))
    # last claim timestamp; running jobs stale beyond the reclaim window are re-pended
    op.add_column("async_jobs", sa.Column("claimed_at", sa.DateTime(timezone=True),
                                         nullable=True))
    op.add_column(
        "async_jobs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "async_jobs", sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3")
    )
    op.add_column("async_jobs", sa.Column("next_retry_at", sa.DateTime(timezone=True),
                                         nullable=True))
    op.add_column("async_jobs", sa.Column("timeout_s", sa.Integer(), nullable=True))
    op.add_column("async_jobs", sa.Column("callback_url", sa.String(500), nullable=True))
    op.create_index("ix_async_jobs_capability_id", "async_jobs", ["capability_id"])
    op.create_index("ix_async_jobs_tenant_id", "async_jobs", ["tenant_id"])
    op.create_index("ix_async_jobs_api_key_prefix", "async_jobs", ["api_key_prefix"])
    op.create_index("ix_async_jobs_api_key_id", "async_jobs", ["api_key_id"])
    op.create_index("uq_task_idempotency", "async_jobs",
                   ["api_key_id", "idempotency_key"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_task_idempotency", table_name="async_jobs")
    op.drop_index("ix_async_jobs_api_key_id", table_name="async_jobs")
    op.drop_column("async_jobs", "idempotency_key")
    op.drop_index("ix_async_jobs_api_key_prefix", table_name="async_jobs")
    op.drop_index("ix_async_jobs_tenant_id", table_name="async_jobs")
    op.drop_index("ix_async_jobs_capability_id", table_name="async_jobs")
    op.drop_column("async_jobs", "callback_url")
    op.drop_column("async_jobs", "timeout_s")
    op.drop_column("async_jobs", "next_retry_at")
    op.drop_column("async_jobs", "max_attempts")
    op.drop_column("async_jobs", "attempts")
    op.drop_column("async_jobs", "claimed_at")
    op.drop_column("async_jobs", "api_key_id")
    op.drop_column("async_jobs", "api_key_prefix")
    op.drop_column("async_jobs", "workspace_id")
    op.drop_column("async_jobs", "tenant_id")
    op.drop_column("async_jobs", "backend_id")
    op.drop_column("async_jobs", "capability_id")
