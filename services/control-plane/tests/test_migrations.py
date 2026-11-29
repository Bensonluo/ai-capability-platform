"""Alembic migration test — upgrade head on sqlite creates the full §4 schema,
downgrade to base drops it cleanly."""

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config

SERVICE_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "tenants",
    "workspaces",
    "api_keys",
    "capabilities",
    "capability_versions",
    "subscriptions",
    "usage_events",
    "usage_daily_rollups",
    "audit_log",
    "capability_backends",
    "async_jobs",
    "eval_runs",
}


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(SERVICE_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVICE_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")
    return cfg


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows}


def test_upgrade_and_downgrade_roundtrip(tmp_path, monkeypatch):
    db = tmp_path / "mig.db"
    # env.py pulls the URL from Settings; pin it so the test is hermetic.
    monkeypatch.setenv("CAP_DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    cfg = _alembic_config(db)

    command.upgrade(cfg, "head")
    tables = _table_names(db)
    assert "alembic_version" in tables
    assert EXPECTED_TABLES <= tables

    command.downgrade(cfg, "base")
    remaining = _table_names(db)
    assert not (EXPECTED_TABLES & remaining), f"leftover tables: {remaining & EXPECTED_TABLES}"


def test_migration_column_parity_with_orm(tmp_path, monkeypatch):
    """Alembic schema must match the ORM metadata column-for-column.

    This is how migration drift escapes: app tests use create_all, so a
    column in a migration that no model declares (or vice versa) is invisible
    until a real migrated database rejects the INSERT.
    """
    from app.models import AsyncJob, CapabilityBackend

    db = tmp_path / "parity.db"
    monkeypatch.setenv("CAP_DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    cfg = _alembic_config(db)
    command.upgrade(cfg, "head")

    with sqlite3.connect(db) as conn:
        for model in (AsyncJob, CapabilityBackend):
            table = model.__tablename__
            migrated_cols = {
                row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            orm_cols = {c.name for c in model.__table__.columns}
            assert migrated_cols == orm_cols, (
                f"{table}: migration-only={migrated_cols - orm_cols}, "
                f"orm-only={orm_cols - migrated_cols}"
            )
            # explicit indexes too: a constraint that lives only in the migration
            # is invisible to create_all-based tests (and vice versa)
            migrated_idx = {
                row[1]
                for row in conn.execute(f"PRAGMA index_list({table})").fetchall()
                if row[3] == "c"  # origin 'c' = CREATE INDEX
            }
            orm_idx = {i.name for i in model.__table__.indexes}
            assert migrated_idx == orm_idx, (
                f"{table}: migration-only={migrated_idx - orm_idx}, "
                f"orm-only={orm_idx - migrated_idx}"
            )


def test_upgrade_backfills_primary_backend_for_existing_capabilities(tmp_path, monkeypatch):
    """Capabilities registered before the backend registry must become
    task-capable on upgrade; capabilities that already have a backend row
    are left untouched."""
    from datetime import UTC, datetime

    import sqlalchemy as sa

    from app.models import Capability

    db = tmp_path / "backfill.db"
    monkeypatch.setenv("CAP_DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    cfg = _alembic_config(db)
    command.upgrade(cfg, "0008")  # schema before the backfill

    engine = sa.create_engine(f"sqlite:///{db}")
    with engine.begin() as conn:
        legacy_id = conn.execute(
            Capability.__table__.insert().values(
                slug="legacy", display_name="Legacy", category="cv",
                upstream_service="legacy-svc", upstream_port=3000,
            )
        ).inserted_primary_key[0]
        kept_id = conn.execute(
            Capability.__table__.insert().values(
                slug="kept", display_name="Kept", category="cv",
                upstream_service="kept-svc", upstream_port=3001,
            )
        ).inserted_primary_key[0]
        conn.execute(
            sa.text(
                "INSERT INTO capability_backends (capability_id, name, kind, zone, address, "
                "port, max_concurrency, weight, enabled, healthy, created_at) VALUES "
                "(:cap, 'primary', 'k8s_service', 'local', 'custom-svc', 9000, 2, 100, 1, 1, :now)"
            ),
            {"cap": kept_id, "now": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")},
        )

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT capability_id, name, kind, address, port, max_concurrency, call_path "
                "FROM capability_backends ORDER BY capability_id"
            )
        ).all()
    engine.dispose()

    assert (legacy_id, "primary", "k8s_service", "legacy-svc", 3000, 1, "/predict") in rows
    assert (kept_id, "primary", "k8s_service", "custom-svc", 9000, 2, "/predict") in rows
    assert len(rows) == 2
