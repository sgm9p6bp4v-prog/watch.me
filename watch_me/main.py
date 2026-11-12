from __future__ import annotations

import asyncio
from ipaddress import IPv4Address, ip_address
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

from .poller_service import PollerSupervisor
from .polling import (
    load_seed_configs,
    poll_live_seeds,
    seed_credentials_record,
    seed_key,
    seed_metadata,
)
from .smc import SmcSourceConfig, discover_smc
from .snmp_live import SnmpSeedConfig, discover_seed
from .state import WatchMeState
from .storage import default_database_url
from .persistence_merge import ConcurrentStateError
from .network_test import QLAB_B_SOURCE, NetworkTestError, NetworkTestService, TestRequest
from .network_path import build_network_path, get_cached_neighbor_mac, get_local_source
from .network_route_sampling import make_route_sampler


ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
STATE_PATH = ROOT_DIR / "data" / "watch.me_state.json"
if not STATE_PATH.exists() and (ROOT_DIR / "data" / "netwatch_state.json").exists():
    STATE_PATH = ROOT_DIR / "data" / "netwatch_state.json"
DATABASE_URL = default_database_url(ROOT_DIR)

app = FastAPI(title="watch.me", version="0.1.0")
state = WatchMeState(STATE_PATH, DATABASE_URL, load_history=False)
poller_supervisor = PollerSupervisor(state, ROOT_DIR)
subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
seed_configs: dict[str, SnmpSeedConfig] = {}
poll_lock = asyncio.Lock()
network_test_service: NetworkTestService | None = None


@app.exception_handler(ConcurrentStateError)
async def concurrent_edit(_request, exc: ConcurrentStateError) -> JSONResponse:
    state.reload()
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(NetworkTestError)
async def speed_test_error(_request, exc: NetworkTestError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                        headers={"Cache-Control": "no-store"})


class SnmpSeedRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=161, ge=1, le=65535)
    version: str = Field(default="2c", pattern="^(2c|3)$")
    community: str = ""
    username: str = ""
    auth_key: str = ""
    priv_key: str = ""
    auth_protocol: str = "SHA"
    priv_protocol: str = "AES"


class SmcSourceRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=80, ge=1, le=65535)
    scheme: str = Field(default="http", pattern="^(http|https)$")


class PollingRequest(BaseModel):
    enabled: bool
    interval_seconds: int = Field(default=30, ge=5, le=3600)


class TopologyLayoutPoint(BaseModel):
    x: float
    y: float
    locked: bool = False


class TopologyLayoutRequest(BaseModel):
    layouts: dict[str, TopologyLayoutPoint]


class MacLabelRequest(BaseModel):
    mac: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=400)


class DeviceLabelRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=200)
    name: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=400)


class InterfaceAlertingRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=200)
    interface_id: str = Field(min_length=1, max_length=240)
    enabled: StrictBool

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def publish(message: dict[str, Any]) -> None:
    stale: list[asyncio.Queue[dict[str, Any]]] = []
    for queue in subscribers:
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            stale.append(queue)
    for queue in stale:
        subscribers.discard(queue)


def load_persisted_seed_configs() -> int:
    return len(load_seed_configs(state, seed_configs))


async def prepare_route_sampler(source: dict, target: str):
    neighbor = await get_cached_neighbor_mac(target, source.get("interface"))
    state.reload()
    return make_route_sampler(state.devices, state.links, load_seed_configs(state), source, target, neighbor)


@app.on_event("startup")
async def startup() -> None:
    global network_test_service
    state.reload()
    load_persisted_seed_configs()
    if state.store is not None:
        candidate = NetworkTestService(state.store.engine, qlab_ssh_dir=ROOT_DIR / "data" / "network-test-ssh",
                                       prepare_route_sampler=prepare_route_sampler)
        try:
            await candidate.start()
        except Exception:
            logging.getLogger(__name__).exception("Speed test service unavailable; monitoring remains active")
            await candidate.shutdown()
        else:
            network_test_service = candidate
    await poller_supervisor.start()


@app.on_event("shutdown")
async def shutdown() -> None:
    global network_test_service
    if network_test_service is not None:
        await network_test_service.shutdown()
        network_test_service = None
    await poller_supervisor.stop()


@app.get("/api/health")
async def health() -> dict[str, Any]:
    state.reload()
    summary = state.operational_summary()
    return {"status": "ok", "service": "watch.me", "storage": state.storage_backend,
            "monitoring_status": summary["poll_health"]["status"],
            "poller_alive": summary["poll_health"]["poller_alive"]}


