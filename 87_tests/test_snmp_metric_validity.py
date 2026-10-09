from __future__ import annotations

import asyncio
import time

import pytest
from pysnmp.proto.rfc1905 import EndOfMibView, NoSuchInstance, NoSuchObject

from watch_me import snmp_live


CONFIG = snmp_live.SnmpSeedConfig(host="192.0.2.1", community="test")
OID = snmp_live.FAST_TABLE_OIDS["if_hc_in_octets"]
COUNTERS = ("in_octets", "out_octets", "in_errors", "out_errors", "in_discards", "out_discards")


def _complete_tables():
    tables = {name: {} for name in snmp_live.FAST_TABLE_OIDS}
    tables.update({
        "if_admin_status": {"1": 1}, "if_oper_status": {"1": 1},
        "if_in_octets": {"1": 100}, "if_out_octets": {"1": 200},
        "if_hc_in_octets": {"1": 1000}, "if_hc_out_octets": {"1": 2000},
        "if_in_errors": {"1": 0}, "if_out_errors": {"1": 0},
        "if_in_discards": {"1": 0}, "if_out_discards": {"1": 0},
        "if_counter_discontinuity_time": {"1": 0}, "sys_uptime": {"0": 12345},
    })
    return tables


def _fast(monkeypatch, tables):
    async def walk(config, definitions, concurrency=4):
        assert definitions is snmp_live.FAST_TABLE_OIDS
        return tables

    monkeypatch.setattr(snmp_live, "_walk_many_bounded", walk)
    return asyncio.run(snmp_live.discover_seed_metrics(CONFIG))


def _mock_full(monkeypatch, metrics, system=None, lldp=None):
    system = system if system is not None else {
        "sys_name": "seed", "sys_object_id": "1.3.6.1.4.1.999", "sys_uptime": 12345,
    }

    async def get_system(config):
        return system

    async def walk(config, definitions):
        rows = {name: {} for name in definitions}
        if definitions is snmp_live.TABLE_OIDS:
            rows.update({name: values for name, values in metrics.items() if name in definitions})
        elif definitions is snmp_live.LLDP_OIDS and lldp:
            rows.update(lldp)
        return rows

    async def management_mac(host):
        return ""

    monkeypatch.setattr(snmp_live, "_get_system", get_system)
    monkeypatch.setattr(snmp_live, "_walk_many", walk)
    monkeypatch.setattr(snmp_live, "_walk_many_optional", walk)
    monkeypatch.setattr(snmp_live, "_resolve_management_mac", management_mac)


@pytest.mark.parametrize("tables", [{}, {"sys_uptime": {"0": 12345}},
                                        {"if_counter_discontinuity_time": {"1": 0}}])
def test_empty_or_non_metric_polls_are_rejected(monkeypatch, tables):
    with pytest.raises(RuntimeError, match="No usable SNMP interface metrics"):
        _fast(monkeypatch, tables)


@pytest.mark.parametrize("value", [None, "bad", -1, 2 ** 64, True, 0.5,
                                       EndOfMibView(), NoSuchInstance(), NoSuchObject()])
def test_invalid_only_readings_are_rejected(monkeypatch, value):
    with pytest.raises(RuntimeError, match="No usable SNMP interface metrics"):
        _fast(monkeypatch, {"if_hc_in_octets": {"1": value}})


def test_missing_oid_values_stay_none_and_status_only_is_partial(monkeypatch):
    result = _fast(monkeypatch, {"if_admin_status": {"1": 1}, "if_oper_status": {"1": 2}})
    reading = result["interfaces"][0]
    assert all(reading[field] is None for field in COUNTERS)
    assert reading["admin_status"] == "up"
    assert reading["oper_status"] == "down"
    assert reading["metrics_valid"] is True
    assert reading["metrics_complete"] is False
    for field in ("counter_bits", "in_counter_bits", "out_counter_bits", "sys_uptime",
                  "if_counter_discontinuity_time", "in_sampled_at", "out_sampled_monotonic"):
        assert reading[field] is None
    assert result["metrics_collection"]["complete"] is False
    assert result["counts"]["metric_interfaces"] == 1
    assert result["counts"]["counter_interfaces"] == 0
    assert any("missing or unsupported" in error for error in result["metrics_collection"]["errors"])


