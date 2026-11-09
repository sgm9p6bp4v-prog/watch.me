from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import sqlalchemy as sa

from watch_me import storage

ROOT = Path(__file__).resolve().parents[1]


def test_historical_migration_does_not_import_future_runtime_schema(monkeypatch):
    path = ROOT / "migrations/versions/0001_initial_schema.py"
    spec = importlib.util.spec_from_file_location("initial_schema_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    future = sa.Table("test_future_table", storage.metadata, sa.Column("id", sa.Integer, primary_key=True))
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            monkeypatch.setattr(module.op, "get_bind", lambda: connection)
            module.upgrade()
            tables = sa.inspect(connection).get_table_names()
            assert "test_future_table" not in tables
            assert "interface_sample_details" not in tables
            assert "devices" in tables
    finally:
        storage.metadata.remove(future)
        engine.dispose()


def test_full_migration_chain_and_provenance_downgrade(tmp_path):
    path = tmp_path / "migration.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}"}
    command = [sys.executable, "-m", "alembic", "-c", str(ROOT / "alembic.ini")]
    subprocess.run([*command, "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("select version_num from alembic_version").fetchone()[0] == "0006_network_tests"
        assert conn.execute("select count(*) from network_test_runs").fetchone()[0] == 0
        conn.execute("insert into interface_samples(device_id, interface_id, ts) values ('s', 'i', 1)")
    subprocess.run([*command, "downgrade", "0004_encrypt_seed_credentials"], cwd=ROOT, env=env, check=True, capture_output=True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("select count(*) from interface_samples").fetchone()[0] == 1
        assert conn.execute("select count(*) from sqlite_master where name='interface_sample_details'").fetchone()[0] == 0
    subprocess.run([*command, "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)


def test_launch_and_backup_scripts_never_install_or_download():
    for name in ("run_watch.me.sh", "run_watch.me_poller.sh", "backup_watch.me.sh", "restore_watch.me.sh"):
        source = (ROOT / "scripts" / name).read_text()
        assert "pip install" not in source
        assert "-m venv" not in source
        assert "127.0.0.1" in source if name == "run_watch.me.sh" else True
        if name == "run_watch.me.sh":
            assert "--timeout-graceful-shutdown 15" in source