@app.get("/api/snapshot")
async def snapshot(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    state.reload()
    data = state.snapshot()
    data["runtime"] = {
        "seed_credentials_loaded": len(seed_configs),
        "seed_credentials_saved": len(state.seed_credentials),
        "smc_sources_saved": len(state.smc_sources),
        "storage_backend": state.storage_backend,
        "external_poller_alive": state.is_external_poller_alive(),
        "last_poll_run": state.poll_runs[0] if state.poll_runs else None,
    }
    return data


@app.get("/api/poll-runs")
async def poll_runs(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    state.reload()
    return {"poll_runs": state.poll_runs}


@app.get("/api/devices/{device_id}/history")
async def device_history(device_id: str, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    state.reload()
    result = state.get_device_history(device_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return result


def _speed_test_service() -> NetworkTestService:
    if network_test_service is None:
        raise HTTPException(status_code=503, detail="Speed test service is unavailable")
    return network_test_service


def _require_local_speed_test(request: Request) -> None:
    try:
        local_peer = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        local_peer = False
    if not local_peer:
        raise HTTPException(status_code=403, detail="Speed tests require a loopback connection")
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(status_code=403, detail="Speed tests are available only on this Mac")
    origin = request.headers.get("origin")
    if origin and origin not in {"http://127.0.0.1:5173", "http://localhost:5173"}:
        raise HTTPException(status_code=403, detail="Cross-origin speed tests are not allowed")


@app.get("/api/network-tests/config")
async def network_test_config(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    service = _speed_test_service()
    state.reload()
    targets = {}
    for device in state.devices:
        try:
            address = IPv4Address(device.get("ip", ""))
            TestRequest(target=str(address))
        except (ValueError, TypeError):
            continue
        targets.setdefault(str(address), {
            "name": str(device.get("name") or address), "ip": str(address),
            "device_id": device["id"], "status": device.get("status", "unknown"),
        })
    return {
        **await service.capabilities(),
        "targets": sorted(targets.values(), key=lambda item: (item["name"].casefold(), item["ip"])),
        "runs": service.list_runs(),
    }


@app.get("/api/network-tests/path")
async def network_test_path(target: str, response: Response, origin: Literal["local", "qlab-b"] = "local") -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        validated = TestRequest(target=target, origin=origin)
    except ValueError:
        detail = "QLab B tests are limited to the configured QNAP" if origin == "qlab-b" else "Enter a private unicast IPv4 destination"
        raise HTTPException(status_code=422, detail=detail) from None
    source = dict(QLAB_B_SOURCE) if origin == "qlab-b" else await get_local_source(validated.target)
    neighbor = await get_cached_neighbor_mac(validated.target, source.get("interface")) if origin == "local" else None
    state.reload()
    return {
        **build_network_path(state.devices, state.links, source, validated.target, target_mac=neighbor),
        "source": source,
    }


@app.get("/api/network-tests")
async def network_test_history(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"runs": _speed_test_service().list_runs()}


@app.post("/api/network-tests", status_code=201)
async def start_network_test(payload: TestRequest, request: Request) -> dict[str, Any]:
    _require_local_speed_test(request)
    try:
        return await _speed_test_service().start_test(payload)
    except NetworkTestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None


@app.get("/api/network-tests/{test_id}")
async def network_test_result(test_id: str, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    result = _speed_test_service().get(test_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Speed test not found")
    return result


@app.post("/api/network-tests/{test_id}/cancel")
async def cancel_network_test(test_id: str, request: Request) -> dict[str, Any]:
    _require_local_speed_test(request)
    try:
        return await _speed_test_service().cancel(test_id)
    except NetworkTestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None


@app.post("/api/poll")
async def run_poll() -> dict[str, Any]:
    state.reload()
    if state.mode == "live":
        if state.is_external_poller_alive():
            result = state.request_manual_poll("manual poll")
            await publish({"type": "poll.queued", "event": result["event"]})
            return result
        async with poll_lock:
            return await poll_live_seeds(state, "manual poll fallback", seed_configs, publish)
    result = state.run_poll()
    await publish({"type": "poll.completed", "event": result["event"]})
    return result


@app.post("/api/discovery")
async def run_discovery() -> dict[str, Any]:
    state.reload()
    if state.mode == "live":
        if state.is_external_poller_alive():
            result = state.request_manual_poll("LLDP discovery")
            await publish({"type": "poll.queued", "event": result["event"]})
            return result
        async with poll_lock:
            return await poll_live_seeds(state, "LLDP discovery fallback", seed_configs, publish)
    result = state.run_discovery()
    await publish({"type": "discovery.completed", "event": result["event"]})
    return result


@app.post("/api/polling")
async def update_polling(payload: PollingRequest) -> dict[str, Any]:
    state.reload()
    result = state.set_backend_polling(payload.enabled, payload.interval_seconds)
    await publish({"type": "polling.updated", "event": result["event"]})
    return result


@app.post("/api/topology/layout")
async def save_topology_layout(payload: TopologyLayoutRequest) -> dict[str, Any]:
    state.reload()
    result = state.update_device_layouts(
        {device_id: point.model_dump() for device_id, point in payload.layouts.items()}
    )
    await publish({"type": "topology.layout.saved", "event": result["event"]})
    return result


@app.post("/api/interface-alerting")
async def update_interface_alerting(payload: InterfaceAlertingRequest) -> dict[str, Any]:
    state.reload()
    try:
        result = state.set_interface_alerting(payload.device_id, payload.interface_id, payload.enabled)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await publish({"type": "interface.alerting.updated", "event": result["event"]})
    return result


@app.post("/api/mac-labels")
async def save_mac_label(payload: MacLabelRequest) -> dict[str, Any]:
    state.reload()
    try:
        result = state.update_mac_label(payload.mac, payload.name, payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await publish({"type": "mac.label.saved", "event": result["event"]})
    return result


@app.post("/api/device-labels")
async def save_device_label(payload: DeviceLabelRequest) -> dict[str, Any]:
    state.reload()
    try:
        result = state.update_device_label(payload.device_id, payload.name, payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await publish({"type": "device.label.saved", "event": result["event"]})
    return result


@app.post("/api/live/clear")
async def clear_live_inventory() -> dict[str, Any]:
    state.reload()
    seed_configs.clear()
    result = state.clear_live_inventory()
    await publish({"type": "live.cleared", "event": result["event"]})
    return result


@app.post("/api/live/seed")
async def add_live_seed(seed: SnmpSeedRequest) -> dict[str, Any]:
    state.reload()
    generation = state.inventory_generation
    if seed.version == "2c" and not seed.community:
        raise HTTPException(status_code=400, detail="SNMPv2c community is required")
    if seed.version == "3" and not seed.username:
        raise HTTPException(status_code=400, detail="SNMPv3 username is required")
    config = SnmpSeedConfig(
        host=seed.host.strip(),
        port=seed.port,
        version=seed.version,
        community=seed.community,
        username=seed.username,
        auth_key=seed.auth_key,
        priv_key=seed.priv_key,
        auth_protocol=seed.auth_protocol,
        priv_protocol=seed.priv_protocol,
    )
    try:
        discovery = await asyncio.wait_for(discover_seed(config, labeled_macs=set(state.mac_labels)), timeout=120)
    except Exception as exc:
        state.reload()
        event = state.add_event(f"Live seed failed for {seed.host}: {exc}")
        await publish({"type": "live.seed.failed", "event": event})
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    state.reload()
    if generation != state.inventory_generation:
        raise HTTPException(status_code=409, detail="Inventory was cleared during discovery; add the host again")
    key = seed_key(config)
    with state.deferred_persistence():
        state.register_seed_credentials(seed_credentials_record(config))
        state.register_live_seed(seed_metadata(config, discovery, discovery["device"].get("status", "unknown")))
        result = state.import_live_discovery(discovery, key)
    seed_configs[key] = config
    result["snapshot"] = state.snapshot()
    await publish({"type": "live.seed.imported", "event": result["event"]})
    return {
        "seed": state.seeds,
        "system": discovery["system"],
        "counts": discovery["counts"],
        "snapshot": result["snapshot"],
        "event": result["event"],
    }


@app.post("/api/live/smc")
async def add_smc_source(source: SmcSourceRequest) -> dict[str, Any]:
    state.reload()
    generation = state.inventory_generation
    try:
        config = SmcSourceConfig(
            host=source.host.strip(),
            port=source.port,
            scheme=source.scheme,
        )
        discovery = await asyncio.wait_for(discover_smc(config), timeout=30)
    except Exception as exc:
        state.reload()
        event = state.add_event(f"SMC host failed for {source.host}: {exc}")
        await publish({"type": "live.smc.failed", "event": event})
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    state.reload()
    if generation != state.inventory_generation:
        raise HTTPException(status_code=409, detail="Inventory was cleared during discovery; add the host again")
    with state.deferred_persistence():
        state.register_smc_source(discovery["source"])
        result = state.import_smc_discovery(discovery, config.key)
    result["snapshot"] = state.snapshot()
    await publish({"type": "live.smc.imported", "event": result["event"]})
    return {
        "source": discovery["source"],
        "machine": discovery["machine"],
        "counts": discovery["counts"],
        "snapshot": result["snapshot"],
        "event": result["event"],
    }


@app.post("/api/alerts/{alert_id}/ack")
async def acknowledge_alert(alert_id: str) -> dict[str, Any]:
    state.reload()
    result = state.update_alert(alert_id, "ack")
    if result is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    await publish({"type": "alert.updated", "event": result["event"], "alert": result["alert"]})
    return result


@app.post("/api/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: str) -> dict[str, Any]:
    state.reload()
    result = state.update_alert(alert_id, "resolve")
    if result is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    await publish({"type": "alert.updated", "event": result["event"], "alert": result["alert"]})
    return result


@app.websocket("/ws/events")
async def events_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=20)
    subscribers.add(queue)
    await websocket.send_json({"type": "connected", "event": {"text": "WebSocket event stream connected"}})
    try:
        while True:
            message = await queue.get()
            await websocket.send_json(message)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        subscribers.discard(queue)


@app.get("/assets/network-test.js", include_in_schema=False)
async def network_test_script() -> FileResponse:
    return FileResponse(Path(__file__).with_name("previews") / "network-test.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-store"})


app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/preview/network-test", include_in_schema=False)
async def network_test_preview() -> FileResponse:
    return FileResponse(
        Path(__file__).with_name("previews") / "network-test.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
