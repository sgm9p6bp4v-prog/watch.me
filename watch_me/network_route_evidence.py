"""Correlate an explicit transfer with aggregate SNMP counters, not packet traces."""

from __future__ import annotations

from typing import NamedTuple


# Match the topology search budget. Truncation must not establish uniqueness.
_MAX_CANDIDATES = 3
_MAX_LINKS = 63
_MIN_SIGNAL_BYTES = 64 * 1024
_MIN_SIGNAL_RATE = 16 * 1024
_CHANNELS = {"in": 0, "out": 1}


class _Sample(NamedTuple):
    ts: float
    octets: tuple[int, int]
    uptime: int
    discontinuity: int


def _uint(value, bits: int) -> bool:
    return type(value) is int and 0 <= value < 1 << bits


def _sample(raw: dict | None) -> _Sample | None:
    if not isinstance(raw, dict):
        return None
    ts = raw.get("ts")
    if type(ts) not in (int, float) or not 0 <= ts <= 1e12:
        return None
    rx, tx = raw.get("in"), raw.get("out")
    uptime, discontinuity = raw.get("uptime"), raw.get("discontinuity")
    if not (_uint(rx, 64) and _uint(tx, 64) and _uint(uptime, 32)
            and _uint(discontinuity, 32) and discontinuity <= uptime):
        return None
    return _Sample(ts, (rx, tx), uptime, discontinuity)


def _valid_window(samples: tuple[_Sample, ...], duration: float) -> bool:
    baseline, before, after, settled = samples
    pre, transfer, post = before.ts - baseline.ts, after.ts - before.ts, settled.ts - after.ts
    earliest = duration - min(0.25, 0.15 * duration)
    latest = duration + max(0.8, 0.2 * duration)
    if not (0.4 <= pre <= 8 and 0.4 <= post <= 8 and earliest <= transfer <= latest):
        return False
    for first, last in zip(samples, samples[1:]):
        elapsed = last.ts - first.ts
        ticks = last.uptime - first.uptime
        if (ticks <= 0 or abs(ticks / 100 - elapsed) > max(0.35, 0.15 * elapsed)
                or first.discontinuity != last.discontinuity
                or any(b < a for a, b in zip(first.octets, last.octets))):
            return False
    return True


def _excess(samples: tuple[_Sample, ...], channel: int, received: int) -> tuple[float, float] | None:
    baseline, before, after, settled = samples
    transfer = after.ts - before.ts
    pre = (before.octets[channel] - baseline.octets[channel]) / (before.ts - baseline.ts) * transfer
    post = (settled.octets[channel] - after.octets[channel]) / (settled.ts - after.ts) * transfer
    low, high = sorted((pre, post))
    if high > 0.45 * received or high - low > 0.20 * received:
        return None
    observed = after.octets[channel] - before.octets[channel]
    return observed - high, observed - low


def _candidate(raw: dict) -> tuple[list[str], bool, dict[str, tuple[int, list[tuple[str, int]]]]]:
    path = list(dict.fromkeys(raw["link_ids"][:_MAX_LINKS]))
    nodes = raw["node_ids"]
    complete = (
        raw["complete"] is True and 0 < len(path) == len(raw["link_ids"]) <= _MAX_LINKS
        and len(nodes) == len(path) + 1 and len(set(nodes)) == len(nodes)
        and len(raw["links"]) == len(path)
    )
    links = {}
    for link in raw["links"][:_MAX_LINKS]:
        link_id, required, raw_ports = link["id"], link["required"], link["ports"]
        if link_id not in path:
            continue
        if link_id in links:
            links[link_id] = (0, [])
            continue
        if type(required) is not int or required not in (1, 2) or len(raw_ports) > required:
            links[link_id] = (0, [])
            continue
        ports = [(port["key"], _CHANNELS[port["send"]]) for port in raw_ports
                 if port["key"] and port["send"] in _CHANNELS]
        if (len({key for key, _ in ports}) != len(ports)
                or (len(ports) == 2 and ports[0][1] == ports[1][1])):
            links[link_id] = (0, [])
        else:
            links[link_id] = (required, ports)
    keys = [key for _, ports in links.values() for key, _ in ports]
    complete = complete and len(set(keys)) == len(keys)
    return path, complete, links


