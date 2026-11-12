from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError

from watch_me import network_test as nt
from watch_me.network_test import NetworkTestError, NetworkTestService, TestRequest


SOURCE = dict(name="test Mac", ip="192.168.0.2", interface="en0", mac="02:00:00:00:00:01")


def request(**values):
    return TestRequest(target="192.168.0.8", **values)


def measured(sender=True, bps=8_000_000, **extra):
    return dict(start=0, end=1, seconds=1, bytes=1_000_000,
                bits_per_second=bps, sender=sender, **extra)


def output(direction="send", protocol="TCP", *, final=True):
    interval = dict(sum=measured(sender=direction != "receive"))
    end = dict(sum_sent=measured(bps=8_100_000, retransmits=3),
               sum_received=measured(sender=False, bps=7_900_000))
    if protocol == "UDP":
        end["sum_sent"].update(jitter_ms=0, lost_packets=0, lost_percent=0)
        end["sum_received"].update(jitter_ms=1.25, lost_packets=4, lost_percent=2)
        # The legacy ambiguous UDP sum must never override either endpoint.
        end["sum"] = measured(bps=999, jitter_ms=99, lost_packets=99, lost_percent=99)
    if direction == "both":
        interval["sum_bidir_reverse"] = measured(sender=False, bps=6_000_000)
        end["sum_sent_bidir_reverse"] = measured(bps=6_100_000, retransmits=7)
        end["sum_received_bidir_reverse"] = measured(sender=False, bps=5_900_000)
        if protocol == "UDP":
            end["sum_received_bidir_reverse"].update(jitter_ms=2.5, lost_packets=1, lost_percent=0.5)
    start = dict(test_start=dict(protocol=protocol))
    raw = dict(start=start, intervals=[interval], end=end)
    events = [dict(event="start", data=start), dict(event="interval", data=interval), dict(event="end", data=end)]
    data = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    if final:
        data += json.dumps(raw, indent=2).encode() + b"\n"
    return data, raw


class Process:
    def __init__(self, stdout=b"", stderr=b"", *, hanging=False, ignore_terminate=False, returncode=0):
        self.stdout = asyncio.StreamReader(limit=nt.LINE_CAP)
        self.stderr = asyncio.StreamReader(limit=nt.LINE_CAP)
        self.stdout.feed_data(stdout)
        self.stderr.feed_data(stderr)
        self.returncode = None
        self.exit_event = asyncio.Event()
        self.ignore_terminate = ignore_terminate
        self.terminated = False
        self.killed = False
        self.waited = False
        if not hanging:
            self.finish(returncode)

    def finish(self, code=0):
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.exit_event.set()

    def terminate(self):
        self.terminated = True
        if not self.ignore_terminate:
            self.finish(-15)

    def kill(self):
        self.killed = True
        self.finish(-9)

    async def wait(self):
        await self.exit_event.wait()
        self.waited = True
        return self.returncode


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'history.sqlite'}")
    yield engine
    engine.dispose()


@pytest.fixture
def fakes(monkeypatch):
    state = dict(calls=[], processes=[], factory=lambda: Process(output()[0]))

    async def source(target):
        state["source_target"] = target
        return dict(SOURCE, local_ips=[SOURCE["ip"]], broadcasts=["192.168.0.255"])

    async def spawn(*args, **kwargs):
        state["calls"].append((args, kwargs))
        if "--version" in args:
            process = Process(b"iperf 3.21\n")
        elif "--help" in args:
            process = Process(b"--json-stream --json-stream-full-output --forceflush\n")
        else:
            process = state["factory"]()
            state["processes"].append(process)
        return process

    monkeypatch.setattr(nt, "_local_source", source)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return state


async def done(service):
    await asyncio.wait_for(asyncio.shield(service._task), 2)
    return service.get(service._record["id"])


