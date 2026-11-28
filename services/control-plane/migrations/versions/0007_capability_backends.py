"""Capability backends: compute-plane node registry (control/compute decoupling).

One row = one schedulable execution point — a local GPU pod (k8s_service,
one row per pinned card) or an external HTTP endpoint such as a rented
cloud GPU (http_endpoint). Routing picks among healthy+enabled backends by
weight; max_concurrency caps per-node in-flight tasks (GPU card = 1).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "capability_backends",
        sa.Column(
            "id", sa.Integer().with_variant(sa.BigInteger(), "postgresql"), primary_key=True
        ),
        sa.Column("capability_id", sa.Integer(), nullable=False, index=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.Enum("k8s_service", "http_endpoint", name="backend_kind"),
                  nullable=False),
        sa.Column("zone", sa.Enum("local", "cloud", name="backend_zone"),
                  nullable=False, server_default="local"),
        sa.Column("address", sa.String(300), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("healthy", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["capability_id"], ["capabilities.id"]),
        sa.UniqueConstraint("capability_id", "name", name="uq_backend_cap_name"),
    )


def downgrade() -> None:
    op.drop_table("capability_backends")
    sa.Enum(name="backend_kind").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="backend_zone").drop(op.get_bind(), checkfirst=True)