def test_zero_is_a_real_counter_not_missing(monkeypatch):
    tables = _complete_tables()
    tables["if_hc_in_octets"]["1"] = 0
    tables["if_hc_out_octets"]["1"] = 0
    result = _fast(monkeypatch, tables)
    assert result["interfaces"][0]["in_octets"] == 0
    assert result["interfaces"][0]["out_octets"] == 0
    assert result["interfaces"][0]["counter_bits"] == 64
    assert result["metrics_collection"] == {"complete": True, "errors": []}


def test_explicit_unknown_status_is_an_observation_not_an_unsupported_oid(monkeypatch):
    tables = _complete_tables()
    tables["if_oper_status"]["1"] = 4
    result = _fast(monkeypatch, tables)
    assert result["interfaces"][0]["oper_status"] == "unknown"
    assert result["interfaces"][0]["metrics_valid"] is True
    assert result["metrics_collection"] == {"complete": True, "errors": []}


@pytest.mark.parametrize("hc_in,hc_out,expected_in,expected_out,bits_in,bits_out", [
    (1000, 2000, 1000, 2000, 64, 64),
    (None, None, 100, 200, 32, 32),
    (None, 2000, 100, 2000, 32, 64),
    (1000, NoSuchInstance(), 1000, 200, 64, 32),
    ("invalid", -1, 100, 200, 32, 32),
])
def test_full_and_fast_choose_identical_counter_profiles(
    monkeypatch, hc_in, hc_out, expected_in, expected_out, bits_in, bits_out,
):
    tables = _complete_tables()
    tables["if_hc_in_octets"] = {"1": hc_in}
    tables["if_hc_out_octets"] = {"1": hc_out}
    fast = _fast(monkeypatch, tables)["interfaces"][0]
    _mock_full(monkeypatch, tables)
    result = asyncio.run(snmp_live.discover_seed(CONFIG))
    full = result["device"]["interfaces"][0]
    for reading in (fast, full):
        assert reading["in_octets"] == expected_in
        assert reading["out_octets"] == expected_out
        assert reading["in_counter_bits"] == bits_in
        assert reading["out_counter_bits"] == bits_out
        assert reading["counter_bits"] == (bits_in if bits_in == bits_out else None)
        assert reading["metrics_complete"] is True
    assert result["metrics_collection"] == {"complete": True, "errors": []}


def test_unusable_rows_are_filtered_without_discarding_valid_interfaces(monkeypatch):
    tables = _complete_tables()
    tables["if_hc_in_octets"].update({"2": NoSuchObject(), "0": 100, "1.2": 100})
    result = _fast(monkeypatch, tables)
    assert [reading["if_index"] for reading in result["interfaces"]] == ["1"]
    assert result["counts"] == {
        "interfaces": 1, "metric_interfaces": 1, "counter_interfaces": 1, "rejected_interfaces": 3,
    }
    assert result["metrics_collection"]["complete"] is False


def test_full_name_only_inventory_is_not_a_successful_metrics_collection(monkeypatch):
    _mock_full(monkeypatch, {"if_name": {"1": "port1"}}, system={"sys_name": "seed"})
    result = asyncio.run(snmp_live.discover_seed(CONFIG))
    reading = result["device"]["interfaces"][0]
    assert result["device"]["status"] == "unknown"
    assert reading["metrics_valid"] is False
    assert all(reading[field] is None for field in COUNTERS)
    assert reading["if_high_speed"] is None
    assert result["counts"]["metric_interfaces"] == 0
    assert result["metrics_collection"]["complete"] is False
    assert result["topology_collection"]["complete"] is True


def test_full_empty_inventory_keeps_topology_contract_but_marks_no_metrics(monkeypatch):
    _mock_full(monkeypatch, {})
    result = asyncio.run(snmp_live.discover_seed(CONFIG))
    assert result["device"]["interfaces"] == []
    assert result["device"]["status"] == "unknown"
    assert result["metrics_collection"]["complete"] is False
    assert result["counts"]["metric_interfaces"] == 0