@pytest.mark.parametrize("target", [
    "example.com", "localhost", "8.8.8.8", "0.0.0.0", "224.0.0.1", "255.255.255.255",
    "127.0.0.1", "::1", "192.168.0.255", "192.168.0.0", "192.168.0.8;id",
    "192.168.0.8%en0", " 192.168.0.8", "192.168.000.8", "169.254.1.2", "100.64.0.1", "240.0.0.1", 123,
])
def test_invalid_targets(target):
    with pytest.raises(ValidationError):
        TestRequest(target=target)


@pytest.mark.parametrize("values", [
    dict(duration=0), dict(duration=31), dict(duration=True), dict(duration="10"),
    dict(rate_mbps=0), dict(rate_mbps=201), dict(rate_mbps=1.5), dict(rate_mbps=True),
    dict(direction="both", rate_mbps=101), dict(protocol="tcp"), dict(direction="reverse"),
    dict(port=0), dict(port=65536), dict(port=True), dict(extra_args="--server"), dict(source="other"),
])
def test_invalid_request_options(values):
    with pytest.raises(ValidationError):
        request(**values)


def test_request_defaults_and_boundaries():
    assert request().model_dump() == dict(target="192.168.0.8", origin="local", port=5201, protocol="TCP", direction="send", duration=10, rate_mbps=50)
    for target in ("10.0.0.1", "172.16.0.1", "172.31.255.254", "192.168.0.8"):
        assert TestRequest(target=target, duration=30, rate_mbps=200).target == target
    assert request(direction="both", rate_mbps=100).rate_mbps == 100


@pytest.fixture
def qlab_profile(tmp_path, monkeypatch):
    path = tmp_path / "SSH profile"
    path.mkdir(mode=0o700)
    (path / "user").write_text("qlab\n")
    (path / "identity.pub").write_text("ssh-ed25519 AAAA dedicated-test\n")
    (path / "known_hosts").write_text("192.168.0.8 ssh-ed25519 BBBB\n")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/test/agent.sock")
    return path