def assess_route_evidence(
    graph: dict, candidates: list[dict], baseline: dict, before: dict, after: dict,
    settled: dict, direction_bytes: dict, *, duration: float,
) -> dict:
    """Assess candidate paths against receiver bytes in a shared monotonic clock.

    Supply a key for each requested direction, with None for a missing receiver
    result; omit unrequested directions. All four samples are needed for usable
    evidence. Ports sampled counts distinct candidate ports with at least one
    valid reading; ports supported counts distinct ports on plausible routes
    with a matching signal in every requested direction. The returned graph is
    the caller's sanitized snapshot, unchanged.
    """
    limited = bool(graph.get("search_limited")) or len(candidates) > _MAX_CANDIDATES
    paths = [_candidate(candidate) for candidate in candidates[:_MAX_CANDIDATES]]
    limited |= any(not path for path, _, _ in paths)
    paths = [(path, complete, links) for path, complete, links in paths if path]
    keys = {key for _, _, links in paths for _, ports in links.values() for key, _ in ports}
    valid_duration = type(duration) in (int, float) and 0.75 <= duration <= 60
    windows, sampled = {}, 0
    for key in keys:
        samples = tuple(_sample(batch.get(key)) for batch in (baseline, before, after, settled))
        sampled += int(any(sample is not None for sample in samples))
        if valid_duration and all(sample is not None for sample in samples) and _valid_window(samples, duration):
            windows[key] = samples
    # Individually plausible windows must also belong to the same sample batches.
    skewed = bool(windows) and any(
        max(samples[index].ts for samples in windows.values())
        - min(samples[index].ts for samples in windows.values()) > max(0.5, min(1.25, 0.15 * duration))
        for index in (1, 2)
    )
    if skewed:
        windows.clear()

    directions = {name: direction_bytes[name] for name in ("send", "receive") if name in direction_bytes}
    usable = {name: received for name, received in directions.items()
              if valid_duration and _uint(received, 64)
              and received >= max(_MIN_SIGNAL_BYTES, duration * _MIN_SIGNAL_RATE)}

    result = dict(status="unavailable", graph=graph, link_ids=[], supported_link_ids=[],
                  ports_sampled=sampled, ports_supported=0, reason="")
    if not paths:
        return {**result, "reason": "No topology path is available for SNMP correlation."}
    if not sampled:
        return {**result, "reason": "No usable SNMP readings were collected for candidate ports."}

    plausible = []
    for path, complete, links in paths:
        supported_links, supported_ports, contradicted = set(), set(), set()
        for link_id in path:
            required, ports = links.get(link_id, (0, []))
            link_matches = set()
            port_matches = {key: set() for key, _ in ports}
            for direction, received in usable.items():
                matching, quiet = [], 0
                for key, send_channel in ports:
                    channel = send_channel if direction == "send" else 1 - send_channel
                    excess = _excess(windows[key], channel, received) if key in windows else None
                    if excess is None:
                        continue
                    low, high = excess
                    # SNMP includes frame overhead; require agreement under both background estimates.
                    if 0.80 * received <= low <= high <= 1.40 * received:
                        matching.append((low + high) / 2)
                        port_matches[key].add(direction)
                    elif high <= 0.20 * received:
                        quiet += 1
                if required and len(matching) == required and max(matching) - min(matching) <= 0.25 * received:
                    link_matches.add(direction)
                elif required and quiet == required:
                    contradicted.add(direction)
            supported_ports.update(key for key, matches in port_matches.items()
                                   if directions and matches == directions.keys())
            if directions and link_matches == directions.keys():
                supported_links.add(link_id)
        # With two directions, a route can remain plausible for either one.
        if not directions or contradicted != directions.keys():
            plausible.append((path, complete, supported_links, supported_ports))

    link_ids = list(dict.fromkeys(link for path, _, _, _ in plausible for link in path))
    supported_links = {link for _, _, links, _ in plausible for link in links}
    result.update(link_ids=link_ids, supported_link_ids=[link for link in link_ids if link in supported_links],
                  ports_supported=len({key for _, _, _, ports in plausible for key in ports}))
    if not plausible:
        status, reason = "ambiguous", "Credible quiet-port readings contradict every measured candidate."
    elif len(plausible) > 1:
        status, reason = "ambiguous", "SNMP evidence does not distinguish between the remaining candidate paths."
    else:
        path, complete, supported_links, _ = plausible[0]
        if complete and not limited and len(supported_links) == len(path):
            status, reason = "coherent", "One end-to-end path matches the transfer in aggregate SNMP counters; this is not a packet trace."
        elif limited:
            status, reason = "partial", "The candidate search was bounded or incomplete; additional paths may exist."
        elif not complete:
            status, reason = "partial", "The topology candidate is incomplete."
        elif not usable or len(usable) != len(directions):
            status, reason = "partial", "At least one requested direction lacks a usable transfer measurement."
        elif skewed or not windows:
            status, reason = "partial", "The available port readings do not form aligned and valid sampling windows."
        else:
            status, reason = "partial", "SNMP readings do not support every required port along the candidate path."
    return {**result, "status": status, "reason": reason}
