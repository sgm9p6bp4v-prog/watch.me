from __future__ import annotations

import asyncio
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import time
from unittest.mock import patch

import pytest

from watch_me.state import WatchMeState


def seed(identity="switch", host="192.0.2.165"):
    return {
        "id": identity, "name": identity, "ip": host, "seed_key": f"{host}:161",
        "device_type": "switch", "alerting_enabled": True, "status": "up",
        "interfaces": [{"id": f"{identity}-if-28", "name": "TGigaEthernet0/28", "if_index": "192",
                        "admin_status": "up", "oper_status": "down", "measurement_quality": "ok",
                        "sampled_at": time.time() - 300, "in_bps": 123, "out_bps": 456,
                        "in_error_rate": 2, "out_error_rate": 0,
                        "in_discard_rate": 3, "out_discard_rate": 0}],
    }


@pytest.fixture
def stored(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "port-policy-isolated-test-key")
    url = f"sqlite:///{tmp_path / 'ports.db'}"
    state = WatchMeState(database_url=url)
    state.devices = [seed()]
    state._sync_alerts_from_devices()
    state.record_interface_history()
    yield state, url
    state.store.engine.dispose()


def test_defaults_are_enabled_without_mutating_discovered_interfaces(stored):
    state, _ = stored
    before = deepcopy(state.devices)
    interface = state.snapshot()["devices"][0]["interfaces"][0]
    assert interface["alerting_enabled"] is True
    assert interface["alerting_configured"] is False
    assert state.devices == before


def test_disabling_persists_and_excludes_incidents_without_claiming_recovery(stored):
    state, url = stored
    before = deepcopy(state.devices)
    history = deepcopy(state.interface_history)
    incidents = deepcopy(state.alerts)
    result = state.set_interface_alerting("switch", "switch-if-28", False)
    assert result["interface_alerting"]["enabled"] is False
    assert state.devices == before
    assert state.interface_history == history
    assert len(state.alerts) == len(incidents) == 3
    for old, current in zip(incidents, state.alerts):
        assert current["id"] == old["id"]
        assert current["state"] == "active"
        assert "resolved_at" not in current
        assert current["quality"] == "excluded"
        assert current["suppressed"] is True
        assert current["transitions"][-1]["reason"] == "port alerting disabled; condition not resolved"
    assert not any("active alert" in p["title"] for p in state.operational_summary()["problems"])
    restored = WatchMeState(database_url=url)
    try:
        interface = restored.snapshot()["devices"][0]["interfaces"][0]
        assert interface["alerting_enabled"] is False
        assert interface["alerting_configured"] is True
        restored._sync_alerts_from_devices()
        assert all(a["suppressed"] for a in restored.alerts)
    finally:
        restored.store.engine.dispose()


def test_reenable_existing_fault_preserves_acknowledgement_and_history(stored):
    state, _ = stored
    alert_id = state.alerts[0]["id"]
    state.update_alert(alert_id, "ack")
    state.set_interface_alerting("switch", "switch-if-28", False)
    transitions = deepcopy(state.alerts[0]["transitions"])
    state._sync_alerts_from_devices()
    assert state.alerts[0]["transitions"] == transitions
    state.set_interface_alerting("switch", "switch-if-28", True)
    for alert in state.alerts:
        assert not alert.get("suppressed")
        assert alert["quality"] == "observed"
        assert "resolved_at" not in alert
    assert next(a for a in state.alerts if a["id"] == alert_id)["state"] == "acknowledged"


def test_reenable_after_valid_recovery_can_resolve_but_missing_data_cannot(stored):
    state, _ = stored
    state.set_interface_alerting("switch", "switch-if-28", False)
    iface = state.devices[0]["interfaces"][0]
    iface.update(oper_status="unknown", measurement_quality="missing", in_error_rate=None,
                 out_error_rate=None, in_discard_rate=None, out_discard_rate=None)
    state.set_interface_alerting("switch", "switch-if-28", True)
    assert all(a["state"] == "active" and a["quality"] == "stale" and not a.get("suppressed") for a in state.alerts)
    iface = state.devices[0]["interfaces"][0]
    iface.update(oper_status="up", measurement_quality="ok", in_error_rate=0,
                 out_error_rate=0, in_discard_rate=0, out_discard_rate=0)
    state._sync_alerts_from_devices()
    assert all(a["state"] == "resolved" and a["quality"] == "observed" for a in state.alerts)


def test_port_exclusion_never_suppresses_device_unreachable(stored):
    state, _ = stored
    state.set_interface_alerting("switch", "switch-if-28", False)
    state.devices[0]["status"] = "down"
    state._sync_alerts_from_devices()
    host_alert = next(a for a in state.alerts if a["interface_id"] is None)
    assert host_alert["state"] == "active"
    assert not host_alert.get("suppressed")