def test_qlab_run_uses_only_restricted_ssh_and_persists_origin(engine, fakes, qlab_profile):
    async def scenario():
        service = NetworkTestService(engine, binary_path="", qlab_ssh_dir=qlab_profile)
        await service.start()
        try:
            config = await service.capabilities()
            assert not config["available"]
            assert config["origins"][1]["available"]
            assert not fakes["calls"]
            run = await service.start_test(TestRequest(origin="qlab-b", target="192.168.0.241",
                                                       duration=1, rate_mbps=1))
            result = await done(service)
            assert result["id"] == run["id"] and result["status"] == "succeeded"
            assert result["source"] == nt.QLAB_B_SOURCE
            assert service.list_runs()[0]["request"]["origin"] == "qlab-b"
            assert "source_target" not in fakes
            ((argv, kwargs),) = fakes["calls"]
            assert argv[:4] == ("/usr/bin/ssh", "-F", "/dev/null", "-T")
            assert "BatchMode=yes" in argv and "IdentitiesOnly=yes" in argv
            assert "StrictHostKeyChecking=yes" in argv and "ClearAllForwardings=yes" in argv
            assert f'UserKnownHostsFile="{qlab_profile}/known_hosts"' in argv
            assert argv[-8:] == ("qlab", "--", "192.168.0.8", "watch-me-iperf-v1", "TCP", "send", "1", "1")
            assert kwargs["stdin"] == asyncio.subprocess.PIPE
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["missing_config", "wrong_host", "unsafe_login", "writable_key", "missing_agent"])
def test_qlab_misconfiguration_never_starts_traffic(engine, fakes, qlab_profile, monkeypatch, reason):
    if reason == "missing_config":
        (qlab_profile / "user").unlink()
    elif reason == "wrong_host":
        (qlab_profile / "known_hosts").write_text("192.168.0.9 ssh-ed25519 BBBB\n")
    elif reason == "unsafe_login":
        (qlab_profile / "user").write_text("-oProxyCommand=anything\n")
    elif reason == "writable_key":
        (qlab_profile / "identity.pub").chmod(0o666)
    else:
        monkeypatch.delenv("SSH_AUTH_SOCK")

    async def scenario():
        service = NetworkTestService(engine, binary_path="", qlab_ssh_dir=qlab_profile)
        await service.start()
        try:
            config = await service.capabilities()
            assert not config["origins"][1]["available"]
            with pytest.raises(NetworkTestError, match="qlab_ssh_unconfigured"):
                await service.start_test(TestRequest(origin="qlab-b", target="192.168.0.241"))
            assert not fakes["calls"] and not service.list_runs()
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_qlab_transport_failure_is_not_a_completed_measurement(engine, fakes, qlab_profile):
    async def scenario():
        fakes["factory"] = lambda: Process(stderr=b"Host key verification failed.", returncode=255)
        service = NetworkTestService(engine, binary_path="", qlab_ssh_dir=qlab_profile)
        await service.start()
        try:
            await service.start_test(TestRequest(origin="qlab-b", target="192.168.0.241"))
            result = await done(service)
            assert result["status"] == "failed"
            assert result["error"].startswith("qlab_ssh_error:")
            assert result["summary"]["received_bps"] is None
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_qlab_protocol_round_trip_with_real_runner_but_no_network(engine, tmp_path, monkeypatch):
    import shutil

    runner = tmp_path / "qlab_iperf_runner.pl"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "watch_me/remote" / runner.name, runner)
    stream, _ = output("receive", "TCP")
    client = tmp_path / "fake-iperf3"
    client.write_text(
        "#!/usr/bin/perl\n"
        "die 'wrong endpoints' unless join(' ', @ARGV[0..5]) eq '--client 192.168.0.241 --port 5201 --bind 192.168.0.8';\n"
        "die 'wrong reverse flags' unless grep { $_ eq '--reverse' } @ARGV;\n"
        "die 'wrong bitrate' unless grep { $_ eq '1M' } @ARGV;\n"
        f"print pack('H*', '{stream.hex()}');\n",
    )
    client.chmod(0o700)
    bridge = tmp_path / "fake-ssh.py"
    bridge.write_text(
        "import os, sys\n"
        "os.environ['SSH_ORIGINAL_COMMAND'] = ' '.join(sys.argv[1:])\n"
        f"os.execv('/usr/bin/perl', ['/usr/bin/perl', {str(runner)!r}, {str(client)!r}])\n",
    )

    async def scenario():
        service = NetworkTestService(engine, binary_path="")
        monkeypatch.setattr(service, "_qlab_ssh_args", lambda: [sys.executable, str(bridge)])
        await service.start()
        try:
            await service.start_test(TestRequest(origin="qlab-b", target="192.168.0.241",
                                                direction="receive", duration=1, rate_mbps=1))
            result = await done(service)
            assert result["status"] == "succeeded", result["error"]
            assert result["summary"]["received_bps"] == 7_900_000
            assert result["samples"][0]["sent_bps"] is None
            assert result["samples"][0]["received_bps"] == 8_000_000
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_remote_cancellation_signals_eof_and_waits_for_ssh_exit():
    async def scenario():
        process = Process(hanging=True)
        class Channel:
            def close(self):
                process.finish(0)
        process.stdin = Channel()
        await nt._terminate(process)
        assert process.waited and not process.terminated and not process.killed
    asyncio.run(scenario())


