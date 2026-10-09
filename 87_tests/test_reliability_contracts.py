from __future__ import annotations

from copy import deepcopy
import asyncio
import json
import sqlite3
import time

import pytest

from watch_me.metrics import build_interface_metric_samples
from watch_me.persistence_merge import ConcurrentStateError
from watch_me.poller_service import PollerSupervisor
from watch_me.state import WatchMeState


def interface(identity="s-if-1", index="1", **fields):
    return {"id": identity, "if_index": index, "name": f"Ethernet{index}",
            "admin_status": "up", "oper_status": "up", "if_high_speed": 1000,
            "in_bps": 100, "out_bps": 200, **fields}


def switch(identity="s", host="192.0.2.1", **fields):
    return {"id": identity, "name": identity, "ip": host, "seed_key": f"{host}:161",
            "device_type": "switch", "status": "up", "alerting_enabled": True,
            "layout": {"x": 100, "y": 200, "locked": True, "source": "saved-map"},
            "interfaces": [interface(f"{identity}-if-1")], **fields}


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "isolated-regression-key")
    url = f"sqlite:///{tmp_path / 'watch.me.db'}"
    state = WatchMeState(None, url)
    state.devices = [switch()]
    state.persist()
    yield state, url, tmp_path / "watch.me.db"
    state.store.engine.dispose()


def test_fresh_production_database_contains_no_demo_devices(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "isolated-regression-key")
    state = WatchMeState(None, f"sqlite:///{tmp_path / 'fresh.db'}")
    assert state.mode == "live"
    assert state.devices == state.links == state.alerts == state.events == []
    state.store.engine.dispose()


def test_corrupt_persisted_state_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("not json")
    with pytest.raises(ValueError, match="refusing"):
        WatchMeState(path)


def test_independent_writers_preserve_layout_labels_and_measurements(database):
    first, url, _ = database
    second = WatchMeState(None, url)
    first.devices[0]["layout"]["x"] = 1234
    first.mac_labels["001122334455"] = {"name": "Asset", "mac": "00:11:22:33:44:55"}
    first.persist()
    second.devices[0]["interfaces"][0]["in_bps"] = 4567
    second.add_event("Poll complete")
    first.reload()
    assert first.devices[0]["layout"]["x"] == 1234
    assert first.devices[0]["interfaces"][0]["in_bps"] == 4567
    assert first.mac_labels["001122334455"]["name"] == "Asset"
    assert first.events[0]["text"] == "Poll complete"
    second.store.engine.dispose()


def test_overlapping_writes_conflict_without_overwriting(database):
    first, url, _ = database
    second = WatchMeState(None, url)
    first.devices[0]["layout"]["x"] = 500
    first.persist()
    second.devices[0]["layout"]["x"] = 900
    with pytest.raises(ConcurrentStateError, match="layout.x"):
        second.persist()
    first.reload()
    assert first.devices[0]["layout"]["x"] == 500
    second.store.engine.dispose()


def test_clear_fences_stale_inventory_and_measurements(database):
    first, url, path = database
    second = WatchMeState(None, url)
    first.clear_live_inventory()
    second.devices[0]["status"] = "down"
    with pytest.raises(ConcurrentStateError, match="cleared"):
        second.persist()
    second.reload()
    assert second.devices == []
    second.interface_history = {"s::s-if-1": [{"ts": time.time(), "in_bps": 123}]}
    second.persist()
    # A collector using the generation before clear cannot append orphan samples.
    stale = WatchMeState(None, url)
    first.clear_live_inventory()
    stale.interface_history.setdefault("s::s-if-1", []).append({"ts": time.time(), "in_bps": 456})
    with pytest.raises(ConcurrentStateError, match="cleared"):
        stale.persist()
    with sqlite3.connect(path) as conn:
        assert conn.execute("select count(*) from interface_samples").fetchone()[0] == 0
    second.store.engine.dispose()
    stale.store.engine.dispose()


def test_unchanged_rows_and_encrypted_credentials_are_not_rewritten(database):
    state, _, path = database
    state.register_seed_credentials({"key": "192.0.2.1:161", "host": "192.0.2.1", "port": 161,
                                     "version": "2c", "community": "private-fixture"})
    with sqlite3.connect(path) as conn:
        device_before = conn.execute("select updated_at from devices").fetchone()
        credential_before = conn.execute("select payload, updated_at from seed_credentials").fetchone()
    state.add_event("Unrelated edit")
    with sqlite3.connect(path) as conn:
        assert conn.execute("select updated_at from devices").fetchone() == device_before
        assert conn.execute("select payload, updated_at from seed_credentials").fetchone() == credential_before
        assert "private-fixture" not in conn.execute("select payload from app_state").fetchone()[0]


