from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import time

import pytest

from watch_me import poller, polling
from watch_me.persistence_merge import ConcurrentStateError


def _config(host="192.0.2.1", community="test"):
    return polling.SnmpSeedConfig(host=host, community=community)


def _metrics(stamp=None, complete=True):
    return {
        "sampled_at": stamp if stamp is not None else time.time(),
        "interfaces": [{"if_index": "1", "in_octets": 100, "out_octets": 200, "metrics_valid": True}],
        "metrics_collection": {"complete": complete, "errors": [] if complete else ["unsupported counter"]},
    }


def _inventory(config, measured=True, complete=True):
    metrics = _metrics(complete=complete)
    interface = {"id": config.host + "-if-1", "name": "port1", **metrics["interfaces"][0],
                 "sampled_at": metrics["sampled_at"]}
    if not measured:
        interface.update(in_octets=None, out_octets=None, metrics_valid=False)
    return {
        "device": {"id": config.host, "name": config.host, "interfaces": [interface]},
        "candidates": [], "links": [], "system": {"sys_name": config.host},
        "counts": {"interfaces": 1, "lldp_candidates": 0, "counter_interfaces": int(measured)},
        "metrics_collection": {"complete": measured and complete},
        "topology_collection": {"complete": True},
    }


class _State:
    """An authoritative persisted-state double with commit-time conflict injection."""

    fields = ("inventory_generation", "seed_credentials", "seeds", "smc_sources", "devices",
              "settings", "poll_runs", "mac_labels", "device_labels", "interface_history")

    def __init__(self, configs=()):
        self.store = object()
        self.persistence_path = None
        self.storage_backend = "fake"
        self.inventory_generation = 1
        self.seed_credentials = [polling.seed_credentials_record(config) for config in configs]
        self.seeds = [{"key": polling.seed_key(config)} for config in configs]
        self.smc_sources = []
        self.devices = [{"id": config.host, "seed_key": polling.seed_key(config), "name": config.host,
                         "device_type": "switch", "layout": {"x": 1, "y": 2},
                         "interfaces": [{"id": config.host + "-if-1", "if_index": "1", "in_octets": 10}]}
                        for config in configs]
        self.settings = {"polling": {"backend_auto_poll": True}}
        self.poll_runs = []
        self.mac_labels = {}
        self.device_labels = {}
        self.interface_history = {}
        self.live_counters = {"previous": {"in_octets": 10}}
        self.log = []
        self.defer_depth = 0
        self.pending = False
        self.mutation = None
        self.import_conflicts = 0
        self.on_conflict = None
        self.on_commit = None
        self.manual_request = None
        self.import_complete = None
        self.durable = self._payload()

    def _payload(self):
        return {field: deepcopy(getattr(self, field)) for field in self.fields}

    def reload(self, include_history=False):
        self.log.append(("reload", include_history))
        for field, value in self.durable.items():
            setattr(self, field, deepcopy(value))
        self.mutation = None

    def persist(self):
        if self.defer_depth:
            self.pending = True
            return
        if self.mutation == "import" and self.import_conflicts:
            self.import_conflicts -= 1
            if self.on_conflict:
                self.on_conflict(self)
            raise ConcurrentStateError("competing user edit")
        self.durable = self._payload()
        self.log.append(("commit", self.mutation))
        if self.on_commit:
            self.on_commit(self)

    @contextmanager
    def deferred_persistence(self):
        self.defer_depth += 1
        try:
            yield
        finally:
            self.defer_depth -= 1
            if not self.defer_depth and self.pending:
                self.pending = False
                self.persist()

    def start_poll_run(self, source, seed_count=0):
        run_id = f"run-{len(self.poll_runs) + 1}"
        self.poll_runs.insert(0, {"id": run_id, "source": source, "status": "running", "seed_count": seed_count})
        self.settings["polling"]["current_poll_run_id"] = run_id
        self.mutation = "run"
        self.persist()
        return run_id

    def finish_poll_run(self, run_id, status, **values):
        run = next((run for run in self.poll_runs if run["id"] == run_id), None)
        if run is None:
            run = {"id": run_id}
            self.poll_runs.insert(0, run)
        run.update(status=status, **values)
        self.settings["polling"]["current_poll_run_id"] = ""
        self.mutation = "run"
        self.persist()

    def register_live_seed(self, metadata):
        existing = next(seed for seed in self.seeds if seed["key"] == metadata["key"])
        existing.update(metadata)
        self.persist()

    def _import(self, key, payload, inventory=False):
        assert self.defer_depth == 1
        if inventory:
            incoming = payload["device"]
            existing = next((device for device in self.devices if device.get("seed_key") == key), {})
            device = {**deepcopy(incoming), "seed_key": key, "layout": existing.get("layout", {})}
            self.devices = [item for item in self.devices if item.get("seed_key") != key] + [device]
        else:
            if not payload.get("interfaces"):
                raise ValueError("no usable interface measurements")
            device = next(device for device in self.devices if device.get("seed_key") == key)
            device["interfaces"][0].update(payload["interfaces"][0], sampled_at=payload["sampled_at"])
        self.log.append(("import", key, self.live_counters["previous"]["in_octets"]))
        self.live_counters["previous"]["in_octets"] = 100
        self.mutation = "import"
        self.persist()
        complete = payload.get("metrics_collection", {}).get("complete", True)
        if self.import_complete is not None:
            complete = self.import_complete
        return {"event": {"id": key} if inventory else None, "metrics_complete": complete}

    def import_live_metrics(self, metrics, key):
        return self._import(key, metrics)

    def import_live_discovery(self, discovery, key, record_history=True):
        assert record_history is False
        return self._import(key, discovery, inventory=True)

    def record_interface_history(self):
        self.log.append(("history",))
        for device in self.devices:
            for interface in device.get("interfaces", []):
                stamp = interface.get("sampled_at")
                samples = self.interface_history.setdefault(interface["id"], [])
                if stamp is not None and (not samples or samples[-1]["ts"] < stamp):
                    samples.append({"ts": stamp, "in_octets": interface.get("in_octets")})
        self.persist()

    def mark_live_poll_failed(self, reason, key):
        self.log.append(("failed", key, reason))
        next(seed for seed in self.seeds if seed["key"] == key)["last_error"] = reason
        self.mutation = "failure"
        self.persist()
        return {"event": {"id": key}}

    def register_smc_source(self, source):
        next(item for item in self.smc_sources if item["key"] == source["key"]).update(source)
        self.persist()

    def import_smc_discovery(self, discovery, key, **kwargs):
        assert kwargs["record_history"] is False
        self.log.append(("import", key))
        self.devices.append(deepcopy(discovery["device"]))
        self.mutation = "import"
        self.persist()
        return {"event": {"id": key}}

    def mark_smc_poll_failed(self, key, reason):
        self.log.append(("failed", key, reason))
        next(source for source in self.smc_sources if source["key"] == key)["last_error"] = reason
        self.mutation = "failure"
        self.persist()
        return {"event": {"id": key}}

    def add_event(self, text):
        self.log.append(("event", text))
        self.persist()
        return {"text": text}

    def snapshot(self):
        return self._payload()

    def recover_interrupted_poll_runs(self):
        return 0

    def pending_manual_poll_request(self):
        return self.manual_request

    def complete_manual_poll_request(self, request_id, result):
        self.log.append(("manual_completed", request_id, deepcopy(result)))
        self.manual_request = None
        self.persist()

    def update_external_poller_status(self, status, pid):
        self.log.append(("heartbeat", status))
        self.settings["polling"].update(external_poller_status=status, external_poller_pid=pid)
        self.persist()