@pytest.mark.parametrize("baseline_ready", [True, False])
def test_route_evidence_is_saved_independently_of_throughput(engine, fakes, baseline_ready):
    calls = []
    graph = {"nodes": [{"id": "switch"}], "links": []}

    class Sampler:
        async def begin(self):
            assert not fakes["processes"]
            calls.append("baseline")
            return baseline_ready

        async def finish(self, record):
            assert fakes["processes"][0].waited
            assert record["summary"]["received_bps"] == 7_900_000
            calls.append("compare")
            return {"status": "partial", "graph": graph, "link_ids": []}

        async def close(self):
            calls.append("closed")

    sampler = Sampler()
    sampler.graph = graph

    async def prepare(source, target):
        assert source == SOURCE and target == "192.168.0.8"
        return sampler

    async def scenario():
        service = NetworkTestService(engine, binary_path="/existing/iperf3", prepare_route_sampler=prepare)
        await service.start()
        try:
            await service.start_test(request(duration=1, rate_mbps=1))
            run = await done(service)
            assert run["status"] == "succeeded"
            evidence = run["route_evidence"]
            assert evidence["status"] == ("partial" if baseline_ready else "unavailable")
            assert evidence["graph"] == graph
            assert "graph" not in service.list_runs()[0]["route_evidence"]
            assert calls == (["baseline", "compare", "closed"] if baseline_ready else ["baseline", "closed"])
            service._record = None
            assert service.get(run["id"])["route_evidence"] == evidence
            assert "graph" not in service.list_runs()[0]["route_evidence"]
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_cancel_during_snmp_baseline_does_not_spawn_iperf(engine, fakes):
    async def scenario():
        entered, closed = asyncio.Event(), asyncio.Event()

        class Sampler:
            async def begin(self):
                entered.set()
                await asyncio.Event().wait()

            async def close(self):
                closed.set()

        async def prepare(_source, _target):
            return Sampler()

        service = NetworkTestService(engine, binary_path="iperf3", prepare_route_sampler=prepare)
        await service.start()
        try:
            run = await service.start_test(request())
            await asyncio.wait_for(entered.wait(), 2)
            result = await service.cancel(run["id"])
            assert result["status"] == "cancelled" and closed.is_set()
            assert result["route_evidence"]["status"] == "unavailable"
            assert not fakes["processes"]
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["send", "receive", "both"])
@pytest.mark.parametrize("protocol", ["TCP", "UDP"])
def test_truthful_stream_and_endpoint_summaries(engine, fakes, direction, protocol):
    async def scenario():
        data, raw = output(direction, protocol)
        fakes["factory"] = lambda: Process(data)
        service = NetworkTestService(engine, binary_path="/existing/iperf3")
        await service.start()
        try:
            initial = await service.start_test(request(direction=direction, protocol=protocol))
            assert initial["status"] == "queued"
            assert initial["started_at"] is None
            assert not fakes["processes"]
            result = await done(service)
            assert result["status"] == "succeeded", result["error"]
            assert result["source"] == SOURCE
            assert result["finished_at"] and result["started_at"]
            assert result["raw"] == raw
            for name in ("send", "receive") if direction == "both" else (direction,):
                summary = result["directions"][name]["summary"]
                reverse = direction == "both" and name == "receive"
                assert summary["sent_bps"] == (6_100_000 if reverse else 8_100_000)
                assert summary["received_bps"] == (5_900_000 if reverse else 7_900_000)
                assert summary["sent_bytes"] == 1_000_000
                if protocol == "UDP":
                    assert summary["jitter_ms"] == (2.5 if reverse else 1.25)
                    assert summary["lost_packets"] == (1 if reverse else 4)
                    assert summary["retransmits"] is None
                else:
                    assert summary["jitter_ms"] is None
                    assert summary["retransmits"] == (7 if reverse else 3)
                sample = result["directions"][name]["samples"][0]
                assert sample["received_bps" if name == "send" else "sent_bps"] is None
                assert sample["sent_bps" if name == "send" else "received_bps"] == (6_000_000 if reverse else 8_000_000)
            if direction == "both":
                assert result["samples"] == []
                assert all(value is None for value in result["summary"].values())
            else:
                assert result["summary"] == result["directions"][direction]["summary"]
            args, kwargs = fakes["calls"][-1]
            assert args[0] == "/existing/iperf3"
            for flag, value in (("--bind", SOURCE["ip"]), ("--bitrate", "50M"), ("--connect-timeout", "3000")):
                assert args[args.index(flag) + 1] == value
            assert ("--rcv-timeout" in args) == (direction != "send")
            if direction != "send":
                assert args[args.index("--rcv-timeout") + 1] == "5000"
            assert ("--reverse" in args) == (direction == "receive")
            assert ("--bidir" in args) == (direction == "both")
            assert ("--udp" in args) == (protocol == "UDP")
            assert "shell" not in kwargs
            assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
            assert fakes["processes"][0].waited
            result["source"]["ip"] = "modified"
            assert service.get(initial["id"])["source"] == SOURCE
            listed = service.list_runs()
            assert "raw" not in listed[0] and "samples" not in listed[0]
            assert "samples" not in listed[0]["directions"]["send"]
            assert "raw" in service.get(initial["id"])
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_stream_without_full_json_has_no_invented_raw(engine, fakes):
    async def scenario():
        fakes["factory"] = lambda: Process(output(final=False)[0])
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            await service.start_test(request())
            result = await done(service)
            assert result["status"] == "succeeded"
            assert "raw" not in result
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("bad_output,code", [
    (b"not json\n", "malformed_output"),
    (b'{"event":"interval","data":{"sum":{"sender":true,"start":0,"end":1,"seconds":1,"bits_per_second":NaN}}}\n', "malformed_output"),
    (b'{"event":"interval","data":{"sum":{"sender":true,"start":0,"end":1,"seconds":1,"bits_per_second":1e999}}}\n', "malformed_output"),
    (b'{"event":"interval","data":{"sum":{"start":0}}}\n', "unsupported_output"),
    (b'{"event":"end","data":{"sum":{"bits_per_second":42}}}\n', "unsupported_output"),
    (b'{"event":"end","data":null}\n', "malformed_output"),
    (b'{"event":"error","data":"connection refused"}\n', "iperf_error"),
    (b'', "unsupported_output"),
    (b'x' * (nt.LINE_CAP + 100) + b'\n', "output_limit"),
])
def test_bad_output_fails_and_reaps(engine, fakes, bad_output, code):
    async def scenario():
        fakes["factory"] = lambda: Process(bad_output)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            await service.start_test(request())
            result = await done(service)
            assert result["status"] == "failed"
            assert result["error"].startswith(code + ":"), result["error"]
            assert all(value is None for value in result["summary"].values())
            assert fakes["processes"][0].waited
            json.dumps(result, allow_nan=False)
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_interval_available_before_process_completion_and_cancel_is_reaped(engine, fakes):
    async def scenario():
        interval = json.dumps(dict(event="interval", data=dict(sum=measured()))).encode() + b"\n"
        process = Process(interval, hanging=True)
        fakes["factory"] = lambda: process
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            run = await service.start_test(request())
            for _ in range(100):
                if service.get(run["id"])["samples"]:
                    break
                await asyncio.sleep(0)
            assert service.get(run["id"])["samples"][0]["sent_bps"] == 8_000_000
            result = await service.cancel(run["id"])
            assert result["status"] == "cancelled"
            assert result["summary"]["sent_bps"] is None
            assert process.terminated and process.waited
            assert await service.cancel(run["id"]) == result
            with pytest.raises(NetworkTestError, match="test_not_found") as error:
                await service.cancel("missing")
            assert error.value.status_code == 404
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_cancel_queued_and_concurrent_requests_are_bounded(engine, fakes):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            results = await asyncio.gather(*(service.start_test(request()) for _ in range(8)), return_exceptions=True)
            runs = [item for item in results if isinstance(item, dict)]
            assert len(runs) == 1
            errors = [item for item in results if isinstance(item, NetworkTestError)]
            assert len(errors) == 7 and all(item.status_code == 409 for item in errors)
            await service.cancel(runs[0]["id"])
            assert len(fakes["processes"]) <= 1
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_immediate_cancel_before_background_work(engine, fakes):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            run = await service.start_test(request())
            result = await service.cancel(run["id"])
            assert result["status"] == "cancelled"
            assert not fakes["processes"]
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_shutdown_kills_stubborn_process_and_releases_lock(engine, fakes, monkeypatch):
    async def scenario():
        process = Process(hanging=True, ignore_terminate=True)
        fakes["factory"] = lambda: process
        monkeypatch.setattr(nt, "TERMINATE_GRACE", 0.001)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        run = await service.start_test(request())
        for _ in range(100):
            if fakes["processes"]:
                break
            await asyncio.sleep(0)
        await service.shutdown()
        await service.shutdown()
        assert service.get(run["id"])["status"] == "cancelled"
        assert process.terminated and process.killed and process.waited
        assert service._process is None
        replacement = NetworkTestService(engine, binary_path="iperf3")
        await replacement.start()
        assert (await replacement.capabilities())["available"]
        await replacement.shutdown()
    asyncio.run(scenario())


