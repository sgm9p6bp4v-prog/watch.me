from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
import time
from typing import Any, Callable

from .persistence_merge import ConcurrentStateError
from .poller_service import poller_lock
from .polling import load_seed_configs, poll_live_metrics, poll_live_seeds
from .state import WatchMeState
from .storage import default_database_url


ROOT_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT_DIR / "data" / "watch.me_state.json"
if not STATE_PATH.exists() and (ROOT_DIR / "data" / "netwatch_state.json").exists():
    STATE_PATH = ROOT_DIR / "data" / "netwatch_state.json"
DATABASE_URL = default_database_url(ROOT_DIR)
METRICS_CYCLE_TIMEOUT_SECONDS = 180.0
INVENTORY_CYCLE_TIMEOUT_SECONDS = 300.0
PERSISTENCE_RETRIES = 2


def _poll_interval_seconds(state: WatchMeState) -> int:
    polling = state.settings.get("polling", {})
    try:
        return max(5, min(3600, int(polling.get("backend_interval_seconds") or 30)))
    except (TypeError, ValueError):
        return 30


def _inventory_interval_seconds(state: WatchMeState) -> int:
    polling = state.settings.get("polling", {})
    try:
        return max(60, min(86400, int(polling.get("inventory_minutes") or 15) * 60))
    except (TypeError, ValueError):
        return 15 * 60


def _cycle_timeout_seconds(state: WatchMeState, inventory: bool) -> float:
    default = INVENTORY_CYCLE_TIMEOUT_SECONDS if inventory else METRICS_CYCLE_TIMEOUT_SECONDS
    key = "inventory_cycle_timeout_seconds" if inventory else "metrics_cycle_timeout_seconds"
    try:
        value = float(state.settings.get("polling", {}).get(key, default))
        return max(1.0, min(900.0, value)) if math.isfinite(value) and value > 0 else default
    except (TypeError, ValueError):
        return default


def _runtime_change(state: WatchMeState, operation: Callable[[], Any]) -> Any:
    for attempt in range(PERSISTENCE_RETRIES + 1):
        state.reload()
        try:
            with state.deferred_persistence():
                return operation()
        except ConcurrentStateError:
            if attempt == PERSISTENCE_RETRIES:
                raise


def _record_cycle_failure(
    state: WatchMeState, source: str, previous_runs: set[str], reason: str,
) -> dict[str, Any]:
    def record():
        run = next((run for run in state.poll_runs
                    if run.get("id") not in previous_runs and run.get("source") == source), None)
        run_id = run["id"] if run else state.start_poll_run(source)
        successes = int((run or {}).get("successes") or 0)
        failures = max(1, int((run or {}).get("failures") or 0))
        state.finish_poll_run(run_id, "failed", successes=successes, failures=failures, error=reason)
        event = state.add_event(f"Poller cycle failed ({source}): {reason}")
        state.settings.setdefault("polling", {})["last_poll_error"] = reason
        return {"event": event, "successes": successes, "failures": failures, "error": reason}

    return _runtime_change(state, record)


