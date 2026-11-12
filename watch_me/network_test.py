"""Bounded iperf3 runs; no inventory or application-state writes."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from sqlalchemy import JSON, Column, MetaData, String, Table, delete, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError


logger = logging.getLogger(__name__)
metadata = MetaData()
network_test_runs = Table(
    "network_test_runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("status", String(16), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("payload", JSON, nullable=False),
)
HISTORY_CAP = 100
OUTPUT_CAP = 2 * 1024 * 1024
LINE_CAP = 128 * 1024
STDERR_CAP = 64 * 1024
WATCHDOG_GRACE = 12
TERMINATE_GRACE = 1.0
PRIVATE_NETWORKS = tuple(IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
QLAB_B_SOURCE = dict(name="QLab B", ip="192.168.0.8", interface=None, mac=None)
QLAB_B_TARGET = dict(name="QNAP TS-431X2", ip="192.168.0.241", port=5201)
SUMMARY_KEYS = (
    "sent_bps", "received_bps", "sent_bytes", "received_bytes", "seconds",
    "retransmits", "jitter_ms", "lost_packets", "lost_percent",
)


class NetworkTestError(RuntimeError):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        self.code = detail.split(":", 1)[0]
        super().__init__(detail)


def _target(value: str, allow_loopback: bool = False) -> str:
    try:
        ip = IPv4Address(value)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid_target: numeric private IPv4 required") from exc
    if allow_loopback and ip.is_loopback:
        return str(ip)
    # Without a subnet mask, reject potential network/directed-broadcast endings.
    if not any(ip in network for network in PRIVATE_NETWORKS) or int(ip) & 255 in (0, 255):
        raise ValueError("invalid_target: private unicast IPv4 required (no .0/.255)")
    return str(ip)


class TestRequest(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid", strict=True)
    target: str
    origin: Literal["local", "qlab-b"] = "local"
    port: int = Field(default=5201, ge=1, le=65535)
    protocol: Literal["TCP", "UDP"] = "TCP"
    direction: Literal["send", "receive", "both"] = "send"
    duration: int = Field(default=10, ge=1, le=30)
    rate_mbps: int = Field(default=50, ge=1, le=200)

    @field_validator("target")
    @classmethod
    def private_target(cls, value: str, info: ValidationInfo) -> str:
        return _target(value, bool(info.context and info.context.get("allow_loopback")))

    @model_validator(mode="after")
    def aggregate_limit(self) -> TestRequest:
        if self.origin == "qlab-b" and (self.target, self.port) != (QLAB_B_TARGET["ip"], QLAB_B_TARGET["port"]):
            raise ValueError("invalid_target: QLab B tests are limited to the configured QNAP on port 5201")
        if self.direction == "both" and self.rate_mbps > 100:
            raise ValueError("rate_limit: bidirectional rate must be <=100 Mbps per direction")
        return self


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_summary() -> dict:
    return dict.fromkeys(SUMMARY_KEYS)


def _number(data: dict, key: str, *, required: bool = False, integer: bool = False):
    value = data.get(key)
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NetworkTestError(502, f"malformed_output: invalid {key}")
    try:
        valid = math.isfinite(value) and value >= 0 and (not integer or int(value) == value)
    except OverflowError:
        valid = False
    if not valid:
        raise NetworkTestError(502, f"malformed_output: invalid {key}")
    return int(value) if integer else value


def _loads(value: bytes) -> Any:
    try:
        result = json.loads(value)
        json.dumps(result, allow_nan=False)
        return result
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise NetworkTestError(502, "malformed_output: invalid or non-finite JSON") from exc


def _summary(end: dict, suffix: str, protocol: str) -> dict:
    sent, received = end.get("sum_sent" + suffix), end.get("sum_received" + suffix)
    if not isinstance(sent, dict) or not isinstance(received, dict):
        raise NetworkTestError(502, "unsupported_output: separate sender/receiver summaries required")
    result = _empty_summary()
    for role, data in (("sent", sent), ("received", received)):
        seconds = _number(data, "seconds", required=True)
        if seconds <= 0:
            raise NetworkTestError(502, "unsupported_output: summary has no measured duration")
        result[role + "_bps"] = _number(data, "bits_per_second", required=True)
        result[role + "_bytes"] = _number(data, "bytes", integer=True)
    # Seconds and loss describe the receiver's observation, never a requested duration.
    result["seconds"] = received["seconds"]
    result["retransmits"] = _number(sent, "retransmits", integer=True) if protocol == "TCP" else None
    if protocol == "UDP":
        for key in ("jitter_ms", "lost_packets", "lost_percent"):
            result[key] = _number(received, key, integer=key == "lost_packets")
        if result["lost_percent"] is not None and result["lost_percent"] > 100:
            raise NetworkTestError(502, "malformed_output: loss exceeds 100 percent")
    return result


def _interval(record: dict, data: dict) -> None:
    direction = record["request"]["direction"]
    for name, key in (("send", "sum"), ("receive", "sum_bidir_reverse")) if direction == "both" else ((direction, "sum"),):
        item = data.get(key)
        if not isinstance(item, dict) or item.get("sender") is not (name == "send"):
            raise NetworkTestError(502, "unsupported_output: interval direction is not explicit")
        if item.get("omitted") is True:
            continue
        sample = {key: _number(item, key, required=True) for key in ("start", "end", "seconds")}
        if sample["end"] <= sample["start"] or sample["seconds"] <= 0:
            raise NetworkTestError(502, "malformed_output: invalid interval duration")
        sample.update(sent_bps=None, received_bps=None)
        sample["sent_bps" if name == "send" else "received_bps"] = _number(item, "bits_per_second", required=True)
        samples = record["directions"][name]["samples"]
        if len(samples) >= 64 or (samples and sample["start"] < samples[-1]["end"] - 0.001):
            raise NetworkTestError(502, "malformed_output: excessive or overlapping intervals")
        samples.append(sample)
    if direction != "both":
        record["samples"] = deepcopy(record["directions"][direction]["samples"])


async def _local_source(target: str) -> dict:
    from .network_path import get_local_source
    return await get_local_source(target)


async def _terminate(process) -> None:
    if process is None:
        return
    async def discard(reader):
        while await reader.read(8192):
            pass
    # Drain after cancelling parsers so full pipe buffers cannot block reaping.
    drains = [asyncio.create_task(discard(reader)) for reader in (process.stdout, process.stderr) if reader is not None]
    try:
        # Keep the SSH session alive long enough to deliver EOF to its runner.
        if process.returncode is None and getattr(process, "stdin", None) is not None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), TERMINATE_GRACE)
            except TimeoutError:
                pass
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), TERMINATE_GRACE)
            except TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        await process.wait()
        await asyncio.gather(*drains)
    finally:
        for task in drains:
            task.cancel()
        await asyncio.gather(*drains, return_exceptions=True)


async def _spawn(*args, keep_stdin=False):
    # A cancelled request must still claim and reap a child created during spawn.
    task = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE if keep_stdin else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=LINE_CAP,
    ))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            process = await task
        except OSError:
            pass
        else:
            await _terminate(process)
        raise


async def _read_limited(reader, cap: int) -> bytes:
    chunks, size = [], 0
    while chunk := await reader.read(8192):
        size += len(chunk)
        if size > cap:
            raise NetworkTestError(502, "output_limit: iperf output exceeded limit")
        chunks.append(chunk)
    return b"".join(chunks)


class NetworkTestService:
    def __init__(self, engine: Engine, *, binary_path=None, allow_loopback: bool = False,
                 qlab_ssh_dir: Path | None = None, prepare_route_sampler=None):
        self.engine = engine
        self.binary_path = str(binary_path) if binary_path is not None else (
            shutil.which("iperf3") or ("/opt/homebrew/bin/iperf3" if Path("/opt/homebrew/bin/iperf3").is_file() else None)
        )
        self.allow_loopback = allow_loopback
        self.qlab_ssh_dir = qlab_ssh_dir
        self.prepare_route_sampler = prepare_route_sampler
        self._lock = asyncio.Lock()
        self._probe_lock = asyncio.Lock()
        self._started = False
        self._startup_error: NetworkTestError | None = None
        self._capabilities: dict | None = None
        self._lock_handle = None
        self._task: asyncio.Task | None = None
        self._cancel_event = asyncio.Event()
        self._process = None
        self._record: dict | None = None

    def _qlab_ssh_args(self) -> list[str]:
        directory = self.qlab_ssh_dir
        try:
            if directory is None or not os.environ.get("SSH_AUTH_SOCK"):
                raise ValueError("missing SSH configuration or agent")
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("unsafe SSH configuration directory")
            user, identity, known_hosts = (directory / name for name in ("user", "identity.pub", "known_hosts"))
            for path in (user, identity, known_hosts):
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022 or not 0 < info.st_size <= 4096:
                    raise ValueError("unsafe SSH configuration file")
            login = user.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", login):
                raise ValueError("invalid SSH username")
            public_key = identity.read_text(encoding="ascii").strip()
            host_key = known_hosts.read_text(encoding="ascii").strip()
            key_pattern = r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}"
            if not re.fullmatch(key_pattern + r"(?: [^\r\n]*)?", public_key):
                raise ValueError("invalid SSH public key")
            if not re.fullmatch(re.escape(QLAB_B_SOURCE["ip"]) + " " + key_pattern, host_key):
                raise ValueError("missing pinned QLab B host key")
            if not Path("/usr/bin/ssh").is_file():
                raise ValueError("OpenSSH unavailable")
        except (OSError, ValueError):
            raise NetworkTestError(503, "qlab_ssh_unconfigured: QLab B requires a pinned host key and dedicated SSH identity") from None

        # Ignore ambient SSH settings and offer only this agent-backed identity.
        hosts_file = str(known_hosts.absolute()).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
        options = [
            "BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=SSH_AUTH_SOCK",
            "PreferredAuthentications=publickey", "StrictHostKeyChecking=yes",
            "GlobalKnownHostsFile=/dev/null", f'UserKnownHostsFile="{hosts_file}"',
            "HostKeyAlgorithms=ssh-ed25519", "PubkeyAcceptedAlgorithms=ssh-ed25519",
            "CertificateFile=none", "UpdateHostKeys=no",
            "ClearAllForwardings=yes", "ForwardAgent=no", "ConnectTimeout=3",
            "ServerAliveInterval=2", "ServerAliveCountMax=2",
        ]
        return [
            "/usr/bin/ssh", "-F", "/dev/null", "-T",
            *(arg for option in options for arg in ("-o", option)),
            "-i", str(identity.absolute()), "-l", login, "--", QLAB_B_SOURCE["ip"],
        ]

    def _acquire_host_lock(self) -> None:
        database = self.engine.url.database
        if self.engine.dialect.name != "sqlite":
            raise NetworkTestError(503, "persistence_error: SQLite engine required")
        if not database or database == ":memory:":
            return
        path = Path(database).resolve()
        try:
            self._lock_handle = path.with_name(path.name + ".network-test.lock").open("a")
            fcntl.flock(self._lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._release_host_lock()
            raise NetworkTestError(503, "service_busy: another network-test service owns this database") from exc
        except (OSError, ValueError) as exc:
            self._release_host_lock()
            raise NetworkTestError(503, "persistence_error: cannot lock network-test history") from exc

    def _release_host_lock(self) -> None:
        if self._lock_handle is not None:
            self._lock_handle.close()
            self._lock_handle = None

    async def start(self) -> None:
        async with self._lock:
            if self._started:
                return
            self._startup_error = None
            try:
                self._acquire_host_lock()
                metadata.create_all(self.engine)
                with self.engine.begin() as connection:
                    stale = connection.execute(select(network_test_runs).where(
                        network_test_runs.c.status.in_(("queued", "running"))
                    )).mappings().all()
                    for row in stale:
                        record = deepcopy(row["payload"])
                        record.update(status="interrupted", finished_at=_now(), error="service_restarted: prior run was interrupted")
                        connection.execute(update(network_test_runs).where(network_test_runs.c.id == row["id"]).values(
                            status="interrupted", payload=record,
                        ))
            except (SQLAlchemyError, NetworkTestError) as exc:
                self._startup_error = exc if isinstance(exc, NetworkTestError) else NetworkTestError(503, "persistence_error: history initialization failed")
                self._release_host_lock()
                logger.warning("Network tests disabled: %s", self._startup_error)
            self._started = True

    def _ready(self) -> None:
        if not self._started:
            raise NetworkTestError(503, "service_not_started: network tests are not started")
        if self._startup_error:
            raise self._startup_error

    def _save(self, record: dict, *, insert: bool = False) -> None:
        try:
            json.dumps(record, allow_nan=False)
            with self.engine.begin() as connection:
                values = dict(status=record["status"], payload=record)
                if insert:
                    connection.execute(network_test_runs.insert().values(
                        id=record["id"], created_at=record["created_at"], **values,
                    ))
                    old = select(network_test_runs.c.id).order_by(
                        network_test_runs.c.created_at.desc(), network_test_runs.c.id.desc(),
                    ).offset(HISTORY_CAP)
                    connection.execute(delete(network_test_runs).where(network_test_runs.c.id.in_(old)))
                else:
                    result = connection.execute(update(network_test_runs).where(network_test_runs.c.id == record["id"]).values(**values))
                    if result.rowcount != 1:
                        raise NetworkTestError(503, "persistence_error: history record disappeared")
        except (SQLAlchemyError, ValueError, NetworkTestError) as exc:
            self._startup_error = NetworkTestError(503, "persistence_error: cannot persist network test")
            raise self._startup_error from exc

    def get(self, testid: str) -> dict | None:
        if self._record is not None and self._record["id"] == testid:
            return deepcopy(self._record)
        try:
            with self.engine.connect() as connection:
                row = connection.execute(select(network_test_runs.c.payload).where(network_test_runs.c.id == testid)).first()
            return deepcopy(row[0]) if row else None
        except SQLAlchemyError as exc:
            raise NetworkTestError(503, "persistence_error: cannot read network-test history") from exc

    def list_runs(self, limit: int = 20) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= HISTORY_CAP:
            raise NetworkTestError(422, "invalid_limit: history limit must be 1..100")
        try:
            with self.engine.connect() as connection:
                compact = func.json_remove(network_test_runs.c.payload, "$.raw", "$.samples",
                                           "$.directions.send.samples", "$.directions.receive.samples",
                                           "$.route_evidence.graph", type_=JSON)
                rows = connection.execute(select(compact).order_by(
                    network_test_runs.c.created_at.desc(), network_test_runs.c.id.desc(),
                ).limit(limit)).scalars().all()
        except SQLAlchemyError as exc:
            raise NetworkTestError(503, "persistence_error: cannot read network-test history") from exc
        results = []
        for payload in rows:
            if self._record and payload["id"] == self._record["id"]:
                record = {key: deepcopy(value) for key, value in self._record.items() if key not in ("raw", "samples", "directions")}
                record["directions"] = {name: dict(summary=deepcopy(value["summary"])) for name, value in self._record["directions"].items()}
                if "route_evidence" in record:
                    record["route_evidence"].pop("graph", None)
            else:
                record = deepcopy(payload)
            results.append(record)
        return results

    async def _probe(self, flag: str) -> bytes:
        process = None
        tasks = []
        try:
            async with asyncio.timeout(3):
                process = await _spawn(self.binary_path, flag)
                tasks = [asyncio.create_task(_read_limited(reader, STDERR_CAP)) for reader in (process.stdout, process.stderr)]
                output = await asyncio.gather(*tasks)
                if await process.wait() != 0:
                    raise OSError("iperf probe failed")
                return b"\n".join(output)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await _terminate(process)

    async def capabilities(self) -> dict:
        async with self._probe_lock:
            if self._capabilities is None:
                result = dict(available=False, binary_version=None, source="local", limits={
                    "duration_min": 1, "duration_max": 30, "rate_mbps_min": 1,
                    "rate_mbps_max": 200, "bidirectional_rate_mbps_max": 100,
                    "aggregate_rate_mbps_max": 200, "active_tests": 1, "history": HISTORY_CAP,
                    "connect_timeout_seconds": 3, "receive_timeout_seconds": 5,
                    "watchdog_grace_seconds": WATCHDOG_GRACE,
                })
                if self.binary_path:
                    try:
                        version = await self._probe("--version")
                        help_output = await self._probe("--help")
                        if not all(flag in help_output.split() for flag in (b"--json-stream", b"--json-stream-full-output", b"--forceflush")):
                            raise OSError("iperf streaming flags missing")
                        result.update(available=True, binary_version=version.decode("utf-8", "replace").splitlines()[0][:256])
                    except (OSError, TimeoutError, NetworkTestError, IndexError):
                        result["error"] = "iperf_unavailable: compatible iperf3 with JSON streaming required"
                else:
                    result["error"] = "iperf_unavailable: iperf3 is not installed"
                self._capabilities = result
            result = deepcopy(self._capabilities)
            if self._startup_error:
                result.update(available=False, error=self._startup_error.detail)
            remote = dict(id="qlab-b", name=QLAB_B_SOURCE["name"], ip=QLAB_B_SOURCE["ip"],
                          target=dict(QLAB_B_TARGET), available=False)
            try:
                self._ready()
                self._qlab_ssh_args()
            except NetworkTestError as exc:
                remote["error"] = exc.detail
            else:
                remote["available"] = True
            result["origins"] = [dict(id="local", name="Mac watch.me", available=result["available"]), remote]
            return result

    async def start_test(self, request: TestRequest) -> dict:
        request = TestRequest.model_validate(request.model_dump(), context={"allow_loopback": self.allow_loopback})
        async with self._lock:
            self._ready()
            if self._task is not None and not self._task.done():
                raise NetworkTestError(409, "test_busy: one network test is already active")
            ssh_args = self._qlab_ssh_args() if request.origin == "qlab-b" else None
            if ssh_args is None and not (await self.capabilities())["available"]:
                raise NetworkTestError(503, "iperf_unavailable: compatible iperf3 is required")
            record = dict(
                id=str(uuid4()), status="queued", created_at=_now(), started_at=None,
                finished_at=None, request=request.model_dump(),
                source=dict(QLAB_B_SOURCE) if ssh_args is not None else dict(name="local", ip=None, interface=None, mac=None),
                samples=[], summary=_empty_summary(), error="",
                directions={name: dict(summary=_empty_summary(), samples=[]) for name in ("send", "receive")},
            )
            self._save(record, insert=True)
            self._record = record
            self._cancel_event = asyncio.Event()
            self._task = asyncio.create_task(self._run(record, ssh_args), name=f"watch.me network test {record['id']}")
            return deepcopy(record)

    async def _stdout(self, record: dict) -> dict | None:
        size, tail, end = 0, [], None
        while True:
            try:
                line = await self._process.stdout.readline()
            except ValueError as exc:
                raise NetworkTestError(502, "output_limit: iperf JSON line exceeded limit") from exc
            if not line:
                break
            size += len(line)
            if size > OUTPUT_CAP:
                raise NetworkTestError(502, "output_limit: iperf output exceeded limit")
            if not line.strip():
                continue
            if tail or line.strip() == b"{":
                tail.append(line)
                continue
            event = _loads(line)
            if not isinstance(event, dict):
                raise NetworkTestError(502, "malformed_output: expected JSON event")
            kind, data = event.get("event"), event.get("data")
            if kind == "error":
                raise NetworkTestError(502, "iperf_error: " + str(data)[:1000])
            if kind == "interval":
                if not isinstance(data, dict):
                    raise NetworkTestError(502, "malformed_output: invalid interval event")
                _interval(record, data)
                self._save(record)
            elif kind == "end":
                if not isinstance(data, dict) or end is not None:
                    raise NetworkTestError(502, "malformed_output: invalid end event")
                end = data
            elif kind == "start":
                if not isinstance(data, dict):
                    raise NetworkTestError(502, "malformed_output: invalid start event")
            elif kind is None and isinstance(event.get("end"), dict):
                tail.append(line)
            else:
                raise NetworkTestError(502, "unsupported_output: unknown iperf JSON event")
        if tail:
            raw = _loads(b"".join(tail))
            if not isinstance(raw, dict) or not isinstance(raw.get("end"), dict):
                raise NetworkTestError(502, "malformed_output: missing final JSON end")
            record["raw"] = raw
            if raw.get("error"):
                raise NetworkTestError(502, "iperf_error: " + str(raw["error"])[:1000])
            if end is not None and end != raw["end"]:
                raise NetworkTestError(502, "malformed_output: conflicting final summaries")
            end = raw["end"]
        return end

    async def _local_test_source(self, request: dict) -> dict:
        try:
            source = await _local_source(request["target"])
            if not isinstance(source, dict):
                raise ValueError("missing local source")
            ip = IPv4Address(source.get("ip"))
            if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
                raise ValueError("invalid local source")
            testing_loopback = self.allow_loopback and ip.is_loopback and IPv4Address(request["target"]).is_loopback
            local_ips, broadcasts = source.get("local_ips"), source.get("broadcasts")
            if not testing_loopback and (
                not isinstance(local_ips, list) or not isinstance(broadcasts, list) or str(ip) not in local_ips
            ):
                raise ValueError("local address/broadcast exclusions are unavailable")
            local_ips, broadcasts = local_ips or [], broadcasts or []
            if not testing_loopback and (str(ip) == request["target"] or request["target"] in local_ips or ip.is_loopback or str(source.get("interface", "")).startswith("lo")):
                raise NetworkTestError(422, "invalid_target: local self-target is not allowed")
            if request["target"] in broadcasts:
                raise NetworkTestError(422, "invalid_target: directed broadcast is not allowed")
            observed_source = {key: source.get(key) for key in ("name", "ip", "interface", "mac")}
            observed_source["ip"] = str(ip)
            if any(value is not None and not isinstance(value, str) for value in observed_source.values()):
                raise ValueError("invalid local source fields")
            return observed_source
        except NetworkTestError:
            raise
        except Exception as exc:
            raise NetworkTestError(503, "source_unavailable: cannot determine local source") from exc
    def _local_test_args(self, request: dict, ip: str) -> list[str]:
        args = [self.binary_path, "--client", request["target"], "--port", str(request["port"]),
                "--bind", ip, "--version4", "--time", str(request["duration"]),
                "--bitrate", f"{request['rate_mbps']}M", "--interval", "1",
                "--connect-timeout", "3000",
                "--json-stream", "--json-stream-full-output", "--forceflush"]
        if request["protocol"] == "UDP":
            args.append("--udp")
        if request["direction"] == "receive":
            args.append("--reverse")
        elif request["direction"] == "both":
            args.append("--bidir")
        # iperf rejects a client receive timeout in pure sending mode.
        if request["direction"] != "send":
            args.extend(("--rcv-timeout", "5000"))
        return args

    async def _execute(self, record: dict, ssh_args: list[str] | None) -> None:
        if self._cancel_event.is_set():
            return
        request = record["request"]
        if ssh_args is None:
            record["source"] = await self._local_test_source(request)
            args = self._local_test_args(request, record["source"]["ip"])
        else:
            args = [*ssh_args, "watch-me-iperf-v1", request["protocol"], request["direction"],
                    str(request["duration"]), str(request["rate_mbps"])]
        sampler = None
        collecting = False
        if ssh_args is None and self.prepare_route_sampler:
            from .network_route_sampling import evidence_unavailable

        try:
            if ssh_args is None and self.prepare_route_sampler:
                record["route_evidence"] = dict(status="collecting", reason="Sampling SNMP port counters")
                try:
                    async with asyncio.timeout(4.0):
                        sampler = await self.prepare_route_sampler(record["source"], request["target"])
                        collecting = await sampler.begin()
                    if not collecting:
                        record["route_evidence"] = evidence_unavailable(
                            "No usable SNMP baseline for the known path or attachment.", sampler.graph)
                except Exception:
                    record["route_evidence"] = evidence_unavailable("SNMP baseline collection unavailable.")
            if self._cancel_event.is_set():
                return
            record.update(status="running", started_at=_now())
            self._save(record)
            await self._execute_client(record, args, ssh_args is not None)
            if collecting:
                try:
                    async with asyncio.timeout(3.5):
                        record["route_evidence"] = await sampler.finish(record)
                except Exception:
                    record["route_evidence"] = evidence_unavailable("SNMP comparison unavailable.", sampler.graph)
        finally:
            if sampler:
                await sampler.close()
            if record.get("route_evidence", {}).get("status") == "collecting":
                record["route_evidence"] = evidence_unavailable("Test ended before SNMP comparison completed.")

    async def _execute_client(self, record: dict, args: list, remote: bool) -> None:
        request = record["request"]
        self._process = await _spawn(*args, keep_stdin=remote)
        tasks = [asyncio.create_task(self._stdout(record)), asyncio.create_task(_read_limited(self._process.stderr, STDERR_CAP))]
        try:
            end, stderr = await asyncio.gather(*tasks)
            returncode = await self._process.wait()
            if returncode != 0:
                code = "qlab_ssh_error" if remote and returncode == 255 else "iperf_error"
                raise NetworkTestError(502, f"{code}: exit {returncode}: " + stderr.decode("utf-8", "replace")[:1000])
            if end is None:
                raise NetworkTestError(502, "unsupported_output: missing iperf summary")
            for name, suffix in (("send", ""), ("receive", "_bidir_reverse")) if request["direction"] == "both" else ((request["direction"], ""),):
                record["directions"][name]["summary"] = _summary(end, suffix, request["protocol"])
            if request["direction"] != "both":
                record["summary"] = deepcopy(record["directions"][request["direction"]]["summary"])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, record: dict, ssh_args: list[str] | None) -> None:
        worker = asyncio.create_task(self._execute(record, ssh_args))
        cancelled = asyncio.create_task(self._cancel_event.wait())
        status, error = "failed", "test_failed: service task ended unexpectedly"
        try:
            async with asyncio.timeout(record["request"]["duration"] + WATCHDOG_GRACE):
                done, _ = await asyncio.wait((worker, cancelled), return_when=asyncio.FIRST_COMPLETED)
                if cancelled in done:
                    status, error = "cancelled", "cancelled: stopped by user or shutdown"
                else:
                    await worker
                    status, error = "succeeded", ""
        except TimeoutError:
            status, error = "failed", "test_timeout: iperf exceeded its watchdog deadline"
        except asyncio.CancelledError:
            status, error = "cancelled", "cancelled: service task was stopped"
        except NetworkTestError as exc:
            status, error = "failed", exc.detail
        except Exception as exc:
            code = "iperf_unavailable" if isinstance(exc, OSError) else "test_failed"
            status, error = "failed", f"{code}: {str(exc)[:1000]}"
        finally:
            worker.cancel()
            cancelled.cancel()
            await asyncio.gather(worker, cancelled, return_exceptions=True)
            await _terminate(self._process)
            self._process = None
            record.update(status=status, error=error, finished_at=_now())
            try:
                self._save(record)
            except NetworkTestError as exc:
                record.update(status="failed", error=exc.detail)
                logger.error("Could not finalize network test %s: %s", record["id"], exc)

    async def cancel(self, testid: str) -> dict:
        async with self._lock:
            record = self.get(testid)
            if record is None:
                raise NetworkTestError(404, "test_not_found: unknown network test")
            task = None
            if self._record and self._record["id"] == testid and self._task and not self._task.done():
                self._cancel_event.set()
                task = self._task
        if task is not None:
            await asyncio.shield(task)
        return self.get(testid)

    async def shutdown(self) -> None:
        async with self._lock:
            self._started = False
            try:
                if self._task is not None and not self._task.done():
                    self._cancel_event.set()
                    try:
                        await asyncio.shield(self._task)
                    except asyncio.CancelledError:
                        await self._task
                        raise
            finally:
                self._release_host_lock()