def test_unmeasured_neighbor_error_counters_are_unknown(monkeypatch):
    _mock_full(monkeypatch, _complete_tables(), lldp={"remote_sys_name": {"3.1.1": "neighbor"}})
    result = asyncio.run(snmp_live.discover_seed(CONFIG))
    reading = result["candidates"][0]["interfaces"][0]
    assert all(reading[field] is None for field in COUNTERS if field in reading)


def test_completion_and_directional_observation_times_are_not_import_times(monkeypatch):
    tables = _complete_tables()
    for name, values in list(tables.items()):
        table = snmp_live._CollectionRows(values)
        table.sampled_at, table.sampled_monotonic = 1000.0, 10.0
        tables[name] = table
    tables["if_hc_in_octets"].observations = {"1": (997.0, 7.0)}
    tables["if_hc_out_octets"].observations = {"1": (998.0, 8.0)}
    tables["if_counter_discontinuity_time"]["1"] = 55
    tables["if_counter_discontinuity_time"].sampled_at = 1005.0
    tables["if_counter_discontinuity_time"].sampled_monotonic = 15.0
    result = _fast(monkeypatch, tables)
    reading = result["interfaces"][0]
    assert result["sampled_at"] == reading["sampled_at"] == 1005.0
    assert result["sampled_monotonic"] == reading["sampled_monotonic"] == 15.0
    assert reading["in_sampled_at"] == 997.0
    assert reading["in_sampled_monotonic"] == 7.0
    assert reading["out_sampled_at"] == 998.0
    assert reading["out_sampled_monotonic"] == 8.0
    assert reading["sys_uptime"] == 12345
    assert reading["if_counter_discontinuity_time"] == reading["counter_discontinuity_time"] == 55
    _mock_full(monkeypatch, tables)
    full = asyncio.run(snmp_live.discover_seed(CONFIG))
    assert full["sampled_at"] == full["device"]["interfaces"][0]["sampled_at"] == 1005.0
    assert full["sampled_monotonic"] == 15.0


def test_32_bit_fallback_uses_its_own_observation_time(monkeypatch):
    tables = _complete_tables()
    tables["if_hc_in_octets"] = {}
    tables["if_in_octets"] = snmp_live._CollectionRows({"1": 100}, observations={"1": (1000.0, 20.0)})
    reading = _fast(monkeypatch, tables)["interfaces"][0]
    assert reading["in_counter_bits"] == 32
    assert reading["in_sampled_at"] == 1000.0
    assert reading["in_sampled_monotonic"] == 20.0


def test_partial_walk_measurements_and_diagnostics_are_preserved(monkeypatch):
    tables = _complete_tables()
    tables["if_hc_in_octets"] = snmp_live._CollectionRows(
        {"1": 1000}, complete=False, errors=["timeout"], observations={"1": (1000.0, 20.0)},
    )
    result = _fast(monkeypatch, tables)
    assert result["interfaces"][0]["in_octets"] == 1000
    assert result["interfaces"][0]["in_sampled_monotonic"] == 20.0
    assert result["metrics_collection"]["complete"] is False
    assert "metrics.if_hc_in_octets: timeout" in result["metrics_collection"]["errors"]


def test_renamed_or_updated_device_keeps_seed_and_interface_identity(monkeypatch):
    system = {"sys_name": "old name", "sys_object_id": "1.3.6.1.4.1.999", "sys_uptime": 1}
    _mock_full(monkeypatch, _complete_tables(), system)
    before = asyncio.run(snmp_live.discover_seed(CONFIG))["device"]
    system.update(sys_name="new name", sys_object_id="1.3.6.1.4.1.999.2")
    after = asyncio.run(snmp_live.discover_seed(CONFIG))["device"]
    assert after["name"] == "new name"
    assert before["id"] == after["id"]
    assert before["interfaces"][0]["id"] == after["interfaces"][0]["id"]
    assert snmp_live._device_id("Seed.EXAMPLE.", "a", "1") == snmp_live._device_id("seed.example", "b", "2")
    assert snmp_live._device_id("192.0.2.2", "a", "1") != before["id"]


class _Engine:
    def __init__(self):
        self.closes = 0

    def close_dispatcher(self):
        self.closes += 1


