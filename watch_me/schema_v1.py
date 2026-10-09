"""Frozen bootstrap schema. Do not import runtime metadata in historical migrations."""
from sqlalchemy import JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text
from sqlalchemy.sql import func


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
