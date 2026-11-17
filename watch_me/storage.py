from __future__ import annotations

import os
import time
import math
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    event,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.sql import func

from .security import CredentialCipher, sanitize_seed_credential
from .persistence_merge import ConcurrentStateError, merge_snapshot


metadata = MetaData()


app_state = Table(
    "app_state",
    metadata,
    Column("key", String(80), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

devices = Table(
    "devices",
    metadata,
    Column("id", String(200), primary_key=True),
    Column("name", String(255), nullable=False, index=True),
    Column("ip", String(80), nullable=False, default="unknown"),
    Column("vendor", String(120), nullable=False, default="unknown"),
    Column("model", Text, nullable=False, default=""),
    Column("status", String(40), nullable=False, index=True),
    Column("device_type", String(40), nullable=False, default="switch", index=True),
    Column("fingerprint", Text, nullable=False, default=""),
    Column("alerting_enabled", Boolean, nullable=False, default=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

interfaces = Table(
    "interfaces",
    metadata,
    Column("id", String(240), primary_key=True),
    Column("device_id", String(200), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("name", String(255), nullable=False),
    Column("if_index", String(80), nullable=False, default=""),
    Column("if_alias", Text, nullable=False, default=""),
    Column("admin_status", String(40), nullable=False, default="unknown"),
    Column("oper_status", String(40), nullable=False, default="unknown"),
    Column("in_bps", Float, nullable=True),
    Column("out_bps", Float, nullable=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

links = Table(
    "links",
    metadata,
    Column("id", String(260), primary_key=True),
    Column("from_device_id", String(200), nullable=False, index=True),
    Column("to_device_id", String(200), nullable=False, index=True),
    Column("from_interface_id", String(240), nullable=True, index=True),
    Column("to_interface_id", String(240), nullable=True, index=True),
    Column("status", String(40), nullable=False, index=True),
    Column("evidence", Text, nullable=False, default=""),
    Column("confidence", Integer, nullable=True, index=True),
    Column("directness", String(40), nullable=True, index=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

topology_evidence = Table(
    "topology_evidence",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("link_id", String(260), ForeignKey("links.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("source", String(80), nullable=False, index=True),
    Column("direction", String(40), nullable=False, default=""),
    Column("weight", Integer, nullable=False, default=0),
    Column("detail", Text, nullable=False, default=""),
    Column("observed_at", String(80), nullable=False, default=""),
    Column("payload", JSON, nullable=False),
)

seeds = Table(
    "seeds",
    metadata,
    Column("key", String(260), primary_key=True),
    Column("host", String(255), nullable=False, index=True),
    Column("port", Integer, nullable=False, default=161),
    Column("version", String(20), nullable=False, default="2c"),
    Column("sys_name", String(255), nullable=False, default=""),
    Column("sys_object_id", Text, nullable=False, default=""),
    Column("status", String(40), nullable=False, index=True),
    Column("last_error", Text, nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

smc_sources = Table(
    "smc_sources",
    metadata,
    Column("key", String(260), primary_key=True),
    Column("host", String(255), nullable=False, index=True),
    Column("port", Integer, nullable=False, default=80),
    Column("scheme", String(20), nullable=False, default="http"),
    Column("hostname", String(255), nullable=False, default=""),
    Column("serial", String(120), nullable=False, default=""),
    Column("status", String(40), nullable=False, index=True),
    Column("last_error", Text, nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

seed_credentials = Table(
    "seed_credentials",
    metadata,
    Column("key", String(260), primary_key=True),
    Column("host", String(255), nullable=False, index=True),
    Column("port", Integer, nullable=False, default=161),
    Column("version", String(20), nullable=False, default="2c"),
    Column("encrypted", Boolean, nullable=False, default=False, index=True),
    Column("key_id", String(80), nullable=False, default="", index=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

alerts = Table(
    "alerts",
    metadata,
    Column("id", String(260), primary_key=True),
    Column("device_id", String(200), nullable=True, index=True),
    Column("interface_id", String(240), nullable=True, index=True),
    Column("state", String(40), nullable=False, index=True),
    Column("severity", String(40), nullable=False, index=True),
    Column("title", Text, nullable=False, default=""),
    Column("created_at", String(80), nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

alert_email_receipts = Table(
    "alert_email_receipts",
    metadata,
    Column("alert_id", String(260), primary_key=True),
    Column("opened_at", String(80), primary_key=True),
    Column("accepted_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

events = Table(
    "events",
    metadata,
    Column("id", String(260), primary_key=True),
    Column("ts", String(80), nullable=False, index=True),
    Column("text", Text, nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

mac_labels = Table(
    "mac_labels",
    metadata,
    Column("mac", String(80), primary_key=True),
    Column("name", String(160), nullable=False, default=""),
    Column("description", Text, nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

device_labels = Table(
    "device_labels",
    metadata,
    Column("device_id", String(200), primary_key=True),
    Column("name", String(160), nullable=False, default=""),
    Column("description", Text, nullable=False, default=""),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

topology_layouts = Table(
    "topology_layouts",
    metadata,
    Column("device_id", String(200), primary_key=True),
    Column("x", Float, nullable=False),
    Column("y", Float, nullable=False),
    Column("locked", Boolean, nullable=False, default=False),
    Column("source", String(80), nullable=False, default="saved-map"),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

interface_samples = Table(
    "interface_samples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_id", String(200), nullable=False, index=True),
    Column("interface_id", String(240), nullable=False, index=True),
    Column("ts", Float, nullable=False, index=True),
    Column("in_bps", Float, nullable=True),
    Column("out_bps", Float, nullable=True),
)

interface_sample_details = Table(
    "interface_sample_details",
    metadata,
    Column("device_id", String(200), primary_key=True),
    Column("interface_id", String(240), primary_key=True),
    Column("ts", Float, primary_key=True),
    Column("payload", JSON, nullable=False),
)

metric_samples = Table(
    "metric_samples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("metric_name", String(160), nullable=False, index=True),
    Column("target_type", String(40), nullable=False, index=True),
    Column("target_id", String(260), nullable=False, index=True),
    Column("device_id", String(200), nullable=True, index=True),
    Column("interface_id", String(240), nullable=True, index=True),
    Column("ts", Float, nullable=False, index=True),
    Column("value_float", Float, nullable=True),
    Column("value_text", Text, nullable=True),
    Column("quality", String(40), nullable=False, default="ok", index=True),
    Column("labels", JSON, nullable=False),
    Column("payload", JSON, nullable=False),
)

poll_runs = Table(
    "poll_runs",
    metadata,
    Column("id", String(260), primary_key=True),
    Column("source", String(160), nullable=False, default="poll", index=True),
    Column("status", String(40), nullable=False, default="unknown", index=True),
    Column("started_at", String(80), nullable=False, default="", index=True),
    Column("finished_at", String(80), nullable=False, default=""),
    Column("duration_ms", Integer, nullable=True),
    Column("seed_count", Integer, nullable=False, default=0),
    Column("successes", Integer, nullable=False, default=0),
    Column("failures", Integer, nullable=False, default=0),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

poller_runtime = Table(
    "poller_runtime",
    metadata,
    Column("key", String(80), primary_key=True),
    Column("status", String(40), nullable=False, default="unknown"),
    Column("last_seen", String(80), nullable=False, default=""),
    Column("last_seen_ts", Float, nullable=False, default=0),
    Column("pid", Integer, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def default_database_url(root_dir: Path) -> str:
    configured = os.getenv("DATABASE_URL", "").strip()
    if configured:
        return configured
    sqlite_path = root_dir / "data" / "watch.me.db"
    legacy_path = root_dir / "data" / "netwatch.db"
    if not sqlite_path.exists() and legacy_path.exists():
        sqlite_path = legacy_path
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{sqlite_path.as_posix()}"


def create_storage_engine(database_url: str) -> Engine:
    connect_args: dict[str, Any] = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 30
    engine = create_engine(database_url, future=True, connect_args=connect_args)
    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


class DatabaseStore:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.engine = create_storage_engine(database_url)
        self.credential_cipher = CredentialCipher(database_url)
        metadata.create_all(self.engine)

    def load_payload(self, include_history: bool = True) -> dict[str, Any] | None:
        with self.engine.begin() as conn:
            row = conn.execute(select(app_state.c.payload).where(app_state.c.key == "snapshot")).first()
            credential_rows = conn.execute(select(seed_credentials)).mappings().all()
            poll_run_rows = conn.execute(
                select(poll_runs).order_by(poll_runs.c.updated_at.desc()).limit(3000)
            ).mappings().all()
            poller_row = conn.execute(
                select(poller_runtime).where(poller_runtime.c.key == "external")
            ).mappings().first()
        if row is None:
            return None
        payload = row[0]
        if not isinstance(payload, dict):
            return None
        payload = dict(payload)
        if credential_rows:
            payload["seed_credentials"] = self._load_seed_credentials(credential_rows)
        else:
            payload["seed_credentials"] = [
                credential
                for credential in payload.get("seed_credentials", [])
                if isinstance(credential, dict) and credential.get("key")
            ]
        if poll_run_rows:
            payload["poll_runs"] = [
                dict(record)
                for row in poll_run_rows
                if isinstance((record := row.get("payload")), dict) and record.get("id")
            ]
        if poller_row:
            settings = payload.setdefault("settings", {})
            polling = settings.setdefault("polling", {})
            polling.update(
                {
                    "external_poller_status": poller_row["status"],
                    "external_poller_last_seen": poller_row["last_seen"],
                    "external_poller_last_seen_ts": poller_row["last_seen_ts"],
                    "external_poller_pid": poller_row["pid"],
                    "backend_status": (
                        "polling"
                        if poller_row["status"] == "polling"
                        else "running"
                        if poller_row["status"] == "running"
                        else str(poller_row["status"] or "unknown")
                    ),
                }
            )
        if include_history:
            if not isinstance(payload.get("interface_history"), dict):
                payload["interface_history"] = self.load_interface_history()
        else:
            payload.pop("interface_history", None)
        return payload

    def load_interface_history(self, seconds: int = 3600, device_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
        cutoff = time.time() - seconds
        def history_query(table):
            query = select(table).where(table.c.ts >= cutoff)
            if device_id is not None:
                query = query.where(table.c.device_id == device_id)
            return query.order_by(table.c.ts)

        with self.engine.begin() as conn:
            sample_rows = conn.execute(history_query(interface_samples)).mappings().all()
            metric_rows = conn.execute(history_query(metric_samples)).mappings().all()
            detail_rows = conn.execute(history_query(interface_sample_details)).mappings().all()
        details = {(str(row["device_id"]), str(row["interface_id"]), float(row["ts"])): row["payload"] for row in detail_rows}

        metrics_by_sample: dict[tuple[str, str, float], list[dict[str, Any]]] = {}
        for row in metric_rows:
            key = (str(row["device_id"] or ""), str(row["interface_id"] or ""), float(row["ts"]))
            metric = row.get("payload")
            if isinstance(metric, dict):
                metrics_by_sample.setdefault(key, []).append(dict(metric))

        history: dict[str, list[dict[str, Any]]] = {}
        for row in sample_rows:
            device_id = str(row["device_id"] or "")
            interface_id = str(row["interface_id"] or "")
            ts = float(row["ts"])
            key = f"{device_id}::{interface_id}"
            in_bps = row["in_bps"]
            out_bps = row["out_bps"]
            history.setdefault(key, []).append(
                {
                    **details.get((device_id, interface_id, ts), {}),
                    "ts": ts,
                    "in_bps": in_bps,
                    "out_bps": out_bps,
                    "quality": details.get((device_id, interface_id, ts), {}).get("quality", "missing" if in_bps is None and out_bps is None else "unverified"),
                    "metrics": metrics_by_sample.get((device_id, interface_id, ts), []),
                }
            )
        return history

    def save_poll_run(self, run: dict[str, Any]) -> None:
        if not run.get("id"):
            return
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            conn.execute(delete(poll_runs).where(poll_runs.c.id == str(run["id"])))
            conn.execute(poll_runs.insert().values(**_poll_run_row(run, now)))
            stale_ids = conn.execute(
                select(poll_runs.c.id).order_by(poll_runs.c.updated_at.desc()).offset(3000)
            ).scalars().all()
            if stale_ids:
                conn.execute(delete(poll_runs).where(poll_runs.c.id.in_(stale_ids)))

    def update_poller_runtime(
        self,
        status: str,
        last_seen: str,
        last_seen_ts: float,
        pid: int | None,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            conn.execute(delete(poller_runtime).where(poller_runtime.c.key == "external"))
            conn.execute(
                poller_runtime.insert().values(
                    key="external",
                    status=status,
                    last_seen=last_seen,
                    last_seen_ts=last_seen_ts,
                    pid=pid,
                    updated_at=now,
                )
            )

    def save_payload(self, payload: dict[str, Any], base_payload: dict[str, Any] | None = None) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            if self.database_url.startswith("sqlite"):
                # Acquire the writer lock before reading the state to merge.
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = conn.execute(select(app_state.c.payload).where(app_state.c.key == "snapshot").with_for_update()).first()
            current = deepcopy(row[0]) if row and isinstance(row[0], dict) else None
            if current is not None:
                credentials = conn.execute(select(seed_credentials)).mappings().all()
                current["seed_credentials"] = self._load_seed_credentials(credentials)
            independent = {"interface_history", "poll_runs"}
            if base_payload is not None and current is not None:
                if int(base_payload.get("inventory_generation", 0)) != int(current.get("inventory_generation", 0)) and payload.get("interface_history", {}) != base_payload.get("interface_history", {}):
                    raise ConcurrentStateError("Inventory was cleared before these measurements could be saved")
                merged = merge_snapshot(
                    {key: value for key, value in base_payload.items() if key not in independent},
                    {key: value for key, value in payload.items() if key not in independent},
                    {key: value for key, value in current.items() if key not in independent},
                )
            else:
                merged = deepcopy(payload)
            merged["events"] = merged.get("events", [])[:1000]
            merged["interface_history"] = payload.get("interface_history", {})
            merged["poll_runs"] = payload.get("poll_runs", [])
            if current and int(current.get("inventory_generation", 0)) != int(merged.get("inventory_generation", 0)):
                for table in (interface_samples, interface_sample_details, metric_samples):
                    conn.execute(delete(table))
            history_to_append = merged["interface_history"]
            if base_payload is not None:
                old_history = base_payload.get("interface_history", {})
                delta = {}
                for key, samples in history_to_append.items():
                    known = {old.get("ts") for old in old_history.get(key, [])}
                    delta[key] = [sample for sample in samples if sample.get("ts") not in known]
                history_to_append = delta
            self._replace_full_payload(conn, {**merged, "interface_history": history_to_append}, now)
        return merged

    def _replace_full_payload(self, conn: Any, payload: dict[str, Any], now: datetime) -> None:
        storage_payload = self._sanitized_payload(payload)
        self._sync_rows(conn, app_state, [{"key": "snapshot", "payload": storage_payload, "updated_at": now}])

        device_rows = []
        interface_rows = []
        layout_rows = []
        for device in payload.get("devices", []):
            if not isinstance(device, dict) or not device.get("id"):
                continue
            device_rows.append(
                {
                    "id": str(device["id"]),
                    "name": str(device.get("name") or device["id"]),
                    "ip": str(device.get("ip") or "unknown"),
                    "vendor": str(device.get("vendor") or "unknown"),
                    "model": str(device.get("model") or ""),
                    "status": str(device.get("status") or "unknown"),
                    "device_type": str(device.get("device_type") or "switch"),
                    "fingerprint": str(device.get("fingerprint") or ""),
                    "alerting_enabled": bool(device.get("alerting_enabled", True)),
                    "payload": device,
                    "updated_at": now,
                }
            )
            layout = device.get("layout")
            if isinstance(layout, dict) and "x" in layout and "y" in layout:
                layout_rows.append(
                    {
                        "device_id": str(device["id"]),
                        "x": float(layout.get("x") or 0),
                        "y": float(layout.get("y") or 0),
                        "locked": bool(layout.get("locked", False)),
                        "source": str(layout.get("source") or "auto"),
                        "payload": layout,
                        "updated_at": now,
                    }
                )
            for interface in device.get("interfaces", []):
                if not isinstance(interface, dict) or not interface.get("id"):
                    continue
                interface_rows.append(
                    {
                        "id": str(interface["id"]),
                        "device_id": str(device["id"]),
                        "name": str(interface.get("name") or interface["id"]),
                        "if_index": str(interface.get("if_index") or ""),
                        "if_alias": str(interface.get("if_alias") or ""),
                        "admin_status": str(interface.get("admin_status") or "unknown"),
                        "oper_status": str(interface.get("oper_status") or "unknown"),
                        "in_bps": _nullable_float(interface.get("in_bps")),
                        "out_bps": _nullable_float(interface.get("out_bps")),
                        "payload": interface,
                        "updated_at": now,
                    }
                )

        self._sync_rows(conn, devices, device_rows)
        self._sync_rows(conn, interfaces, interface_rows)
        self._sync_rows(conn, topology_layouts, layout_rows)

        link_rows = []
        for link in payload.get("links", []):
            if not isinstance(link, dict) or not link.get("id"):
                continue
            link_rows.append(
                {
                    "id": str(link["id"]),
                    "from_device_id": str(link.get("from") or ""),
                    "to_device_id": str(link.get("to") or ""),
                    "from_interface_id": _nullable_string(link.get("from_interface")),
                    "to_interface_id": _nullable_string(link.get("to_interface")),
                    "status": str(link.get("status") or "unknown"),
                    "evidence": str(link.get("evidence") or ""),
                    "confidence": _nullable_int(link.get("confidence")),
                    "directness": _nullable_string(link.get("directness")),
                    "payload": link,
                    "updated_at": now,
                }
            )
        changed_links = self._sync_rows(conn, links, link_rows)

        evidence_rows = []
        for link in payload.get("links", []):
            if not isinstance(link, dict) or not link.get("id"):
                continue
            if str(link["id"]) not in changed_links:
                continue
            for evidence in link.get("evidence_sources", []) or []:
                if not isinstance(evidence, dict):
                    continue
                evidence_rows.append(
                    {
                        "link_id": str(link["id"]),
                        "source": str(evidence.get("source") or "unknown"),
                        "direction": str(evidence.get("direction") or ""),
                        "weight": int(evidence.get("weight") or 0),
                        "detail": str(evidence.get("detail") or ""),
                        "observed_at": str(evidence.get("observed_at") or link.get("last_seen") or ""),
                        "payload": evidence,
                    }
                )
        if changed_links:
            conn.execute(delete(topology_evidence).where(topology_evidence.c.link_id.in_(changed_links)))
        if evidence_rows:
            conn.execute(topology_evidence.insert(), evidence_rows)

        seed_rows = []
        for seed in payload.get("seeds", []):
            if not isinstance(seed, dict) or not seed.get("key"):
                continue
            seed_rows.append(
                {
                    "key": str(seed["key"]),
                    "host": str(seed.get("host") or ""),
                    "port": int(seed.get("port") or 161),
                    "version": str(seed.get("version") or "2c"),
                    "sys_name": str(seed.get("sys_name") or ""),
                    "sys_object_id": str(seed.get("sys_object_id") or ""),
                    "status": str(seed.get("status") or "unknown"),
                    "last_error": str(seed.get("last_error") or ""),
                    "payload": seed,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, seeds, seed_rows)

        smc_source_rows = []
        for source in payload.get("smc_sources", []):
            if not isinstance(source, dict) or not source.get("key"):
                continue
            smc_source_rows.append(
                {
                    "key": str(source["key"]),
                    "host": str(source.get("host") or ""),
                    "port": int(source.get("port") or 80),
                    "scheme": str(source.get("scheme") or "http"),
                    "hostname": str(source.get("hostname") or ""),
                    "serial": str(source.get("serial") or ""),
                    "status": str(source.get("status") or "unknown"),
                    "last_error": str(source.get("last_error") or ""),
                    "payload": source,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, smc_sources, smc_source_rows)

        credential_rows = []
        existing_credentials = {row["key"]: row for row in conn.execute(select(seed_credentials)).mappings()}
        for credential in payload.get("seed_credentials", []):
            if not isinstance(credential, dict) or not credential.get("key"):
                continue
            previous = existing_credentials.get(str(credential["key"]))
            encrypted_payload = previous["payload"] if previous and self.credential_cipher.decrypt_record(previous["payload"]) == credential else self.credential_cipher.encrypt_record(credential)
            credential_rows.append(
                {
                    "key": str(credential["key"]),
                    "host": str(credential.get("host") or ""),
                    "port": int(credential.get("port") or 161),
                    "version": str(credential.get("version") or "2c"),
                    "encrypted": True,
                    "key_id": self.credential_cipher.info.key_id,
                    "payload": encrypted_payload,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, seed_credentials, credential_rows)

        alert_rows = []
        for alert in payload.get("alerts", []):
            if not isinstance(alert, dict) or not alert.get("id"):
                continue
            alert_rows.append(
                {
                    "id": str(alert["id"]),
                    "device_id": _nullable_string(alert.get("device_id")),
                    "interface_id": _nullable_string(alert.get("interface_id")),
                    "state": str(alert.get("state") or "active"),
                    "severity": str(alert.get("severity") or "warning"),
                    "title": str(alert.get("title") or ""),
                    "created_at": str(alert.get("created_at") or ""),
                    "payload": alert,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, alerts, alert_rows)

        event_rows = []
        for index, event in enumerate(payload.get("events", [])):
            if not isinstance(event, dict):
                continue
            ts = str(event.get("ts") or event.get("created_at") or "")
            event_rows.append(
                {
                    "id": str(event.get("id") or f"{index}-{ts}-{event.get('text', '')}")[:260],
                    "ts": ts,
                    "text": str(event.get("text") or event.get("message") or ""),
                    "payload": event,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, events, event_rows)

        mac_label_rows = []
        for mac, label in payload.get("mac_labels", {}).items():
            if not isinstance(label, dict):
                continue
            mac_label_rows.append(
                {
                    "mac": str(mac),
                    "name": str(label.get("name") or ""),
                    "description": str(label.get("description") or ""),
                    "payload": label,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, mac_labels, mac_label_rows)

        device_label_rows = []
        for device_id, label in payload.get("device_labels", {}).items():
            if not isinstance(label, dict):
                continue
            device_label_rows.append(
                {
                    "device_id": str(device_id),
                    "name": str(label.get("name") or ""),
                    "description": str(label.get("description") or ""),
                    "payload": label,
                    "updated_at": now,
                }
            )
        self._sync_rows(conn, device_labels, device_label_rows)

        poll_run_rows = []
        for run in payload.get("poll_runs", []):
            if not isinstance(run, dict) or not run.get("id"):
                continue
            poll_run_rows.append(_poll_run_row(run, now))
        has_poll_runs = conn.execute(select(poll_runs.c.id).limit(1)).first() is not None
        if poll_run_rows and not has_poll_runs:
            conn.execute(poll_runs.insert(), poll_run_rows)

        self._append_latest_history(conn, payload)

    def _sync_rows(self, conn: Any, table: Table, rows: list[dict[str, Any]]) -> set[str]:
        key = next(iter(table.primary_key.columns)).name
        existing = {str(row[key]): dict(row) for row in conn.execute(select(table)).mappings()}
        wanted = {str(row[key]): row for row in rows}
        removed = set(existing) - set(wanted)
        if removed:
            conn.execute(delete(table).where(table.c[key].in_(removed)))
        changed = set(removed)
        for identity, row in wanted.items():
            previous = existing.get(identity)
            if previous is not None and all(previous.get(field) == value for field, value in row.items() if field != "updated_at"):
                continue
            changed.add(identity)
            if previous is None:
                conn.execute(table.insert(), row)
            else:
                conn.execute(update(table).where(table.c[key] == row[key]).values(**row))
        return changed

    def _append_latest_history(self, conn: Any, payload: dict[str, Any]) -> None:
        retention = int(payload.get("settings", {}).get("metrics", {}).get("retention_seconds") or 3600)
        cutoff = time.time() - max(300, min(retention, 31_536_000))
        conn.execute(delete(interface_samples).where(interface_samples.c.ts < cutoff))
        conn.execute(delete(interface_sample_details).where(interface_sample_details.c.ts < cutoff))
        conn.execute(delete(metric_samples).where(metric_samples.c.ts < cutoff))
        timestamps = sorted({_nullable_float(sample.get("ts")) for samples in payload.get("interface_history", {}).values() for sample in samples
                             if isinstance(sample, dict) and _nullable_float(sample.get("ts")) is not None})
        stored, stored_metrics = set(), set()
        for offset in range(0, len(timestamps), 500):
            batch = timestamps[offset:offset + 500]
            stored.update(conn.execute(select(interface_samples.c.device_id, interface_samples.c.interface_id, interface_samples.c.ts)
                                       .where(interface_samples.c.ts.in_(batch))).all())
            stored_metrics.update(conn.execute(select(metric_samples.c.device_id, metric_samples.c.interface_id, metric_samples.c.ts, metric_samples.c.metric_name)
                                               .where(metric_samples.c.ts.in_(batch))).all())
        sample_rows = []
        metric_sample_rows = []
        detail_rows = []
        for key, samples in payload.get("interface_history", {}).items():
            if not isinstance(samples, list) or not samples:
                continue
            device_id, interface_id = _split_history_key(key)
            for sample in samples:
                if not isinstance(sample, dict):
                    continue
                ts = _nullable_float(sample.get("ts"))
                if ts is None or ts < cutoff or ts > time.time() + 60:
                    continue
                identity = (device_id, interface_id, ts)
                if identity not in stored:
                    stored.add(identity)
                    sample_rows.append({"device_id": device_id, "interface_id": interface_id, "ts": ts,
                                        "in_bps": _nullable_float(sample.get("in_bps")), "out_bps": _nullable_float(sample.get("out_bps"))})
                    detail_rows.append({"device_id": device_id, "interface_id": interface_id, "ts": ts,
                                        "payload": {field: value for field, value in sample.items() if field != "metrics"}})
                for metric in sample.get("metrics", []) or []:
                    if not isinstance(metric, dict) or not metric.get("metric"):
                        continue
                    metric_identity = (*identity, str(metric["metric"]))
                    if metric_identity in stored_metrics:
                        continue
                    labels = metric.get("labels") if isinstance(metric.get("labels"), dict) else {}
                    value_float = _nullable_float(metric.get("value_float"))
                    value_text = _nullable_string(metric.get("value_text"))
                    if value_float is None and value_text is None:
                        continue
                    stored_metrics.add(metric_identity)
                    metric_sample_rows.append({
                        "metric_name": str(metric["metric"]), "target_type": str(metric.get("target_type") or "unknown"),
                        "target_id": str(metric.get("target_id") or labels.get("interface_id") or interface_id),
                        "device_id": device_id, "interface_id": interface_id, "ts": ts,
                        "value_float": value_float, "value_text": value_text, "quality": str(metric.get("quality") or "ok"),
                        "labels": labels, "payload": metric,
                    })
        if sample_rows:
            conn.execute(interface_samples.insert(), sample_rows)
        if metric_sample_rows:
            conn.execute(metric_samples.insert(), metric_sample_rows)
        if detail_rows:
            conn.execute(interface_sample_details.insert(), detail_rows)

    def latest_sample_timestamps(self) -> dict[str, float]:
        return {key: value["ts"] for key, value in self.interface_sample_stats().items()}

    def interface_sample_stats(self) -> dict[str, dict[str, Any]]:
        with self.engine.begin() as conn:
            rows = conn.execute(select(interface_samples.c.device_id, interface_samples.c.interface_id, func.max(interface_samples.c.ts), func.count())
                                .group_by(interface_samples.c.device_id, interface_samples.c.interface_id))
            return {f"{device_id}::{interface_id}": {"ts": float(ts), "count": int(count)}
                    for device_id, interface_id, ts, count in rows if ts is not None}

    def _sanitized_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        sanitized = dict(payload)
        sanitized.pop("interface_history", None)
        sanitized.pop("poll_runs", None)
        sanitized["seed_credentials"] = [
            sanitize_seed_credential(credential)
            for credential in payload.get("seed_credentials", [])
            if isinstance(credential, dict) and credential.get("key")
        ]
        return sanitized

    def _load_seed_credentials(self, credential_rows: list[Any]) -> list[dict[str, Any]]:
        credentials: list[dict[str, Any]] = []
        for row in credential_rows:
            payload = row.get("payload") if hasattr(row, "get") else row["payload"]
            if not isinstance(payload, dict):
                continue
            record = self.credential_cipher.decrypt_record(payload)
            record.setdefault("key", row.get("key") if hasattr(row, "get") else row["key"])
            record.setdefault("host", row.get("host") if hasattr(row, "get") else row["host"])
            record.setdefault("port", row.get("port") if hasattr(row, "get") else row["port"])
            record.setdefault("version", row.get("version") if hasattr(row, "get") else row["version"])
            credentials.append(record)
        return credentials


def _nullable_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _nullable_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _nullable_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _poll_run_row(run: dict[str, Any], updated_at: datetime) -> dict[str, Any]:
    return {
        "id": str(run["id"]),
        "source": str(run.get("source") or "poll"),
        "status": str(run.get("status") or "unknown"),
        "started_at": str(run.get("started_at") or ""),
        "finished_at": str(run.get("finished_at") or ""),
        "duration_ms": _nullable_int(run.get("duration_ms")),
        "seed_count": int(run.get("seed_count") or 0),
        "successes": int(run.get("successes") or 0),
        "failures": int(run.get("failures") or 0),
        "payload": run,
        "updated_at": updated_at,
    }


def _split_history_key(key: str) -> tuple[str, str]:
    if "::" not in key:
        return "", key
    device_id, interface_id = key.split("::", 1)
    return device_id, interface_id