async def _keep_polling_heartbeat(state: WatchMeState, pid: int, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except TimeoutError:
            try:
                # Heartbeats describe process liveness, never collection progress.
                _runtime_change(state, lambda: state.update_external_poller_status("polling", pid))
            except Exception as exc:
                print(f"watch.me poller heartbeat failed: {exc}", flush=True)


async def run_poller() -> None:
    state = WatchMeState(STATE_PATH, DATABASE_URL, load_history=False)
    recovered_runs = state.recover_interrupted_poll_runs()
    next_poll_at = 0.0
    next_inventory_at = time.time() + _inventory_interval_seconds(state)
    last_heartbeat_at = 0.0
    pid = os.getpid()
    print(f"watch.me poller started pid={pid} storage={state.storage_backend}", flush=True)
    if recovered_runs:
        print(f"Recovered {recovered_runs} interrupted poll run(s)", flush=True)

    try:
        while True:
            state.reload()
            now = time.time()
            interval = _poll_interval_seconds(state)
            inventory_interval = _inventory_interval_seconds(state)
            polling_settings = state.settings.get("polling", {})
            auto_enabled = bool(polling_settings.get("backend_auto_poll"))
            manual_request = state.pending_manual_poll_request()

            if now - last_heartbeat_at >= 10:
                try:
                    _runtime_change(state, lambda: state.update_external_poller_status("running", pid))
                except Exception as exc:
                    print(f"watch.me poller heartbeat failed: {exc}", flush=True)
                last_heartbeat_at = now

            should_poll = bool(manual_request) or (auto_enabled and now >= next_poll_at)
            if should_poll:
                cycle_started_at = time.time()
                seed_configs = load_seed_configs(state)
                full_inventory = bool(manual_request) or now >= next_inventory_at
                source = (
                    manual_request["source"]
                    if manual_request
                    else "scheduled inventory"
                    if full_inventory
                    else "scheduled metrics"
                )
                try:
                    _runtime_change(state, lambda: state.update_external_poller_status("polling", pid))
                except Exception as exc:
                    print(f"watch.me poller could not persist polling status: {exc}", flush=True)
                started = time.monotonic()
                result: dict[str, Any] | None = None
                heartbeat_stop = asyncio.Event()
                heartbeat_task = asyncio.create_task(_keep_polling_heartbeat(state, pid, heartbeat_stop))
                previous_runs = {run["id"] for run in state.poll_runs}
                timeout = _cycle_timeout_seconds(state, full_inventory)
                cancelled = False
                try:
                    work = (
                        poll_live_seeds(state, source, seed_configs) if full_inventory
                        else poll_live_metrics(state, source, seed_configs)
                    )
                    result = await asyncio.wait_for(work, timeout=timeout)
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                except Exception as exc:
                    reason = str(exc)
                    if isinstance(exc, TimeoutError):
                        reason = f"{'inventory' if full_inventory else 'metrics'} cycle exceeded {timeout:g}s deadline"
                    try:
                        result = _record_cycle_failure(state, source, previous_runs, reason)
                    except Exception as record_error:
                        result = {"successes": 0, "failures": 1, "error": reason}
                        print(f"watch.me poller could not persist cycle failure: {record_error}", flush=True)
                    print(f"watch.me poller cycle failed: {reason}", flush=True)
                finally:
                    heartbeat_stop.set()
                    heartbeat_task.cancel()
                    await asyncio.gather(heartbeat_task, return_exceptions=True)
                    elapsed_ms = round((time.monotonic() - started) * 1000)

                    def finish_cycle():
                        polling = state.settings.setdefault("polling", {})
                        polling["last_poll_duration_ms"] = elapsed_ms
                        polling["last_poll_finished_at"] = time.time()
                        if result is not None:
                            polling["last_poll_error"] = result.get("error", "")
                        if manual_request and not cancelled:
                            state.complete_manual_poll_request(manual_request["id"], result or {})
                        state.persist()
                        if not cancelled:
                            state.update_external_poller_status("running", pid)

                    try:
                        _runtime_change(state, finish_cycle)
                    except Exception as exc:
                        print(f"watch.me poller could not persist cycle completion: {exc}", flush=True)
                    last_heartbeat_at = time.time()
                if full_inventory:
                    next_inventory_at = time.time() + inventory_interval
                    next_poll_at = time.time() + interval
                else:
                    next_poll_at = max(cycle_started_at + interval, time.time() + 1)

            await asyncio.sleep(1)
    except asyncio.CancelledError:
        raise
    finally:
        try:
            _runtime_change(state, lambda: state.update_external_poller_status("stopped", pid))
        except Exception as exc:
            print(f"watch.me poller could not persist stopped status: {exc}", flush=True)
        print("watch.me poller stopped", flush=True)


def main() -> None:
    with poller_lock(ROOT_DIR / "data" / "watch.me.poller.lock") as acquired:
        if not acquired:
            print("watch.me poller already running; skipping duplicate startup", flush=True)
            return
        try:
            asyncio.run(run_poller())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
