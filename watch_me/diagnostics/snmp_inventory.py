"""Bounded, sequential SNMP reads using existing encrypted SQLite credentials."""
from __future__ import annotations

import argparse
import asyncio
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
from ..polling import load_seed_configs
from ..security import CredentialCipher, CredentialSecurityInfo, _fernet_key, default_master_key_path
from ..state import WatchMeState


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


def _load_source(host: str) -> tuple[snmp.SnmpSeedConfig, WatchMeState]:
    root = Path(__file__).resolve().parents[2]
    path = root / "data" / "watch.me.db"
    if not path.exists():
        path = root / "data" / "netwatch.db"
    database_url = os.getenv("DATABASE_URL", "").strip() or f"sqlite:///{path}"
    url = make_url(database_url)
    if url.drivername != "sqlite" or not url.database or url.query:
        raise ValueError("Existing local SQLite database required")
    path = Path(url.database).expanduser().resolve(strict=True)
    cipher = _existing_cipher(f"sqlite:///{path}")
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2) as connection:
        connection.execute("PRAGMA query_only=ON")
        records = connection.execute(
            "SELECT payload FROM seed_credentials WHERE host = ?", (host,),
        ).fetchall()
        saved = connection.execute("SELECT payload FROM app_state WHERE key = 'snapshot'").fetchone()
    credentials = []
    for row in records:
        encrypted = json.loads(row[0])
        if not isinstance(encrypted, dict) or encrypted.get("encrypted") is not True:
            raise ValueError("Encrypted saved credentials required")
        credentials.append(cipher.decrypt_record(encrypted))
    # Avoid _load(), which can persist topology normalization as a side effect.
    state = WatchMeState(load_history=False)
    state.seed_credentials = credentials
    if saved:
        payload = json.loads(saved[0])
        state.devices = payload.get("devices", [])
        state.seeds = payload.get("seeds", [])
    configs = [config for config in load_seed_configs(state).values() if config.host == host]
    if len(configs) != 1:
        raise ValueError("Exactly one saved source required")
    config = configs[0]
    if not (config.username if config.version == "3" else config.community):
        raise ValueError("Existing credentials required")
    return config, state


def _safe_errors(error: BaseException | None, rows: dict) -> list[str]:
    # Never print exception text: third-party errors may embed auth or row values.
    if isinstance(error, TimeoutError):
        return ["table_deadline"]
    if isinstance(error, OSError):
        return ["transport_error"]
    if error is not None:
        return ["snmp_error"]
    if not getattr(rows, "complete", True):
        reasons = getattr(rows, "errors", [])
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


def _definitions(mode: str, state: WatchMeState, host: str) -> dict[str, str]:
    if mode in {"metrics", "get"}:
        return dict(snmp.FAST_TABLE_OIDS)
    definitions = {name: oid for group in (
        snmp.TABLE_OIDS, snmp.LLDP_OIDS, snmp.LLDP_LOCAL_OIDS,
        snmp.LLDP_REMOTE_MGMT_OIDS, snmp.BRIDGE_OIDS, snmp.Q_BRIDGE_OIDS, snmp.ARP_OIDS,
    ) for name, oid in group.items()}
    if any(str(seed.get("sys_object_id", "")).startswith(snmp.FS_ENTERPRISE_OID)
           for seed in state.seeds if seed.get("host") == host):
        definitions.update({f"fs_{name}": oid for group in (
            snmp.FS_LLDP_OIDS, snmp.FS_LLDP_LOCAL_OIDS, snmp.FS_LLDP_REMOTE_MGMT_OIDS,
        ) for name, oid in group.items()})
    return definitions


def _saved_count(state: WatchMeState, host: str, name: str) -> int | None:
    key = {"if_descr": "if_descr_rows", "if_name": "if_name_rows", "if_oper_status": "if_oper_status_rows",
           "remote_sys_name": "lldp_remote_sys_name_rows", "fdb_port": "bridge_fdb_rows",
           "q_fdb_port": "q_bridge_fdb_rows", "q_pvid": "q_bridge_pvid_rows",
           "ip_net_to_media_phys_address": "arp_rows"}.get(name)
    for seed in state.seeds:
        if seed.get("host") == host and key:
            count = seed.get("last_counts", {}).get(key)
            if isinstance(count, int):
                return count
    return None


async def _get_rows(config, oid: str, indexes: list[str], timeout: float) -> dict:
    engine = snmp.SnmpEngine()
    rows = {}
    try:
        async with asyncio.timeout(timeout):
            target = await snmp._target(config)
            for offset in range(0, len(indexes), 25):
                indication, status, _, bindings = await snmp.get_cmd(
                    engine, snmp._auth_data(config), target, snmp.ContextData(),
                    *(snmp.ObjectType(snmp.ObjectIdentity(f"{oid}.{index}"))
                      for index in indexes[offset:offset + 25]),
                )
                if indication or status:
                    raise RuntimeError("SNMP GET failed")
                for name, value in bindings:
                    if isinstance(value, (EndOfMibView, NoSuchInstance, NoSuchObject)):
                        continue
                    index = snmp._suffix(name, oid)
                    if index is not None:
                        rows[index] = value
        return snmp._CollectionRows(rows, complete=len(rows) == len(indexes), errors=["unsupported"] if len(rows) != len(indexes) else [])
    except (RuntimeError, TimeoutError, OSError) as error:
        raise snmp._PartialWalkError("timeout" if isinstance(error, TimeoutError) else "snmp_error", rows) from error
    finally:
        snmp._close_engine(engine)


async def _probe(config, state, args) -> int:
    definitions = _definitions(args.mode, state, config.host)
    if args.oid:
        definitions = {name: oid for name, oid in definitions.items() if oid in args.oid}
        if len(set(args.oid)) != len(set(definitions.values())):
            raise ValueError("OID is outside the selected collection")
    indexes = sorted({str(interface["if_index"]) for device in state.devices if device.get("ip") == config.host
                      for interface in device.get("interfaces", [])
                      if str(interface.get("if_index", "")).isdigit() and int(interface["if_index"]) > 0}, key=int)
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
                selected = ["0"] if name == "sys_uptime" else indexes[:args.max_rows]
                if not selected:
                    raise ValueError("No saved interface indexes")
                rows = await _get_rows(config, oid, selected, timeout)
            else:
                rows = await snmp._walk_table(config, oid, max_rows=args.max_rows,
                                             table_timeout=timeout, max_repetitions=args.max_repetitions)
        except (RuntimeError, TimeoutError, OSError) as exc:
            error = exc.__cause__ if isinstance(exc.__cause__, TimeoutError) else exc
            rows = getattr(exc, "rows", {})
        report = _report(config.host, oid, time.monotonic() - started, rows, error,
                         _saved_count(state, config.host, name))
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, type=lambda value: str(ip_address(value)))
    parser.add_argument("--mode", choices=("inventory", "metrics", "get"), default="inventory")
    parser.add_argument("--table-timeout", type=_finite_seconds, default=8.0)
    parser.add_argument("--deadline", type=_finite_seconds, default=120.0)
    parser.add_argument("--max-rows", type=_positive_count, default=768)
    parser.add_argument("--max-repetitions", type=_positive_count, default=25)
    parser.add_argument("--oid", action="append")
    args = parser.parse_args(argv)
    try:
        config, state = _load_source(args.host)
        return asyncio.run(_probe(config, state, args))
    except Exception:
        # No traceback, database path, decrypted payload or arbitrary error text.
        print(json.dumps({"source_ip": args.host, "complete": False, "errors": ["diagnostic_unavailable"]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