def test_history_inserts_every_interface_timestamp_not_global_watermark(database):
    state, _, path = database
    stamp = time.time() - 10
    state.interface_history = {"s::s-if-1": [{"ts": stamp, "in_bps": 1, "quality": "ok", "source": "snmp"}]}
    state.persist()
    state.interface_history["s::s-if-2"] = [{"ts": stamp - 1, "in_bps": None, "out_bps": 0, "quality": "estimated", "source": "switch-port"}]
    state.interface_history["s::s-if-1"].extend([{"ts": stamp + 1, "in_bps": 2}, {"ts": stamp + 2, "in_bps": 3}])
    state.persist()
    state.persist()
    with sqlite3.connect(path) as conn:
        assert conn.execute("select count(*) from interface_samples").fetchone()[0] == 4
    history = state.store.load_interface_history()
    sample = history["s::s-if-2"][0]
    assert sample["in_bps"] is None and sample["out_bps"] == 0
    assert sample["quality"] == "estimated" and sample["source"] == "switch-port"


def test_latest_data_uses_database_not_api_history_cache(database):
    state, url, _ = database
    api = WatchMeState(None, url)
    state.devices[0]["interfaces"][0]["sampled_at"] = time.time()
    state.record_interface_history()
    api.reload()
    assert api.interface_history == {}
    summary = api.operational_summary()["latest_data"]
    assert summary["status"] == "fresh"
    assert summary["sample_count"] == 1
    assert summary["interfaces_with_samples"] == 1
    api.store.engine.dispose()


def test_missing_live_timestamp_does_not_manufacture_history(database):
    state, _, path = database
    state.record_interface_history()
    assert state.get_device_history("s")["interfaces"][0]["samples"] == []
    with sqlite3.connect(path) as conn:
        assert conn.execute("select count(*) from interface_samples").fetchone()[0] == 0


def test_deferred_exception_does_not_persist_partial_import(database):
    state, _, _ = database
    with pytest.raises(ValueError):
        with state.deferred_persistence():
            state.devices = []
            state.persist()
            raise ValueError("invalid import")
    assert state.devices[0]["id"] == "s"


def memory_state():
    state = WatchMeState()
    state.mode = "live"
    state.devices, state.links, state.alerts, state.events = [switch()], [], [], []
    state.seeds = [{"key": "192.0.2.1:161", "status": "up"}]
    return state


def test_timeout_does_not_resolve_active_port_alert_but_recovery_does():
    state = memory_state()
    state.devices[0]["interfaces"][0].update(oper_status="down", measurement_quality="ok")
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "active"
    state.mark_live_poll_failed("timeout", "192.0.2.1:161")
    assert state.alerts[0]["state"] == "active"
    assert state.alerts[0]["quality"] == "stale"
    state.import_live_metrics({"interfaces": [{"if_index": "1", "oper_status": "up", "admin_status": "up", "in_octets": 10, "out_octets": 20}]}, "192.0.2.1:161")
    assert state.alerts[0]["state"] == "resolved"
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "resolved"
    assert state.alerts[0]["resolved_at"]


def test_error_alerts_use_deltas_not_lifetime_totals_and_keep_episodes():
    state = memory_state()
    port = state.devices[0]["interfaces"][0]
    port.update(in_errors=99999, out_errors=100000, in_error_rate=0, out_error_rate=0)
    state._sync_alerts_from_devices()
    assert state.alerts == []
    port["in_error_rate"] = 5
    state._sync_alerts_from_devices()
    state.update_alert(state.alerts[0]["id"], "ack")
    port["in_error_rate"] = 0
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "resolved"
    port["in_error_rate"] = 10
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "active"
    assert len(state.alerts[0]["episodes"]) == 1
    assert [item["state"] for item in state.alerts[0]["transitions"]] == ["active", "acknowledged", "resolved", "active"]