@pytest.mark.parametrize("inventory", [False, True])
def test_each_finished_source_is_committed_before_the_slow_source(monkeypatch, inventory):
    configs = [_config(), _config("192.0.2.2")]
    state = _State(configs)
    slow_started, release, committed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def discover(config, **kwargs):
        if config.host == "192.0.2.2":
            slow_started.set()
            await release.wait()
        else:
            await slow_started.wait()
        return _inventory(config) if inventory else _metrics()

    def on_commit(current):
        if any(entry[:2] == ("import", "192.0.2.1:161") for entry in current.log):
            committed.set()

    state.on_commit = on_commit
    monkeypatch.setattr(polling, "discover_seed" if inventory else "discover_seed_metrics", discover)

    async def run():
        work = polling.poll_live_seeds if inventory else polling.poll_live_metrics
        task = asyncio.create_task(work(state, "test"))
        await asyncio.wait_for(committed.wait(), 1)
        assert not task.done()
        assert state.durable["poll_runs"][0]["status"] == "running"
        first = next(device for device in state.durable["devices"] if device["id"] == "192.0.2.1")
        assert first["interfaces"][0]["in_octets"] == 100
        release.set()
        result = await task
        assert result["successes"] == 2

    asyncio.run(run())
    assert state.poll_runs[0]["status"] == "succeeded"


