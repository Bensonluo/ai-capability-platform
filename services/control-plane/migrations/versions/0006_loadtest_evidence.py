"""Load test evidence on versions (压测门禁:三道门禁之二进版本流,§15-⑥)。

GA promote 需 eval_baseline(质量)+ loadtest_evidence(性能)双门禁——
loadtest_gateway.py 的结构化结果(rps/p99/错误率)由调用方提交入档。

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-22

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "capability_versions",
        sa.Column("loadtest_evidence", JSONVariant, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("capability_versions", "loadtest_evidence")