@pytest.mark.parametrize("kind", ["error", "discard"])
def test_timeout_does_not_reconfirm_cached_rate_alerts(kind):
    state = memory_state()
    port = state.devices[0]["interfaces"][0]
    port.update(measurement_quality="ok", **{f"in_{kind}_rate": 5, f"out_{kind}_rate": 0})
    state._sync_alerts_from_devices()
    state.mark_live_poll_failed("timeout", "192.0.2.1:161")
    assert state.alerts[0]["state"] == "active"
    assert state.alerts[0]["quality"] == "stale"
    assert all(port[field] is None for field in ("in_error_rate", "out_error_rate", "in_discard_rate", "out_discard_rate"))
    port[f"in_{kind}_rate"] = 5
    state._sync_alerts_from_devices()
    assert state.alerts[0]["quality"] == "stale"


@pytest.mark.parametrize("kind", ["error", "discard"])
def test_counter_alert_requires_both_directions_to_confirm_recovery(kind):
    state = memory_state()
    port = state.devices[0]["interfaces"][0]
    port.update(measurement_quality="ok", **{f"in_{kind}_rate": 5, f"out_{kind}_rate": 0})
    state._sync_alerts_from_devices()
    port.update(**{f"in_{kind}_rate": 0, f"out_{kind}_rate": None})
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "active"
    assert state.alerts[0]["quality"] == "stale"
    port[f"out_{kind}_rate"] = 0
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "resolved"


def test_smc_import_preserves_observation_time_in_history():
    state = memory_state()
    stamp = time.time() - 45
    host = {"id": "smc-host", "name": "Media host", "status": "up", "sampled_at": stamp,
            "interfaces": [{"id": "smc-host-if-1", "name": "Ethernet", "sampled_at": stamp - 1}]}
    state.import_smc_discovery({"device": host}, "smc:test", record_event=False)
    sample = state.get_device_history("smc-host")["interfaces"][0]["samples"][0]
    assert sample["ts"] == stamp - 1


def test_supervisor_restarts_only_owned_overdue_worker(monkeypatch, tmp_path):
    state = memory_state()
    state.settings["polling"]["metrics_cycle_timeout_seconds"] = 60
    state.poll_runs = [{"id": "stalled", "source": "external-metrics", "status": "running",
                        "started_at_ts": time.time() - 100}]
    supervisor = PollerSupervisor(state, tmp_path)

    class Process:
        pid = 12345
        returncode = None

    old, replacement = Process(), Process()
    stopped = []

    async def stop(process):
        stopped.append(process)
        process.returncode = 0

    async def start(*args, **kwargs):
        assert kwargs["cwd"] == tmp_path
        return replacement

    supervisor._process = old
    monkeypatch.setattr(supervisor, "_stop_process", stop)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    asyncio.run(supervisor._ensure_running())
    assert stopped == [old]
    assert supervisor._process is replacement
    state.poll_runs[0]["started_at_ts"] = time.time()
    asyncio.run(supervisor._ensure_running())
    assert stopped == [old]


def test_supervisor_does_not_take_ownership_of_manual_worker(monkeypatch, tmp_path):
    state = memory_state()
    state.settings["polling"].update(external_poller_status="polling", external_poller_pid=23456)
    supervisor = PollerSupervisor(state, tmp_path)
    monkeypatch.setattr("watch_me.poller_service._pid_is_alive", lambda value: value == 23456)

    async def forbidden(*args, **kwargs):
        pytest.fail("Manual worker must not be replaced")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    asyncio.run(supervisor._ensure_running())
    assert supervisor._process is None


@pytest.mark.parametrize("source,expected", [("external-metrics", 45), ("external-inventory", 150), ("manual", 150), ("LLDP discovery", 150)])
def test_monitoring_deadlines_match_poller_configuration(source, expected):
    from watch_me.poller import _cycle_timeout_seconds
    state = memory_state()
    state.settings["polling"].update(metrics_cycle_timeout_seconds=45, inventory_cycle_timeout_seconds=150)
    inventory = source != "external-metrics"
    assert state._poll_deadline_seconds(source) == _cycle_timeout_seconds(state, inventory) == expected


