from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import subprocess
import tarfile

import pytest

from watch_me.backup import create_backup, restore_backup


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("DATABASE_URL", "WATCH_ME_MASTER_KEY", "WATCH_ME_MASTER_KEY_FILE",
                 "NETWATCH_MASTER_KEY", "NETWATCH_MASTER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


def _database(root: Path, value: str = "original", name: str = "watch.me.db") -> Path:
    path = root / "data" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE entries (payload TEXT)")
        connection.execute("INSERT INTO entries VALUES (?)", (value,))
        connection.commit()
    finally:
        connection.close()
    return path


def _rows(path: Path) -> list[str]:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return [row[0] for row in connection.execute("SELECT payload FROM entries")]
    finally:
        connection.close()


def _archive(tmp_path: Path, files: dict[str, bytes], metadata: dict | None = None,
             filename: str = "fixture.tar.gz") -> Path:
    archive_path = tmp_path / filename
    if metadata is None:
        metadata = {"format": "netwatch-light-backup", "format_version": 1,
                    "includes": ["/old/temporary/directory/data/netwatch.db"]}
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, content in {"backup-metadata.json": json.dumps(metadata).encode(), **files}.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.mode = 0o777
            archive.addfile(member, io.BytesIO(content))
    return archive_path


def _payloads(archive_path: Path) -> tuple[dict, dict[str, bytes]]:
    with tarfile.open(archive_path) as archive:
        metadata = json.load(archive.extractfile("backup-metadata.json"))
        files = {member.name: archive.extractfile(member).read()
                 for member in archive.getmembers()
                 if member.isfile() and member.name != "backup-metadata.json"}
    return metadata, files


@pytest.mark.parametrize("legacy", [False, True])
def test_active_wal_committed_rows_survive_restore_elsewhere(tmp_path, monkeypatch, legacy):
    root = tmp_path / "source #1"
    database = root / "data" / ("netwatch.db" if legacy else "watch.me.db")
    database.parent.mkdir(parents=True)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE entries (payload TEXT)")
        connection.execute("INSERT INTO entries VALUES ('committed in WAL')")
        connection.commit()
        connection.execute("INSERT INTO entries VALUES ('not committed')")
        wal = Path(str(database) + "-wal")
        assert wal.stat().st_size > 0
        main_before, wal_before = database.read_bytes(), wal.read_bytes()
        database.chmod(0o400)

        archive = create_backup(root)
        assert database.read_bytes() == main_before
        assert wal.read_bytes() == wal_before
        metadata, files = _payloads(archive)
        assert set(files) == {"data/watch.me.db"}
        assert metadata["includes"] == ["data/watch.me.db"]
        assert metadata["checksums"]["data/watch.me.db"] == hashlib.sha256(files["data/watch.me.db"]).hexdigest()
        restored_root = tmp_path / "restored"
        restored = restore_backup(restored_root, archive)
        restored_database = restored_root / "data" / "watch.me.db"
        assert restored == [restored_database]
        assert _rows(restored_database) == ["committed in WAL"]
        assert not Path(str(restored_database) + "-wal").exists()
        assert connection.execute("SELECT payload FROM entries").fetchall() == [
            ("committed in WAL",), ("not committed",),
        ]
    finally:
        connection.close()


def test_backup_source_connection_is_read_only(tmp_path, monkeypatch):
    root = tmp_path / "source"
    database = _database(root)
    original_connect = sqlite3.connect
    source_connections = []

    def connect(path, *args, **kwargs):
        if str(path).startswith(database.as_uri()):
            source_connections.append((path, kwargs))
        return original_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    create_backup(root)
    assert source_connections == [(database.as_uri() + "?mode=ro", {"uri": True})]


@pytest.mark.parametrize("legacy", [True, False])
def test_checksum_free_legacy_archive_restores_valid_sqlite_and_key(tmp_path, legacy):
    database = _database(tmp_path / "source")
    name = "netwatch" if legacy else "watch.me"
    archive = _archive(tmp_path, {
        f"data/{name}.db": database.read_bytes(),
        f"data/{name}_master.key": b"existing-secret\n",
        "config/metrics.yaml": b"metrics: []\n",
    }, {"format": "netwatch-light-backup" if legacy else "watch.me-backup", "format_version": 1,
        "includes": ["/old/temporary/directory/data/netwatch.db"]})
    root = tmp_path / "restored"
    restored = restore_backup(root, archive)
    assert _rows(root / "data" / "watch.me.db") == ["original"]
    assert (root / "data" / "watch.me_master.key").read_bytes() == b"existing-secret\n"
    assert len(restored) == 3
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in restored)
    assert not (root / "data" / "netwatch.db").exists()


