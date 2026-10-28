"""Bounded, sequential SNMP reads using existing encrypted SQLite credentials."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
from ipaddress import ip_address
import json
import math
import os
from pathlib import Path
import sqlite3
import time

from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url
from pysnmp.proto.rfc1905 import EndOfMibView, NoSuchInstance, NoSuchObject

from .. import snmp_live as snmp
from ..security import CredentialCipher, CredentialSecurityInfo, _fernet_key, default_master_key_path


@dataclass(frozen=True)
class _SavedSource:
    interface_indexes: tuple[str, ...] = ()
    sys_object_id: str = ""
    counts: dict[str, int] = field(default_factory=dict)


def _existing_cipher(database_url: str) -> CredentialCipher:
    # Do not use the normal initializer: it creates a key if one is missing.
    material = None
    for prefix in ("WATCH_ME", "NETWATCH"):
        key = os.getenv(f"{prefix}_MASTER_KEY", "").strip()
        key_file = os.getenv(f"{prefix}_MASTER_KEY_FILE", "").strip()
        if key:
            material = key.encode("utf-8")
            break
        if key_file:
            material = Path(key_file).expanduser().read_bytes().strip()
            break
    if material is None:
        material = default_master_key_path(database_url).read_bytes().strip()
    fernet_key = _fernet_key(material)
    cipher = object.__new__(CredentialCipher)
    cipher._fernet = Fernet(fernet_key)
    cipher.info = CredentialSecurityInfo(True, "existing", hashlib.sha256(fernet_key).hexdigest()[:16], "fernet")
    return cipher


def _load_source(host: str, database_url: str | None = None) -> tuple[snmp.SnmpSeedConfig, _SavedSource]:
    host = str(ip_address(host))
    root = Path(__file__).resolve().parents[2]
    path = root / "data" / "watch.me.db"
    if not path.exists():
        path = root / "data" / "netwatch.db"
    database_url = database_url or os.getenv("DATABASE_URL", "").strip() or f"sqlite:///{path}"
    url = make_url(database_url)
    if (url.drivername != "sqlite" or not url.database or url.database == ":memory:"
            or url.query or url.host or url.username or url.password or url.port):
        raise ValueError("Existing local SQLite database required")
    path = Path(url.database).expanduser().resolve(strict=True)
    cipher = _existing_cipher(f"sqlite:///{path}")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        records = connection.execute(
            "SELECT port, version, encrypted, payload FROM seed_credentials WHERE host = ? LIMIT 2", (host,),
        ).fetchall()
        indexes = connection.execute(
            "SELECT i.if_index FROM interfaces i JOIN devices d ON d.id = i.device_id WHERE d.ip = ?",
            (host,),
        ).fetchall()
        seeds = connection.execute(
            "SELECT sys_object_id, payload FROM seeds WHERE host = ? LIMIT 2", (host,),
        ).fetchall()
    if len(records) != 1 or len(seeds) > 1:
        raise ValueError("Exactly one saved source required")
    port, version, encrypted_flag, payload = records[0]
    encrypted = json.loads(payload)
    if encrypted_flag != 1 or not isinstance(encrypted, dict) or encrypted.get("encrypted") is not True:
        raise ValueError("Encrypted saved credentials required")
    record = cipher.decrypt_record(encrypted)
    if (str(ip_address(record.get("host", ""))) != host or record.get("port") != port
            or record.get("version") != version or type(port) is not int or not 0 < port <= 65535
            or version not in {"2c", "3"}):
        raise ValueError("Saved source identity mismatch")
    fields = ("community", "username", "auth_key", "priv_key", "auth_protocol", "priv_protocol")
    if any(not isinstance(record.get(name, ""), str) for name in fields):
        raise ValueError("Invalid saved credentials")
    config = snmp.SnmpSeedConfig(host=host, port=port, version=version,
                               **{name: record[name] for name in fields if name in record})
    if not (config.username if config.version == "3" else config.community).strip():
        raise ValueError("Existing credentials required")
    valid_indexes = {str(row[0]) for row in indexes
                     if str(row[0]).isascii() and str(row[0]).isdigit()
                     and len(str(row[0])) <= 10 and 0 < int(row[0]) <= 2**31 - 1}
    saved = json.loads(seeds[0][1]) if seeds else {}
    counts = saved.get("last_counts", {}) if isinstance(saved, dict) else {}
    return config, _SavedSource(
        tuple(sorted({str(int(index)) for index in valid_indexes}, key=int)),
        seeds[0][0] if seeds else "",
        {key: value for key, value in counts.items() if type(value) is int and value >= 0}
        if isinstance(counts, dict) else {},
    )


def _safe_errors(error: BaseException | None, rows: dict) -> list[str]:
    # Never print exception text: third-party errors may embed auth or row values.
    if isinstance(error, snmp._PartialWalkError) and error.__cause__ is not None:
        error = error.__cause__
    if isinstance(error, TimeoutError):
        return ["table_deadline"]
    if isinstance(error, OSError):
        return ["transport_error"]
    if error is not None:
        return ["snmp_error"]
    if not getattr(rows, "complete", True):
        reasons = [reason for reason in getattr(rows, "errors", []) if isinstance(reason, str)]
        if any(reason.startswith("max_rows=") for reason in reasons):
            return ["row_limit"]
        if any("deadline" in reason or "timeout" in reason.lower() for reason in reasons):
            return ["table_deadline"]
        return ["incomplete"]
    return []


def _report(host: str, oid: str, elapsed: float, rows: dict, error=None, saved_rows=None) -> dict:
    errors = _safe_errors(error, rows)
    result = {
        "source_ip": str(ip_address(host)), "oid": oid,
        "elapsed_seconds": round(elapsed, 3), "row_count": len(rows),
        "complete": not errors, "errors": errors,
    }
    if saved_rows is not None:
        result["saved_row_count"] = saved_rows
    return result


def _definitions(mode: str, source: _SavedSource) -> dict[str, str]:
    if mode in {"metrics", "get"}:
        return dict(snmp.FAST_TABLE_OIDS)
    definitions = {name: oid for group in (
        snmp.TABLE_OIDS, snmp.LLDP_OIDS, snmp.LLDP_LOCAL_OIDS,
        snmp.LLDP_REMOTE_MGMT_OIDS, snmp.BRIDGE_OIDS, snmp.Q_BRIDGE_OIDS, snmp.ARP_OIDS,
    ) for name, oid in group.items()}
    if (source.sys_object_id == snmp.FS_ENTERPRISE_OID
            or source.sys_object_id.startswith(snmp.FS_ENTERPRISE_OID + ".")):
        definitions.update({f"fs_{name}": oid for group in (
            snmp.FS_LLDP_OIDS, snmp.FS_LLDP_LOCAL_OIDS, snmp.FS_LLDP_REMOTE_MGMT_OIDS,
        ) for name, oid in group.items()})
    return definitions


def _saved_count(source: _SavedSource, name: str) -> int | None:
    key = {"if_descr": "if_descr_rows", "if_name": "if_name_rows", "if_oper_status": "if_oper_status_rows",
           "remote_sys_name": "lldp_remote_sys_name_rows", "fdb_port": "bridge_fdb_rows",
           "q_fdb_port": "q_bridge_fdb_rows", "q_pvid": "q_bridge_pvid_rows",
           "ip_net_to_media_phys_address": "arp_rows"}.get(name)
    return source.counts.get(key)


async def _get_rows(config, oid: str, indexes: list[str], timeout: float,
                    *, max_rows: int = snmp.MANDATORY_MAX_ROWS) -> dict:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError("Invalid GET timeout")
    _finite_seconds(str(timeout))
    _positive_count(str(max_rows))
    if type(max_rows) is not int or not indexes or any(
        not isinstance(index, str) or not index.isascii() or not index.isdigit()
        or len(index) > 10 or not 0 <= int(index) <= 2**31 - 1 for index in indexes
    ):
        raise ValueError("Invalid GET indexes or row limit")
    selected = list(dict.fromkeys(indexes))
    truncated = len(selected) > max_rows
    selected = selected[:max_rows]
    engine = snmp.SnmpEngine()
    rows = {}
    try:
        async with asyncio.timeout(timeout):
            target = await snmp._target(config)
            for offset in range(0, len(selected), 25):
                batch = selected[offset:offset + 25]
                indication, status, _, bindings = await snmp.get_cmd(
                    engine, snmp._auth_data(config), target, snmp.ContextData(),
                    *(snmp.ObjectType(snmp.ObjectIdentity(f"{oid}.{index}"))
                      for index in batch),
                )
                if indication or status:
                    raise RuntimeError("SNMP GET failed")
                for name, value in bindings:
                    if isinstance(value, (EndOfMibView, NoSuchInstance, NoSuchObject)):
                        continue
                    index = snmp._suffix(name, oid)
                    if index in batch:
                        rows[index] = value
        errors = [f"max_rows={max_rows} reached"] if truncated else []
        if len(rows) != len(selected):
            errors.append("unsupported")
        return snmp._CollectionRows(rows, complete=not errors, errors=errors)
    except asyncio.CancelledError as error:
        error.rows = snmp._CollectionRows(rows)
        raise
    except (RuntimeError, TimeoutError, OSError) as error:
        raise snmp._PartialWalkError("timeout" if isinstance(error, TimeoutError) else "snmp_error", rows) from error
    finally:
        snmp._close_engine(engine)


async def _probe(config, source, args) -> int:
    definitions = _definitions(args.mode, source)
    if args.oid:
        definitions = {name: oid for name, oid in definitions.items() if oid in args.oid}
        if len(set(args.oid)) != len(set(definitions.values())):
            raise ValueError("OID is outside the selected collection")
    if (args.mode == "get" and not source.interface_indexes
            and any(name != "sys_uptime" for name in definitions)):
        raise ValueError("No saved interface indexes")
    deadline = time.monotonic() + args.deadline
    failed = False
    for name, oid in definitions.items():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(json.dumps(_report(config.host, oid, 0, {}, TimeoutError())))
            return 1
        started = time.monotonic()
        error = None
        rows = {}
        try:
            timeout = min(args.table_timeout, remaining)
            if args.mode == "get":
                selected = ["0"] if name == "sys_uptime" else list(source.interface_indexes)
                rows = await _get_rows(config, oid, selected, timeout, max_rows=args.max_rows)
            else:
                rows = await snmp._walk_table(config, oid, max_rows=args.max_rows,
                                             table_timeout=timeout, max_repetitions=args.max_repetitions)
        except (RuntimeError, TimeoutError, OSError) as exc:
            error = exc
            rows = getattr(exc, "rows", {})
        report = _report(config.host, oid, time.monotonic() - started, rows, error,
                         _saved_count(source, name))
        print(json.dumps(report), flush=True)
        failed |= not report["complete"]
        # An unreachable first table is not a reason to hammer all other tables.
        if error is not None and not rows and name == next(iter(definitions)):
            return 1
    return int(failed)


def _finite_seconds(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not 0 < number <= 120:
        raise argparse.ArgumentTypeError("Deadline must be finite, positive and at most 120 seconds")
    return number


def _positive_count(value: str) -> int:
    number = int(value)
    if not 0 < number <= snmp.MANDATORY_MAX_ROWS:
        raise argparse.ArgumentTypeError("Count must be positive and at most 4096")
    return number


def _bulk_count(value: str) -> int:
    number = int(value)
    if not 0 < number <= snmp.MAX_BULK_REPETITIONS:
        raise argparse.ArgumentTypeError("Bulk repetitions must be positive and at most 100")
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, type=lambda value: str(ip_address(value)))
    parser.add_argument("--database-url", help="Existing local SQLite URL (defaults to DATABASE_URL)")
    parser.add_argument("--mode", choices=("inventory", "metrics", "get"), default="inventory")
    parser.add_argument("--table-timeout", type=_finite_seconds, default=8.0)
    parser.add_argument("--deadline", type=_finite_seconds, default=120.0)
    parser.add_argument("--max-rows", type=_positive_count, default=768)
    parser.add_argument("--max-repetitions", type=_bulk_count, default=25)
    parser.add_argument("--oid", action="append")
    args = parser.parse_args(argv)
    try:
        config, source = _load_source(args.host, args.database_url)
        return asyncio.run(_probe(config, source, args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print(json.dumps({"source_ip": args.host, "complete": False, "errors": ["interrupted"]}))
        return 130
    except Exception:
        # No traceback, database path, decrypted payload or arbitrary error text.
        print(json.dumps({"source_ip": args.host, "complete": False, "errors": ["diagnostic_unavailable"]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
