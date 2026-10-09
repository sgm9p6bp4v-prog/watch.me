from __future__ import annotations

from contextlib import closing
import sqlite3

from watch_me.backup import create_backup, restore_backup
from watch_me.state import WatchMeState
from watch_me.storage import default_database_url


def test_backup_and_restore_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "backup-test-key")
    root = tmp_path / "app"
    root.mkdir()
    (root / "config").mkdir()
    (root / "config" / "metric_catalog.yaml").write_text("version: 1\nmetrics: []\n", encoding="utf-8")

    db_url = default_database_url(root)
    state = WatchMeState(root / "data" / "watch.me_state.json", db_url)
    assert state.store is not None
    try:
        state.events = [{"id": "event-1", "time": "12:00:00", "text": "backup fixture"}]
        state.persist()
        archive = create_backup(root, root / "backups")
        assert archive.exists()
    finally:
        state.store.engine.dispose()

    db_path = root / "data" / "watch.me.db"
    assert not db_path.with_name(db_path.name + "-wal").exists()
    assert not db_path.with_name(db_path.name + "-shm").exists()
    db_path.unlink()
    restored = restore_backup(root, archive, force=True)

    assert db_path in restored
    with closing(sqlite3.connect(db_path)) as conn:
        payload = conn.execute("select payload from app_state where key = 'snapshot'").fetchone()[0]
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert "backup fixture" in payload


def test_restore_rejects_overwrite_without_force(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "backup-test-key")
    root = tmp_path / "app"
    root.mkdir()
    state = WatchMeState(root / "data" / "watch.me_state.json", default_database_url(root))
    assert state.store is not None
    try:
        state.persist()
        archive = create_backup(root, root / "backups")
    finally:
        state.store.engine.dispose()

    try:
        restore_backup(root, archive, force=False)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Restore should require --force when local data exists")