def test_watchdog_bounds_a_silent_child(engine, fakes, monkeypatch):
    async def scenario():
        process = Process(hanging=True)
        fakes["factory"] = lambda: process
        monkeypatch.setattr(nt, "WATCHDOG_GRACE", -0.98)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            await service.start_test(request(duration=1))
            result = await done(service)
            assert result["status"] == "failed"
            assert result["error"].startswith("test_timeout:")
            assert process.terminated and process.waited
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("source", [None, {}, dict(SOURCE, ip="bad"), dict(SOURCE, ip="192.168.0.8"), dict(SOURCE, ip="127.0.0.1", interface="lo0"), dict(SOURCE, local_ips=["192.168.0.8"]), dict(SOURCE, broadcasts=["192.168.0.8"]), dict(SOURCE, name=float("nan"))])
def test_invalid_or_self_source_never_launches(engine, fakes, monkeypatch, source):
    async def scenario():
        async def local_source(target):
            return source
        monkeypatch.setattr(nt, "_local_source", local_source)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            run = await service.start_test(request())
            assert run["status"] == "queued"
            result = await done(service)
            assert result["status"] == "failed"
            assert result["error"].startswith(("invalid_target:", "source_unavailable:"))
            assert not fakes["processes"]
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_queued_record_precedes_source_and_spawn(engine, fakes, monkeypatch):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        async def source(target):
            with engine.connect() as connection:
                row = connection.execute(select(nt.network_test_runs)).mappings().one()
            assert row["status"] == "queued"
            assert row["payload"]["request"]["target"] == target
            return dict(SOURCE, local_ips=[SOURCE["ip"]], broadcasts=["192.168.0.255"])
        monkeypatch.setattr(nt, "_local_source", source)
        try:
            await service.start_test(request())
            assert (await done(service))["status"] == "succeeded"
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_persistence_failure_before_spawn_is_fail_closed(engine, fakes, monkeypatch):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        def broken():
            raise OperationalError("write", {}, Exception("disk full"))
        monkeypatch.setattr(engine, "begin", broken)
        try:
            with pytest.raises(NetworkTestError, match="persistence_error"):
                await service.start_test(request())
            assert not fakes["processes"]
            assert not (await service.capabilities())["available"]
            assert service._task is None
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_initialization_failure_does_not_break_monitor_startup(engine, fakes, monkeypatch):
    async def scenario():
        def broken(*args, **kwargs):
            raise OperationalError("create", {}, Exception("read only"))
        monkeypatch.setattr(nt.metadata, "create_all", broken)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        assert not (await service.capabilities())["available"]
        with pytest.raises(NetworkTestError, match="persistence_error"):
            await service.start_test(request())
        assert not fakes["processes"]
        await service.shutdown()
    asyncio.run(scenario())


