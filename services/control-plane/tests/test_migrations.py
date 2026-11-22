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
