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
