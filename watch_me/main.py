from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import smtplib
import ssl
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

from .alert_email import MAILPIT_PORT, automatic_mailpit_host, mailpit_tls_context, run_alert_email_worker, send_test_alert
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


ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
STATE_PATH = ROOT_DIR / "data" / "watch.me_state.json"
if not STATE_PATH.exists() and (ROOT_DIR / "data" / "netwatch_state.json").exists():
    STATE_PATH = ROOT_DIR / "data" / "netwatch_state.json"
DATABASE_URL = default_database_url(ROOT_DIR)
MAILPIT_CONFIG_PATH = ROOT_DIR / "data/watch.me.mailpit.json"
TEST_MAILPIT_HOST = "192.168.0.11"

app = FastAPI(title="watch.me", version="0.1.0")
state = WatchMeState(STATE_PATH, DATABASE_URL, load_history=False)
poller_supervisor = PollerSupervisor(state, ROOT_DIR)
subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
seed_configs: dict[str, SnmpSeedConfig] = {}
poll_lock = asyncio.Lock()
alert_email_stop = asyncio.Event()
alert_email_task: asyncio.Task[None] | None = None
test_alert_lock = asyncio.Lock()


@app.exception_handler(ConcurrentStateError)
async def concurrent_edit(_request, exc: ConcurrentStateError) -> JSONResponse:
    state.reload()
    return JSONResponse(status_code=409, content={"detail": str(exc)})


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


@app.on_event("startup")
async def startup() -> None:
    global alert_email_task
    state.reload()
    load_persisted_seed_configs()
    await poller_supervisor.start()
    if not state.store or alert_email_task is not None:
        return
    log = logging.getLogger("uvicorn.error")
    try:
        host = automatic_mailpit_host(MAILPIT_CONFIG_PATH)
        context = mailpit_tls_context(MAILPIT_CONFIG_PATH) if host is not None else None
    except (OSError, ValueError) as exc:
        log.error("Alert email disabled: %s", exc)
        return
    if host is None:
        return
    alert_email_stop.clear()
    alert_email_task = asyncio.create_task(
        run_alert_email_worker(state.store.engine, ROOT_DIR / "data/watch.me.alert-email.lock", alert_email_stop, host, context),
        name="watch.me Mailpit alerts",
    )
    log.info("Automatic critical alert emails configured for Mailpit at %s:%s (%s)",
             host, MAILPIT_PORT, "verified STARTTLS required" if context is not None else "unencrypted")


@app.on_event("shutdown")
async def shutdown() -> None:
    global alert_email_task
    try:
        if alert_email_task is not None:
            alert_email_stop.set()
            await alert_email_task
            alert_email_task = None
    finally:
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


@app.post("/api/notifications/test-alert")
async def send_dashboard_test_alert(request: Request) -> dict[str, str | int]:
    loopback = {"127.0.0.1", "::1"}
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if (request.client is None or request.client.host not in loopback
            or request.url.hostname not in loopback | {"localhost"}
            or request.headers.get("origin") not in {None, origin}):
        raise HTTPException(status_code=403, detail="The test alert is only available from this Mac.")
    if test_alert_lock.locked():
        raise HTTPException(status_code=409, detail="A test alert is already being sent.")

    target = f"{TEST_MAILPIT_HOST}:{MAILPIT_PORT}"
    async with test_alert_lock:
        try:
            context = mailpit_tls_context(MAILPIT_CONFIG_PATH)
            accepted = await asyncio.to_thread(send_test_alert, TEST_MAILPIT_HOST, context)
        except ssl.SSLCertVerificationError as exc:
            raise HTTPException(status_code=502, detail="Mailpit certificate verification failed. No unencrypted retry was made.") from exc
        except smtplib.SMTPNotSupportedError as exc:
            raise HTTPException(status_code=502, detail="Mailpit does not support the required STARTTLS. No unencrypted retry was made.") from exc
        except ValueError as exc:
            raise HTTPException(status_code=503, detail="Invalid Mailpit TLS configuration.") from exc
        except ConnectionRefusedError as exc:
            raise HTTPException(status_code=503, detail=f"Windows refused the connection on {target}. Check that Mailpit is listening.") from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=f"No SMTP confirmation from Windows ({target}). Check the LAN and the Mailpit inbox before retrying.") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise HTTPException(status_code=502, detail=f"Could not confirm delivery to Windows ({target}). Check the Mailpit inbox before retrying.") from exc
    if accepted != 1:
        raise HTTPException(status_code=502, detail="No test alert was accepted.")
    return {"status": "accepted", "host": TEST_MAILPIT_HOST, "port": MAILPIT_PORT}


@app.get("/api/devices/{device_id}/history")
async def device_history(device_id: str, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    state.reload()
    result = state.get_device_history(device_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return result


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


app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
