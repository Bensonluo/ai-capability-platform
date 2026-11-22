"""Capability pricing (§12-⑨): dimension → unit price (yuan/unit) on capabilities.
Billing prototype — rollup computes cost_estimate, portal shows cost columns.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-21

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("capabilities", sa.Column("pricing", JSONVariant, nullable=True))


def downgrade() -> None:
    op.drop_column("capabilities", "pricing")
