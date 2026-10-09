from __future__ import annotations

import asyncio
from copy import deepcopy
import time
from typing import Any, Awaitable, Callable

from .persistence_merge import ConcurrentStateError
from .smc import SmcSourceConfig, discover_smc, smc_config_from_record
from .snmp_live import SnmpSeedConfig, discover_seed, discover_seed_metrics
from .state import WatchMeState

PublishCallback = Callable[[dict[str, Any]], Awaitable[None]]
SOURCE_DISCOVERY_CONCURRENCY = 4
METRIC_POLL_CONCURRENCY = 4
METRIC_SOURCE_TIMEOUT_SECONDS = 35.0
INVENTORY_SOURCE_TIMEOUT_SECONDS = 120.0
SMC_SOURCE_TIMEOUT_SECONDS = 30.0
SOURCE_APPLY_RETRIES = 2


def seed_key(config: SnmpSeedConfig) -> str:
    return f"{config.host}:{config.port}"


def seed_metadata(config: SnmpSeedConfig, discovery: dict[str, Any], status: str = "up") -> dict[str, Any]:
    key = seed_key(config)
    system = discovery.get("system", {})
    return {
        "key": key,
        "host": config.host,
        "port": config.port,
        "version": config.version,
        "sys_name": system.get("sys_name") or config.host,
        "sys_object_id": system.get("sys_object_id") or "unknown",
        "status": status,
        "last_error": "",
        "last_counts": discovery.get("counts", {}),
        "topology_collection": discovery.get("topology_collection", {"complete": True}),
    }


def seed_credentials_record(config: SnmpSeedConfig) -> dict[str, Any]:
    return {
        "key": seed_key(config),
        "host": config.host,
        "port": config.port,
        "version": config.version,
        "community": config.community,
        "username": config.username,
        "auth_key": config.auth_key,
        "priv_key": config.priv_key,
        "auth_protocol": config.auth_protocol,
        "priv_protocol": config.priv_protocol,
    }


def seed_config_from_record(record: dict[str, Any]) -> SnmpSeedConfig:
    host = str(record.get("host") or "").strip()
    if not host:
        raise ValueError("seed credential record is missing host")
    return SnmpSeedConfig(
        host=host,
        port=int(record.get("port") or 161),
        version=str(record.get("version") or "2c"),
        community=str(record.get("community") or ""),
        username=str(record.get("username") or ""),
        auth_key=str(record.get("auth_key") or ""),
        priv_key=str(record.get("priv_key") or ""),
        auth_protocol=str(record.get("auth_protocol") or "SHA"),
        priv_protocol=str(record.get("priv_protocol") or "AES"),
    )


def load_seed_configs(
    state: WatchMeState,
    target: dict[str, SnmpSeedConfig] | None = None,
) -> dict[str, SnmpSeedConfig]:
    loaded: dict[str, SnmpSeedConfig] = {}
    for record in state.seed_credentials:
        try:
            config = seed_config_from_record(record)
        except (TypeError, ValueError):
            continue
        loaded[seed_key(config)] = config
    if target is not None:
        target.clear()
        target.update(loaded)
    return loaded


def load_smc_configs(state: WatchMeState) -> dict[str, SmcSourceConfig]:
    loaded: dict[str, SmcSourceConfig] = {}
    for record in state.smc_sources:
        try:
            config = smc_config_from_record(record)
        except (TypeError, ValueError):
            continue
        loaded[config.key] = config
    return loaded


def _poll_configs(state: WatchMeState, cache: dict | None) -> tuple[dict, bool]:
    persisted = getattr(state, "store", None) is not None or getattr(state, "persistence_path", None) is not None
    if persisted or state.seed_credentials or cache is None:
        return load_seed_configs(state, cache), False
    # Explicit configurations are still useful for unpersisted, in-memory callers.
    return dict(cache), True


def _source_is_current(state: WatchMeState, item: dict, generation: int, cache: dict | None) -> bool:
    if getattr(state, "inventory_generation", 0) != generation:
        return False
    key = item["key"]
    if item["kind"] == "smc":
        return load_smc_configs(state).get(key) == item["config"]
    if item["guard"] == "credentials":
        return load_seed_configs(state).get(key) == item["config"]
    if item["guard"] == "seed":
        return any(seed.get("key") == key for seed in state.seeds)
    return cache is not None and cache.get(key) == item["config"]


