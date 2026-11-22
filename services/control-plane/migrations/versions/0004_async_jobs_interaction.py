"""Async jobs + capability interaction mode (交互模式三件套 §15-⑤).

- async_jobs: 平台异步任务底座(通用,不绑定业务)—— 提交→后台执行→状态/结果;
  第一个 handler = batch_document_extract(文档批处理,复核 §13 蓝图 R1)
- capabilities.interaction: 契约三件套 sync/stream/async-job 落库为能力一等属性
  (此前只存在于 capability.yaml 文本,平台不可查询)

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-22

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "async_jobs",
        sa.Column(
            "id", sa.Integer().with_variant(sa.BigInteger(), "postgresql"), primary_key=True
        ),
        sa.Column("job_type", sa.String(100), nullable=False, index=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0"),
        sa.Column("payload", JSONVariant, nullable=False),
        sa.Column("result", JSONVariant, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False, server_default="admin"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "capabilities",
        sa.Column("interaction", sa.String(20), nullable=False, server_default="sync"),
    )


def downgrade() -> None:
    op.drop_column("capabilities", "interaction")
    op.drop_table("async_jobs")
