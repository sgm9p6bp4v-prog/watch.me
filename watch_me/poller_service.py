from __future__ import annotations

import asyncio
from contextlib import contextmanager
import fcntl
import logging
import os
from pathlib import Path
import signal
import sys
import time
from typing import Iterator, TYPE_CHECKING

if TYPE_CHECKING:
    from .state import WatchMeState


logger = logging.getLogger(__name__)


@contextmanager
def poller_lock(path: Path) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            yield True
        finally:
            # Keep the file: unlinking it would let contenders lock different inodes.
            fcntl.flock(handle, fcntl.LOCK_UN)


def _pid_is_alive(value: object) -> bool:
    try:
        pid = int(value)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class PollerSupervisor:
    def __init__(
        self,
        state: WatchMeState,
        root_dir: Path,
        check_interval: float = 5.0,
        shutdown_timeout: float = 10.0,
    ) -> None:
        self.state = state
        self.root_dir = root_dir
        self.check_interval = check_interval
        self.shutdown_timeout = shutdown_timeout
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        await self._ensure_running()
        self._task = asyncio.create_task(self._supervise(), name="watch.me poller supervisor")

    async def _ensure_running(self) -> None:
        self.state.reload()
        if self._process is not None:
            if self._process.returncode is None:
                runs = getattr(self.state, "poll_runs", [])
                run = runs[0] if runs else {}
                try:
                    deadline = self.state._poll_deadline_seconds(run.get("source"))
                    overdue = run.get("status") == "running" and time.time() - float(run.get("started_at_ts") or time.time()) > deadline + 20
                except (TypeError, ValueError):
                    overdue = False
                if not overdue:
                    return
                logger.error("Managed poller pid=%s exceeded its progress deadline; restarting", self._process.pid)
                await self._stop_process(self._process)
            logger.warning("Poller exited with code %s; checking for a replacement", self._process.returncode)
            self._process = None

        self.state.reload()
        polling = self.state.settings.get("polling", {})
        if polling.get("external_poller_status") in {"running", "polling"} and _pid_is_alive(
            polling.get("external_poller_pid")
        ):
            # Observe existing/manual pollers without taking ownership of their shutdown.
            return
        try:
            self._process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-u",
                "-m",
                "watch_me.poller",
                cwd=self.root_dir,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            logger.exception("Could not start the poller; retrying in %s seconds", self.check_interval)
        else:
            logger.info("Started managed poller pid=%s", self._process.pid)

    async def _supervise(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.check_interval)
            except TimeoutError:
                try:
                    await self._ensure_running()
                except Exception:
                    logger.exception("Poller supervision failed; retrying in %s seconds", self.check_interval)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None
        process = self._process
        self._process = None
        await self._stop_process(process)

    async def _stop_process(self, process: asyncio.subprocess.Process | None) -> None:
        if process is None or process.returncode is not None:
            return
        try:
            process.send_signal(signal.SIGINT)
        except ProcessLookupError:
            await process.wait()
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=self.shutdown_timeout)
        except TimeoutError:
            logger.warning("Poller pid=%s did not stop in time; killing it", process.pid)
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
