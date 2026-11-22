"""Eval runs table (§12-⑥): per-version evaluation results from the eval runner
(upstream live calls vs expected fields). Replaces reliance on the manually
supplied eval_baseline dict as the promote-gate evidence.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-21

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# 与 app/models/capability.py 的 JSONVariant 同源（迁移不 import 应用模块，防循环）
JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Integer().with_variant(sa.BigInteger(), "postgresql"), primary_key=True),
        sa.Column(
            "version_id",
            sa.Integer().with_variant(sa.BigInteger(), "postgresql"),
            sa.ForeignKey("capability_versions.id"),
            nullable=False,
        ),
        sa.Column("sample_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("metrics", JSONVariant, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_eval_runs_version_id", "eval_runs", ["version_id"])


def downgrade() -> None:
    op.drop_index("ix_eval_runs_version_id", table_name="eval_runs")
    op.drop_table("eval_runs")
