"""Smoke-test packaged sources with the existing host runtime, not the Linux wheels."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time

from websockets.sync.client import connect


def main(archive_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="watchme-bundle-smoke-") as temporary:
        root = Path(temporary)
        with tarfile.open(archive_path) as archive:
            archive.extractall(root, filter="data")
        application = next(root.iterdir())
        persistent = root / "persistent"
        persistent.mkdir(mode=0o700)
        (application / "data").symlink_to(persistent, target_is_directory=True)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("WATCH_ME_", "NETWATCH_", "DATABASE_URL", "PYTHONPATH"))}
        env.update(WATCH_ME_MAILPIT_ALERTS="0", PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                       cwd=application, env=env, check=True, capture_output=True)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]

        def request(path, payload=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                connection.request("POST" if payload is not None else "GET", path,
                                   body=json.dumps(payload) if payload is not None else None,
                                   headers={"Host": "watchme.lan", "Content-Type": "application/json"})
                response = connection.getresponse()
                body = response.read()
                assert response.status == 200, (path, response.status, body)
                return json.loads(body) if path.startswith("/api/") else body
            finally:
                connection.close()

        for iteration in range(2):
            with (root / f"server-{iteration}.log").open("w+") as log:
                process = subprocess.Popen([
                    sys.executable, "-m", "uvicorn", "watch_me.main:app", "--host", "127.0.0.1",
                    "--port", str(port), "--workers", "1", "--timeout-graceful-shutdown", "15",
                ], cwd=application, env=env, stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            log.seek(0)
                            raise AssertionError(log.read())
                        try:
                            if request("/api/health")["poller_alive"]:
                                break
                        except OSError:
                            pass
                        time.sleep(0.1)
                    else:
                        raise AssertionError("Packaged API/poller readiness timeout")
                    snapshot = request("/api/snapshot")
                    assert snapshot["mode"] == "live"
                    assert snapshot["devices"] == [] and snapshot["seeds"] == []
                    assert snapshot["storage"]["backend"] == "database"
                    assert b"watch.me" in request("/")
                    assert request("/assets/app.js")
                    with connect(f"ws://127.0.0.1:{port}/ws/events", origin="http://watchme.lan",
                                 proxy=None, open_timeout=5) as websocket:
                        assert json.loads(websocket.recv(timeout=5))["type"] == "connected"
                    if iteration == 0:
                        request("/api/mac-labels", {"mac": "02:00:00:00:00:01", "name": "Release smoke fixture"})
                    else:
                        assert any(label["mac"] == "02:00:00:00:00:01" and label["name"] == "Release smoke fixture"
                                   for label in snapshot["mac_labels"].values())
                finally:
                    process.send_signal(signal.SIGTERM)
                    try:
                        process.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                        raise AssertionError("Packaged service did not shut down cleanly")
                log.seek(0)
                shutdown_log = log.read()
                # Uvicorn re-raises a handled Unix SIGTERM after completing shutdown.
                assert process.returncode in {0, -signal.SIGTERM}, shutdown_log
                assert "Application shutdown complete." in shutdown_log, shutdown_log
            with sqlite3.connect(persistent / "watch.me.db") as database:
                assert database.execute("select status from poller_runtime where key='external'").fetchone() == ("stopped",)
        assert (persistent / "watch.me.db").is_file()
        assert (persistent / "watch.me_master.key").stat().st_mode & 0o777 == 0o600
        print("PASS: packaged sources, fresh migrations, live empty inventory, HTTP/watchme.lan, WebSocket, "
              "managed poller, restart, persistent label and private master key (host runtime only).")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
