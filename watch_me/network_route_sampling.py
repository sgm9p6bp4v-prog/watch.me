"""Short-lived SNMP samples for a specific speed test, not an inventory poll."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import suppress

from .network_path import build_network_path, get_cached_neighbor_mac
from .network_route_evidence import assess_route_evidence
from .snmp_live import RouteCounterReader


MAX_SWITCHES = 4
MAX_PORTS = 24
SAMPLE_INTERVAL = 1.0


def plan_route_ports(graph: dict, devices: list[dict], links: list[dict], configs: dict):
    nodes = {device["id"]: device for device in devices}
    raw_links = {link["id"]: link for link in links}
    edges = {link["id"]: link for link in graph["links"]}
    groups = defaultdict(dict)
    candidates = []
    for path in graph["candidates"]:
        node_ids = path["node_ids"]
        complete = path["complete"] and all(nodes[node_id].get("device_type") == "switch" for node_id in node_ids[1:-1])
        used_keys, path_links = set(), []
        for position, link_id in enumerate(path["link_ids"]):
            edge, raw = edges[link_id], raw_links[link_id]
            sides = (("from_device_id", "from_interface"), ("to_device_id", "to_interface"))
            required, ports = 0, []
            for device_key, interface_key in sides:
                device = nodes[edge[device_key]]
                if device.get("device_type") != "switch":
                    continue
                required += 1
                seed = device.get("seed_key")
                if seed not in configs:
                    continue
                matches = [port for port in device.get("interfaces", []) if port.get("id") == raw.get(interface_key)]
                if len(matches) != 1 or matches[0].get("internal_management"):
                    continue
                interface = matches[0]
                index = str(interface.get("if_index", ""))
                if not index.isascii() or not index.isdecimal() or len(index) > 10 or not 1 <= int(index) <= 2147483647:
                    continue
                index = int(index)
                if ((seed not in groups and len(groups) >= MAX_SWITCHES)
                    or (index not in groups.get(seed, {}) and sum(map(len, groups.values())) >= MAX_PORTS)):
                    complete = False
                    continue
                key = groups[seed].setdefault(index, interface["id"])
                if key in used_keys:
                    complete = False
                used_keys.add(key)
                ports.append(dict(key=key, send="out" if device["id"] == node_ids[position] else "in"))
            path_links.append(dict(id=link_id, required=max(1, required), ports=ports))
        candidates.append(dict(path, complete=complete, links=path_links))
    return candidates, dict(groups)


def evidence_unavailable(reason: str, graph: dict | None = None) -> dict:
    return dict(status="unavailable", reason=reason, graph=graph, link_ids=[],
                supported_link_ids=[], ports_sampled=0, ports_supported=0)


class RouteEvidenceSampler:
    def __init__(self, graph, candidates, groups, configs):
        self.graph = graph
        self.candidates = candidates
        self.groups = groups
        self.configs = configs
        self.readers = {}
        self.baseline, self.before = {}, {}
        self._during = []
        self._stop = asyncio.Event()
        self._task = None

    async def _sample(self) -> dict:
        async def switch(seed, ports):
            try:
                if seed not in self.readers:
                    self.readers[seed] = RouteCounterReader(self.configs[seed])
                readings = await self.readers[seed].read(tuple(ports))
            except Exception:
                # One unreachable switch must not prevent the speed test.
                return {}
            return {ports[index]: row for index, row in readings.items() if index in ports}

        results = await asyncio.gather(*(switch(seed, ports) for seed, ports in self.groups.items()))
        return {key: row for result in results for key, row in result.items()}

    async def begin(self) -> bool:
        if not self.groups:
            return False
        self.baseline = await self._sample()
        if not self.baseline:
            return False
        await asyncio.sleep(SAMPLE_INTERVAL)
        self.before = await self._sample()
        if not (self.baseline.keys() & self.before.keys()):
            return False
        self._task = asyncio.create_task(self._sample_during(), name="watch.me route counters")
        return True

    async def _sample_during(self) -> None:
        for _ in range(30):
            if self._stop.is_set():
                return
            try:
                await asyncio.wait_for(self._stop.wait(), SAMPLE_INTERVAL)
                return
            except TimeoutError:
                self._during.append(await self._sample())

    async def finish(self, record: dict) -> dict:
        self._stop.set()
        if self._task:
            await self._task
        after = await self._sample()
        await asyncio.sleep(SAMPLE_INTERVAL)
        settled = await self._sample()
        for key in self.before.keys() & after.keys():
            readings = [self.before[key], *(sample[key] for sample in self._during if key in sample), after[key]]
            if any(right[field] < left[field] or right["discontinuity"] != left["discontinuity"]
                   for left, right in zip(readings, readings[1:]) for field in ("in", "out", "uptime")):
                settled.pop(key, None)
        request = record["request"]
        directions = ("send", "receive") if request["direction"] == "both" else (request["direction"],)
        summaries = {name: record["directions"][name]["summary"] for name in directions}
        return assess_route_evidence(
            self.graph, self.candidates, self.baseline, self.before, after, settled,
            {name: summary["received_bytes"] for name, summary in summaries.items()},
            duration=max(summary["seconds"] for summary in summaries.values()),
        )

    async def close(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        for reader in self.readers.values():
            with suppress(Exception):
                reader.close()
        self.readers.clear()


def make_route_sampler(devices: list[dict], links: list[dict], configs: dict,
                       source: dict, target: str, target_mac: str | None) -> RouteEvidenceSampler:
    graph = build_network_path(devices, links, source, target, target_mac=target_mac)
    candidates, groups = plan_route_ports(graph, devices, links, configs)
    # Save the test region, not a copy of the entire monitoring inventory.
    edge_ids = {key for candidate in candidates for key in candidate["link_ids"]}
    node_ids = {key for candidate in candidates for key in candidate["node_ids"]}
    node_ids.update((graph["source_node_id"], graph["target_node_id"]))
    graph["nodes"] = [node for node in graph["nodes"] if node["id"] in node_ids]
    graph["links"] = [edge for edge in graph["links"] if edge["id"] in edge_ids]
    return RouteEvidenceSampler(graph, candidates, groups, configs)