def _mock_transport(monkeypatch, walk=None):
    engines = []

    def engine():
        result = _Engine()
        engines.append(result)
        return result

    async def target(config):
        return object()

    monkeypatch.setattr(snmp_live, "SnmpEngine", engine)
    monkeypatch.setattr(snmp_live, "_target", target)
    if walk is not None:
        monkeypatch.setattr(snmp_live, "bulk_walk_cmd", walk)
    return engines


@pytest.mark.parametrize("ending", ["success", "failure", "deadline", "row_cap"])
def test_owned_walk_engine_closes_on_every_exit(monkeypatch, ending):
    closed = []

    async def walk(*args, **kwargs):
        try:
            yield None, 0, 0, [(OID + ".1", 10)]
            if ending == "failure":
                yield "timeout", 0, 0, []
            elif ending == "deadline":
                await asyncio.Event().wait()
        finally:
            closed.append(True)

    engines = _mock_transport(monkeypatch, walk)
    monkeypatch.setattr(snmp_live, "MANDATORY_TABLE_TIMEOUT", 0.01)
    before_wall, before_mono = time.time(), time.monotonic()
    if ending in {"failure", "deadline"}:
        with pytest.raises(snmp_live._PartialWalkError, match="timeout") as caught:
            asyncio.run(snmp_live._walk_table(CONFIG, OID))
        rows = caught.value.rows
    else:
        rows = asyncio.run(snmp_live._walk_table(CONFIG, OID, max_rows=1 if ending == "row_cap" else 4096))
    assert rows == {"1": 10}
    assert rows.observations["1"][0] >= before_wall
    assert rows.observations["1"][1] >= before_mono
    assert rows.sampled_at <= time.time()
    assert rows.sampled_monotonic <= time.monotonic()
    if ending == "row_cap":
        assert rows.complete is False
    assert len(engines) == 1 and engines[0].closes == 1
    assert closed == [True]


def test_walk_does_not_close_borrowed_engine(monkeypatch):
    async def walk(*args, **kwargs):
        yield None, 0, 0, [(OID + ".1", 10)]

    engines = _mock_transport(monkeypatch, walk)
    borrowed = _Engine()
    asyncio.run(snmp_live._walk_table(CONFIG, OID, snmp_engine=borrowed, transport_target=object()))
    assert borrowed.closes == 0
    assert engines == []


def test_mandatory_walk_default_row_cap_closes_engine_and_marks_incomplete(monkeypatch):
    async def walk(*args, **kwargs):
        yield None, 0, 0, [(OID + f".{index}", 10) for index in range(1, 4098)]

    engines = _mock_transport(monkeypatch, walk)
    rows = asyncio.run(snmp_live._walk_table(CONFIG, OID))
    assert len(rows) == snmp_live.MANDATORY_MAX_ROWS == 4096
    assert rows.complete is False
    assert rows.errors == ["max_rows=4096 reached"]
    assert engines[0].closes == 1


def test_external_walk_cancellation_propagates_after_engine_cleanup(monkeypatch):
    started = asyncio.Event()

    async def walk(*args, **kwargs):
        yield None, 0, 0, [(OID + ".1", 10)]
        started.set()
        await asyncio.Event().wait()

    engines = _mock_transport(monkeypatch, walk)

    async def cancel():
        task = asyncio.create_task(snmp_live._walk_table(CONFIG, OID))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as caught:
            await task
        assert caught.value.rows == {"1": 10}

    asyncio.run(cancel())
    assert engines[0].closes == 1


@pytest.mark.parametrize("bounded", [False, True])
def test_required_collection_total_deadline_is_bounded(monkeypatch, bounded):
    closed = []

    async def walk(*args, **kwargs):
        try:
            yield None, 0, 0, [(OID + ".1", 10)]
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    engines = _mock_transport(monkeypatch, walk)
    monkeypatch.setattr(snmp_live, "MANDATORY_COLLECTION_TIMEOUT", 0.01)
    definitions = {"one": OID, "two": OID}
    if bounded:
        rows = asyncio.run(snmp_live._walk_many_bounded(CONFIG, definitions, concurrency=1))
        assert rows["one"] == {"1": 10}
        assert rows["two"] == {}
        assert all(not table.complete for table in rows.values())
        assert all("collection deadline" in table.errors for table in rows.values())
        assert rows["one"].observations["1"][1] > 0
    else:
        with pytest.raises(TimeoutError):
            asyncio.run(snmp_live._walk_many(CONFIG, definitions))
    assert closed == [True]
    assert len(engines) == 1 and engines[0].closes == 1