def test_restart_recovers_stale_runs_without_execution_and_keeps_history(engine, fakes):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        await service.start_test(request())
        result = await done(service)
        await service.shutdown()
        with engine.begin() as connection:
            for status in ("queued", "running"):
                payload = deepcopy(result)
                payload.update(id=status, status=status, finished_at=None)
                connection.execute(nt.network_test_runs.insert().values(id=status, status=status, created_at=result["created_at"], payload=payload))
        fakes["calls"].clear()
        restarted = NetworkTestService(engine, binary_path="iperf3")
        await restarted.start()
        try:
            assert not fakes["calls"]
            assert restarted.get(result["id"]) == result
            for status in ("queued", "running"):
                run = restarted.get(status)
                assert run["status"] == "interrupted"
                assert run["finished_at"]
                assert run["error"].startswith("service_restarted:")
            assert len(restarted.list_runs(100)) == 3
            assert restarted.get("missing") is None
            assert inspect(engine).get_table_names() == ["network_test_runs"]
        finally:
            await restarted.shutdown()
    asyncio.run(scenario())


def test_second_service_cannot_steal_lock_or_recover_owned_run(engine, fakes):
    async def scenario():
        process = Process(hanging=True)
        fakes["factory"] = lambda: process
        first = NetworkTestService(engine, binary_path="iperf3")
        second = NetworkTestService(engine, binary_path="iperf3")
        await first.start()
        run = await first.start_test(request())
        await second.start()
        try:
            assert second.get(run["id"])["status"] == "queued"
            capabilities = await second.capabilities()
            assert not capabilities["available"]
            assert capabilities["error"].startswith("service_busy:")
            with pytest.raises(NetworkTestError, match="service_busy"):
                await second.start_test(request())
        finally:
            await second.shutdown()
            await first.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [0, 101, True, "20", -1])