def _apply_source(
    state: WatchMeState, item: dict, generation: int, cache: dict | None, operation: Callable,
) -> dict | None:
    for attempt in range(SOURCE_APPLY_RETRIES + 1):
        state.reload()
        if not _source_is_current(state, item, generation, cache):
            return None
        counters_before = deepcopy(getattr(state, "live_counters", {}))
        try:
            with state.deferred_persistence():
                result = operation()
            return result
        except ConcurrentStateError:
            # Undo transient rate/history caches before reapplying the same observation.
            state.reload(include_history=True)
            if hasattr(state, "live_counters"):
                state.live_counters = counters_before if getattr(state, "inventory_generation", 0) == generation else {}
            if attempt == SOURCE_APPLY_RETRIES:
                raise
    return None


def _finish_run(
    state: WatchMeState, run_id: str, status: str, successes: int, failures: int, error: str = "",
) -> None:
    for attempt in range(SOURCE_APPLY_RETRIES + 1):
        state.reload()
        try:
            with state.deferred_persistence():
                state.finish_poll_run(run_id, status, successes=successes, failures=failures, error=error)
            return
        except ConcurrentStateError:
            if attempt == SOURCE_APPLY_RETRIES:
                raise


def _has_inventory_measurement(discovery: dict, result: dict) -> bool:
    if result.get("metrics_valid") is False:
        return False
    if "device" in discovery:
        return any(
            isinstance(interface.get(field), int) and not isinstance(interface.get(field), bool)
            and interface[field] >= 0 and interface.get("metrics_valid") is not False
            for interface in discovery["device"].get("interfaces", [])
            for field in ("in_octets", "out_octets")
        )
    # A real importer rejects a missing device; retain compatibility with stub importers.
    return result.get("metrics_valid", True) is not False


def _import_source(state: WatchMeState, item: dict, inventory: bool) -> dict:
    key = item["key"]
    if item["kind"] == "snmp" and not inventory:
        payload = item["metrics"]
        result = state.import_live_metrics(payload, key)
        measurement = True
    else:
        payload = item["discovery"]
        if item["kind"] == "snmp":
            measurement = _has_inventory_measurement(payload, {})
            state.register_live_seed(seed_metadata(item["config"], payload, "up" if measurement else "unknown"))
            result = state.import_live_discovery(payload, key, record_history=False)
            measurement = _has_inventory_measurement(payload, result)
        else:
            state.register_smc_source(payload["source"])
            result = state.import_smc_discovery(payload, key, record_event=inventory, record_history=False)
            measurement = True
    complete = (
        result.get("metrics_complete", True) is not False
        and payload.get("metrics_collection", {}).get("complete", True) is not False
        and payload.get("topology_collection", {}).get("complete", True) is not False
        and measurement
    )
    if measurement:
        # The state recorder uses original sampled_at and deduplicates observations.
        state.record_interface_history()
    polling = state.settings.setdefault("polling", {})
    polling["last_poll_progress_at"] = time.time()
    polling["last_poll_progress_source"] = key
    state.persist()
    return {**result, "measurement": measurement, "metrics_complete": complete}