def test_archive_restored_files_and_rollback_copies_are_private(tmp_path):
    root = tmp_path / "source"
    database = _database(root, "incoming")
    key = root / "data" / "watch.me_master.key"
    key.write_bytes(b"incoming secret")
    config = root / "config" / "metrics.yaml"
    config.parent.mkdir()
    config.write_bytes(b"metrics: []\n")
    for path in (database, key, config):
        path.chmod(0o666)
    target = tmp_path / "target"
    old_database = _database(target, "existing")
    old_key = target / "data" / "watch.me_master.key"
    old_key.write_bytes(b"existing secret")
    old_database.chmod(0o666)
    old_key.chmod(0o666)
    old_bytes = old_database.read_bytes()

    old_umask = os.umask(0)
    try:
        archive = create_backup(root)
        other_archive = create_backup(root)
        assert other_archive != archive
        assert archive.exists() and other_archive.exists()
        assert archive.stat().st_mode & 0o777 == 0o600
        assert archive.parent.stat().st_mode & 0o777 == 0o700
        with tarfile.open(archive) as contents:
            assert all(member.mode & 0o777 == (0o700 if member.isdir() else 0o600)
                       for member in contents.getmembers())
        restored = restore_backup(target, archive, force=True)
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in restored)
        database_copy = next(old_database.parent.glob("watch.me.db.pre-restore-*"))
        key_copy = next(old_key.parent.glob("watch.me_master.key.pre-restore-*"))
        assert database_copy.read_bytes() == old_bytes
        assert key_copy.read_bytes() == b"existing secret"
        assert database_copy.stat().st_mode & 0o777 == 0o600
        assert key_copy.stat().st_mode & 0o777 == 0o600
        assert _rows(old_database) == ["incoming"]
        restore_backup(target, archive, force=True)
        assert len(list(old_database.parent.glob("watch.me.db.pre-restore-*"))) == 2
    finally:
        os.umask(old_umask)
    assert all(path.stat().st_mode & 0o777 == 0o666 for path in (database, key, config))


@pytest.mark.parametrize("corruption", ["not-sqlite", "truncated", "empty"])
def test_restore_rejects_corrupt_database_without_changing_destination(tmp_path, corruption):
    database = _database(tmp_path / "source")
    payload = {"not-sqlite": b"not a database", "truncated": database.read_bytes()[:100], "empty": b""}[corruption]
    archive = _archive(tmp_path, {"data/netwatch.db": payload, "data/netwatch_master.key": b"incoming"})
    root = tmp_path / "target"
    existing = _database(root, "must survive")
    original_bytes = existing.read_bytes()
    with pytest.raises(ValueError, match="SQLite"):
        restore_backup(root, archive, force=True)
    assert existing.read_bytes() == original_bytes
    assert not list(existing.parent.glob("*.pre-restore-*"))
    assert not (existing.parent / "watch.me_master.key").exists()


def test_backup_rejects_corrupt_source_and_publishes_no_archive(tmp_path):
    root = tmp_path / "source"
    database = _database(root)
    database.write_bytes(database.read_bytes()[:100])
    with pytest.raises(ValueError, match="SQLite"):
        create_backup(root)
    assert not list(root.rglob("*.tar.gz"))


def test_backup_rejects_empty_source_database(tmp_path):
    root = tmp_path / "source"
    database = root / "data" / "watch.me.db"
    database.parent.mkdir(parents=True)
    database.touch()
    with pytest.raises(ValueError, match="SQLite"):
        create_backup(root)
    assert database.read_bytes() == b""
    assert not list(root.rglob("*.tar.gz"))


def test_backup_timeout_cleans_up_without_publishing_archive(tmp_path, monkeypatch):
    from watch_me import backup

    root = tmp_path / "source"
    database = _database(root)
    before = database.read_bytes()
    times = iter((0, 31))
    monkeypatch.setattr(backup.time, "monotonic", lambda: next(times))
    with pytest.raises(TimeoutError, match="SQLite backup timed out"):
        create_backup(root)
    assert database.read_bytes() == before
    assert not list(root.rglob("*.tar.gz"))


def test_backup_requires_existing_database(tmp_path):
    root = tmp_path / "missing"
    with pytest.raises(FileNotFoundError, match="database does not exist"):
        create_backup(root)
    assert not (root / "data" / "watch.me.db").exists()
    assert not list(root.rglob("*.tar.gz"))


def test_restore_rejects_corrupt_archive_before_writing(tmp_path):
    archive = tmp_path / "corrupt.tar.gz"
    archive.write_bytes(b"not gzip or tar")
    root = tmp_path / "target"
    with pytest.raises(ValueError, match="Corrupt backup archive"):
        restore_backup(root, archive)
    assert not root.exists()


