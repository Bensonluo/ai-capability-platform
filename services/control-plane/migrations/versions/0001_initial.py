"""Initial schema (§4): tenants, workspaces, api_keys, capabilities (+versions),
subscriptions, usage_events (PG: RANGE-partitioned by ts), usage_daily_rollups, audit_log.

PG partitioning note: a partitioned table cannot carry UNIQUE(event_id) alone —
the partition key (ts) must be part of any unique constraint. Event-level
idempotent dedupe therefore stays app-side (usage/ingest.py select-before-insert)
with a plain index on event_id for the lookup; sqlite (tests) keeps the strict
unique constraint because it is not partitioned.

Revision ID: 0001
Revises:
Create Date: 2026-11-20

"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

# sqlite maps BIGINT PK to plain INTEGER so tests keep rowid autoincrement;
# PostgreSQL keeps BIGINT + IDENTITY (§4 usage tables).
BigIntPK = sa.BigInteger().with_variant(sa.Integer, "sqlite")

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = [
    "usage_events",
    "subscriptions",
    "capability_versions",
    "api_keys",
    "capabilities",
    "audit_log",
    "usage_daily_rollups",
    "workspaces",
    "tenants",
]

_PG_ENUMS = [
    "tenant_kind",
    "tenant_status",
    "capability_category",
    "capability_status",
    "api_key_status",
    "version_status",
    "sla_tier",
    "subscription_status",
]


def _ts_column() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def _month_start(d: datetime) -> datetime:
    return datetime(d.year, d.month, 1, tzinfo=UTC)


def _next_month(d: datetime) -> datetime:
    return _month_start(d.replace(year=d.year + 1, month=1) if d.month == 12 else d.replace(month=d.month + 1))


def _create_usage_events_pg() -> None:
    """usage_events as a RANGE(ts)-partitioned table on PostgreSQL (§4).

    Partitions for the current and next month are created inline so a fresh
    install is immediately writable; later months are added by ops (§7).
    """
    op.execute(
        """
        CREATE TABLE usage_events (
            id BIGINT GENERATED ALWAYS AS IDENTITY,
            event_id VARCHAR(64) NOT NULL,
            ts TIMESTAMPTZ NOT NULL,
            tenant_id INTEGER NOT NULL REFERENCES tenants(id),
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            key_id INTEGER REFERENCES api_keys(id),
            capability_id INTEGER NOT NULL REFERENCES capabilities(id),
            capability_version VARCHAR(50) NOT NULL DEFAULT '',
            dimension VARCHAR(50) NOT NULL,
            quantity NUMERIC(18, 4) NOT NULL,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            status_code INTEGER NOT NULL DEFAULT 200,
            trace_id VARCHAR(64) NOT NULL DEFAULT '',
            -- PG: a partitioned PK must include the partition key; id stays a
            -- per-table identity (globally unique in practice), (id, ts) is the
            -- addressable row key. event_id dedupe stays app-side (§3.3).
            PRIMARY KEY (id, ts)
        ) PARTITION BY RANGE (ts)
        """
    )
    op.execute("CREATE INDEX ix_usage_events_ts ON usage_events (ts)")
    op.execute("CREATE INDEX ix_usage_events_event_id ON usage_events (event_id)")

    now = datetime.now(UTC)
    cursor = _month_start(now)
    for _ in range(2):
        end = _next_month(cursor)
        name = f"usage_events_y{cursor.year}_m{cursor.month:02d}"
        op.execute(
            f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF usage_events "
            f"FOR VALUES FROM ('{cursor.date().isoformat()}') TO ('{end.date().isoformat()}')"
        )
        cursor = end


def _create_usage_events_default() -> None:
    """Non-partitioned usage_events (sqlite tests): strict UNIQUE(event_id) holds."""
    op.create_table(
        "usage_events",
        sa.Column("id", BigIntPK, sa.Identity(), primary_key=True),
        sa.Column("event_id", sa.String(64), nullable=False, unique=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("workspace_id", sa.Integer, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("key_id", sa.Integer, sa.ForeignKey("api_keys.id"), nullable=True),
        sa.Column("capability_id", sa.Integer, sa.ForeignKey("capabilities.id"), nullable=False),
        sa.Column("capability_version", sa.String(50), nullable=False, server_default=""),
        sa.Column("dimension", sa.String(50), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("latency_ms", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status_code", sa.Integer, nullable=False, server_default="200"),
        sa.Column("trace_id", sa.String(64), nullable=False, server_default=""),
    )


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "tenants",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(200), nullable=False, unique=True),
        sa.Column("kind", sa.Enum("internal", "customer", name="tenant_kind"), nullable=False),
        sa.Column("contact", sa.String(500), nullable=False, server_default=""),
        sa.Column("status", sa.Enum("active", "disabled", name="tenant_status"), nullable=False),
        _ts_column(),
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        _ts_column(),
    )
    op.create_table(
        "capabilities",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("slug", sa.String(100), nullable=False, unique=True),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column(
            "category",
            sa.Enum("cv", "ocr", "asr", "llm", "rag", "data", name="capability_category"),
            nullable=False,
        ),
        sa.Column("owner_team", sa.String(200), nullable=False, server_default=""),
        sa.Column("owner_contact", sa.String(200), nullable=False, server_default=""),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column(
            "status",
            sa.Enum("dev", "canary", "ga", "deprecated", name="capability_status"),
            nullable=False,
        ),
        sa.Column("upstream_service", sa.String(100), nullable=False, server_default=""),
        sa.Column("upstream_port", sa.Integer, nullable=False, server_default="3000"),
        _ts_column(),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.Integer, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("key_prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("key_encrypted", sa.LargeBinary, nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("scopes", sa.JSON, nullable=False),
        sa.Column(
            "status",
            sa.Enum("active", "revoked", "suspended", name="api_key_status"),
            nullable=False,
        ),
        sa.Column("created_by", sa.String(200), nullable=False, server_default=""),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        _ts_column(),
    )
    op.create_table(
        "capability_versions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("capability_id", sa.Integer, sa.ForeignKey("capabilities.id"), nullable=False),
        sa.Column("version", sa.String(50), nullable=False),
        sa.Column("image", sa.String(500), nullable=False, server_default=""),
        sa.Column("git_sha", sa.String(40), nullable=False, server_default=""),
        sa.Column("eval_baseline", sa.JSON, nullable=True),
        sa.Column("contract", sa.JSON, nullable=True),
        sa.Column(
            "status",
            sa.Enum("dev", "staging", "canary", "ga", "deprecated", name="version_status"),
            nullable=False,
        ),
        _ts_column(),
        sa.UniqueConstraint("capability_id", "version", name="uq_cap_version"),
    )
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.Integer, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("capability_id", sa.Integer, sa.ForeignKey("capabilities.id"), nullable=False),
        sa.Column("sla_tier", sa.Enum("standard", "platinum", name="sla_tier"), nullable=False),
        sa.Column("quota_rpm", sa.Integer, nullable=False, server_default="60"),
        sa.Column("quota_concurrency", sa.Integer, nullable=False, server_default="8"),
        sa.Column("quota_daily", sa.JSON, nullable=False),
        sa.Column("budget_monthly", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("effective_from", sa.Date, nullable=True),
        sa.Column("effective_to", sa.Date, nullable=True),
        sa.Column(
            "status",
            sa.Enum("active", "expired", "suspended", name="subscription_status"),
            nullable=False,
        ),
        _ts_column(),
        sa.UniqueConstraint("workspace_id", "capability_id", name="uq_ws_capability"),
    )

    if bind.dialect.name == "postgresql":
        _create_usage_events_pg()
    else:
        _create_usage_events_default()

    op.create_table(
        "usage_daily_rollups",
        sa.Column("id", BigIntPK, sa.Identity(), primary_key=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("capability_id", sa.Integer, sa.ForeignKey("capabilities.id"), nullable=False),
        sa.Column("dimension", sa.String(50), nullable=False),
        sa.Column("total_quantity", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("call_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("p99_ms", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cost_estimate", sa.Numeric(12, 4), nullable=False, server_default="0"),
        sa.Column("extra", sa.JSON, nullable=False),
        sa.UniqueConstraint(
            "day", "tenant_id", "capability_id", "dimension", name="uq_rollup_day_tenant_cap_dim"
        ),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column("action", sa.String(100), nullable=False, index=True),
        sa.Column("target_type", sa.String(50), nullable=False),
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("detail", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    # CASCADE is PostgreSQL-only; sqlite has no FK enforcement mid-drop here.
    suffix = " CASCADE" if bind.dialect.name == "postgresql" else ""
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}{suffix}")
    if bind.dialect.name == "postgresql":
        for enum_name in _PG_ENUMS:
            op.execute(f"DROP TYPE IF EXISTS {enum_name} CASCADE")