def test_shared_collection_retains_failed_column_without_faking_success(monkeypatch):
    async def walk(*args, **kwargs):
        yield None, 0, 0, [(OID + ".1", 10)]
        yield "timeout", 0, 0, []

    engines = _mock_transport(monkeypatch, walk)
    tables = asyncio.run(snmp_live._walk_many_bounded(CONFIG, {"in": OID, "out": OID}))
    assert all(rows == {"1": 10} and not rows.complete for rows in tables.values())
    assert all(rows.errors == ["timeout"] for rows in tables.values())
    assert len(engines) == 1 and engines[0].closes == 1


def test_shared_collection_external_cancellation_closes_engine_and_propagates(monkeypatch):
    started = asyncio.Event()

    async def walk(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()
        yield

    engines = _mock_transport(monkeypatch, walk)

    async def cancel():
        task = asyncio.create_task(snmp_live._walk_many_bounded(CONFIG, {"in": OID}))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert engines[0].closes == 1


@pytest.mark.parametrize("method", ["walk", "system", "shared"])
def test_target_failure_still_closes_owned_engine(monkeypatch, method):
    engines = _mock_transport(monkeypatch)

    async def target(config):
        raise OSError("target failed")

    monkeypatch.setattr(snmp_live, "_target", target)
    collection = {
        "walk": lambda: snmp_live._walk_table(CONFIG, OID),
        "system": lambda: snmp_live._get_system(CONFIG),
        "shared": lambda: snmp_live._walk_many_bounded(CONFIG, {"in": OID}),
    }[method]
    with pytest.raises((OSError, RuntimeError), match="target failed"):
        asyncio.run(collection())
    assert engines[0].closes == 1


@pytest.mark.parametrize("uptime", [None, NoSuchInstance(), 0, 12345])
def test_system_get_maps_uptime_by_oid_and_closes_engine(monkeypatch, uptime):
    engines = _mock_transport(monkeypatch)

    async def get(*args, **kwargs):
        values = [(snmp_live.SYSTEM_OIDS["sys_name"], "seed")]
        if uptime is not None:
            values.insert(0, (snmp_live.SYSTEM_OIDS["sys_uptime"], uptime))
        return None, 0, 0, values

    monkeypatch.setattr(snmp_live, "get_cmd", get)
    result = asyncio.run(snmp_live._get_system(CONFIG))
    assert result["sys_name"] == "seed"
    assert result["sys_uptime"] == (uptime if isinstance(uptime, int) else None)
    assert engines[0].closes == 1


@pytest.mark.parametrize("ending", ["failure", "deadline", "cancel"])
def test_system_get_failure_and_cancellation_cleanup(monkeypatch, ending):
    started = asyncio.Event()
    engines = _mock_transport(monkeypatch)

    async def get(*args, **kwargs):
        if ending == "failure":
            return "timeout", 0, 0, []
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(snmp_live, "get_cmd", get)
    monkeypatch.setattr(snmp_live, "MANDATORY_TABLE_TIMEOUT", 0.01 if ending == "deadline" else 8)

    async def collect():
        task = asyncio.create_task(snmp_live._get_system(CONFIG))
        if ending == "cancel":
            await started.wait()
            task.cancel()
        with pytest.raises({"failure": RuntimeError, "deadline": TimeoutError, "cancel": asyncio.CancelledError}[ending]):
            await task

    asyncio.run(collect())
    assert engines[0].closes == 1


def test_discovery_failure_waits_for_sibling_cancellation_cleanup():
    started = asyncio.Event()
    closed = []

    async def sibling():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    async def failure():
        await started.wait()
        raise RuntimeError("collection failed")

    with pytest.raises(RuntimeError, match="collection failed"):
        asyncio.run(snmp_live._collect_all(sibling(), failure()))
    assert closed == [True]