def test_lightweight_state_retains_full_durable_history_without_full_cache(database):
    state, url, _ = database
    worker = WatchMeState(None, url, load_history=False)
    stamp = time.time() - 30
    for offset in range(3):
        worker.devices[0]["interfaces"][0]["sampled_at"] = stamp + offset
        worker.record_interface_history()
    assert len(worker.interface_history["s::s-if-1"]) == 1
    api = WatchMeState(None, url, load_history=False)
    assert api.interface_history == {}
    history = api.get_device_history("s")
    assert [sample["ts"] for sample in history["interfaces"][0]["samples"]] == [stamp, stamp + 1, stamp + 2]
    api.reload()
    assert api.interface_history == {}
    assert len(api.store.load_interface_history(device_id="s")["s::s-if-1"]) == 3
    assert api.store.load_interface_history(device_id="another-device") == {}
    worker.store.engine.dispose()
    api.store.engine.dispose()


@pytest.mark.parametrize("reverse_port,reciprocal", [(" gigAethernet0/28 ", True), ("GigaEthernet0/27", False)])
def test_reciprocal_lldp_can_match_actual_port_labels_without_interface_ids(reverse_port, reciprocal):
    state = memory_state()
    state.devices.append(switch("t", "192.0.2.2"))
    state.links = [
        {"id": "forward", "from": "s", "to": "t", "status": "confirmed", "evidence": "LLDP one side",
         "local_port": "GigaEthernet0/28", "remote_port": "TGigaEthernet0/25"},
        {"id": "reverse", "from": "t", "to": "s", "status": "confirmed", "evidence": "LLDP one side",
         "local_port": "TGigaEthernet0/25", "remote_port": reverse_port},
    ]
    state._confirm_reciprocal_links()
    assert all((link["evidence"] == "LLDP both sides") == reciprocal for link in state.links)


@pytest.mark.parametrize("kind", ["endpoint", "segment", "pending"])
def test_equivalent_auto_observations_preserve_identity_layout_and_links(kind):
    state = memory_state()
    old = {"id": "original", "name": "Asset", "seed_key": "192.0.2.1:161",
           "status": "pending" if kind == "pending" else "observed",
           "device_type": "endpoint" if kind == "pending" else kind,
           "observed_source": "LLDP" if kind == "pending" else "PORT-DESCRIPTION",
           "observed_local_port": "GigaEthernet0/3", "chassis_id": "00:11:22:33:44:55" if kind == "pending" else "",
           "layout": {"x": 123, "y": 456, "locked": False, "source": "saved-map"},
           "interfaces": [interface("original-port")]}
    newer = deepcopy(old)
    newer.update(id="rediscovered", name="New observation", layout={"x": 0, "y": 0})
    newer["interfaces"][0]["id"] = "rediscovered-port"
    state.devices.extend([old, newer])
    state.links = [{"id": "new-link", "from": "s", "to": "rediscovered", "from_interface": "s-if-1",
                    "to_interface": "rediscovered-port", "local_port": "GigaEthernet0/3"}]
    assert state._deduplicate_equivalent_observations()
    assert [d["id"] for d in state.devices] == ["s", "original"]
    assert state.devices[-1]["layout"] == old["layout"]
    assert state.links[0]["to"] == "original" and state.links[0]["to_interface"] == "original-port"
    assert not state._deduplicate_equivalent_observations()


def test_port_observation_deduplication_preserves_distinct_port_components():
    state = memory_state()
    for identifier, port in (("a", "eth1/23"), ("b", "eth12/3")):
        state.devices.append({"id": identifier, "status": "observed", "device_type": "endpoint",
                              "seed_key": "192.0.2.1:161", "observed_source": "PORT-DESCRIPTION",
                              "observed_local_port": port, "interfaces": []})
    assert not state._deduplicate_equivalent_observations()
    assert len(state.devices) == 3


def test_resolving_a_neighbor_never_moves_an_existing_saved_seed():
    state = memory_state()
    state.devices[0]["chassis_id"] = "00:11:22:33:44:55"
    saved = deepcopy(state.devices[0]["layout"])
    state.devices.append({"id": "pending", "status": "pending", "chassis_id": "00:11:22:33:44:55",
                          "layout": {"x": 900, "y": 1000, "source": "saved-map"}, "interfaces": []})
    assert state._deduplicate_resolved_pending_devices()
    assert state.devices[0]["layout"] == saved


@pytest.mark.parametrize("missing", ["interface", "admin_status"])
def test_missing_interface_or_admin_status_cannot_resolve_a_port_alarm(missing):
    state = memory_state()
    state.devices[0]["interfaces"][0]["oper_status"] = "down"
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "active"
    if missing == "interface":
        state.devices[0]["interfaces"] = []
    else:
        state.devices[0]["interfaces"][0]["admin_status"] = "unknown"
    state._sync_alerts_from_devices()
    assert state.alerts[0]["state"] == "active"
    assert state.alerts[0]["quality"] == "stale"