def test_history_limit_is_bounded(engine, limit):
    with pytest.raises(NetworkTestError, match="invalid_limit"):
        NetworkTestService(engine).list_runs(limit)


def test_history_retention_never_exceeds_100(engine):
    async def scenario():
        service = NetworkTestService(engine)
        await service.start()
        try:
            for number in range(105):
                service._save(dict(id=str(number), status="failed", created_at=f"{number:06}", directions={}), insert=True)
            runs = service.list_runs(100)
            assert len(runs) == 100 and runs[0]["id"] == "104"
            assert service.get("0") is None
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("probe_result", ["missing", "old_flags", "bad_exit"])
def test_missing_binary_and_unsupported_flags_disable_tests_only(engine, monkeypatch, probe_result):
    async def scenario():
        async def missing(*args, **kwargs):
            if probe_result == "missing":
                raise FileNotFoundError("not installed")
            return Process(b"iperf 3.21\n" if "--version" in args else b"--json-stream-full-output --forceflush\n", returncode=2 if probe_result == "bad_exit" else 0)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
        service = NetworkTestService(engine, binary_path="/missing/iperf3")
        await service.start()
        try:
            result = await service.capabilities()
            assert not result["available"] and result["source"] == "local"
            assert result["binary_version"] is None
            with pytest.raises(NetworkTestError, match="iperf_unavailable"):
                await service.start_test(request())
            assert service.list_runs() == []
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_output_caps_stop_and_reap_a_live_child(engine, fakes, monkeypatch, stream):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        await service.capabilities()
        monkeypatch.setattr(nt, "OUTPUT_CAP" if stream == "stdout" else "STDERR_CAP", 32)
        process = Process(output()[0] if stream == "stdout" else b"", b"x" * 64 if stream == "stderr" else b"", hanging=True)
        fakes["factory"] = lambda: process
        try:
            await service.start_test(request())
            result = await done(service)
            assert result["status"] == "failed" and result["error"].startswith("output_limit:")
            assert process.terminated and process.waited
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_persistence_failure_during_stream_terminates_and_prevents_next_run(engine, fakes, monkeypatch):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        process = Process(output()[0], hanging=True)
        def broken():
            raise OperationalError("update", {}, Exception("disk full"))
        def factory():
            monkeypatch.setattr(engine, "begin", broken)
            return process
        fakes["factory"] = factory
        try:
            await service.start_test(request())
            result = await done(service)
            assert result["status"] == "failed" and result["error"].startswith("persistence_error:")
            assert process.terminated and process.waited
            with pytest.raises(NetworkTestError, match="persistence_error"):
                await service.start_test(request())
            assert len(fakes["processes"]) == 1
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_cancellation_during_spawn_reaps_child(engine, fakes, monkeypatch):
    async def scenario():
        original = asyncio.create_subprocess_exec
        entered, release = asyncio.Event(), asyncio.Event()
        process = Process(hanging=True)
        async def spawn(*args, **kwargs):
            if "--client" not in args:
                return await original(*args, **kwargs)
            entered.set()
            await release.wait()
            return process
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            run = await service.start_test(request())
            await asyncio.wait_for(entered.wait(), 1)
            cancellation = asyncio.create_task(service.cancel(run["id"]))
            await asyncio.sleep(0)
            release.set()
            result = await asyncio.wait_for(cancellation, 1)
            assert result["status"] == "cancelled"
            assert process.terminated and process.waited
        finally:
            release.set()
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("change,code", [("negative", "malformed_output"), ("boolean", "malformed_output"), ("no_seconds", "malformed_output"), ("zero_seconds", "unsupported_output"), ("bidir_missing", "unsupported_output"), ("legacy_udp", "unsupported_output"), ("conflicting", "malformed_output")])
def test_untrustworthy_final_summaries_are_not_success(engine, fakes, change, code):
    async def scenario():
        _, raw = output()
        direction, protocol = "send", "TCP"
        if change == "negative":
            raw["end"]["sum_received"]["bits_per_second"] = -1
        elif change == "boolean":
            raw["end"]["sum_sent"]["bytes"] = True
        elif change == "no_seconds":
            raw["end"]["sum_received"].pop("seconds")
        elif change == "zero_seconds":
            raw["end"]["sum_sent"]["seconds"] = 0
        elif change == "bidir_missing":
            direction = "both"
        elif change == "legacy_udp":
            protocol = "UDP"
            raw["end"] = dict(sum=measured())
        data = json.dumps(dict(event="end", data=raw["end"])).encode() + b"\n"
        if change == "conflicting":
            raw["end"]["sum_sent"]["bits_per_second"] = 123
            data += json.dumps(raw, indent=2).encode() + b"\n"
        fakes["factory"] = lambda: Process(data)
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            await service.start_test(request(direction=direction, protocol=protocol))
            result = await done(service)
            assert result["status"] == "failed" and result["error"].startswith(code + ":")
        finally:
            await service.shutdown()
    asyncio.run(scenario())