@pytest.mark.parametrize("kind,inventory,constant", [
    ("snmp", False, "METRIC_SOURCE_TIMEOUT_SECONDS"),
    ("snmp", True, "INVENTORY_SOURCE_TIMEOUT_SECONDS"),
    ("smc", False, "SMC_SOURCE_TIMEOUT_SECONDS"),
    ("smc", True, "SMC_SOURCE_TIMEOUT_SECONDS"),
])
def test_source_deadlines_record_failure_without_history_restamp(monkeypatch, kind, inventory, constant):
    state = _State([_config()] if kind == "snmp" else [])
    if kind == "smc":
        state.smc_sources = [{"key": "http://192.0.2.50", "host": "192.0.2.50", "port": 80}]
        state.persist()
    closed = []

    async def hung(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(polling, constant, 0.01)
    monkeypatch.setattr(polling, "discover_smc" if kind == "smc" else "discover_seed" if inventory else "discover_seed_metrics", hung)
    result = asyncio.run((polling.poll_live_seeds if inventory else polling.poll_live_metrics)(state, "deadline"))
    assert result["successes"] == 0 and result["failures"] == 1
    assert state.poll_runs[0]["status"] == "failed"
    assert "deadline" in next(entry[2] for entry in state.log if entry[0] == "failed")
    assert not any(entry[0] == "history" for entry in state.log)
    assert "last_poll_progress_at" not in state.settings["polling"]
    assert closed == [True]


def test_persisted_credentials_replace_the_entire_supplied_cache(monkeypatch):
    current = _config(community="new")
    state = _State([current])
    cache = {polling.seed_key(current): _config(community="old"), "192.0.2.99:161": _config("192.0.2.99")}
    seen = []

    async def discover(config):
        seen.append(config)
        return _metrics()

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test", cache))
    assert seen == [current]
    assert cache == {polling.seed_key(current): current}
    assert result["successes"] == 1


def test_removed_persisted_sources_are_not_restored_from_a_nonempty_cache():
    state = _State()
    cache = {"192.0.2.1:161": _config()}
    result = asyncio.run(polling.poll_live_seeds(state, "test", cache))
    assert cache == {}
    assert result["successes"] == 0
    assert state.poll_runs[0]["status"] == "skipped"
    assert state.devices == []


@pytest.mark.parametrize("inventory", [False, True])
@pytest.mark.parametrize("change", ["clear", "remove", "credentials"])
def test_stale_results_are_discarded_before_import_or_failure_updates(monkeypatch, inventory, change):
    config = _config()
    state = _State([config])

    async def discover(*args, **kwargs):
        if change == "clear":
            state.durable["inventory_generation"] += 1
            state.durable["devices"] = []
        if change in {"clear", "remove"}:
            state.durable["seed_credentials"] = []
            state.durable["seeds"] = []
        else:
            state.durable["seed_credentials"][0]["community"] = "changed"
        return _inventory(config) if inventory else _metrics()

    monkeypatch.setattr(polling, "discover_seed" if inventory else "discover_seed_metrics", discover)
    result = asyncio.run((polling.poll_live_seeds if inventory else polling.poll_live_metrics)(state, "test"))
    assert result["successes"] == result["failures"] == 0
    assert result["discarded"] == 1
    assert not any(entry[0] in {"import", "failed", "history"} for entry in state.log)
    assert state.poll_runs[0]["status"] == "aborted"
    if change == "clear":
        assert state.devices == [] and state.inventory_generation == 2


def test_removing_an_smc_source_discards_its_result(monkeypatch):
    state = _State()
    state.smc_sources = [{"key": "http://192.0.2.50", "host": "192.0.2.50"}]
    state.persist()

    async def discover(config):
        state.durable["smc_sources"] = []
        return {"source": {"key": config.key}, "device": {"id": "smc", "interfaces": []}}

    monkeypatch.setattr(polling, "discover_smc", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["discarded"] == 1 and result["successes"] == 0
    assert state.smc_sources == []


def test_stale_failures_do_not_recreate_or_mark_a_removed_source(monkeypatch):
    state = _State([_config()])

    async def discover(config):
        state.durable.update(seed_credentials=[], seeds=[], devices=[])
        raise RuntimeError("old source timeout")

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["discarded"] == 1 and result["failures"] == 0
    assert not any(entry[0] == "failed" for entry in state.log)
    assert state.devices == []


@pytest.mark.parametrize("inventory", [False, True])
def test_conflict_reloads_preserves_user_edits_and_reapplies_original_observation(monkeypatch, inventory):
    config = _config()
    state = _State([config])
    stamp = time.time() - 1

    async def discover(*args, **kwargs):
        state.import_conflicts = 1
        result = _inventory(config) if inventory else _metrics(stamp)
        if inventory:
            result["device"]["interfaces"][0]["sampled_at"] = stamp
        return result

    def edit(current):
        current.durable["devices"][0]["layout"] = {"x": 99, "y": 88}
        current.durable["device_labels"] = {config.host: {"name": "User label"}}

    state.on_conflict = edit
    monkeypatch.setattr(polling, "discover_seed" if inventory else "discover_seed_metrics", discover)
    result = asyncio.run((polling.poll_live_seeds if inventory else polling.poll_live_metrics)(state, "test"))
    assert result["successes"] == 1 and result["failures"] == 0
    assert [entry[2] for entry in state.log if entry[0] == "import"] == [10, 10]
    assert state.devices[0]["layout"] == {"x": 99, "y": 88}
    assert state.device_labels[config.host]["name"] == "User label"
    assert state.interface_history[config.host + "-if-1"] == [{"ts": stamp, "in_octets": 100}]


def test_persistence_retry_is_bounded_to_two_reapplications(monkeypatch):
    state = _State([_config()])

    async def discover(config):
        state.import_conflicts = 10
        return _metrics()

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert len([entry for entry in state.log if entry[0] == "import"]) == 3
    assert result["successes"] == 0 and result["failures"] == 1
    assert state.poll_runs[0]["status"] == "failed"
    assert state.devices[0]["interfaces"][0]["in_octets"] == 10


def test_clear_during_commit_conflict_is_checked_again_before_retry(monkeypatch):
    state = _State([_config()])

    async def discover(config):
        state.import_conflicts = 1
        return _metrics()

    def clear(current):
        current.durable.update(inventory_generation=2, seed_credentials=[], seeds=[], devices=[], interface_history={})

    state.on_conflict = clear
    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["discarded"] == 1
    assert len([entry for entry in state.log if entry[0] == "import"]) == 1
    assert state.devices == [] and state.interface_history == {}


@pytest.mark.parametrize("metadata_complete,import_complete", [(False, True), (True, False)])
def test_incomplete_metrics_are_partial_from_collector_or_importer(monkeypatch, metadata_complete, import_complete):
    state = _State([_config()])
    state.import_complete = import_complete

    async def discover(config):
        return _metrics(complete=metadata_complete)

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["successes"] == 1 and result["incomplete"] == 1
    assert state.poll_runs[0]["status"] == "partial"


def test_empty_metrics_are_failures_not_history_refreshes(monkeypatch):
    state = _State([_config()])

    async def discover(config):
        return {"interfaces": []}

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["successes"] == 0 and result["failures"] == 1
    assert not any(entry[0] == "history" for entry in state.log)


def test_inventory_without_counters_imports_observations_but_not_measurement_success(monkeypatch):
    config = _config()
    state = _State([config])

    async def discover(config, **kwargs):
        return _inventory(config, measured=False)

    monkeypatch.setattr(polling, "discover_seed", discover)
    result = asyncio.run(polling.poll_live_seeds(state, "test"))
    assert result["successes"] == 0 and result["incomplete"] == 1
    assert any(entry[0] == "import" for entry in state.log)
    assert not any(entry[0] == "history" for entry in state.log)
    assert state.poll_runs[0]["status"] == "partial"


def test_history_keeps_observation_times_and_does_not_refresh_untouched_devices(monkeypatch):
    config = _config()
    state = _State([config])
    stamp, old = time.time() - 1, time.time() - 30
    state.devices.append({"id": "untouched", "interfaces": [{"id": "old-if", "sampled_at": old}]})
    state.interface_history = {"old-if": [{"ts": old}]}
    state.persist()

    async def discover(config):
        return _metrics(stamp)

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    asyncio.run(polling.poll_live_metrics(state, "test"))
    assert state.interface_history["old-if"] == [{"ts": old}]
    assert state.interface_history[config.host + "-if-1"][0]["ts"] == stamp


def test_publish_runs_after_source_commit_not_inside_deferred_persistence(monkeypatch):
    config = _config()
    state = _State([config])
    published = []

    async def discover(config, **kwargs):
        return _inventory(config)

    async def publish(payload):
        assert state.defer_depth == 0
        assert state.durable["devices"][0]["interfaces"][0]["in_octets"] == 100
        published.append(payload)

    monkeypatch.setattr(polling, "discover_seed", discover)
    asyncio.run(polling.poll_live_seeds(state, "test", publish=publish))
    assert published[0]["type"] == "poll.completed"


@pytest.mark.parametrize("inventory", [False, True])
def test_external_cancellation_aborts_run_and_awaits_source_cleanup(monkeypatch, inventory):
    state = _State([_config()])
    started = asyncio.Event()
    closed = []

    async def discover(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(polling, "discover_seed" if inventory else "discover_seed_metrics", discover)

    async def run():
        work = polling.poll_live_seeds if inventory else polling.poll_live_metrics
        task = asyncio.create_task(work(state, "test"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert state.poll_runs[0]["status"] == "aborted"
    assert "cancelled" in state.poll_runs[0]["error"]
    assert closed == [True]


def test_cancellation_keeps_already_committed_measurements_and_success_count(monkeypatch):
    state = _State([_config(), _config("192.0.2.2")])
    committed = asyncio.Event()

    async def discover(config):
        if config.host == "192.0.2.2":
            await asyncio.Event().wait()
        return _metrics()

    state.on_commit = lambda current: committed.set() if current.mutation == "import" else None
    monkeypatch.setattr(polling, "discover_seed_metrics", discover)

    async def run():
        task = asyncio.create_task(polling.poll_live_metrics(state, "test"))
        await committed.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert state.poll_runs[0]["status"] == "aborted"
    assert state.poll_runs[0]["successes"] == 1
    assert state.devices[0]["interfaces"][0]["in_octets"] == 100


def test_cancellation_is_not_replaced_by_an_abort_persistence_failure(monkeypatch, capsys):
    state = _State([_config()])
    started = asyncio.Event()

    async def discover(config):
        started.set()
        await asyncio.Event().wait()

    def fail_finish(*args, **kwargs):
        raise ConcurrentStateError("cannot save run")

    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    monkeypatch.setattr(polling, "_finish_run", fail_finish)

    async def run():
        task = asyncio.create_task(polling.poll_live_metrics(state, "test"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert "could not persist aborted poll run" in capsys.readouterr().out


def test_source_timeout_starts_after_semaphore_admission(monkeypatch):
    state = _State([_config(), _config("192.0.2.2")])

    async def discover(config):
        if config.host == "192.0.2.1":
            await asyncio.Event().wait()
        return _metrics()

    monkeypatch.setattr(polling, "METRIC_POLL_CONCURRENCY", 1)
    monkeypatch.setattr(polling, "METRIC_SOURCE_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(polling, "discover_seed_metrics", discover)
    result = asyncio.run(polling.poll_live_metrics(state, "test"))
    assert result["successes"] == result["failures"] == 1
    assert result["status"] == "partial"


class _Clock:
    def __init__(self):
        self.wall = time.time()

    def time(self):
        self.wall += 10
        return self.wall

    def monotonic(self):
        return time.monotonic()


def _mock_poller(monkeypatch, state):
    monkeypatch.setattr(poller, "WatchMeState", lambda *args, **kwargs: state)
    monkeypatch.setattr(poller, "time", _Clock())
    monkeypatch.setattr(poller, "_inventory_interval_seconds", lambda state: 86400)
    original_sleep = asyncio.sleep

    async def quick_sleep(seconds):
        await original_sleep(0)

    monkeypatch.setattr(poller.asyncio, "sleep", quick_sleep)


@pytest.mark.parametrize("inventory", [False, True])
@pytest.mark.parametrize("failure", ["exception", "deadline"])
def test_poller_records_failed_cycle_then_continues_and_cancellation_propagates(monkeypatch, inventory, failure):
    state = _State([_config()])
    if inventory:
        state.manual_request = {"id": "manual-1", "source": "manual inventory"}
    _mock_poller(monkeypatch, state)
    monkeypatch.setattr(poller, "_cycle_timeout_seconds", lambda state, inventory: 0.01)
    calls = []
    second_started = asyncio.Event()

    async def hung(config, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(polling, "discover_seed_metrics", hung)
    monkeypatch.setattr(polling, "discover_seed", hung)

    async def cycle(current, source, configs):
        calls.append(source)
        if len(calls) == 1:
            if failure == "exception":
                raise RuntimeError("cycle broke")
        else:
            second_started.set()
        work = polling.poll_live_seeds if source == "manual inventory" else polling.poll_live_metrics
        return await work(current, source, configs)

    monkeypatch.setattr(poller, "poll_live_metrics", cycle)
    monkeypatch.setattr(poller, "poll_live_seeds", cycle)

    async def run():
        task = asyncio.create_task(poller.run_poller())
        await asyncio.wait_for(second_started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(calls) == 2
    failed = [run for run in state.poll_runs if run["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["failures"] >= 1
    assert ("deadline" if failure == "deadline" else "cycle broke") in failed[0]["error"]
    assert state.settings["polling"]["external_poller_status"] == "stopped"
    assert "last_poll_progress_at" not in state.settings["polling"]
    if inventory:
        assert any(entry[0] == "manual_completed" for entry in state.log)


def test_heartbeat_reports_liveness_without_advancing_progress(monkeypatch):
    state = _State()
    state.settings["polling"]["last_poll_progress_at"] = 123
    state.persist()
    stop = asyncio.Event()
    original_wait = asyncio.wait_for

    async def quick_wait(awaitable, timeout):
        return await original_wait(awaitable, timeout=0.001)

    original_update = state.update_external_poller_status

    def update(status, pid):
        original_update(status, pid)
        stop.set()

    state.update_external_poller_status = update
    monkeypatch.setattr(poller.asyncio, "wait_for", quick_wait)
    asyncio.run(poller._keep_polling_heartbeat(state, 1234, stop))
    assert state.settings["polling"]["last_poll_progress_at"] == 123
    assert state.settings["polling"]["external_poller_status"] == "polling"


def test_heartbeat_conflicts_do_not_exit_the_poller_before_collection(monkeypatch):
    state = _State([_config()])
    _mock_poller(monkeypatch, state)
    started = asyncio.Event()
    attempts = []
    original_update = state.update_external_poller_status

    def update(status, pid):
        if status == "running" and len(attempts) < 3:
            attempts.append(status)
            raise ConcurrentStateError("heartbeat conflict")
        original_update(status, pid)

    state.update_external_poller_status = update

    async def collect(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(poller, "poll_live_metrics", collect)

    async def run():
        task = asyncio.create_task(poller.run_poller())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(attempts) == 3
    assert state.settings["polling"]["external_poller_status"] == "stopped"


def test_default_deadlines_and_invalid_config_values_are_bounded():
    state = _State()
    assert polling.METRIC_SOURCE_TIMEOUT_SECONDS == 35
    assert polling.INVENTORY_SOURCE_TIMEOUT_SECONDS == 120
    assert polling.SMC_SOURCE_TIMEOUT_SECONDS == 30
    assert poller._cycle_timeout_seconds(state, False) == 180
    assert poller._cycle_timeout_seconds(state, True) == 300
    for value in (None, "bad", float("nan"), float("inf"), -1):
        state.settings["polling"]["metrics_cycle_timeout_seconds"] = value
        assert poller._cycle_timeout_seconds(state, False) == 180
    state.settings["polling"]["inventory_cycle_timeout_seconds"] = 100000
    assert poller._cycle_timeout_seconds(state, True) == 900
