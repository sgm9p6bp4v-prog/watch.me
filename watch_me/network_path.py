"""Read-only route-source discovery and candidate paths through observed topology."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict, deque
from ipaddress import IPv4Address, IPv4Network
import math
import os
import re
import socket
from typing import Any


_IFCONFIG = "/sbin/ifconfig"
_ARP = "/usr/sbin/arp"
_SOURCE_TIMEOUT = 2.0
_MAX_IFCONFIG_BYTES = 256 * 1024
_MAX_CANDIDATE_PATHS = 3
_MAX_SEARCH_STATES = 4096
_MAX_PATH_NODES = 64
_ACTIVE_LINK_STATUSES = {"confirmed", "observed", "up", "active"}
_INACTIVE_STATUSES = {"down", "pending", "stale", "offline", "failed", "disabled"}
_INACTIVE_PORT_STATUSES = _INACTIVE_STATUSES | {"testing", "dormant", "lowerlayerdown", "notpresent"}
_ENDPOINT_TYPES = {"endpoint", "media-server", "server", "host", "client", "workstation"}
_CONTROL_ROLES = {"management", "mgmt", "control", "control-plane", "control_plane"}
_TRACE_WARNING = (
    "This is an inferred topology candidate, not a packet trace. "
    "iperf does not trace L2 hops or prove the forwarding path."
)


def _text(value: Any, default: str = "") -> str:
    return value.strip() if isinstance(value, str) and value.strip() else default


def _ipv4(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(IPv4Address(value))
    except ValueError:
        return None


def _mac(value: Any) -> str | None:
    value = _text(value).lower()
    if not re.fullmatch(r"[0-9a-f]{12}|(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}", value):
        return None
    digits = re.sub(r"[:.\-]", "", value)
    if digits in {"0" * 12, "f" * 12}:
        return None
    return ":".join(digits[index:index + 2] for index in range(0, 12, 2))


def _route_source_ip(target_ip: str) -> str:
    # UDP connect selects a local route without sending any application payload.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_socket:
        route_socket.settimeout(_SOURCE_TIMEOUT)
        route_socket.connect((target_ip, 9))
        local_ip = _ipv4(route_socket.getsockname()[0])
    if local_ip is None or IPv4Address(local_ip).is_unspecified or IPv4Address(local_ip).is_multicast:
        raise ValueError("Routing did not select a usable local IPv4 address")
    return local_ip


async def _system_output(executable: str, *args: str, limit: int, timeout: float) -> str:
    if not os.path.isfile(executable) or not os.access(executable, os.X_OK):
        raise OSError("Local interface inspection command is unavailable")
    process = None

    async def read_bounded() -> bytes:
        nonlocal process
        process = await asyncio.create_subprocess_exec(
            executable, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        chunks = bytearray()
        while True:
            chunk = await process.stdout.read(min(8192, limit + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
            if len(chunks) > limit:
                raise ValueError("Interface output exceeded the local inspection limit")
        if await process.wait() != 0:
            raise OSError("Interface command could not inspect local interfaces")
        return bytes(chunks)

    try:
        output = await asyncio.wait_for(read_bounded(), timeout=timeout)
    except BaseException:
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
        raise
    return output.decode("utf-8", errors="replace")


async def _ifconfig_output() -> str:
    return await _system_output(_IFCONFIG, limit=_MAX_IFCONFIG_BYTES, timeout=_SOURCE_TIMEOUT)


async def get_cached_neighbor_mac(target: str, interface: str | None) -> str | None:
    # Read an exact, interface-scoped cache entry. Never probe the LAN to populate it.
    if _ipv4(target) != target or not interface or not re.fullmatch(r"en[0-9]{1,3}", interface):
        return None
    try:
        output = await _system_output(_ARP, "-n", target, limit=2048, timeout=0.6)
    except (OSError, ValueError, TimeoutError):
        return None
    matches = set()
    for line in output.splitlines():
        entry = re.search(r"\(([^)]+)\) at ([0-9a-fA-F:]+) on (\S+)", line)
        if not entry or (entry[1], entry[3]) != (target, interface) or "published" in line or "proxy" in line:
            continue
        mac = _mac(":".join(part.zfill(2) for part in entry[2].split(":")))
        if mac and not int(mac[:2], 16) & 1:
            matches.add(mac)
    return next(iter(matches)) if len(matches) == 1 else None


def _interface_for_ip(output: str, ip: str) -> tuple[str | None, str | None, str | None]:
    interfaces: dict[str, dict[str, Any]] = {}
    current = None
    for line in output.splitlines():
        header = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.:-]{0,63}):\s", line)
        if header:
            current = interfaces.setdefault(header.group(1), {"ips": set(), "macs": set()})
        elif line and not line[0].isspace():
            current = None
        if current is None:
            continue
        fields = line.split()
        if len(fields) > 1 and fields[0] == "inet" and (address := _ipv4(fields[1])):
            current["ips"].add(address)
        if len(fields) > 1 and fields[0] == "ether" and (address := _mac(fields[1])):
            current["macs"].add(address)
    matches = [(name, values) for name, values in interfaces.items() if ip in values["ips"]]
    if len(matches) != 1:
        return None, None, "Local source interface is unknown or ambiguous in ifconfig"
    name, values = matches[0]
    if len(values["macs"]) != 1:
        return name, None, "Local source MAC is unknown or ambiguous in ifconfig"
    return name, next(iter(values["macs"])), None


def _local_addresses(output: str) -> tuple[list[str], list[str]]:
    addresses, broadcasts = set(), set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] != "inet" or not (ip := _ipv4(fields[1])):
            continue
        addresses.add(ip)
        if "netmask" in fields:
            index = fields.index("netmask") + 1
            if index >= len(fields):
                raise ValueError("Local subnet mask is unavailable")
            mask = fields[index]
            try:
                if mask.startswith("0x"):
                    mask = str(IPv4Address(int(mask, 16)))
                network = IPv4Network(f"{ip}/{mask}", strict=False)
            except ValueError as exc:
                raise ValueError("Local subnet mask is invalid") from exc
            if network.prefixlen < 31:
                broadcasts.add(str(network.broadcast_address))
        if "broadcast" in fields:
            index = fields.index("broadcast") + 1
            broadcast = _ipv4(fields[index]) if index < len(fields) else None
            if broadcast is None:
                raise ValueError("Local broadcast address is invalid")
            broadcasts.add(broadcast)
    return sorted(addresses), sorted(broadcasts)


async def get_local_source(target_ip: str) -> dict[str, Any]:
    """Select the actual route source; unknown fields are null, never guesses."""
    source = {"name": "Mac watch.me", "ip": None, "interface": None, "mac": None}
    target = _ipv4(target_ip)
    if target is None:
        return {**source, "error": "Target must be a numeric IPv4 address"}
    try:
        source["ip"] = await asyncio.to_thread(_route_source_ip, target)
    except (OSError, ValueError) as exc:
        return {**source, "error": f"Local route source is unknown: {exc}"}
    try:
        output = await _ifconfig_output()
    except TimeoutError:
        return {**source, "error": "Local interface inspection timed out after 2 seconds"}
    except (OSError, ValueError) as exc:
        return {**source, "error": str(exc)}
    try:
        source["local_ips"], source["broadcasts"] = _local_addresses(output)
    except ValueError as exc:
        return {**source, "error": str(exc)}
    source["interface"], source["mac"], error = _interface_for_ip(output, source["ip"])
    if error:
        source["error"] = error
    return source


def _interfaces(device: dict[str, Any]) -> list[dict[str, Any]]:
    raw = device.get("interfaces")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _device_ips(device: dict[str, Any]) -> set[str]:
    values = [device.get("ip"), device.get("observed_ip")]
    values.extend(interface.get("ip") for interface in _interfaces(device))
    return {ip for value in values if (ip := _ipv4(value))}


def _device_macs(device: dict[str, Any]) -> list[str]:
    values = [device.get("asset_mac"), device.get("mac")]
    observed = device.get("observed_macs")
    if isinstance(observed, list):
        values.extend(observed)
    for interface in _interfaces(device):
        values.extend(interface.get(key) for key in ("if_phys_address", "mac", "mac_address"))
    return list(dict.fromkeys(mac for value in values if (mac := _mac(value))))


def _number(value: Any) -> int | float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):
                return value
        except OverflowError:
            pass
    return None


def _node(device: dict[str, Any], index: int) -> dict[str, Any]:
    layout = device.get("layout") if isinstance(device.get("layout"), dict) else {}
    x, y = _number(layout.get("x")), _number(layout.get("y"))
    macs = _device_macs(device)
    primary_mac = _mac(device.get("asset_mac")) or _mac(device.get("mac"))
    return {
        "id": device["id"], "name": _text(device.get("name"), device["id"]),
        "ip": _ipv4(device.get("ip")), "device_type": _text(device.get("device_type"), "unknown"),
        "status": _text(device.get("status"), "unknown"),
        "x": x if x is not None else 120 + (index % 6) * 240,
        "y": y if y is not None else 100 + (index // 6) * 150,
        "mac": primary_mac or (macs[0] if len(macs) == 1 else None),
    }


def _evidence_sources(link: dict[str, Any]) -> list[dict[str, Any]]:
    raw = link.get("evidence_sources")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _source_summary(link: dict[str, Any]) -> str:
    sources = _evidence_sources(link)
    if not sources:
        return _text(link.get("source"), "unknown")
    return "; ".join(sorted({
        _text(item.get("source"), "unknown") + (f" ({direction})" if (direction := _text(item.get("direction"))) else "")
        for item in sources
    }))


def _edge(link: dict[str, Any]) -> dict[str, Any]:
    confidence = _number(link.get("confidence"))
    return {
        "id": link["id"],
        "from_device_id": _text(link.get("from_device_id")) or _text(link.get("from")),
        "to_device_id": _text(link.get("to_device_id")) or _text(link.get("to")),
        "status": _text(link.get("status"), "unknown"),
        "confidence": confidence if confidence is not None and 0 <= confidence <= 100 else None,
        "directness": _text(link.get("directness"), "unknown"),
        "stale": bool(link.get("stale")), "evidence": _text(link.get("evidence")),
        "source": _source_summary(link),
    }


def _management_link(link: dict[str, Any]) -> bool:
    if any(_text(link.get(key)).lower() in _CONTROL_ROLES for key in ("link_type", "directness", "direction", "source")):
        return True
    for item in _evidence_sources(link):
        if any(_text(item.get(key)).lower() in _CONTROL_ROLES for key in ("source", "direction")):
            return True
    return bool(re.search(r"\b(?:management|mgmt|control[- ]plane)\b", _text(link.get("evidence")), re.I))


def _evidence_kinds(link: dict[str, Any]) -> set[str]:
    sources = _evidence_sources(link)
    if sources:
        return {_text(item.get("source")).lower() for item in sources}
    text = (_text(link.get("evidence")) + " " + _text(link.get("source"))).lower()
    kinds = set()
    if "lldp" in text:
        kinds.add("lldp")
    if any(token in text for token in ("mac table", "fdb", "q-bridge", "bridge-mib", "shared mac segment")):
        kinds.add("fdb")
    return kinds


def _usable_link(link: dict[str, Any], edge: dict[str, Any], devices: dict[str, dict[str, Any]]) -> bool:
    if edge["status"].lower() not in _ACTIVE_LINK_STATUSES or edge["stale"] or link.get("needs_confirmation"):
        return False
    if _management_link(link) or (link.get("missing_polls") and str(link["missing_polls"]) != "0"):
        return False
    if link.get("confidence") is not None and (edge["confidence"] is None or edge["confidence"] <= 0):
        return False
    for key, interface_key in (("from_device_id", "from_interface"), ("to_device_id", "to_interface")):
        device = devices.get(edge[key])
        if device is None or _text(device.get("status")).lower() in _INACTIVE_STATUSES or device.get("stale"):
            return False
        for interface in _interfaces(device):
            if not link.get(interface_key) or interface.get("id") != link[interface_key]:
                continue
            if interface.get("internal_management") or any(
                _text(interface.get(status_key)).lower() in _INACTIVE_PORT_STATUSES
                for status_key in ("admin_status", "oper_status")
            ):
                return False
    return bool(_evidence_kinds(link) & {"lldp", "fdb", "fdb-segment"})


def _candidate_paths(adjacency: dict[str, list[tuple[str, str]]], nodes: dict[str, dict[str, Any]], source: str, target: str):
    queue = deque([([source], [])])
    paths = []
    states = 1
    limited = False
    while queue:
        path_nodes, path_links = queue.popleft()
        current = path_nodes[-1]
        if current == target:
            paths.append((path_nodes, path_links))
            if len(paths) == _MAX_CANDIDATE_PATHS:
                return paths, limited or bool(queue)
            continue
        if current != source and nodes[current]["device_type"].lower() in _ENDPOINT_TYPES:
            continue
        for neighbor, link_id in adjacency.get(current, []):
            if neighbor in path_nodes:
                continue
            if neighbor != target and nodes[neighbor]["device_type"].lower() in _ENDPOINT_TYPES:
                continue
            if len(path_nodes) >= _MAX_PATH_NODES:
                limited = True
                continue
            if states >= _MAX_SEARCH_STATES:
                limited = True
                continue
            queue.append((path_nodes + [neighbor], path_links + [link_id]))
            states += 1
    return paths, limited


def build_network_path(devices: list[dict[str, Any]], links: list[dict[str, Any]], source: dict[str, Any], target_ip: str, *, target_mac: str | None = None) -> dict[str, Any]:
    """Copy topology, then infer up to three candidates without mutating inputs.

    ``source`` on output links summarizes observation sources and directions.
    ``alternatives`` counts additional candidates, not the selected path (0..2).
    """
    warnings = [_TRACE_WARNING]
    valid_devices = [item for item in devices if isinstance(item, dict) and _text(item.get("id"))]
    device_counts = Counter(item["id"] for item in valid_devices)
    by_id = {item["id"]: item for item in valid_devices if device_counts[item["id"]] == 1}
    nodes = [_node(by_id[key], index) for index, key in enumerate(sorted(by_id))]
    node_index = {node["id"]: node for node in nodes}
    valid_links = [item for item in links if isinstance(item, dict) and _text(item.get("id"))]
    link_counts = Counter(item["id"] for item in valid_links)
    raw_links = {item["id"]: item for item in valid_links if link_counts[item["id"]] == 1}
    edges = [_edge(raw_links[key]) for key in sorted(raw_links)]
    if len(by_id) != len(devices) or len(edges) != len(links):
        warnings.append("Malformed or duplicate topology IDs were omitted; inventory was not modified.")
    if source.get("error"):
        warnings.append("Local source inspection: " + _text(source.get("error"), "unknown"))
    source_ip, source_mac, target = _ipv4(source.get("ip")), _mac(source.get("mac")), _ipv4(target_ip)
    source_matches = sorted(key for key, item in by_id.items() if
                            (source_ip and source_ip in _device_ips(item)) or (source_mac and source_mac in _device_macs(item)))
    target_matches = sorted(key for key, item in by_id.items() if target and target in _device_ips(item))
    if not target_matches and target and (neighbor := _mac(target_mac)):
        target_matches = sorted(
            key for key, item in by_id.items()
            if _text(item.get("device_type")).lower() in _ENDPOINT_TYPES
            and not _device_ips(item) and neighbor in _device_macs(item)
        )
        if target_matches:
            warnings.append("Destination matched by the local IPv4 neighbor cache and inventory MAC, not by name.")
    result = {
        "nodes": nodes, "links": edges,
        "source_node_id": source_matches[0] if len(source_matches) == 1 else None,
        "target_node_id": target_matches[0] if len(target_matches) == 1 else None,
        "path_node_ids": [], "path_link_ids": [], "status": "unknown", "reason": "",
        "warnings": warnings, "alternatives": 0, "candidates": [], "search_limited": False,
    }
    if len(source_matches) > 1 or len(target_matches) > 1:
        result.update(status="ambiguous", reason="Source IP/MAC or target IP matches multiple topology nodes; no attachment was guessed.")
        warnings.append("Duplicate or conflicting IP/MAC identities prevent a unique endpoint assignment.")
        return result
    missing = []
    if not source_matches:
        missing.append("Source IP/MAC has no exact topology match")
    if not target_matches:
        missing.append("Target IP has no exact topology match" if target else "Target must be a numeric IPv4 address")
    if missing:
        result["reason"] = "; ".join(missing) + "; no attachment was guessed."
        # A verified attachment can still be measured when the opposite endpoint
        # is absent. It must never be promoted to an end-to-end path.
        known = result["target_node_id"] or result["source_node_id"]
        adjacent = [
            edge for edge in edges if known and known in (edge["from_device_id"], edge["to_device_id"])
            and _usable_link(raw_links[edge["id"]], edge, by_id)
            and any(by_id[edge[key]].get("device_type") == "switch" for key in ("from_device_id", "to_device_id"))
        ]
        for edge in adjacent[:_MAX_CANDIDATE_PATHS]:
            peer = edge["to_device_id"] if edge["from_device_id"] == known else edge["from_device_id"]
            if peer != known:
                node_ids = [peer, known] if result["target_node_id"] else [known, peer]
                result["candidates"].append(dict(node_ids=node_ids, link_ids=[edge["id"]], complete=False))
        result["search_limited"] = len(adjacent) > _MAX_CANDIDATE_PATHS
        return result
    source_id, target_id = source_matches[0], target_matches[0]
    if source_id == target_id:
        result["reason"] = "Source and target identify the same inventory node; no inter-device path can be inferred."
        return result
    adjacency = defaultdict(list)
    for edge in edges:
        if _usable_link(raw_links[edge["id"]], edge, by_id):
            a, b = edge["from_device_id"], edge["to_device_id"]
            if a != b:
                adjacency[a].append((b, edge["id"]))
                adjacency[b].append((a, edge["id"]))
    for neighbors in adjacency.values():
        neighbors.sort()
    paths, limited = _candidate_paths(adjacency, node_index, source_id, target_id)
    result["search_limited"] = limited
    result["candidates"] = [dict(node_ids=nodes, link_ids=links, complete=True) for nodes, links in paths]
    if limited:
        warnings.append(
            "Bounded candidate search stopped early; additional paths may exist "
            f"(maximum {_MAX_CANDIDATE_PATHS} candidates, {_MAX_SEARCH_STATES} states, {_MAX_PATH_NODES} nodes per path)."
        )
    if not paths:
        result["reason"] = "No candidate found before the search limit." if limited else "No active, non-stale forwarding-evidence path connects the matched endpoints."
        return result
    result["path_node_ids"], result["path_link_ids"] = paths[0]
    result["alternatives"] = len(paths) - 1
    result["status"] = "ambiguous" if len(paths) > 1 or limited else "inferred"
    result["reason"] = "Multiple plausible topology paths; one deterministic candidate is shown." if len(paths) > 1 else "One topology candidate found; packet forwarding is not verified."
    if limited and len(paths) == 1:
        result["reason"] = "One candidate found before the search limit; uniqueness is unknown."
    warnings.append("VLAN, STP forwarding state, LAG selection and routed next hops are unknown; the candidate may not carry the test traffic.")
    candidate_links = {link_id for _, link_ids in paths for link_id in link_ids}
    if any("lldp" not in _evidence_kinds(raw_links[link_id]) for link_id in candidate_links):
        warnings.append("Candidate uses weak FDB/shared-segment evidence without LLDP; this is uncertain and does not prove direct adjacency.")
    if any(edge["id"] in candidate_links and (edge["confidence"] is None or edge["confidence"] < 75) for edge in edges):
        warnings.append("Candidate includes low or unknown-confidence topology evidence.")
    if any(node_index[node_id]["device_type"].lower() == "segment" for path_ids, _ in paths for node_id in path_ids):
        warnings.append("A shared segment is an observed L2 junction, not a verified switch or a known set of internal hops.")
    if any(node_index[node_id]["device_type"] == "unknown" for node_id in paths[0][0][1:-1]):
        warnings.append("An intermediate node has unknown device type; its forwarding capability is unverified.")
    return result