def test_empty_or_invalid_metrics_cannot_mark_device_up_or_restamp():
    state = memory_state()
    state.mark_live_poll_failed("timeout", "192.0.2.1:161")
    stamp = state.devices[0]["interfaces"][0]["sampled_at"]
    for readings in ([], [{"if_index": "1", "metrics_valid": False}], [{"if_index": "1"}]):
        with pytest.raises(ValueError):
            state.import_live_metrics({"interfaces": readings}, "192.0.2.1:161")
    assert state.devices[0]["status"] == "unknown"
    assert state.devices[0]["interfaces"][0]["sampled_at"] == stamp


def test_unmatched_interfaces_clear_old_counters_and_rates():
    state = memory_state()
    state.devices[0]["interfaces"].append(interface("s-if-2", "2", in_octets=1000, out_octets=2000))
    result = state.import_live_metrics({"interfaces": [{"if_index": "1", "in_octets": 10, "out_octets": 20}]}, "192.0.2.1:161")
    missing = state.devices[0]["interfaces"][1]
    assert missing["in_octets"] is None and missing["in_bps"] is None
    assert missing["measurement_quality"] == "missing"
    assert result["metrics_complete"] is False
    assert state.devices[0]["metrics_collection"]["complete"] is False
    assert state.seeds[0]["metrics_collection"]["complete"] is False
    assert "without measurements" in state.seeds[0]["metrics_collection"]["errors"][0]


def test_rate_timing_reset_and_counter_width():
    state = memory_state()
    device, port = state.devices[0], state.devices[0]["interfaces"][0]
    device["sys_uptime"] = 1000
    port.update(in_octets=100, out_octets=200, in_counter_bits=64, out_counter_bits=64,
                counter_discontinuity_time=0, sampled_monotonic=10, in_sampled_monotonic=10, out_sampled_monotonic=12)
    state._calculate_live_rates(device)
    assert port["in_bps"] is None
    port.update(in_octets=200, out_octets=400, sampled_monotonic=20, in_sampled_monotonic=20, out_sampled_monotonic=32)
    state._calculate_live_rates(device)
    assert port["in_bps"] == 80 and port["out_bps"] == 80
    device["sys_uptime"] = 10
    port.update(in_octets=250, out_octets=450, sampled_monotonic=40)
    state._calculate_live_rates(device)
    assert port["in_bps"] is None and port["measurement_quality"] == "discontinuity"
    device["sys_uptime"] = 20
    port.update(in_counter_bits=32, out_counter_bits=32, sampled_monotonic=50)
    state._calculate_live_rates(device)
    assert port["in_bps"] is None


def test_counter32_ambiguous_long_interval_cannot_create_rate():
    state = memory_state()
    device, port = state.devices[0], state.devices[0]["interfaces"][0]
    device["sys_uptime"] = 1000
    port.update(in_octets=100, out_octets=200, counter_bits=32, counter_discontinuity_time=0, sampled_monotonic=10)
    state._calculate_live_rates(device)
    port.update(in_octets=200, out_octets=300, sampled_monotonic=50)
    state._calculate_live_rates(device)
    assert port["in_bps"] is None and port["measurement_quality"] == "ambiguous-counter"


@pytest.mark.parametrize("missing", ["uptime", "discontinuity", "both"])
def test_rate_verification_requires_continuity_metadata_on_both_samples(missing):
    state = memory_state()
    device, port = state.devices[0], state.devices[0]["interfaces"][0]
    device["sys_uptime"] = None if missing in {"uptime", "both"} else 1000
    port.update(in_octets=100, out_octets=100, counter_bits=64, sampled_monotonic=10,
                counter_discontinuity_time=None if missing in {"discontinuity", "both"} else 0)
    state._calculate_live_rates(device)
    device["sys_uptime"] = 1001
    port.update(in_octets=200, out_octets=200, sampled_monotonic=20, counter_discontinuity_time=0)
    state._calculate_live_rates(device)
    assert port["in_bps"] == 80
    assert port["measurement_quality"] == "unverified"
    device["sys_uptime"] = 1002
    port.update(in_octets=300, out_octets=300, sampled_monotonic=30)
    state._calculate_live_rates(device)
    assert port["measurement_quality"] == "ok"


