from __future__ import annotations

import argparse
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time
from typing import Iterable, Iterator
import zlib

from .security import default_master_key_path
from .storage import default_database_url


BACKUP_FORMAT_VERSION = 2
LEGACY_DATA_FILENAMES = {
    "netwatch.db": "watch.me.db",
    "netwatch_master.key": "watch.me_master.key",
}


def create_backup(root_dir: Path, output_dir: Path | None = None) -> Path:
    root_dir = root_dir.resolve()
    output_dir = (output_dir or root_dir / "data" / "backups").resolve()
    database_url = default_database_url(root_dir)
    db_path = _sqlite_path(database_url)
    key_path = default_master_key_path(database_url)
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {db_path}")

    metadata = {
        "format": "watch.me-backup",
        "format_version": BACKUP_FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "includes": [],
        "checksums": {},
    }

    with tempfile.TemporaryDirectory(prefix="watch.me-backup-") as tmp:
        staging = Path(tmp) / "watch.me-backup"
        staging.mkdir()
        _snapshot_database(db_path, staging / "data" / "watch.me.db")
        _copy_if_exists(key_path, staging / "data" / "watch.me_master.key")
        for config_file in sorted((root_dir / "config").glob("*.yaml")):
            _copy_if_exists(config_file, staging / "config" / config_file.name)
        payloads = sorted(path for path in staging.rglob("*") if path.is_file())
        metadata["includes"] = [path.relative_to(staging).as_posix() for path in payloads]
        metadata["checksums"] = {
            path.relative_to(staging).as_posix(): _checksum(path) for path in payloads
        }
        (staging / "backup-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        (staging / "backup-metadata.json").chmod(0o600)

        output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        fd, temporary = tempfile.mkstemp(prefix=".watch.me-backup-", suffix=".tar.gz", dir=output_dir)
        temporary_path = Path(temporary)
        suffix = temporary_path.name.removeprefix(".watch.me-backup-")
        archive_path = output_dir / f"watch.me-backup-{timestamp}-{suffix}"
        try:
            with os.fdopen(fd, "wb") as handle:
                with tarfile.open(fileobj=handle, mode="w:gz") as archive:
                    for path in sorted(staging.rglob("*")):
                        archive.add(path, arcname=path.relative_to(staging), recursive=False)
                handle.flush()
                os.fsync(handle.fileno())
            temporary_path.replace(archive_path)
        finally:
            temporary_path.unlink(missing_ok=True)

    return archive_path


def restore_backup(root_dir: Path, archive_path: Path, force: bool = False) -> list[Path]:
    root_dir = root_dir.resolve()
    archive_path = archive_path.resolve()
    if not archive_path.exists():
        raise FileNotFoundError(archive_path)
    restored: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="watch.me-restore-") as tmp:
        staging = Path(tmp) / "restore"
        staging.mkdir()
        try:
            with gzip.open(archive_path, "rb") as compressed:
                with tarfile.open(fileobj=compressed, mode="r:") as archive:
                    _safe_extract(archive, staging)
                # Tar stops at its end marker; read through gzip's CRC/trailer as well.
                while compressed.read(1024 * 1024):
                    pass
        except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error) as exc:
            raise ValueError(f"Corrupt backup archive: {exc}") from exc

        metadata_path = staging / "backup-metadata.json"
        if not metadata_path.exists():
            raise ValueError("Backup archive is missing backup-metadata.json")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or metadata.get("format") not in (
            "watch.me-backup", "netwatch-light-backup",
        ):
            raise ValueError("Backup archive has an unsupported format")
        version = metadata.get("format_version", 1)
        if type(version) is not int or version not in {1, BACKUP_FORMAT_VERSION}:
            raise ValueError("Backup archive has an unsupported format version")

        planned = _restore_plan(root_dir, staging, force)
        _verify_manifest(staging, metadata, version)
        for source, target, _ in planned:
            if target.name == "watch.me.db":
                _verify_database(source)

        _check_sqlite_sidecars(root_dir)
        with _restore_lock(root_dir):
            _check_sqlite_sidecars(root_dir)
            planned = _restore_plan(root_dir, staging, force)
            for _, _, existing in planned:
                for path in existing:
                    _backup_existing_file(path)
            for source, target, _ in planned:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _atomic_copy(source, target)
                restored.append(target)

    return restored