@pytest.mark.parametrize("corruption", ["missing-trailer", "bad-crc", "truncated-content"])
def test_restore_validates_complete_compressed_stream(tmp_path, corruption):
    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    contents = bytearray(archive.read_bytes())
    if corruption == "missing-trailer":
        contents = contents[:-8]
    elif corruption == "bad-crc":
        contents[-8] ^= 1
    else:
        contents = contents[:len(contents) // 2]
    archive.write_bytes(contents)
    root = tmp_path / "target"
    with pytest.raises(ValueError, match="Corrupt backup archive"):
        restore_backup(root, archive, force=True)
    assert not root.exists()


@pytest.mark.parametrize("change", ["content", "missing", "manifest", "version", "includes", "database"])
def test_restore_verifies_versioned_manifest_and_database_before_writing(tmp_path, change):
    source = tmp_path / "source"
    _database(source)
    (source / "data" / "watch.me_master.key").write_bytes(b"secret")
    metadata, files = _payloads(create_backup(source))
    if change == "content":
        files["data/watch.me_master.key"] = b"tampered"
    elif change == "missing":
        files.pop("data/watch.me_master.key")
    elif change == "manifest":
        metadata.pop("checksums")
    elif change == "version":
        metadata["format_version"] = 999
    elif change == "includes":
        metadata["includes"] = ["data/watch.me.db"]
    else:
        files["data/watch.me.db"] = files["data/watch.me.db"][:100]
        metadata["checksums"]["data/watch.me.db"] = hashlib.sha256(files["data/watch.me.db"]).hexdigest()
    archive = _archive(tmp_path, files, metadata)
    root = tmp_path / "target"
    with pytest.raises(ValueError):
        restore_backup(root, archive, force=True)
    assert not root.exists()


@pytest.mark.parametrize("member_type", ["duplicate", "symlink", "hardlink", "traversal", "absolute", "wal"])
def test_restore_rejects_unsafe_archive_members(tmp_path, member_type):
    database = _database(tmp_path / "source")
    archive = _archive(tmp_path, {"data/watch.me.db": database.read_bytes()})
    metadata, files = _payloads(archive)
    with tarfile.open(archive, "w:gz") as contents:
        for name, content in {"backup-metadata.json": json.dumps(metadata).encode(), **files}.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            contents.addfile(member, io.BytesIO(content))
        name = {"duplicate": "./data/watch.me.db", "traversal": "../outside",
                "absolute": str(tmp_path / "outside"), "wal": "data/watch.me.db-wal"}.get(member_type, "data/watch.me_master.key")
        member = tarfile.TarInfo(name)
        if member_type in {"symlink", "hardlink"}:
            member.type = tarfile.SYMTYPE if member_type == "symlink" else tarfile.LNKTYPE
            member.linkname = "data/watch.me.db"
        contents.addfile(member)
    root = tmp_path / "target"
    with pytest.raises(ValueError):
        restore_backup(root, archive, force=True)
    assert not root.exists()
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("name", ["watch.me.db", "netwatch.db"])
@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_restore_refuses_sqlite_sidecars_even_with_force(tmp_path, name, suffix):
    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    root = tmp_path / "target"
    database = _database(root, "must survive", name)
    sidecar = database.with_name(name + suffix)
    sidecar.write_bytes(b"must not be deleted")
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    with pytest.raises(ValueError, match="Unsafe live restore.*SQLite sidecar"):
        restore_backup(root, archive, force=True)
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before


def test_restore_refuses_real_active_wal_database_without_data_destruction(tmp_path):
    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    root = tmp_path / "target"
    database = _database(root, "must survive")
    connection = sqlite3.connect(database)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO entries VALUES ('live committed row')")
        connection.commit()
        with pytest.raises(ValueError, match="Unsafe live restore"):
            restore_backup(root, archive, force=True)
        assert connection.execute("SELECT payload FROM entries").fetchall() == [
            ("must survive",), ("live committed row",),
        ]
        assert not list(database.parent.glob("*.pre-restore-*"))
    finally:
        connection.close()


@pytest.mark.parametrize("lock_name", ["watch.me.poller.lock", "netwatch.poller.lock"])
def test_restore_refuses_held_poller_lock(tmp_path, lock_name):
    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    root = tmp_path / "target"
    database = _database(root, "must survive")
    before = database.read_bytes()
    with (database.parent / lock_name).open("w+") as handle:
        handle.write(str(os.getpid()))
        handle.flush()
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="Unsafe live restore.*poller lock"):
            restore_backup(root, archive, force=True)
    assert database.read_bytes() == before
    assert not list(database.parent.glob("*.pre-restore-*"))


