from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from watch_me.network_test import NetworkTestError


@pytest.fixture
def api(monkeypatch):
    state = SimpleNamespace(
        store=None, reload=lambda: None, links=[],
        devices=[{"id": "target", "ip": "192.168.0.8", "name": "QLab B", "status": "observed"},
                 {"id": "missing", "ip": "unknown", "name": "No address"}],
    )
    path = Path(__file__).resolve().parents[1] / "watch_me/main.py"
    spec = importlib.util.spec_from_file_location("watch_me._network_api_test", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(__import__("sys").modules, spec.name, module)
    with patch("watch_me.state.WatchMeState", return_value=state):
        spec.loader.exec_module(module)

    class FakeService:
        def __init__(self):
            self.started = []
            self.cancelled = []
        async def capabilities(self):
            return {"available": True, "binary_version": "iperf 3.21", "limits": {"duration_max": 30}}
        def list_runs(self):
            return []
        def get(self, identity):
            return {"id": identity, "status": "succeeded"} if identity == "known" else None
        async def start_test(self, payload):
            self.started.append(payload.model_dump())
            return {"id": "new", "status": "queued", "request": payload.model_dump()}
        async def cancel(self, identity):
            self.cancelled.append(identity)
            if identity != "known":
                raise NetworkTestError(404, "Unknown test")
            return {"id": identity, "status": "cancelled"}
    module.network_test_service = FakeService()
    return module


def request(api, path, method="GET", payload=None, origin=None, host="127.0.0.1:5173", client_host="127.0.0.1"):
    async def run():
        messages = []
        body = json.dumps(payload).encode() if payload is not None else b""
        route, _, query = path.partition("?")
        headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
        if origin:
            headers.append((b"origin", origin.encode()))
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        async def send(message):
            messages.append(message)
        await api.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                       "method": method, "scheme": "http", "path": route, "raw_path": route.encode(),
                       "query_string": query.encode(), "headers": headers,
                       "client": (client_host, 1234), "server": ("127.0.0.1", 5173)}, receive, send)
        return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages[1:]))
    return asyncio.run(run())


def test_config_returns_real_capabilities_and_addressed_inventory_only(api):
    status, body = request(api, "/api/network-tests/config")
    assert status == 200 and body["available"] is True
    assert body["targets"] == [{"name": "QLab B", "ip": "192.168.0.8", "device_id": "target", "status": "observed"}]
    assert body["runs"] == []
    assert api.network_test_service.started == []


def test_start_is_explicit_and_cancel_preserves_terminal_state(api):
    status, body = request(api, "/api/network-tests", "POST", {"target": "192.168.0.8"}, origin="http://127.0.0.1:5173")
    assert status == 201 and body["status"] == "queued"
    assert api.network_test_service.started[0]["rate_mbps"] == 50
    assert request(api, "/api/network-tests/known/cancel", "POST")[1]["status"] == "cancelled"
    assert request(api, "/api/network-tests/missing/cancel", "POST")[0] == 404


@pytest.mark.parametrize("payload", [
    {"target": "example.org"}, {"target": "8.8.8.8"}, {"target": "127.0.0.1"},
    {"target": "192.168.0.8", "duration": 31}, {"target": "192.168.0.8", "rate_mbps": 201},
    {"target": "192.168.0.8", "command": "unsafe"}, {"target": "192.168.0.8", "duration": True},
    {"origin": "arbitrary-ssh-host", "target": "192.168.0.241"},
    {"origin": "qlab-b", "target": "192.168.0.8"},
    {"origin": "qlab-b", "target": "192.168.0.241", "port": 22},
])
def test_api_rejects_invalid_or_extra_parameters_without_launching(api, payload):
    assert request(api, "/api/network-tests", "POST", payload)[0] == 422
    assert api.network_test_service.started == []


@pytest.mark.parametrize("path", ["/api/network-tests", "/api/network-tests/known/cancel"])
def test_foreign_origins_cannot_generate_or_cancel_traffic(api, path):
    assert request(api, path, "POST", {"target": "192.168.0.8"}, origin="https://foreign.example")[0] == 403
    assert api.network_test_service.started == api.network_test_service.cancelled == []


def test_rebinding_host_is_rejected(api):
    assert request(api, "/api/network-tests", "POST", {"target": "192.168.0.8"}, host="foreign.example:5173")[0] == 403


@pytest.mark.parametrize("path", ["/api/network-tests", "/api/network-tests/known/cancel"])
def test_spoofed_local_host_does_not_authorize_a_remote_peer(api, path):
    assert request(api, path, "POST", {"target": "192.168.0.8"}, client_host="192.168.0.20")[0] == 403
    assert api.network_test_service.started == api.network_test_service.cancelled == []


def test_history_missing_results_and_unavailable_service_are_truthful(api):
    assert request(api, "/api/network-tests")[1] == {"runs": []}
    assert request(api, "/api/network-tests/known")[1]["status"] == "succeeded"
    assert request(api, "/api/network-tests/missing")[0] == 404
    api.network_test_service = None
    assert request(api, "/api/network-tests/config")[0] == 503


def test_path_is_read_only_and_never_launches_a_test(api, monkeypatch):
    async def source(target):
        return {"name": "Mac watch.me", "ip": "192.168.0.242", "mac": None, "interface": "en12"}
    monkeypatch.setattr(api, "get_local_source", source)
    status, body = request(api, "/api/network-tests/path?target=192.168.0.8")
    assert status == 200 and body["status"] == "unknown"
    assert body["target_node_id"] == "target"
    assert body["path_link_ids"] == []
    assert request(api, "/api/network-tests/path?target=example.org")[0] == 422
    assert api.network_test_service.started == []


def test_qlab_path_uses_configured_source_and_never_opens_ssh(api, monkeypatch):
    async def local_source(_target):
        pytest.fail("remote origin must not use the watch.me Mac route")
    monkeypatch.setattr(api, "get_local_source", local_source)
    status, body = request(api, "/api/network-tests/path?origin=qlab-b&target=192.168.0.241")
    assert status == 200 and body["source"]["ip"] == "192.168.0.8"
    assert body["status"] == "unknown"
    assert request(api, "/api/network-tests/path?origin=qlab-b&target=192.168.0.8")[0] == 422
    assert api.network_test_service.started == []


def test_history_storage_errors_are_503_not_empty_success(api):
    def fail():
        raise NetworkTestError(503, "persistence_error")
    api.network_test_service.list_runs = fail
    assert request(api, "/api/network-tests")[0] == 503