def test_constructor_loopback_gate_cannot_be_bypassed_by_constructed_request(engine, fakes):
    async def scenario():
        service = NetworkTestService(engine, binary_path="iperf3")
        await service.start()
        try:
            allowed_only_in_test = TestRequest.model_validate(dict(target="127.0.0.1"), context={"allow_loopback": True})
            with pytest.raises(ValidationError):
                await service.start_test(allowed_only_in_test)
            assert not fakes["processes"] and service.list_runs() == []
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("protocol,direction", [("TCP", "send"), ("TCP", "receive"), ("TCP", "both"), ("UDP", "send"), ("UDP", "receive"), ("UDP", "both")])
def test_existing_binary_isolated_loopback_only(engine, monkeypatch, protocol, direction):
    binary = Path("/opt/homebrew/bin/iperf3")
    if not binary.is_file():
        pytest.skip("existing iperf3 not available; no install allowed")

    async def scenario():
        async def local_source(target):
            assert target == "127.0.0.1"
            return dict(name="loopback test", ip="127.0.0.1", interface="lo0", mac=None)
        monkeypatch.setattr(nt, "_local_source", local_source)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = await asyncio.create_subprocess_exec(str(binary), "--server", "--one-off", "--bind", "127.0.0.1", "--port", str(port),
                                                      stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        service = NetworkTestService(engine, binary_path=binary, allow_loopback=True)
        await service.start()
        try:
            await asyncio.sleep(0.1)
            req = TestRequest.model_validate(dict(target="127.0.0.1", port=port, protocol=protocol, direction=direction, duration=1, rate_mbps=1), context={"allow_loopback": True})
            run = await service.start_test(req)
            await asyncio.wait_for(asyncio.shield(service._task), 8)
            result = service.get(run["id"])
            assert result["status"] == "succeeded", result["error"]
            assert result["raw"]["start"]["connected"][0]["remote_host"] == "127.0.0.1"
            for name in ("send", "receive") if direction == "both" else (direction,):
                assert result["directions"][name]["samples"]
                assert result["directions"][name]["summary"]["received_bps"] > 0
        finally:
            await service.shutdown()
            await nt._terminate(server)
        assert server.returncode is not None
    asyncio.run(scenario())