def main() -> None:
    parser = argparse.ArgumentParser(description="Backup and restore watch.me local data")
    subparsers = parser.add_subparsers(dest="command", required=True)

    backup_parser = subparsers.add_parser("create", help="Create a backup archive")
    backup_parser.add_argument("--root", default=".", help="Application root directory")
    backup_parser.add_argument("--output", default="", help="Output backup directory")

    restore_parser = subparsers.add_parser("restore", help="Restore a backup archive")
    restore_parser.add_argument("archive", help="Backup archive path")
    restore_parser.add_argument("--root", default=".", help="Application root directory")
    restore_parser.add_argument("--force", action="store_true", help="Overwrite current local data")

    args = parser.parse_args()
    try:
        if args.command == "create":
            output = Path(args.output) if args.output else None
            archive = create_backup(Path(args.root), output)
            print(archive)
            return
        restored = restore_backup(Path(args.root), Path(args.archive), force=args.force)
        for path in restored:
            print(path)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"watch.me backup: {exc}\n")


def _copy_if_exists(source: Path, target: Path) -> None:
    if not source.exists():
        return
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _atomic_copy(source, target)


def _snapshot_database(source: Path, target: Path) -> None:
    _check_sqlite_header(source)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + 30

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("SQLite backup timed out; retry when database activity is lower")

    try:
        # mode=ro reads committed WAL frames; immutable=1 would incorrectly ignore them.
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as connection:
            with closing(sqlite3.connect(target)) as snapshot:
                connection.backup(snapshot, pages=256, progress=progress, sleep=0.1)
                snapshot.execute("PRAGMA journal_mode=DELETE")
        _verify_database(target)
    except sqlite3.Error as exc:
        raise ValueError(f"Unable to back up SQLite database {source}: {exc}") from exc


def _check_sqlite_header(path: Path) -> None:
    with path.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\x00":
            raise ValueError(f"Invalid SQLite database: {path.name}")


def _verify_database(path: Path) -> None:
    _check_sqlite_header(path)
    try:
        # Staged databases must be standalone: never create or consult WAL sidecars here.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
            result = connection.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise ValueError(f"SQLite integrity check failed: {path.name}")
    except sqlite3.Error as exc:
        raise ValueError(f"SQLite integrity check failed: {path.name}: {exc}") from exc


def _checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _verify_manifest(staging: Path, metadata: dict, version: int) -> None:
    files = {path.relative_to(staging).as_posix(): path for path in staging.rglob("*")
             if path.is_file() and path.name != "backup-metadata.json"}
    checksums = metadata.get("checksums")
    if version == 1 and checksums is None:
        return  # Old archives have no checksums and sometimes absolute `includes` paths.
    if not isinstance(checksums, dict) or set(checksums) != set(files):
        raise ValueError("Backup checksum manifest does not match archive files")
    if version == BACKUP_FORMAT_VERSION:
        includes = metadata.get("includes")
        if not isinstance(includes, list) or not all(isinstance(name, str) for name in includes):
            raise ValueError("Invalid backup includes manifest")
        if len(includes) != len(files) or set(includes) != set(files):
            raise ValueError("Backup includes manifest does not match archive files")
    for name, path in files.items():
        if checksums[name] != _checksum(path):
            raise ValueError(f"Backup checksum mismatch: {name}")


def _check_destination(root_dir: Path, target: Path) -> None:
    for path in (target, *target.parents):
        if path == root_dir:
            break
        if path.is_symlink():
            raise ValueError(f"Unsafe symlink in restore destination: {path}")


def _check_sqlite_sidecars(root_dir: Path) -> None:
    for name in ("watch.me.db", "netwatch.db"):
        for suffix in ("-wal", "-shm", "-journal"):
            path = root_dir / "data" / (name + suffix)
            if path.exists() or path.is_symlink():
                raise ValueError(f"Unsafe live restore: SQLite sidecar {path.name} exists; "
                                 "restore into a separate directory or cleanly stop all database users first")


