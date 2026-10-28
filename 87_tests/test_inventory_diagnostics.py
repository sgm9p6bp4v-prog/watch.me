from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from cryptography.fernet import Fernet
import pytest
from pysnmp.proto.rfc1905 import EndOfMibView, NoSuchInstance, NoSuchObject

from watch_me import snmp_live as snmp
from watch_me.diagnostics import snmp_inventory as diagnostic
from watch_me.security import CredentialCipher, _fernet_key


HOST = "192.0.2.165"
SECRET = "private-credential-sentinel"
ROW_VALUE = "private-row-sentinel"
CONFIG = snmp.SnmpSeedConfig(host=HOST, community=SECRET)
OID = snmp.FAST_TABLE_OIDS["if_oper_status"]


@pytest.fixture
def saved_database(tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "WATCH_ME_MASTER_KEY", "WATCH_ME_MASTER_KEY_FILE",
                 "NETWATCH_MASTER_KEY", "NETWATCH_MASTER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "custom # inventory.db"
    key = _fernet_key(b"test-only-existing-key")
    key_path = tmp_path / "watch.me_master.key"
    key_path.write_bytes(key + b"\n")
    record = {"host": HOST, "port": 161, "version": "2c", "community": SECRET}
    encrypt = lambda value: json.dumps({
        "encrypted": True, "algorithm": "fernet",
        "ciphertext": Fernet(key).encrypt(json.dumps(value).encode()).decode(),
    })
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE seed_credentials (host TEXT, port INTEGER, version TEXT,
                                           encrypted INTEGER, payload TEXT);
            CREATE TABLE devices (id TEXT, ip TEXT);
            CREATE TABLE interfaces (device_id TEXT, if_index TEXT);
            CREATE TABLE seeds (host TEXT, sys_object_id TEXT, payload TEXT);
        """)
        conn.execute("INSERT INTO seed_credentials VALUES (?,161,'2c',1,?)", (HOST, encrypt(record)))
        conn.executemany("INSERT INTO devices VALUES (?,?)", [("target", HOST), ("other", "192.0.2.1")])
        conn.executemany("INSERT INTO interfaces VALUES (?,?)", [
            ("target", index) for index in ("10", "02", "2", "1", "0", "bad", "1.2", "2147483648")
        ] + [("other", "999")])
        conn.execute("INSERT INTO seeds VALUES (?,?,?)", (
            HOST, snmp.FS_ENTERPRISE_OID + ".1", json.dumps({
                "last_counts": {"if_oper_status_rows": 3, "arp_rows": True, "bridge_fdb_rows": -1},
                "unused": ROW_VALUE,
            }),
        ))
        conn.commit()
    return SimpleNamespace(path=path, url=f"sqlite:///{path}", key_path=key_path,
                           key=key, record=record, encrypt=encrypt)


def _files(directory):
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in directory.iterdir() if path.is_file()}


def test_loader_uses_normalized_tables_custom_path_and_closes_readonly_connection(
    saved_database, monkeypatch, capsys,
):
    db = saved_database
    before = _files(db.path.parent)
    original_connect = sqlite3.connect
    connections, statements = [], []

    def connect(database, **kwargs):
        assert database == db.path.as_uri() + "?mode=ro"
        assert kwargs == {"uri": True, "timeout": 2}
        conn = original_connect(database, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM seeds")
        conn.rollback()
        conn.set_trace_callback(statements.append)
        connections.append(conn)
        return conn

    def forbidden(*args, **kwargs):
        pytest.fail("Diagnostic must not initialize storage or create keys/files")

    with monkeypatch.context() as patch:
        patch.setattr(diagnostic.sqlite3, "connect", connect)
        patch.setattr(CredentialCipher, "__init__", forbidden)
        patch.setattr(Path, "write_bytes", forbidden)
        patch.setattr(Path, "write_text", forbidden)
        patch.setattr(Path, "mkdir", forbidden)
        config, source = diagnostic._load_source(HOST, db.url)
    assert config == CONFIG
    assert source.interface_indexes == ("1", "2", "10")
    assert source.counts == {"if_oper_status_rows": 3}
    assert diagnostic._saved_count(source, "if_oper_status") == 3
    assert "fs_remote_mgmt_address" in diagnostic._definitions("inventory", source)
    assert not any("app_state" in statement for statement in statements)
    assert all(statement.startswith(("SELECT", "PRAGMA query_only=ON", "BEGIN")) for statement in statements)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")
    assert _files(db.path.parent) == before
    assert capsys.readouterr() == ("", "")


def test_loader_reads_wal_without_changing_persistent_database_files(saved_database):
    db = saved_database
    with closing(sqlite3.connect(db.path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE interfaces SET if_index='11' WHERE if_index='10'")
        writer.commit()
        before = _files(db.path.parent)
        _, source = diagnostic._load_source(HOST, db.url)
        assert source.interface_indexes == ("1", "2", "11")
        after = _files(db.path.parent)
        assert after.keys() == before.keys()
        # SQLite WAL readers update shared read-lock metadata, never DB/WAL/key data.
        assert {name: data for name, data in after.items() if not name.endswith("-shm")} == {
            name: data for name, data in before.items() if not name.endswith("-shm")
        }


@pytest.mark.parametrize("missing", ["key", "database", "explicit_key_file"])
def test_missing_files_fail_closed_without_creation(saved_database, monkeypatch, capsys, missing):
    db = saved_database
    if missing == "key":
        db.key_path.unlink()
    elif missing == "database":
        db.path.unlink()
    else:
        monkeypatch.setenv("WATCH_ME_MASTER_KEY_FILE", str(db.path.parent / "nonexistent" / "key"))
    before = _files(db.path.parent)
    assert diagnostic.main(["--host", HOST, "--database-url", db.url]) == 2
    assert _files(db.path.parent) == before
    assert not (db.path.parent / "nonexistent").exists()
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {
        "source_ip": HOST, "complete": False, "errors": ["diagnostic_unavailable"],
    }


@pytest.mark.parametrize("setting", ["WATCH_ME_MASTER_KEY", "WATCH_ME_MASTER_KEY_FILE",
                                     "NETWATCH_MASTER_KEY", "NETWATCH_MASTER_KEY_FILE"])
def test_existing_key_overrides_and_database_environment(saved_database, monkeypatch, setting):
    db = saved_database
    monkeypatch.setenv("DATABASE_URL", db.url)
    monkeypatch.setenv(setting, str(db.key_path) if setting.endswith("FILE") else db.key.decode())
    assert diagnostic._load_source(HOST)[0] == CONFIG


def test_canonical_key_takes_precedence_over_legacy(saved_database, monkeypatch):
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", saved_database.key.decode())
    monkeypatch.setenv("NETWATCH_MASTER_KEY", "incorrect-key")
    assert diagnostic._load_source(HOST, saved_database.url)[0] == CONFIG


def test_explicit_database_path_takes_precedence_over_environment(saved_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/unused")
    assert diagnostic._load_source(HOST, saved_database.url)[0] == CONFIG


def test_legacy_existing_key_is_read_without_creating_canonical_key(saved_database):
    db = saved_database
    db.key_path.rename(db.path.parent / "netwatch_master.key")
    before = _files(db.path.parent)
    assert diagnostic._load_source(HOST, db.url)[0] == CONFIG
    assert _files(db.path.parent) == before


def test_loader_preserves_existing_v3_credentials(saved_database):
    db = saved_database
    record = dict(db.record, version="3", username=SECRET, auth_key=SECRET, priv_key=SECRET,
                  auth_protocol="SHA", priv_protocol="AES")
    with closing(sqlite3.connect(db.path)) as conn:
        conn.execute("UPDATE seed_credentials SET version='3', payload=?", (db.encrypt(record),))
        conn.commit()
    config, _ = diagnostic._load_source(HOST, db.url)
    assert config.version == "3"
    assert config.username == config.auth_key == config.priv_key == SECRET


@pytest.mark.parametrize("url", ["sqlite:///:memory:", "postgresql://localhost/test",
                                 "sqlite:///absent.db?mode=rwc", "sqlite://"])
def test_loader_rejects_nonlocal_or_mutable_urls(url):
    with pytest.raises(ValueError):
        diagnostic._load_source(HOST, url)


@pytest.mark.parametrize("change", ["plaintext", "bad_ciphertext", "different_host", "different_port",
                                    "different_version", "empty_credentials", "duplicate", "no_credentials"])
def test_invalid_credentials_are_not_probed_or_printed(saved_database, monkeypatch, capsys, change):
    db = saved_database
    with closing(sqlite3.connect(db.path)) as conn:
        if change == "duplicate":
            conn.execute("INSERT INTO seed_credentials SELECT * FROM seed_credentials")
        elif change == "no_credentials":
            conn.execute("DELETE FROM seed_credentials")
        else:
            record = dict(db.record)
            if change == "different_host":
                record["host"] = "192.0.2.1"
            elif change == "different_port":
                record["port"] = 162
            elif change == "different_version":
                record["version"] = "3"
            elif change == "empty_credentials":
                record["community"] = ""
            payload = (json.dumps(record) if change == "plaintext" else
                       json.dumps({"encrypted": True, "ciphertext": SECRET}) if change == "bad_ciphertext"
                       else db.encrypt(record))
            conn.execute("UPDATE seed_credentials SET payload=?", (payload,))
        conn.commit()
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid credentials must not start a probe")
    monkeypatch.setattr(diagnostic, "_probe", forbidden)
    before = _files(db.path.parent)
    assert diagnostic.main(["--host", HOST, "--database-url", db.url]) == 2
    assert _files(db.path.parent) == before
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
    assert ROW_VALUE not in output.out + output.err
    assert str(db.path) not in output.out + output.err
    assert json.loads(output.out)["errors"] == ["diagnostic_unavailable"]


class _Engine:
    def __init__(self):
        self.closes = 0

    def close_dispatcher(self):
        self.closes += 1


def _transport(monkeypatch):
    engines = []
    def engine():
        result = _Engine()
        engines.append(result)
        return result
    async def target(config):
        return object()
    monkeypatch.setattr(snmp, "SnmpEngine", engine)
    monkeypatch.setattr(snmp, "_target", target)
    monkeypatch.setattr(snmp, "_auth_data", lambda config: object())
    monkeypatch.setattr(snmp, "ObjectIdentity", lambda oid: oid)
    monkeypatch.setattr(snmp, "ObjectType", lambda oid: oid)
    return engines


@pytest.mark.parametrize("max_rows,complete,batches", [(30, False, [25, 5]), (60, True, [25, 25, 10])])
def test_get_batches_caps_rows_and_reports_truncation(monkeypatch, max_rows, complete, batches):
    engines = _transport(monkeypatch)
    calls = []
    async def get(*args):
        requested = args[4:]
        calls.append(len(requested))
        return None, 0, 0, [(oid, ROW_VALUE) for oid in requested] + [(OID + ".999", SECRET)]
    monkeypatch.setattr(snmp, "get_cmd", get)
    rows = asyncio.run(diagnostic._get_rows(CONFIG, OID, [str(i) for i in range(1, 61)], 1, max_rows=max_rows))
    assert len(rows) == max_rows
    assert rows.complete is complete
    assert calls == batches
    assert "999" not in rows
    assert diagnostic._safe_errors(None, rows) == ([] if complete else ["row_limit"])
    assert engines[0].closes == 1


@pytest.mark.parametrize("sentinel", [EndOfMibView(), NoSuchInstance(), NoSuchObject()])
def test_get_unsupported_values_are_incomplete(monkeypatch, sentinel):
    engines = _transport(monkeypatch)
    async def get(*args):
        return None, 0, 0, [(OID + ".1", sentinel)]
    monkeypatch.setattr(snmp, "get_cmd", get)
    rows = asyncio.run(diagnostic._get_rows(CONFIG, OID, ["1"], 1))
    assert rows == {} and rows.complete is False
    assert diagnostic._safe_errors(None, rows) == ["incomplete"]
    assert engines[0].closes == 1


@pytest.mark.parametrize("kind", ["get", "bulk"])
@pytest.mark.parametrize("ending", ["deadline", "cancel", "transport", "snmp"])
def test_partial_reads_close_engines_preserve_rows_and_redact_errors(monkeypatch, kind, ending):
    engines = _transport(monkeypatch)
    started = asyncio.Event()
    cleaned = []
    async def finish():
        started.set()
        if ending == "transport":
            raise OSError(SECRET + ROW_VALUE)
        if ending == "snmp":
            raise RuntimeError(SECRET + ROW_VALUE)
        await asyncio.Event().wait()
    async def get(*args):
        if args[4] == OID + ".1":
            return None, 0, 0, [(oid, ROW_VALUE) for oid in args[4:]]
        await finish()
    async def bulk(*args, **kwargs):
        try:
            yield None, 0, 0, [(OID + ".1", ROW_VALUE)]
            await finish()
        finally:
            cleaned.append(True)
    monkeypatch.setattr(snmp, "get_cmd", get)
    monkeypatch.setattr(snmp, "bulk_walk_cmd", bulk)
    async def run():
        operation = (diagnostic._get_rows(CONFIG, OID, [str(i) for i in range(1, 27)], 0.02)
                     if kind == "get" else snmp._walk_table(CONFIG, OID, table_timeout=0.02))
        task = asyncio.create_task(operation)
        if ending == "cancel":
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as caught:
                await task
        else:
            with pytest.raises(snmp._PartialWalkError) as caught:
                await asyncio.wait_for(task, 1)
        assert len(caught.value.rows) == (25 if kind == "get" else 1)
        if ending != "cancel":
            report = diagnostic._report(HOST, OID, 0.1, caught.value.rows, caught.value)
            expected = {"deadline": "table_deadline", "transport": "transport_error", "snmp": "snmp_error"}
            assert report["errors"] == [expected[ending]]
            assert SECRET not in json.dumps(report) and ROW_VALUE not in json.dumps(report)
    asyncio.run(run())
    assert engines[0].closes == 1
    if kind == "bulk":
        assert cleaned == [True]


def test_bulk_custom_limits_and_default_parameters_are_preserved(monkeypatch):
    engines = _transport(monkeypatch)
    repetitions = []
    async def bulk(*args, **kwargs):
        repetitions.append(args[5])
        assert kwargs == {"lexicographicMode": False}
        yield None, 0, 0, [(OID + f".{i}", ROW_VALUE) for i in range(1, 6)]
    monkeypatch.setattr(snmp, "bulk_walk_cmd", bulk)
    capped = asyncio.run(snmp._walk_table(CONFIG, OID, max_rows=2, table_timeout=0.5, max_repetitions=3))
    default = asyncio.run(snmp._walk_table(CONFIG, OID))
    assert len(capped) == 2 and capped.complete is False
    assert diagnostic._safe_errors(None, capped) == ["row_limit"]
    assert len(default) == 5 and default.complete is True
    assert repetitions == [3, 25]
    assert all(engine.closes == 1 for engine in engines)


@pytest.mark.parametrize("kwargs", [
    {"table_timeout": value} for value in (0, -1, float("nan"), float("inf"), 121, True, "1")
] + [
    {"max_repetitions": value} for value in (0, -1, 101, True, 1.5)
] + [
    {"max_rows": value} for value in (0, -1, 4097, True, 1.5)
])
def test_bulk_invalid_limits_fail_before_engine_creation(monkeypatch, kwargs):
    engines = _transport(monkeypatch)
    with pytest.raises(ValueError):
        asyncio.run(snmp._walk_table(CONFIG, OID, **kwargs))
    assert engines == []


@pytest.mark.parametrize("indexes,timeout,max_rows", [
    ([], 1, 1), (["secret-index"], 1, 1), (["2147483648"], 1, 1),
    (["1"], float("nan"), 1), (["1"], 0, 1), (["1"], 1, 0), (["1"], 1, True),
    (["1"], True, 1), (["1"], "1", 1),
])
def test_get_invalid_inputs_fail_before_engine_creation(monkeypatch, indexes, timeout, max_rows):
    engines = _transport(monkeypatch)
    with pytest.raises((ValueError, argparse.ArgumentTypeError)):
        asyncio.run(diagnostic._get_rows(CONFIG, OID, indexes, timeout, max_rows=max_rows))
    assert engines == []


def _args(**overrides):
    return SimpleNamespace(**({"mode": "metrics", "oid": None, "deadline": 1,
                              "table_timeout": 0.5, "max_rows": 64, "max_repetitions": 5} | overrides))


def test_probe_is_sequential_uses_total_deadline_and_emits_only_safe_fields(monkeypatch, capsys):
    calls, ticks = [], [0.0]
    monkeypatch.setattr(diagnostic.time, "monotonic", lambda: ticks[0])
    async def walk(config, oid, **kwargs):
        calls.append((oid, kwargs))
        ticks[0] += 0.4
        await asyncio.sleep(0)
        return {"secret-index": ROW_VALUE}
    monkeypatch.setattr(snmp, "_walk_table", walk)
    assert asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(), _args())) == 1
    assert len(calls) == 3
    assert [call[1]["table_timeout"] for call in calls] == pytest.approx([0.5, 0.5, 0.2])
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(reports) == 4 and reports[-1]["errors"] == ["table_deadline"]
    assert all(set(report) == {"source_ip", "oid", "elapsed_seconds", "row_count", "complete", "errors"}
               for report in reports)
    assert SECRET not in json.dumps(reports) and ROW_VALUE not in json.dumps(reports)


@pytest.mark.parametrize("mode", ["metrics", "inventory", "get"])
def test_probe_first_transport_failure_stops_without_hammering(monkeypatch, capsys, mode):
    calls = []
    async def fail(*args, **kwargs):
        calls.append(True)
        raise OSError(SECRET + ROW_VALUE)
    monkeypatch.setattr(snmp, "_walk_table", fail)
    monkeypatch.setattr(diagnostic, "_get_rows", fail)
    assert asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(("1",)), _args(mode=mode))) == 1
    assert calls == [True]
    report = json.loads(capsys.readouterr().out)
    assert report["errors"] == ["transport_error"]
    assert SECRET not in json.dumps(report) and ROW_VALUE not in json.dumps(report)


def test_probe_uses_get_for_saved_indexes_and_zero_for_scalar(monkeypatch, capsys):
    calls = []
    async def get(config, oid, indexes, timeout, **kwargs):
        calls.append((oid, indexes, kwargs["max_rows"]))
        return {index: ROW_VALUE for index in indexes}
    monkeypatch.setattr(diagnostic, "_get_rows", get)
    assert asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(("1", "7")), _args(mode="get"))) == 0
    assert len(calls) == len(snmp.FAST_TABLE_OIDS)
    assert all(indexes == (["0"] if oid == snmp.FAST_TABLE_OIDS["sys_uptime"] else ["1", "7"])
               and max_rows == 64 for oid, indexes, max_rows in calls)
    assert ROW_VALUE not in capsys.readouterr().out


def test_get_scalar_does_not_require_saved_interfaces(monkeypatch, capsys):
    async def get(config, oid, indexes, timeout, **kwargs):
        assert indexes == ["0"]
        return {"0": ROW_VALUE}
    monkeypatch.setattr(diagnostic, "_get_rows", get)
    args = _args(mode="get", oid=[snmp.FAST_TABLE_OIDS["sys_uptime"]])
    assert asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(), args)) == 0
    assert json.loads(capsys.readouterr().out)["row_count"] == 1


def test_vendor_oid_requires_an_enterprise_component_boundary():
    definitions = diagnostic._definitions("inventory", diagnostic._SavedSource(
        sys_object_id=snmp.FS_ENTERPRISE_OID + "0.1",
    ))
    assert not any(name.startswith("fs_") for name in definitions)


def test_probe_cancellation_propagates_without_a_success_report(monkeypatch, capsys):
    started = asyncio.Event()
    async def walk(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(snmp, "_walk_table", walk)
    async def run():
        task = asyncio.create_task(diagnostic._probe(CONFIG, diagnostic._SavedSource(), _args()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert capsys.readouterr() == ("", "")


def test_redacted_incomplete_reasons_never_include_arbitrary_text():
    rows = snmp._CollectionRows({SECRET: ROW_VALUE}, complete=False, errors=[SECRET, ROW_VALUE, None])
    report = diagnostic._report(HOST, OID, 0.1, rows)
    assert report["errors"] == ["incomplete"]
    assert SECRET not in json.dumps(report) and ROW_VALUE not in json.dumps(report)


def test_unknown_oid_and_no_saved_indexes_fail_before_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid source or OID must not send packets")
    monkeypatch.setattr(snmp, "_walk_table", forbidden)
    monkeypatch.setattr(diagnostic, "_get_rows", forbidden)
    with pytest.raises(ValueError):
        asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(), _args(oid=["1.2.3"])))
    with pytest.raises(ValueError):
        asyncio.run(diagnostic._probe(CONFIG, diagnostic._SavedSource(), _args(mode="get")))


@pytest.mark.parametrize("field,value", [("--deadline", "nan"), ("--table-timeout", "inf"),
                                         ("--deadline", "121"), ("--max-rows", "4097"),
                                         ("--max-repetitions", "101"), ("--max-repetitions", "0")])
def test_cli_rejects_unbounded_limits(field, value):
    with pytest.raises(SystemExit) as caught:
        diagnostic.main(["--host", HOST, field, value])
    assert caught.value.code == 2


def test_main_redacts_arbitrary_failure_and_interruption(monkeypatch, capsys):
    monkeypatch.setattr(diagnostic, "_load_source", lambda *args: (CONFIG, diagnostic._SavedSource()))
    for error, code, expected in [(ValueError(SECRET + ROW_VALUE), 2, "diagnostic_unavailable"),
                                  (KeyboardInterrupt(SECRET), 130, "interrupted")]:
        async def fail(*args):
            raise error
        monkeypatch.setattr(diagnostic, "_probe", fail)
        assert diagnostic.main(["--host", HOST]) == code
        output = capsys.readouterr()
        assert output.err == ""
        assert SECRET not in output.out and ROW_VALUE not in output.out
        assert json.loads(output.out)["errors"] == [expected]