def test_shared_port_is_not_attributed_to_individual_endpoints():
    state = memory_state()
    for identity in ("e1", "e2"):
        state.devices.append({"id": identity, "device_type": "endpoint", "status": "observed",
                              "interfaces": [interface(f"{identity}-port")], "observed_port_mac_count": 2})
        state.links.append({"id": f"l-{identity}", "from": "s", "to": identity, "from_interface": "s-if-1", "to_interface": f"{identity}-port"})
    state.devices[0]["interfaces"][0]["sampled_at"] = time.time()
    state._propagate_endpoint_port_traffic()
    state.record_interface_history()
    for device in state.devices[1:]:
        assert device["interfaces"][0]["in_bps"] is None
        assert device["observed_traffic"]["switch_in_bps"] == 100
        sample = state.get_device_history(device["id"])["interfaces"][0]["samples"][0]
        assert sample["shared_port"] and sample["source"] == "switch-port"


def test_fdb_reciprocity_never_becomes_lldp_and_ports_must_match():
    state = memory_state()
    state.devices.append(switch("b", "192.0.2.2"))
    pair = [{"id": "ab", "from": "s", "to": "b", "from_interface": "s-if-1", "to_interface": "b-if-1", "status": "observed", "evidence": "MAC table"},
            {"id": "ba", "from": "b", "to": "s", "from_interface": "b-if-1", "to_interface": "s-if-1", "status": "observed", "evidence": "MAC table"}]
    state.links = pair
    state._confirm_reciprocal_links()
    assert all(item["evidence"] == "MAC table" for item in state.links)
    for item in pair:
        item.update(evidence="LLDP one side", status="pending")
    pair[1]["to_interface"] = "s-if-2"
    state._confirm_reciprocal_links()
    assert all(item["evidence"] != "LLDP both sides" for item in pair)
    pair[1]["to_interface"] = "s-if-1"
    state._confirm_reciprocal_links()
    assert all(item["reciprocal_ports_verified"] for item in pair)


def test_hostname_does_not_override_conflicting_chassis_identity():
    state = memory_state()
    existing = switch(chassis_id="00:11:22:33:44:55")
    candidate = {"id": "new", "name": "s", "lldp_sys_name": "s", "chassis_id": "00:11:22:33:44:66"}
    assert state._find_existing_device_id(candidate, {"s": existing}) is None


def test_seed_rename_keeps_ids_interfaces_and_saved_positions():
    state = memory_state()
    fresh = switch("new-id", name="Renamed", layout={"x": 0, "y": 0, "source": "manual"})
    state.import_live_discovery({"device": fresh, "candidates": [], "links": [], "system": {},
                                "counts": {"interfaces": 1, "lldp_candidates": 0}}, "192.0.2.1:161")
    assert len(state.devices) == 1 and state.devices[0]["id"] == "s"
    assert state.devices[0]["interfaces"][0]["id"] == "s-if-1"
    assert state.devices[0]["layout"]["x"] == 100


def test_metric_samples_have_provenance_and_reject_nonfinite_values():
    state = memory_state()
    port = state.devices[0]["interfaces"][0]
    port.update(in_bps=float("nan"), out_bps=0, measurement_source="switch-port", measurement_quality="estimated")
    samples = build_interface_metric_samples(state.metric_catalog_details, state.devices[0], port, time.time())
    assert not any(item["metric"] == "interface.in_bps" for item in samples)
    out = next(item for item in samples if item["metric"] == "interface.out_bps")
    assert out["quality"] == "estimated" and out["source"] == "switch-port" and out["value_float"] == 0


def test_heartbeat_does_not_make_stalled_or_stale_collection_healthy():
    state = memory_state()
    state.settings["polling"].update(external_poller_last_seen_ts=time.time(), external_poller_status="polling")
    state.poll_runs = [{"status": "running", "source": "scheduled metrics", "started_at_ts": time.time() - 400}]
    health = state.operational_summary()["poll_health"]
    assert health["poller_alive"] and health["progress_overdue"] and health["status"] == "down"
    state.poll_runs = [{"status": "succeeded", "started_at_ts": time.time() - 400, "duration_ms": 1000}]
    assert state.operational_summary()["poll_health"]["collection_stale"]
    assert state.operational_summary()["poll_health"]["status"] != "ok"
