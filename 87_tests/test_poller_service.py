from __future__ import annotations

import asyncio
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from watch_me import poller, poller_service
from watch_me.poller_service import PollerSupervisor, poller_lock


class FakeState:
    def __init__(self, pid=None, status="unknown"):
        self.settings = {"polling": {"external_poller_pid": pid, "external_poller_status": status}}
        self.reloads = 0

    def reload(self):
        self.reloads += 1


class FakeProcess:
    def __init__(self, pid=12345, exit_on_signal=True):
        self.pid = pid
        self.returncode = None
        self.signals = []
        self.killed = False
        self.exit_on_signal = exit_on_signal
        self.exited = asyncio.Event()

    def exit(self, code=0):
        self.returncode = code
        self.exited.set()

    def send_signal(self, value):
        self.signals.append(value)
        if self.exit_on_signal:
            self.exit()

    def kill(self):
        self.killed = True
        self.exit(-signal.SIGKILL)

    async def wait(self):
        await self.exited.wait()
        return self.returncode


def test_start_launches_one_separate_poller_and_stop_reaps_it(tmp_path, monkeypatch):
    async def scenario():
        process = FakeProcess()
        launches = []

        async def spawn(*args, **kwargs):
            launches.append((args, kwargs))
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        supervisor = PollerSupervisor(FakeState(), tmp_path)
        await supervisor.start()
        await supervisor.start()
        await supervisor.stop()
        await supervisor.stop()

        assert launches == [
            (
                (sys.executable, "-u", "-m", "watch_me.poller"),
                {"cwd": tmp_path, "stdin": asyncio.subprocess.DEVNULL, "start_new_session": True},
            )
        ]
        assert process.signals == [signal.SIGINT]
        assert process.returncode == 0
        assert supervisor._task is None

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["running", "polling"])
def test_existing_poller_is_not_duplicated_or_stopped(tmp_path, monkeypatch, status):
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("An existing poller must not be duplicated")

    async def scenario():
        monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected_spawn)
        supervisor = PollerSupervisor(FakeState(os.getpid(), status), tmp_path)
        await supervisor.start()
        await supervisor.stop()
        assert supervisor._process is None

    asyncio.run(scenario())


def test_dead_persisted_pid_does_not_block_startup(tmp_path, monkeypatch):
    async def scenario():
        process = FakeProcess()

        async def spawn(*args, **kwargs):
            return process

        monkeypatch.setattr(poller_service, "_pid_is_alive", lambda value: False)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        supervisor = PollerSupervisor(FakeState(12345, "polling"), tmp_path)
        await supervisor.start()
        assert supervisor._process is process
        await supervisor.stop()

    asyncio.run(scenario())


def test_supervisor_restarts_exited_child(tmp_path, monkeypatch):
    async def scenario():
        processes = [FakeProcess(12345), FakeProcess(12346)]
        launches = []
        replacement_started = asyncio.Event()

        async def spawn(*args, **kwargs):
            process = processes[len(launches)]
            launches.append(process)
            if len(launches) == 2:
                replacement_started.set()
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        supervisor = PollerSupervisor(FakeState(), tmp_path, check_interval=0.001)
        await supervisor.start()
        processes[0].exit(1)
        try:
            await asyncio.wait_for(replacement_started.wait(), timeout=1)
            assert supervisor._process is processes[1]
        finally:
            await supervisor.stop()
        assert len(launches) == 2
        assert processes[0].signals == []
        assert processes[1].signals == [signal.SIGINT]

    asyncio.run(scenario())


def test_launch_failure_is_retried_without_failing_server_startup(tmp_path, monkeypatch):
    async def scenario():
        process = FakeProcess()
        attempts = 0
        started = asyncio.Event()

        async def spawn(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary process startup failure")
            started.set()
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        supervisor = PollerSupervisor(FakeState(), tmp_path, check_interval=0.001)
        await supervisor.start()
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
        finally:
            await supervisor.stop()
        assert attempts == 2

    asyncio.run(scenario())


def test_shutdown_kills_unresponsive_owned_child(tmp_path, monkeypatch):
    async def scenario():
        process = FakeProcess(exit_on_signal=False)

        async def spawn(*args, **kwargs):
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        supervisor = PollerSupervisor(FakeState(), tmp_path, shutdown_timeout=0.001)
        await supervisor.start()
        await supervisor.stop()
        assert process.signals == [signal.SIGINT]
        assert process.killed
        assert process.returncode == -signal.SIGKILL

    asyncio.run(scenario())


def test_poller_lock_excludes_other_processes_and_is_released(tmp_path):
    path = tmp_path / "data" / "poller.lock"
    command = [
        sys.executable,
        "-c",
        "from pathlib import Path; from watch_me.poller_service import poller_lock; "
        "import sys; "
        "\nwith poller_lock(Path(sys.argv[1])) as acquired: print(int(acquired))",
        str(path),
    ]
    with poller_lock(path) as acquired:
        assert acquired
        assert path.read_text() == str(os.getpid())
        contender = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
        assert contender.stdout.strip() == "0"
    successor = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
    assert successor.stdout.strip() == "1"
    assert path.exists()


def test_duplicate_poller_exits_before_loading_or_recovering_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(poller, "ROOT_DIR", tmp_path)

    async def unexpected_run():
        pytest.fail("A duplicate worker must not touch poll state")

    monkeypatch.setattr(poller, "run_poller", unexpected_run)
    with poller_lock(tmp_path / "data" / "watch.me.poller.lock"):
        poller.main()
    assert "already running" in capsys.readouterr().out


@pytest.mark.parametrize("value", [None, "invalid", 0, -1, 1, float("inf")])
def test_invalid_pids_are_not_treated_as_active(value):
    assert not poller_service._pid_is_alive(value)


def test_pid_probe_treats_permission_error_as_alive(monkeypatch):
    def denied(pid, value):
        raise PermissionError

    monkeypatch.setattr(os, "kill", denied)
    assert poller_service._pid_is_alive(12345)
