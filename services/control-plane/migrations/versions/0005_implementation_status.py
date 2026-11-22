"""Capability implementation status (真实现 vs mock 示例——目录诚实标注)。

implementation: "real" = 真实算法内核(可交付) / "mock" = 确定性示例(管道验证用)。
由注册者声明,目录卡片展示;CEO/客户一眼看出哪些能交付、哪些是骨架。

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-22

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "capabilities",
        sa.Column("implementation", sa.String(20), nullable=False, server_default="mock"),
    )
    # 真实现标注(存量两个真实算法内核)
    op.execute("UPDATE capabilities SET implementation = 'real' WHERE slug IN ('cv-order-recognizer', 'doc-extractor')")


def downgrade() -> None:
    op.drop_column("capabilities", "implementation")