def test_restore_holds_poller_locks_while_replacing_files(tmp_path, monkeypatch):
    from watch_me import backup

    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    root = tmp_path / "target"
    original_copy = backup._atomic_copy
    checked = []

    def copy(source_path, target):
        for name in ("watch.me.poller.lock", "netwatch.poller.lock"):
            with (root / "data" / name).open("r+") as handle:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            checked.append(name)
        original_copy(source_path, target)

    monkeypatch.setattr(backup, "_atomic_copy", copy)
    restore_backup(root, archive)
    assert checked == ["watch.me.poller.lock", "netwatch.poller.lock"]
    for name in checked:
        with (root / "data" / name).open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("change", ["database", "key", "wal", "symlink"])
def test_restore_rechecks_destinations_after_acquiring_locks(tmp_path, monkeypatch, change):
    from watch_me import backup

    source = tmp_path / "source"
    _database(source)
    (source / "data" / "watch.me_master.key").write_bytes(b"incoming secret")
    archive = create_backup(source)
    root = tmp_path / "target"
    original_lock = backup._restore_lock
    name = {"database": "watch.me.db", "key": "watch.me_master.key",
            "wal": "watch.me.db-wal", "symlink": "watch.me.db"}[change]
    new_path = root / "data" / name
    outside = tmp_path / "outside"
    outside.write_bytes(b"must survive")

    @contextmanager
    def lock(directory):
        with original_lock(directory):
            if change == "symlink":
                new_path.symlink_to(outside)
            else:
                new_path.write_bytes(b"new concurrent data")
            yield

    monkeypatch.setattr(backup, "_restore_lock", lock)
    with pytest.raises((ValueError, FileExistsError)):
        restore_backup(root, archive)
    assert new_path.read_bytes() == (b"must survive" if change == "symlink" else b"new concurrent data")
    assert outside.read_bytes() == b"must survive"
    assert not list((root / "data").glob("*.pre-restore-*"))
    if change == "key":
        assert not (root / "data" / "watch.me.db").exists()


@pytest.mark.parametrize("name", ["watch.me.db", "watch.me.poller.lock"])
def test_restore_rejects_non_regular_destination_files(tmp_path, name):
    source = tmp_path / "source"
    _database(source)
    archive = create_backup(source)
    root = tmp_path / "target"
    (root / "data").mkdir(parents=True)
    fifo = root / "data" / name
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="non-regular"):
        restore_backup(root, archive, force=True)
    assert fifo.exists()
    assert not list(fifo.parent.glob("*.pre-restore-*"))


@pytest.mark.parametrize("destination", ["data", "database", "key", "config", "lock"])
def test_restore_rejects_symlink_destinations(tmp_path, destination):
    source = tmp_path / "source"
    _database(source)
    (source / "data" / "watch.me_master.key").write_bytes(b"secret")
    (source / "config").mkdir()
    (source / "config" / "metrics.yaml").write_bytes(b"metrics: []\n")
    archive = create_backup(source)
    root = tmp_path / "target"
    (root / "data").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"do not overwrite")
    path = {"data": root / "data", "database": root / "data" / "watch.me.db",
            "key": root / "data" / "netwatch_master.key", "config": root / "config",
            "lock": root / "data" / "watch.me.poller.lock"}[destination]
    if path.is_dir():
        path.rmdir()
    path.symlink_to(outside if destination in {"data", "config"} else sentinel)
    with pytest.raises(ValueError, match="symlink"):
        restore_backup(root, archive, force=True)
    assert sentinel.read_bytes() == b"do not overwrite"
    assert not list(root.rglob("*.pre-restore-*"))


@pytest.mark.parametrize("script_name", ["backup_watch.me.sh", "restore_watch.me.sh"])
def test_scripts_require_existing_runtime_without_installing(tmp_path, script_name):
    root = Path(__file__).resolve().parent.parent
    script = tmp_path / "scripts" / script_name
    script.parent.mkdir()
    script.write_bytes((root / "scripts" / script_name).read_bytes())
    assert "pip install" not in script.read_text()
    assert "-m venv" not in script.read_text()
    result = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True)
    assert result.returncode == 1
    assert "requires an existing .venv runtime" in result.stderr
    assert not (tmp_path / ".venv").exists()
    runtime = tmp_path / ".venv" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("#!/bin/sh\nexit 1\n")
    runtime.chmod(0o700)
    result = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True)
    assert result.returncode == 1
    assert "dependencies are unavailable" in result.stderr
    assert "no packages were installed" in result.stderr
