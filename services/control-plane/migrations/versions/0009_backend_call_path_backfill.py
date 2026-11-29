"""Backend call path + backfill for capabilities registered before 0007.

- capability_backends.call_path: request path of the inference endpoint
  ("/predict" by default). Without it the worker posted to the Service root.
- Backfill: every capability without a backend row gets its primary
  k8s_service backend from (upstream_service, upstream_port), so tasks can
  be submitted for capabilities registered before the backend registry
  existed. Row-by-row parameterized inserts: enum columns accept a bind
  parameter on PostgreSQL, whereas a string literal in INSERT ... SELECT
  does not.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "capability_backends",
        sa.Column("call_path", sa.String(200), nullable=False, server_default="/predict"),
    )

    bind = op.get_bind()
    missing = bind.execute(
        sa.text(
            "SELECT c.id, c.upstream_service, c.upstream_port FROM capabilities c "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM capability_backends b WHERE b.capability_id = c.id)"
        )
    ).fetchall()
    if not missing:
        return
    backends = sa.table(
        "capability_backends",
        sa.column("capability_id"),
        sa.column("name"),
        sa.column("kind"),
        sa.column("zone"),
        sa.column("address"),
        sa.column("port"),
        sa.column("call_path"),
        sa.column("max_concurrency"),
        sa.column("weight"),
        sa.column("enabled"),
        sa.column("healthy"),
        sa.column("created_at"),
    )
    now = sa.func.now()  # timestamptz now() on PostgreSQL, UTC CURRENT_TIMESTAMP on SQLite
    for cap_id, upstream_service, upstream_port in missing:
        op.execute(
            backends.insert().values(
                capability_id=cap_id,
                name="primary",
                kind="k8s_service",
                zone="local",
                address=upstream_service,
                port=upstream_port,
                call_path="/predict",
                max_concurrency=1,
                weight=100,
                enabled=True,
                healthy=True,
                created_at=now,
            )
        )


def downgrade() -> None:
    op.drop_column("capability_backends", "call_path")
