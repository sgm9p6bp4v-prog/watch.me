from __future__ import annotations

import asyncio
from email.message import EmailMessage
from email.utils import formatdate
from hashlib import sha256
import logging
from pathlib import Path
import smtplib
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from .poller_service import poller_lock
from .storage import alert_email_receipts, alerts, devices


logger = logging.getLogger(__name__)
MAILPIT_FROM = "monitor@watch.me"
MAILPIT_TO = "operator@watch.me"
BATCH_SIZE = 20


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


def send_pending_alert_emails(engine: Engine, should_stop: Callable[[], bool]) -> int:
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
    smtp = smtplib.SMTP("127.0.0.1", 1025, local_hostname="[127.0.0.1]", timeout=3)
    try:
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


async def run_alert_email_worker(engine: Engine, lock_path: Path, stop: asyncio.Event) -> None:
    with poller_lock(lock_path) as acquired:
        if not acquired:
            logger.warning("Another watch.me alert email worker is already running")
            return
        while not stop.is_set():
            try:
                await asyncio.to_thread(send_pending_alert_emails, engine, stop.is_set)
            except Exception as exc:
                logger.warning("Alert email batch did not finish (%s); will retry", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=15)
            except TimeoutError:
                pass
