from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tarfile

import pytest

from watch_me.backup import create_backup, restore_backup
from watch_me.security import (
    CredentialCipher,
    CredentialEncryptionError,
    default_master_key_path,
)


KEY_VARIABLES = (
    "WATCH_ME_MASTER_KEY",
    "WATCH_ME_MASTER_KEY_FILE",
    "NETWATCH_MASTER_KEY",
    "NETWATCH_MASTER_KEY_FILE",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (*KEY_VARIABLES, "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("variable", KEY_VARIABLES)
def test_new_and_legacy_key_settings_decrypt_existing_credentials(tmp_path, monkeypatch, variable):
    database_url = f"sqlite:///{tmp_path / 'watch.me.db'}"
    key_file = tmp_path / "configured.key"
    key_file.write_text("existing-secret\n", encoding="utf-8")
    monkeypatch.setenv("NETWATCH_MASTER_KEY", "existing-secret")
    encrypted = CredentialCipher(database_url).encrypt_record({"community": "private"})
    monkeypatch.delenv("NETWATCH_MASTER_KEY")
    monkeypatch.setenv(variable, str(key_file) if variable.endswith("_FILE") else "existing-secret")

    cipher = CredentialCipher(database_url)
    assert cipher.decrypt_record(encrypted) == {"community": "private"}
    assert cipher.info.key_source == (
        f"file:{key_file}" if variable.endswith("_FILE") else f"env:{variable}"
    )
    assert not (tmp_path / "watch.me_master.key").exists()


@pytest.mark.parametrize(
    "preferred,other",
    [(KEY_VARIABLES[i], KEY_VARIABLES[j]) for i in range(4) for j in range(i + 1, 4)],
)
def test_new_settings_take_priority_over_legacy_settings(tmp_path, monkeypatch, preferred, other):
    database_url = f"sqlite:///{tmp_path / 'watch.me.db'}"
    key_file = tmp_path / "preferred.key"
    key_file.write_text("preferred-secret", encoding="utf-8")
    monkeypatch.setenv(preferred, str(key_file) if preferred.endswith("_FILE") else "preferred-secret")
    expected = CredentialCipher(database_url)
    other_file = tmp_path / "other.key"
    other_file.write_text("other-secret", encoding="utf-8")
    monkeypatch.setenv(other, str(other_file) if other.endswith("_FILE") else "other-secret")

    cipher = CredentialCipher(database_url)
    assert cipher.info == expected.info
    assert cipher.decrypt_record(expected.encrypt_record({"community": "private"})) == {"community": "private"}


def test_empty_new_settings_fall_back_to_legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "  ")
    monkeypatch.setenv("WATCH_ME_MASTER_KEY_FILE", "  ")
    monkeypatch.setenv("NETWATCH_MASTER_KEY", "legacy-secret")
    assert CredentialCipher(f"sqlite:///{tmp_path / 'watch.me.db'}").info.key_source == "env:NETWATCH_MASTER_KEY"


@pytest.mark.parametrize("variable", ["WATCH_ME_MASTER_KEY_FILE", "NETWATCH_MASTER_KEY_FILE"])
def test_explicit_missing_key_file_fails_without_generating_key(tmp_path, monkeypatch, variable):
    monkeypatch.setenv(variable, str(tmp_path / "missing.key"))
    if variable == "WATCH_ME_MASTER_KEY_FILE":
        monkeypatch.setenv("NETWATCH_MASTER_KEY", "legacy-secret")
    with pytest.raises(CredentialEncryptionError, match=variable):
        CredentialCipher(f"sqlite:///{tmp_path / 'watch.me.db'}")
    assert not (tmp_path / "watch.me_master.key").exists()


@pytest.mark.parametrize("sqlite", [True, False])
def test_default_key_path_prefers_canonical_then_legacy(tmp_path, monkeypatch, sqlite):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path if sqlite else Path("data")
    directory.mkdir(exist_ok=True)
    database_url = f"sqlite:///{tmp_path / 'watch.me.db'}" if sqlite else "postgresql://localhost/test"
    canonical = directory / "watch.me_master.key"
    legacy = directory / "netwatch_master.key"
    assert default_master_key_path(database_url) == canonical
    legacy.write_text("legacy-secret", encoding="utf-8")
    assert default_master_key_path(database_url) == legacy
    canonical.write_text("canonical-secret", encoding="utf-8")
    assert default_master_key_path(database_url) == canonical


def test_new_data_generates_only_canonical_key(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'data' / 'watch.me.db'}"
    cipher = CredentialCipher(database_url)
    canonical = tmp_path / "data" / "watch.me_master.key"
    assert cipher.info.key_source == f"generated-file:{canonical}"
    assert canonical.stat().st_mode & 0o777 == 0o600
    assert not canonical.with_name("netwatch_master.key").exists()
    assert CredentialCipher(database_url).info.key_id == cipher.info.key_id


def test_existing_legacy_key_decrypts_after_database_rename(tmp_path):
    legacy_key = tmp_path / "netwatch_master.key"
    legacy_key.write_text("legacy-secret\n", encoding="utf-8")
    encrypted = CredentialCipher(f"sqlite:///{tmp_path / 'netwatch.db'}").encrypt_record({"community": "private"})
    cipher = CredentialCipher(f"sqlite:///{tmp_path / 'watch.me.db'}")
    assert cipher.decrypt_record(encrypted) == {"community": "private"}
    assert cipher.info.key_source == f"file:{legacy_key}"
    assert not (tmp_path / "watch.me_master.key").exists()


def _sqlite_database(path: Path, payload: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE backup_fixture (payload TEXT NOT NULL)")
        connection.execute("INSERT INTO backup_fixture VALUES (?)", (payload,))
        connection.commit()
    return path.read_bytes()


def _sqlite_payload(path: Path) -> str:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return connection.execute("SELECT payload FROM backup_fixture").fetchone()[0]


def _archive(tmp_path, files, backup_format="netwatch-light-backup"):
    archive_path = tmp_path / "fixture.tar.gz"
    metadata = json.dumps({"format": backup_format, "format_version": 1}).encode()
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, content in {"backup-metadata.json": metadata, **files}.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return archive_path


@pytest.mark.parametrize("legacy", [True, False])
def test_backup_uses_canonical_archive_names_and_roundtrips_key(tmp_path, monkeypatch, legacy):
    root = tmp_path / "source"
    data = root / "data"
    data.mkdir(parents=True)
    database = data / ("netwatch.db" if legacy else "watch.me.db")
    key = data / ("netwatch_master.key" if legacy else "watch.me_master.key")
    _sqlite_database(database, "database fixture")
    key.write_text("existing-secret", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    archive = create_backup(root)
    assert archive.name.startswith("watch.me-backup-")
    with tarfile.open(archive) as contents:
        metadata = json.load(contents.extractfile("backup-metadata.json"))
        assert metadata["format"] == "watch.me-backup"
        assert "data/watch.me.db" in contents.getnames()
        assert "data/watch.me_master.key" in contents.getnames()
        assert "data/netwatch_master.key" not in contents.getnames()

    restored_root = tmp_path / "restored"
    restored = restore_backup(restored_root, archive)
    assert set(restored) == {
        restored_root / "data" / "watch.me.db",
        restored_root / "data" / "watch.me_master.key",
    }
    assert _sqlite_payload(restored_root / "data" / "watch.me.db") == _sqlite_payload(database) == "database fixture"
    assert CredentialCipher(f"sqlite:///{restored_root / 'data' / 'watch.me.db'}").info.key_id == (
        CredentialCipher(f"sqlite:///{database}").info.key_id
    )


def test_legacy_backup_migrates_database_and_preserves_credential_decryption(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "netwatch_master.key").write_text("legacy-secret", encoding="utf-8")
    database = source / "netwatch.db"
    encrypted = CredentialCipher(f"sqlite:///{database}").encrypt_record({"community": "private"})
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE seed_credentials (payload TEXT)")
        connection.execute("INSERT INTO seed_credentials VALUES (?)", (json.dumps(encrypted),))
        connection.commit()
    archive = _archive(tmp_path, {
        "data/netwatch.db": database.read_bytes(),
        "data/netwatch_master.key": (source / "netwatch_master.key").read_bytes(),
        "config/metrics.yaml": b"metrics: []\n",
    })
    root = tmp_path / "restored"
    restored = restore_backup(root, archive)
    canonical_database = root / "data" / "watch.me.db"
    assert set(restored) == {
        canonical_database, root / "data" / "watch.me_master.key", root / "config" / "metrics.yaml",
    }
    with closing(sqlite3.connect(canonical_database)) as connection:
        payload = json.loads(connection.execute("SELECT payload FROM seed_credentials").fetchone()[0])
    assert CredentialCipher(f"sqlite:///{canonical_database}").decrypt_record(payload) == {"community": "private"}
    assert not (root / "data" / "netwatch.db").exists()
    assert not (root / "data" / "netwatch_master.key").exists()


@pytest.mark.parametrize("backup_format", ["watch.me-backup", "netwatch-light-backup"])
@pytest.mark.parametrize("conflict", ["data/watch.me_master.key", "config/metrics.yaml"])
def test_restore_preflights_all_conflicts_before_writing(tmp_path, backup_format, conflict):
    archive = _archive(tmp_path, {
        "data/netwatch.db": _sqlite_database(tmp_path / "incoming.db", "incoming database"),
        "data/netwatch_master.key": b"incoming key",
        "config/metrics.yaml": b"incoming config",
    }, backup_format)
    root = tmp_path / "restored"
    existing = root / conflict
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"existing data")
    with pytest.raises(FileExistsError):
        restore_backup(root, archive)
    assert existing.read_bytes() == b"existing data"
    assert sorted(path for path in root.rglob("*") if path.is_file()) == [existing]


@pytest.mark.parametrize("name", ["watch.me.db", "watch.me_master.key"])
@pytest.mark.parametrize("force", [True, False])
def test_restore_rejects_colliding_legacy_and_canonical_members(tmp_path, name, force):
    legacy_name = "netwatch.db" if name == "watch.me.db" else "netwatch_master.key"
    if name.endswith(".db"):
        canonical = _sqlite_database(tmp_path / "canonical.db", "canonical")
        legacy = _sqlite_database(tmp_path / "legacy.db", "legacy")
    else:
        canonical, legacy = b"canonical", b"legacy"
    archive = _archive(tmp_path, {f"data/{name}": canonical, f"data/{legacy_name}": legacy})
    root = tmp_path / "restored"
    with pytest.raises(ValueError, match="[Cc]onflict|[Dd]uplicate"):
        restore_backup(root, archive, force=force)
    assert not root.exists()


def test_forced_legacy_restore_preserves_existing_canonical_files(tmp_path):
    files = {
        "data/netwatch.db": _sqlite_database(tmp_path / "incoming.db", "incoming database"),
        "data/netwatch_master.key": b"incoming key",
    }
    archive = _archive(tmp_path, files)
    root = tmp_path / "restored"
    (root / "data").mkdir(parents=True)
    database = root / "data" / "watch.me.db"
    key = root / "data" / "watch.me_master.key"
    existing_database = _sqlite_database(database, "existing database")
    key.write_bytes(b"existing key")
    restore_backup(root, archive, force=True)
    assert _sqlite_payload(database) == "incoming database"
    assert key.read_bytes() == files["data/netwatch_master.key"]
    database_copy = next(database.parent.glob("watch.me.db.pre-restore-*"))
    assert database_copy.read_bytes() == existing_database
    assert _sqlite_payload(database_copy) == "existing database"
    assert next(key.parent.glob("watch.me_master.key.pre-restore-*")).read_bytes() == b"existing key"


def test_restore_rejects_unknown_format(tmp_path):
    archive = _archive(tmp_path, {
        "data/watch.me.db": _sqlite_database(tmp_path / "source.db", "database"),
    }, "unrecognized")
    with pytest.raises(ValueError, match="unsupported format"):
        restore_backup(tmp_path / "restored", archive)