def test_exclusion_stays_effective_when_interface_is_temporarily_absent(stored):
    state, _ = stored
    state.set_interface_alerting("switch", "switch-if-28", False)
    state.devices[0]["interfaces"] = []
    state._sync_alerts_from_devices()
    assert all(a.get("suppressed") and a["quality"] == "excluded" for a in state.alerts)


@pytest.mark.parametrize("kind", ["endpoint", "segment", "media-server"])
def test_only_managed_snmp_seed_ports_can_be_changed(stored, kind):
    state, _ = stored
    state.devices[0]["device_type"] = kind
    with pytest.raises(ValueError, match="managed SNMP"):
        state.set_interface_alerting("switch", "switch-if-28", False)
    assert state.settings["port_alerting"] == {}


def test_candidates_are_not_configurable(stored):
    state, _ = stored
    state.devices[0]["id"] = "candidate-switch"
    with pytest.raises(ValueError, match="managed SNMP"):
        state.set_interface_alerting("candidate-switch", "switch-if-28", False)


@pytest.mark.parametrize("device_id,interface_id", [("missing", "switch-if-28"), ("switch", "other-if")])
def test_unknown_or_wrong_device_interface_cannot_change_settings(stored, device_id, interface_id):
    state, _ = stored
    with pytest.raises(LookupError):
        state.set_interface_alerting(device_id, interface_id, False)
    assert state.settings["port_alerting"] == {}


@pytest.mark.parametrize("enabled", [0, 1, "false", "true", None])
def test_policy_rejects_non_boolean_values(stored, enabled):
    state, _ = stored
    with pytest.raises(ValueError, match="boolean"):
        state.set_interface_alerting("switch", "switch-if-28", enabled)


def test_independent_port_choices_and_metric_updates_merge(stored):
    first, url = stored
    first.devices.append(seed("other", "192.0.2.166"))
    first.persist()
    second = WatchMeState(database_url=url)
    try:
        first.set_interface_alerting("switch", "switch-if-28", False)
        second.devices[0]["interfaces"][0]["in_bps"] = 999
        second.set_interface_alerting("other", "other-if-28", False)
        first.reload()
        assert first.settings["port_alerting"] == {"switch": {"switch-if-28": False}, "other": {"other-if-28": False}}
        assert first.devices[0]["interfaces"][0]["in_bps"] == 999
        first._sync_alerts_from_devices()
        assert all(a.get("suppressed") for a in first.alerts)
    finally:
        second.store.engine.dispose()


def test_clear_all_resets_port_overrides_along_with_inventory(stored):
    state, _ = stored
    state.set_interface_alerting("switch", "switch-if-28", False)
    state.clear_live_inventory()
    assert state.settings["port_alerting"] == {}
    assert state.devices == state.alerts == []


def test_rediscovery_does_not_erase_policy_or_mutate_discovery_payload(stored):
    state, _ = stored
    state.set_interface_alerting("switch", "switch-if-28", False)
    state.devices = [seed()]
    state._sync_alerts_from_devices()
    assert state.snapshot()["devices"][0]["interfaces"][0]["alerting_enabled"] is False
    assert "alerting_enabled" not in state.devices[0]["interfaces"][0]
    assert all(a["suppressed"] for a in state.alerts)


def test_failed_transaction_does_not_leave_muted_alerts_or_settings(stored, monkeypatch):
    state, _ = stored
    def fail(*args, **kwargs):
        raise OSError("isolated write failure")
    monkeypatch.setattr(state.store, "save_payload", fail)
    with pytest.raises(OSError, match="isolated"):
        state.set_interface_alerting("switch", "switch-if-28", False)
    assert state.settings["port_alerting"] == {}
    assert not any(a.get("suppressed") for a in state.alerts)


@pytest.fixture
def api(stored, monkeypatch):
    state, _ = stored
    path = Path(__file__).resolve().parents[1] / "watch_me" / "main.py"
    name = "watch_me._port_alerting_api_test"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(__import__("sys").modules, name, module)
    with patch("watch_me.state.WatchMeState", return_value=state):
        spec.loader.exec_module(module)
    return module


def post(api, payload):
    async def request():
        body = json.dumps(payload).encode()
        messages = []
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        async def send(message):
            messages.append(message)
        await api.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                       "method": "POST", "scheme": "http", "path": "/api/interface-alerting",
                       "raw_path": b"/api/interface-alerting", "query_string": b"",
                       "headers": [(b"content-type", b"application/json")],
                       "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 5173)}, receive, send)
        return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages[1:]))
    return asyncio.run(request())


