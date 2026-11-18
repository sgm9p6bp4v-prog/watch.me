from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import smtplib
import ssl
import sqlite3
import subprocess
import sys
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
import pytest

from watch_me import storage
from watch_me.alert_email import automatic_mailpit_host, configured_mailpit_host, mailpit_tls_context, send_pending_alert_emails, send_test_alert
from watch_me.state import WatchMeState

ROOT = Path(__file__).resolve().parents[1]


def test_historical_migration_does_not_import_future_runtime_schema(monkeypatch):
    path = ROOT / "migrations/versions/0001_initial_schema.py"
    spec = importlib.util.spec_from_file_location("initial_schema_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    future = sa.Table("test_future_table", storage.metadata, sa.Column("id", sa.Integer, primary_key=True))
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            monkeypatch.setattr(module.op, "get_bind", lambda: connection)
            module.upgrade()
            tables = sa.inspect(connection).get_table_names()
            assert "test_future_table" not in tables
            assert "interface_sample_details" not in tables
            assert "devices" in tables
    finally:
        storage.metadata.remove(future)
        engine.dispose()


def test_full_migration_chain_and_provenance_downgrade(tmp_path):
    path = tmp_path / "migration.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}"}
    command = [sys.executable, "-m", "alembic", "-c", str(ROOT / "alembic.ini")]
    subprocess.run([*command, "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("select version_num from alembic_version").fetchone()[0] == "0007_alert_email_receipts"
        assert conn.execute("select count(*) from alert_email_receipts").fetchone()[0] == 0
        assert conn.execute("select count(*) from network_test_runs").fetchone()[0] == 0
        conn.execute("insert into interface_samples(device_id, interface_id, ts) values ('s', 'i', 1)")
    subprocess.run([*command, "downgrade", "0004_encrypt_seed_credentials"], cwd=ROOT, env=env, check=True, capture_output=True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("select count(*) from interface_samples").fetchone()[0] == 1
        assert conn.execute("select count(*) from sqlite_master where name='interface_sample_details'").fetchone()[0] == 0
    subprocess.run([*command, "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)


def test_launch_and_backup_scripts_never_install_or_download():
    for name in ("run_watch.me.sh", "run_watch.me_poller.sh", "backup_watch.me.sh", "restore_watch.me.sh"):
        source = (ROOT / "scripts" / name).read_text()
        assert "pip install" not in source
        assert "-m venv" not in source
        assert "127.0.0.1" in source if name == "run_watch.me.sh" else True
        if name == "run_watch.me.sh":
            assert "--timeout-graceful-shutdown 15" in source


def test_critical_alert_emails_filter_retry_deduplicate_and_allow_new_episodes(tmp_path):
    engine = storage.create_storage_engine(f"sqlite:///{tmp_path / 'mail.db'}")
    storage.metadata.create_all(engine)
    opened = "2026-11-17T10:00:00+00:00"
    rebooted = "2026-11-17T11:00:00+00:00"

    def add_alert(conn, kind, *, severity="critical", state="active", quality="observed", suppressed=False):
        conn.execute(storage.alerts.insert().values(
            id=kind, severity=severity, state=state, title=f"{kind}\nSecond line", created_at=opened,
            payload={"quality": quality, "suppressed": suppressed, "detail": "Observed integration-test alert"},
        ))

    with engine.begin() as conn:
        add_alert(conn, "live-alert-a")
        add_alert(conn, "live-alert-b")
        add_alert(conn, "live-alert-warning", severity="warning")
        add_alert(conn, "live-alert-acknowledged", state="acknowledged")
        add_alert(conn, "live-alert-resolved", state="resolved")
        add_alert(conn, "live-alert-stale", quality="stale")
        add_alert(conn, "live-alert-suppressed", suppressed=True)
        add_alert(conn, "demo-alert")

    with patch("watch_me.alert_email.smtplib.SMTP") as connect:
        smtp = connect.return_value
        smtp.send_message.side_effect = [None, smtplib.SMTPServerDisconnected]
        with pytest.raises(smtplib.SMTPServerDisconnected):
            send_pending_alert_emails(engine, lambda: False)
        connect.assert_called_once_with("127.0.0.1", 1025, local_hostname="watchme.localhost", timeout=3)
        first, second = [call.args[0] for call in smtp.send_message.call_args_list]
        assert first["From"] == "monitor@watch.me"
        assert first["To"] == "operator@watch.me"
        assert first["Subject"] == "[watch.me] Critical: live-alert-a Second line"
        assert "Observed integration-test alert" in first.get_content()
        assert first["Message-ID"] != second["Message-ID"]

        engine.dispose()
        smtp.send_message.side_effect = None
        smtp.send_message.reset_mock()
        assert send_pending_alert_emails(engine, lambda: False) == 1
        assert smtp.send_message.call_args.args[0]["Message-ID"] == second["Message-ID"]
        assert send_pending_alert_emails(engine, lambda: False) == 0
        assert smtp.send_message.call_count == 1

        with engine.begin() as conn:
            conn.execute(storage.alerts.update().where(storage.alerts.c.id == "live-alert-a").values(created_at=rebooted))
        assert send_pending_alert_emails(engine, lambda: True) == 0
        assert send_pending_alert_emails(engine, lambda: False) == 1
        assert smtp.send_message.call_args.args[0]["Message-ID"] != first["Message-ID"]


def test_mailpit_synthetic_alert_uses_configured_lan_host_and_is_labeled(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'must-not-be-created.db'}")
    monkeypatch.delenv("WATCH_ME_MAILPIT_HOST", raising=False)
    assert configured_mailpit_host() == "127.0.0.1"
    monkeypatch.setenv("WATCH_ME_MAILPIT_HOST", "192.168.0.11")
    with patch("watch_me.alert_email.smtplib.SMTP") as connect:
        assert send_test_alert(configured_mailpit_host()) == 1
        connect.assert_called_once_with("192.168.0.11", 1025, local_hostname="watchme.localhost", timeout=3)
        smtp = connect.return_value
        smtp.send_message.assert_called_once()
        message = smtp.send_message.call_args.args[0]
        assert message["From"] == "monitor@watch.me"
        assert message["To"] == "operator@watch.me"
        assert message["Subject"] == "[watch.me] Critical: TEST - Synthetic SMTP alert"
        assert "No real device was affected" in message.get_content()
        smtp.close.assert_called_once()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("host", ["", "mail.example.com", "8.8.8.8", "192.0.2.1", "192.168.0.11:1025"])
def test_mailpit_host_configuration_rejects_non_lan_targets(monkeypatch, host):
    monkeypatch.setenv("WATCH_ME_MAILPIT_HOST", host)
    with pytest.raises(ValueError, match="private IPv4"):
        configured_mailpit_host()


def test_persistent_mailpit_config_and_env_overrides(monkeypatch, tmp_path):
    monkeypatch.delenv("WATCH_ME_MAILPIT_ALERTS", raising=False)
    monkeypatch.delenv("WATCH_ME_MAILPIT_HOST", raising=False)
    config = tmp_path / "watch.me.mailpit.json"
    assert automatic_mailpit_host(config) is None
    config.write_text('{"enabled": true, "host": "192.168.0.11"}', encoding="utf-8")
    assert automatic_mailpit_host(config) == "192.168.0.11"
    monkeypatch.setenv("WATCH_ME_MAILPIT_HOST", "127.0.0.1")
    assert automatic_mailpit_host(config) == "127.0.0.1"
    monkeypatch.setenv("WATCH_ME_MAILPIT_ALERTS", "0")
    assert automatic_mailpit_host(config) is None
    monkeypatch.setenv("WATCH_ME_MAILPIT_ALERTS", "1")
    assert automatic_mailpit_host(tmp_path / "missing.json") == "127.0.0.1"
    monkeypatch.delenv("WATCH_ME_MAILPIT_HOST")
    config.write_text('{"enabled": true, "host": "8.8.8.8"}', encoding="utf-8")
    with pytest.raises(ValueError, match="private IPv4"):
        automatic_mailpit_host(config)
    config.write_text('{"enabled": "true", "host": "192.168.0.11"}', encoding="utf-8")
    with pytest.raises(ValueError, match="boolean enabled"):
        automatic_mailpit_host(config)


def test_mailpit_starttls_context_requires_valid_configuration(tmp_path):
    config = tmp_path / "mailpit.json"
    assert mailpit_tls_context(config) is None
    config.write_text('{"starttls": "true"}', encoding="utf-8")
    with pytest.raises(ValueError, match="boolean"):
        mailpit_tls_context(config)
    config.write_text('{"starttls": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="ca_file"):
        mailpit_tls_context(config)
    config.write_text('{"starttls": true, "ca_file": "missing.pem"}', encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        mailpit_tls_context(config)
    context = ssl.create_default_context()
    with patch("watch_me.alert_email.ssl.create_default_context", return_value=context) as create_context:
        loaded = mailpit_tls_context(config)
        create_context.assert_called_once_with(cafile=str(tmp_path / "missing.pem"))
    assert loaded.check_hostname is True
    assert loaded.verify_mode == ssl.CERT_REQUIRED
    assert loaded.minimum_version >= ssl.TLSVersion.TLSv1_2


@pytest.mark.parametrize("error", [smtplib.SMTPNotSupportedError, ssl.SSLCertVerificationError])
def test_mailpit_starttls_never_falls_back_or_records_failed_delivery(tmp_path, error):
    engine = storage.create_storage_engine(f"sqlite:///{tmp_path / 'mail.db'}")
    storage.metadata.create_all(engine, tables=[storage.devices, storage.alerts, storage.alert_email_receipts])
    with engine.begin() as conn:
        conn.execute(storage.alerts.insert().values(
            id="live-alert-tls-test", title="TLS test", created_at="2026-11-18T10:00:00+00:00",
            state="active", severity="critical", payload={"quality": "observed"},
        ))
    context = ssl.create_default_context()
    try:
        with patch("watch_me.alert_email.smtplib.SMTP") as connect:
            smtp = connect.return_value
            smtp.starttls.side_effect = error("TLS unavailable or invalid")
            with pytest.raises(error):
                send_pending_alert_emails(engine, lambda: False, "192.168.0.11", context)
            connect.assert_called_once()
            smtp.starttls.assert_called_once_with(context=context)
            smtp.send_message.assert_not_called()
            smtp.close.assert_called_once()
            with engine.connect() as conn:
                assert conn.execute(sa.select(sa.func.count()).select_from(storage.alert_email_receipts)).scalar_one() == 0
            smtp.reset_mock()
            smtp.starttls.side_effect = None
            assert send_pending_alert_emails(engine, lambda: False, "192.168.0.11", context) == 1
            assert [call[0] for call in smtp.method_calls] == ["starttls", "ehlo", "send_message", "close"]
            assert send_pending_alert_emails(engine, lambda: False, "192.168.0.11", context) == 0
    finally:
        engine.dispose()


def test_dashboard_test_alert_is_local_and_retired_routes_are_not_served(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'monitor.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("WATCH_ME_MASTER_KEY", "isolated-startup-test-key")
    monkeypatch.delenv("WATCH_ME_MAILPIT_ALERTS", raising=False)
    monkeypatch.delenv("WATCH_ME_MAILPIT_HOST", raising=False)
    state = WatchMeState(database_url=url, load_history=False)
    path = ROOT / "watch_me/main.py"
    spec = importlib.util.spec_from_file_location("watch_me._retired_routes_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch("watch_me.state.WatchMeState", return_value=state):
        spec.loader.exec_module(module)
    config = tmp_path / "watch.me.mailpit.json"
    monkeypatch.setattr(module, "MAILPIT_CONFIG_PATH", config)
    started, stopped = AsyncMock(), AsyncMock()
    monkeypatch.setattr(module.poller_supervisor, "start", started)
    monkeypatch.setattr(module.poller_supervisor, "stop", stopped)

    async def request(method, path, *, client="127.0.0.1", host="127.0.0.1:5173", origin=None):
        messages = []
        headers = [(b"host", host.encode())]
        if origin is not None:
            headers.append((b"origin", origin.encode()))

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await module.app({
            "type": "http", "http_version": "1.1", "method": method, "scheme": "http",
            "path": path, "query_string": b"", "headers": headers, "client": (client, 1234),
        }, receive, send)
        return messages[0]["status"], b"".join(message.get("body", b"") for message in messages)

    async def verify():
        await module.startup()
        try:
            started.assert_awaited_once()
            status, body = await request("GET", "/api/health")
            assert status == 200 and json.loads(body)["status"] == "ok"
            status, body = await request("GET", "/")
            assert status == 200
            assert b"presentationSpeedTestButton" not in body
            assert b"dashboardTestEmailButton" not in body
            assert b"dashboardTestAlertButton" not in body
            assert b"speedTestModal" not in body
            assert b"presentationDashboardCards" in body
            for path in ("/preview/network-test", "/assets/network-test.js",
                         "/assets/media/network-test-macbook-v1.png",
                         "/api/network-tests", "/api/network-tests/config", "/api/network-tests/path",
                         "/api/network-tests/old-test"):
                assert (await request("GET", path))[0] == 404
            assert (await request("POST", "/api/network-tests"))[0] == 404
            assert (await request("POST", "/api/network-tests/old-test/cancel"))[0] == 404
            assert (await request("POST", "/api/notifications/test-email"))[0] == 404

            alert_path = "/api/notifications/test-alert"
            with patch.object(module, "send_test_alert", return_value=1) as send_test:
                assert (await request("POST", alert_path, client="192.0.2.3"))[0] == 403
                assert (await request("POST", alert_path, origin="http://other.test"))[0] == 403
                assert (await request("POST", alert_path, host="other.test"))[0] == 403
                async with module.test_alert_lock:
                    assert (await request("POST", alert_path))[0] == 409
                send_test.assert_not_called()
                status, body = await request("POST", alert_path, origin="http://127.0.0.1:5173")
                assert status == 200
                assert json.loads(body) == {"status": "accepted", "host": "192.168.0.11", "port": 1025}
                send_test.assert_called_once_with("192.168.0.11", None)
                send_test.side_effect = TimeoutError
                status, body = await request("POST", alert_path)
                assert status == 504 and "192.168.0.11:1025" in json.loads(body)["detail"]
                send_test.side_effect = ConnectionRefusedError
                assert (await request("POST", alert_path))[0] == 503
                send_test.side_effect = ssl.SSLCertVerificationError
                status, body = await request("POST", alert_path)
                assert status == 502 and "No unencrypted retry" in json.loads(body)["detail"]
        finally:
            await module.shutdown()
        stopped.assert_awaited_once()

        config.write_text('{"enabled": true, "host": "192.168.0.11"}', encoding="utf-8")
        with patch.object(module, "run_alert_email_worker", new_callable=AsyncMock) as worker:
            await module.startup()
            await module.shutdown()
            worker.assert_awaited_once()
            assert worker.await_args.args[-2:] == ("192.168.0.11", None)

    try:
        # Startup must leave the old history intact, without using it.
        with state.store.engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE network_test_runs (id TEXT PRIMARY KEY, payload TEXT)")
            conn.exec_driver_sql("INSERT INTO network_test_runs VALUES ('old-test', '{}')")
        asyncio.run(verify())
        with state.store.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT id FROM network_test_runs").scalar_one() == "old-test"
    finally:
        state.store.engine.dispose()