@contextmanager
def _restore_lock(root_dir: Path) -> Iterator[None]:
    directory = root_dir / "data"
    _check_destination(root_dir, directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as stack:
        for name in ("watch.me.poller.lock", "netwatch.poller.lock"):
            path = directory / name
            _check_destination(root_dir, path)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            stack.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(f"Unsafe non-regular poller lock: {path}")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(f"Unsafe live restore: poller lock {name} is held; "
                                 "stop the poller or restore into a separate directory") from exc
        yield


def _sqlite_path(database_url: str) -> Path:
    if not database_url.startswith("sqlite:///"):
        raise ValueError("The light backup command currently supports local SQLite DATABASE_URL only")
    return Path(database_url[len("sqlite:///") :]).resolve()


def _restore_plan(root_dir: Path, staging: Path, force: bool) -> list[tuple[Path, Path, list[Path]]]:
    planned: list[tuple[Path, Path, list[Path]]] = []
    destinations: set[Path] = set()
    for relative, destination in _restore_candidates(staging):
        source = staging / relative
        target = root_dir / destination
        _check_destination(root_dir, target)
        if target in destinations:
            raise ValueError(f"Conflicting backup files map to {destination}")
        destinations.add(target)
        if not source.is_file():
            raise ValueError(f"Backup candidate is not a file: {relative}")
        aliases = [root_dir / "data" / old for old, new in LEGACY_DATA_FILENAMES.items()
                   if destination == Path("data") / new]
        for alias in aliases:
            _check_destination(root_dir, alias)
        existing = [path for path in (target, *aliases) if path.exists() or path.is_symlink()]
        if existing and not force:
            raise FileExistsError(f"{existing[0]} exists; use --force to restore over it")
        for path in existing:
            if path.is_dir():
                raise IsADirectoryError(path)
            if not path.is_file():
                raise ValueError(f"Unsafe non-regular restore destination: {path}")
        planned.append((source, target, existing))
    if not planned:
        raise ValueError("Backup archive contains no restorable files")
    return planned


def _restore_candidates(staging: Path) -> Iterable[tuple[Path, Path]]:
    for name in (*LEGACY_DATA_FILENAMES.values(), *LEGACY_DATA_FILENAMES):
        relative = Path("data") / name
        if (staging / relative).exists():
            yield relative, Path("data") / LEGACY_DATA_FILENAMES.get(name, name)
    config_dir = staging / "config"
    if config_dir.exists():
        for path in sorted(config_dir.glob("*.yaml")):
            relative = path.relative_to(staging)
            yield relative, relative


def _safe_extract(archive: tarfile.TarFile, target_dir: Path) -> None:
    seen: set[PurePosixPath] = set()
    for member in archive.getmembers():
        relative = PurePosixPath(member.name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError(f"Unsafe path in backup archive: {member.name}")
        if relative in seen:
            raise ValueError(f"Duplicate path in backup archive: {member.name}")
        seen.add(relative)
        if not (member.isfile() or member.isdir()):
            raise ValueError(f"Unsafe member in backup archive: {member.name}")
        allowed = (
            member.isdir() and relative.as_posix() in {"data", "config"}
            or member.isfile() and relative.as_posix() == "backup-metadata.json"
            or member.isfile() and len(relative.parts) == 2 and (
                relative.parts[0] == "data" and relative.name in {
                    *LEGACY_DATA_FILENAMES, *LEGACY_DATA_FILENAMES.values(),
                }
                or relative.parts[0] == "config" and relative.suffix == ".yaml"
            )
        )
        if not allowed:
            raise ValueError(f"Unsupported file in backup archive: {member.name}")
    # Do not trust archived permissions or link handling, even for legacy archives.
    for member in archive.getmembers():
        target = target_dir / member.name
        if member.isdir():
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            content = archive.extractfile(member)
            if content is None:
                raise ValueError(f"Unreadable backup member: {member.name}")
            with content, target.open("xb") as handle:
                target.chmod(0o600)
                shutil.copyfileobj(content, handle)


def _backup_existing_file(path: Path) -> None:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fd, backup_path = tempfile.mkstemp(prefix=f"{path.name}.pre-restore-{timestamp}-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target, path.open("rb") as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        Path(backup_path).unlink(missing_ok=True)
        raise


def _atomic_copy(source: Path, target: Path) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}-", dir=target.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle, source.open("rb") as content:
            shutil.copyfileobj(content, handle)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(target)
    finally:
        temporary_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