def test_api_saves_boolean_choice_and_returns_truthful_snapshot(api):
    status, body = post(api, {"device_id": "switch", "interface_id": "switch-if-28", "enabled": False})
    assert status == 200
    assert body["interface_alerting"]["enabled"] is False
    assert body["snapshot"]["devices"][0]["interfaces"][0]["alerting_enabled"] is False
    assert all(a["suppressed"] for a in body["snapshot"]["alerts"])


@pytest.mark.parametrize("enabled", ["false", 0, None])
def test_api_does_not_coerce_non_boolean_inputs(api, enabled):
    status, _ = post(api, {"device_id": "switch", "interface_id": "switch-if-28", "enabled": enabled})
    assert status == 422


def test_api_rejects_cross_device_interface_ids(api):
    status, _ = post(api, {"device_id": "switch", "interface_id": "wrong", "enabled": False})
    assert status == 404


def metric_sample(offset=0, *, oper="up", octets=1000):
    stamp = time.time() - 120 + offset
    return {"sampled_at": stamp, "sampled_monotonic": 1000 + offset,
            "sys_uptime": 100000 + offset * 100, "metrics_collection": {"complete": True, "errors": []},
            "interfaces": [{"if_index": "192", "metrics_valid": True, "admin_status": "up", "oper_status": oper,
                            "in_octets": octets, "out_octets": octets * 2,
                            "in_counter_bits": 64, "out_counter_bits": 64, "counter_bits": 64,
                            "counter_discontinuity_time": 0, "sampled_at": stamp,
                            "sampled_monotonic": 1000 + offset, "in_errors": 0, "out_errors": 0,
                            "in_discards": 0, "out_discards": 0}]}


def test_isolated_outage_requires_three_failures_then_recovers_without_cached_traffic(stored):
    state, _ = stored
    key = state.devices[0]["seed_key"]
    state.seeds = [{"key": key, "status": "up", "consecutive_failures": 0}]
    state.import_live_metrics(metric_sample(), key)
    state.import_live_metrics(metric_sample(30, octets=4000), key)
    assert state.devices[0]["interfaces"][0]["in_bps"] == 800
    for count, expected in ((1, "unknown"), (2, "unknown"), (3, "down")):
        state.mark_live_poll_failed("isolated SNMP timeout", key)
        assert state.devices[0]["status"] == expected
        assert state.seeds[0]["consecutive_failures"] == count
        iface = state.devices[0]["interfaces"][0]
        assert iface["oper_status"] == "unknown"
        assert iface["in_bps"] is None and iface["out_bps"] is None
        assert iface["measurement_quality"] == "missing"
    assert any(a["interface_id"] is None and a["state"] == "active" for a in state.alerts)
    state.import_live_metrics(metric_sample(60, octets=7000), key)
    iface = state.devices[0]["interfaces"][0]
    assert state.devices[0]["status"] == "up"
    assert iface["measurement_quality"] == "warming-up"
    assert iface["in_bps"] is None
    assert next(a for a in state.alerts if a["interface_id"] is None)["state"] == "resolved"
    state.import_live_metrics(metric_sample(90, octets=10000), key)
    assert state.devices[0]["interfaces"][0]["in_bps"] == 800
    assert state.devices[0]["interfaces"][0]["measurement_quality"] == "ok"


def test_disabled_port_still_collects_traffic_and_history_during_failure_and_recovery(stored):
    state, _ = stored
    key = state.devices[0]["seed_key"]
    state.set_interface_alerting("switch", "switch-if-28", False)
    for offset, oper in ((0, "down"), (30, "down"), (60, "up")):
        state.import_live_metrics(metric_sample(offset, oper=oper, octets=1000 + offset * 100), key)
        state.record_interface_history()
    interface = state.snapshot()["devices"][0]["interfaces"][0]
    assert interface["alerting_enabled"] is False
    assert interface["oper_status"] == "up"
    assert interface["in_bps"] == 800
    history = state.get_device_history("switch")
    assert history is not None
    assert len(state.interface_history["switch::switch-if-28"]) >= 3
    assert all(a.get("suppressed") and a["state"] != "resolved" for a in state.alerts)


def test_real_port_down_observation_creates_alert_and_valid_up_resolves_it(stored):
    state, _ = stored
    key = state.devices[0]["seed_key"]
    state.alerts = []
    state.import_live_metrics(metric_sample(oper="down"), key)
    port_alert = next(a for a in state.alerts if a["id"] == "live-alert-switch-if-28")
    assert port_alert["state"] == "active" and port_alert["quality"] == "observed"
    state.import_live_metrics(metric_sample(30, oper="up", octets=4000), key)
    assert next(a for a in state.alerts if a["id"] == port_alert["id"])["state"] == "resolved"