async def _poll_sources(
    state: WatchMeState, source: str, seed_configs: dict | None, publish: PublishCallback | None,
    *, inventory: bool,
) -> dict:
    state.reload()
    generation = getattr(state, "inventory_generation", 0)
    configs, explicit = _poll_configs(state, seed_configs)
    smc_configs = load_smc_configs(state)
    source_count = len(configs) + len(smc_configs)
    run_id = state.start_poll_run(source, seed_count=source_count)
    successes = failures = incomplete = discarded = observations = 0
    last_result = None
    tasks = []
    source_errors = []
    try:
        if not source_count:
            _finish_run(state, run_id, "skipped", 0, 0)
            return {"event": None, "snapshot": state.snapshot(), "successes": 0, "failures": 0}
        semaphore = asyncio.Semaphore(SOURCE_DISCOVERY_CONCURRENCY if inventory else METRIC_POLL_CONCURRENCY)
        known_macs = set(state.mac_labels)
        known_macs.update(
            str(device["mac"]) for device in state.devices
            if device.get("device_type") == "endpoint" and device.get("mac")
        )

        async def collect(item: dict) -> dict:
            async with semaphore:
                if item["kind"] == "smc":
                    timeout = SMC_SOURCE_TIMEOUT_SECONDS
                else:
                    timeout = INVENTORY_SOURCE_TIMEOUT_SECONDS if inventory else METRIC_SOURCE_TIMEOUT_SECONDS
                try:
                    if item["kind"] == "smc":
                        work = discover_smc(item["config"])
                    elif inventory:
                        work = discover_seed(item["config"], labeled_macs=known_macs)
                    else:
                        work = discover_seed_metrics(item["config"])
                    payload = await asyncio.wait_for(work, timeout=timeout)
                    if item["kind"] == "smc":
                        stamp = time.time()
                        payload["device"].setdefault("sampled_at", stamp)
                        for interface in payload["device"].get("interfaces", []):
                            interface.setdefault("sampled_at", stamp)
                    field = "discovery" if inventory or item["kind"] == "smc" else "metrics"
                    return {**item, field: payload}
                except TimeoutError:
                    return {**item, "error": TimeoutError(f"{item['kind']} source {item['key']} exceeded {timeout:g}s deadline")}
                except Exception as exc:
                    return {**item, "error": exc}

        for key, config in configs.items():
            guard = "credentials"
            if explicit:
                guard = "seed" if any(seed.get("key") == key for seed in state.seeds) else "ephemeral"
            tasks.append(asyncio.create_task(collect({"kind": "snmp", "key": key, "config": config, "guard": guard})))
        tasks.extend(
            asyncio.create_task(collect({"kind": "smc", "key": key, "config": config}))
            for key, config in smc_configs.items()
        )
        for finished in asyncio.as_completed(tasks):
            item = await finished
            error = item.get("error")
            result = None
            if error is None:
                try:
                    result = _apply_source(state, item, generation, seed_configs, lambda: _import_source(state, item, inventory))
                except Exception as exc:
                    error = exc
            if error is not None:
                def mark_failed():
                    if item["kind"] == "snmp":
                        return state.mark_live_poll_failed(str(error), item["key"])
                    return state.mark_smc_poll_failed(item["key"], str(error))

                try:
                    result = _apply_source(state, item, generation, seed_configs, mark_failed)
                except ConcurrentStateError:
                    failures += 1
                    source_errors.append(f"{item['key']}: could not persist failure after bounded retries")
                    continue
                if result is not None:
                    failures += 1
                    source_errors.append(f"{item['key']}: {error}")
            elif result is not None:
                observations += 1
                successes += bool(result["measurement"])
                incomplete += result["metrics_complete"] is False
            if result is None:
                discarded += 1
                continue
            last_result = result
            if publish and result.get("event"):
                await publish({
                    "type": "poll.failed" if error is not None else "poll.completed",
                    "event": result["event"], "source": item["key"],
                    "seed" if item["kind"] == "snmp" else "smc": item["key"],
                    "metrics_complete": result.get("metrics_complete", False),
                })
        if successes and not (failures or incomplete or discarded):
            status = "succeeded"
        elif observations:
            status = "partial"
        else:
            status = "failed" if failures else "aborted"
        diagnostics = source_errors
        if incomplete:
            diagnostics.append(f"{incomplete} incomplete source collection(s)")
        if discarded:
            diagnostics.append(f"{discarded} stale source result(s) discarded")
        error = "; ".join(diagnostics)
        _finish_run(state, run_id, status, successes, failures, error)
        return {
            "event": (last_result or {}).get("event"), "snapshot": state.snapshot(),
            "successes": successes, "failures": failures, "incomplete": incomplete,
            "discarded": discarded, "status": status, "error": error,
        }
    except asyncio.CancelledError:
        try:
            _finish_run(state, run_id, "aborted", successes, failures, "poll cancelled before all sources completed")
        except Exception as exc:
            print(f"watch.me could not persist aborted poll run: {exc}", flush=True)
        raise
    except Exception as exc:
        _finish_run(state, run_id, "failed", successes, failures, str(exc))
        raise
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def poll_live_seeds(
    state: WatchMeState, source: str, seed_configs: dict[str, SnmpSeedConfig] | None = None,
    publish: PublishCallback | None = None,
) -> dict[str, Any]:
    return await _poll_sources(state, source, seed_configs, publish, inventory=True)


async def poll_live_metrics(
    state: WatchMeState, source: str, seed_configs: dict[str, SnmpSeedConfig] | None = None,
    publish: PublishCallback | None = None,
) -> dict[str, Any]:
    return await _poll_sources(state, source, seed_configs, publish, inventory=False)
