from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import os
from pathlib import Path
import smtplib
import ssl
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from .poller_service import poller_lock
from .storage import alert_email_receipts, alerts, create_storage_engine, devices, metadata


logger = logging.getLogger(__name__)
MAILPIT_FROM = "monitor@watch.me"
MAILPIT_TO = "operator@watch.me"
MAILPIT_LOCAL_HOST = "127.0.0.1"
MAILPIT_PORT = 1025
MAILPIT_LAN_NETWORKS = tuple(IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
BATCH_SIZE = 20


def _read_mailpit_config(config_path: Path) -> dict[str, Any]:
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict) or not isinstance(config.get("enabled", False), bool):
        raise ValueError(f"{config_path.name} must contain a JSON object with a boolean enabled flag")
    return config


def mailpit_tls_context(config_path: Path) -> ssl.SSLContext | None:
    config = _read_mailpit_config(config_path)
    required = config.get("starttls", False)
    if not isinstance(required, bool):
        raise ValueError("starttls must be a boolean")
    if not required:
        return None
    ca_file = config.get("ca_file")
    if not isinstance(ca_file, str) or not ca_file.strip():
        raise ValueError("STARTTLS requires a ca_file with the trusted CA certificate")
    path = Path(ca_file)
    if not path.is_absolute():
        path = config_path.parent / path
    context = ssl.create_default_context(cafile=str(path))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def configured_mailpit_host(default: str = MAILPIT_LOCAL_HOST) -> str:
    value = os.getenv("WATCH_ME_MAILPIT_HOST", default)
    error = "WATCH_ME_MAILPIT_HOST must be 127.0.0.1 or a private IPv4 address."
    try:
        address = IPv4Address(value.strip())
    except ValueError as exc:
        raise ValueError(error) from exc
    if str(address) != MAILPIT_LOCAL_HOST and not any(address in network for network in MAILPIT_LAN_NETWORKS):
        raise ValueError(error)
    return str(address)


def automatic_mailpit_host(config_path: Path) -> str | None:
    override = os.getenv("WATCH_ME_MAILPIT_ALERTS")
    if override is not None and override != "1":
        return None
    config = _read_mailpit_config(config_path)
    if not config.get("enabled") and override != "1":
        return None
    host = config.get("host", MAILPIT_LOCAL_HOST)
    if not isinstance(host, str):
        raise ValueError(f"{config_path.name}: host must be an IPv4 address string")
    return configured_mailpit_host(host)


def _message(alert: Any) -> EmailMessage:
    title = " ".join(alert.title.split())[:160]
    episode = f"{alert.id}/{alert.created_at}"
    message = EmailMessage()
    message["From"] = MAILPIT_FROM
    message["To"] = MAILPIT_TO
    message["Subject"] = f"[watch.me] Critical: {title}"
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = f"<{sha256(episode.encode()).hexdigest()}@watch.me>"
    message.set_content(
        f"{title}\nDevice: {alert.device_name or alert.device_id or 'Unknown'}\n"
        f"Opened (UTC): {alert.created_at}\n\n{alert.payload.get('detail', '')}\n\n"
        f"Alert ID: {alert.id}\n"
    )
    return message


def send_pending_alert_emails(
    engine: Engine, should_stop: Callable[[], bool], host: str = MAILPIT_LOCAL_HOST,
    tls_context: ssl.SSLContext | None = None,
) -> int:
    sent = select(alert_email_receipts.c.alert_id).where(
        alert_email_receipts.c.alert_id == alerts.c.id,
        alert_email_receipts.c.opened_at == alerts.c.created_at,
    ).exists()
    query = select(
        alerts.c.id, alerts.c.created_at, alerts.c.title, alerts.c.payload, alerts.c.device_id,
        devices.c.name.label("device_name"),
    ).outerjoin(devices, devices.c.id == alerts.c.device_id).where(
        alerts.c.id.like("live-alert-%"),
        alerts.c.created_at != "",
        alerts.c.state == "active",
        alerts.c.severity == "critical",
        alerts.c.payload["quality"].as_string() == "observed",
        func.coalesce(alerts.c.payload["suppressed"].as_boolean(), False).is_(False),
        ~sent,
    ).order_by(alerts.c.created_at, alerts.c.id).limit(BATCH_SIZE)
    with engine.connect() as conn:
        pending = conn.execute(query).all()
    if not pending or should_stop():
        return 0

    accepted = 0
    smtp = smtplib.SMTP(host, MAILPIT_PORT, local_hostname="watchme.localhost", timeout=3)
    try:
        if tls_context is not None:
            smtp.starttls(context=tls_context)
            smtp.ehlo()
        for alert in pending:
            if should_stop():
                break
            smtp.send_message(_message(alert))
            # SMTP can accept a message before a crash prevents recording its receipt.
            # The stable Message-ID identifies that episode even in this retry case.
            with engine.begin() as conn:
                conn.execute(alert_email_receipts.insert().values(alert_id=alert.id, opened_at=alert.created_at))
            accepted += 1
    finally:
        smtp.close()
    return accepted


async def run_alert_email_worker(
    engine: Engine, lock_path: Path, stop: asyncio.Event, host: str,
    tls_context: ssl.SSLContext | None = None,
) -> None:
    with poller_lock(lock_path) as acquired:
        if not acquired:
            logger.warning("Another watch.me alert email worker is already running")
            return
        while not stop.is_set():
            try:
                await asyncio.to_thread(send_pending_alert_emails, engine, stop.is_set, host, tls_context)
            except Exception as exc:
                logger.warning("Alert email batch did not finish (%s); will retry", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=15)
            except TimeoutError:
                pass


def send_test_alert(host: str, tls_context: ssl.SSLContext | None = None) -> int:
    # Exercise the normal alert-selection and delivery path without touching live data.
    engine = create_storage_engine("sqlite://")
    try:
        metadata.create_all(engine, tables=[devices, alerts, alert_email_receipts])
        with engine.begin() as conn:
            conn.execute(alerts.insert().values(
                id="live-alert-mailpit-test",
                state="active",
                severity="critical",
                title="TEST - Synthetic SMTP alert",
                created_at=datetime.now(timezone.utc).isoformat(),
                payload={"quality": "observed", "detail": "This is a synthetic watch.me delivery test. No real device was affected."},
            ))
        return send_pending_alert_emails(engine, lambda: False, host, tls_context)
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a synthetic watch.me alert through the normal Mailpit delivery path.")
    parser.add_argument("--test", action="store_true", required=True, help="Send one synthetic critical alert")
    parser.add_argument("--tls-ca", type=Path, help="Require STARTTLS and trust this CA certificate for the test")
    args = parser.parse_args()
    try:
        host = configured_mailpit_host()
        if args.tls_ca:
            context = ssl.create_default_context(cafile=str(args.tls_ca))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
        else:
            context = mailpit_tls_context(Path(__file__).resolve().parent.parent / "data/watch.me.mailpit.json")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    try:
        accepted = send_test_alert(host, context)
    except (OSError, smtplib.SMTPException) as exc:
        parser.exit(1, f"No SMTP confirmation from {host}:{MAILPIT_PORT}: {exc}\n")
    if accepted != 1:
        parser.exit(1, "The synthetic test alert was not sent.\n")
    print(f"Mailpit at {host}:{MAILPIT_PORT} accepted 1 synthetic alert: {MAILPIT_FROM} -> {MAILPIT_TO}")


if __name__ == "__main__":
    main()
