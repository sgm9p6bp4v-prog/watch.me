import asyncio
from copy import deepcopy

from watch_me import network_path as path
from watch_me import network_route_sampling as sampling
from watch_me import snmp_live


def topology():
    devices = [
        dict(id="mac", name="Mac", ip="192.168.0.242", device_type="endpoint", status="observed"),
        dict(id="qlab", name="QLab B Daten", ip="unknown", mac="64:4b:f0:39:42:13", device_type="endpoint", status="observed"),
        dict(id="a", name="Switch A", device_type="switch", status="up", seed_key="seed-a",
             interfaces=[dict(id="a-1", if_index="1"), dict(id="a-2", if_index="2")]),
        dict(id="b", name="Rack201", device_type="switch", status="up", seed_key="seed-b",
             interfaces=[dict(id="b-1", if_index="1"), dict(id="b-2", if_index="172")]),
    ]
    links = [
        dict(id="access-mac", from_device_id="a", to_device_id="mac", from_interface="a-1", status="observed", evidence="MAC table"),
        dict(id="trunk", from_device_id="b", to_device_id="a", from_interface="b-1", to_interface="a-2", status="confirmed", evidence="LLDP"),
        dict(id="access-qlab", from_device_id="b", to_device_id="qlab", from_interface="b-2", status="observed", evidence="MAC table"),
    ]
    return devices, links


def make(devices=None, links=None, configs=None, source="192.168.0.242"):
    fixture_devices, fixture_links = topology()
    return sampling.make_route_sampler(
        fixture_devices if devices is None else devices, fixture_links if links is None else links,
        {"seed-a": object(), "seed-b": object()} if configs is None else configs,
        {"ip": source}, "192.168.0.8", "64:4b:f0:39:42:13",
    )


def test_exact_switch_interfaces_and_direction_are_selected():
    sampler = make()
    candidate, = sampler.candidates
    assert candidate["complete"]
    assert candidate["node_ids"] == ["mac", "a", "b", "qlab"]
    assert sampler.groups == {"seed-a": {1: "a-1", 2: "a-2"}, "seed-b": {1: "b-1", 172: "b-2"}}
    assert candidate["links"] == [
        dict(id="access-mac", required=1, ports=[dict(key="a-1", send="in")]),
        dict(id="trunk", required=2, ports=[dict(key="b-1", send="in"), dict(key="a-2", send="out")]),
        dict(id="access-qlab", required=1, ports=[dict(key="b-2", send="out")]),
    ]


def test_unknown_source_can_only_sample_verified_destination_attachment():
    sampler = make(source="192.168.0.250")
    candidate, = sampler.candidates
    assert not candidate["complete"]
    assert candidate["node_ids"] == ["b", "qlab"]
    assert sampler.graph["source_node_id"] is None
    assert sampler.groups == {"seed-b": {172: "b-2"}}


def test_no_guess_for_ambiguous_mac_or_conflicting_destination_ip():
    devices, links = topology()
    devices.append(dict(devices[1], id="qlab-duplicate"))
    sampler = make(devices, links)
    assert sampler.graph["status"] == "ambiguous"
    assert not sampler.groups
    devices.pop()
    devices[1]["ip"] = "192.168.0.9"
    assert make(devices, links).graph["target_node_id"] is None


def test_missing_switch_credentials_does_not_lower_required_trunk_sides():
    sampler = make(configs={"seed-b": object()})
    trunk = sampler.candidates[0]["links"][1]
    assert trunk["required"] == 2
    assert trunk["ports"] == [dict(key="b-1", send="in")]
    assert set(sampler.groups) == {"seed-b"}


def test_route_port_budget_is_fail_closed(monkeypatch):
    monkeypatch.setattr(sampling, "MAX_PORTS", 2)
    sampler = make()
    assert sum(map(len, sampler.groups.values())) == 2
    assert not sampler.candidates[0]["complete"]


def test_neighbor_cache_accepts_only_exact_address_and_interface(monkeypatch):
    async def output(*args, **kwargs):
        assert args[1:] == ("-n", "192.168.0.8")
        return ("? (192.168.0.8) at 64:4b:f0:39:42:13 on en5 ifscope [ethernet]\n"
                "? (192.168.0.8) at 12:34:56:78:90:ab on en2 ifscope [ethernet]\n")
    monkeypatch.setattr(path, "_system_output", output)
    assert asyncio.run(path.get_cached_neighbor_mac("192.168.0.8", "en5")) == "64:4b:f0:39:42:13"
    assert asyncio.run(path.get_cached_neighbor_mac("192.168.0.8", "en9")) is None


def test_reader_requests_exact_scalar_oids_and_skips_missing_counters(monkeypatch):
    calls = []

    async def get(*args):
        calls.append(args[4:])
        values = [("1.3.6.1.2.1.1.3.0", 800),
                  ("1.3.6.1.2.1.31.1.1.1.6.172", 1 << 40),
                  ("1.3.6.1.2.1.31.1.1.1.10.172", 2 << 40),
                  ("1.3.6.1.2.1.31.1.1.1.19.172", 0)]
        return None, 0, 0, values

    monkeypatch.setattr(snmp_live, "get_cmd", get)
    monkeypatch.setattr(snmp_live, "ObjectType", lambda value: value)
    monkeypatch.setattr(snmp_live, "ObjectIdentity", lambda value: value)

    async def scenario():
        reader = snmp_live.RouteCounterReader(snmp_live.SnmpSeedConfig("192.168.100.103"))
        reader.transport = object()
        try:
            result = await reader.read((172, 173))
            assert set(result) == {172}
            assert result[172]["in"] == 1 << 40 and result[172]["uptime"] == 800
            assert len(calls[0]) == 7
            assert set(calls[0][1:]) == {
                f"1.3.6.1.2.1.31.1.1.1.{field}.{index}" for field in (6, 10, 19) for index in (172, 173)
            }
        finally:
            reader.close()
    asyncio.run(scenario())


def test_sampler_passes_measured_receiver_bytes_and_closes_readers(monkeypatch):
    monkeypatch.setattr(sampling, "SAMPLE_INTERVAL", 0)
    sampler = make()
    # Readings are injected; no LAN access or iperf traffic.
    responses = iter({key: dict(ts=ts, uptime=ts*100, discontinuity=0, **{"in": ts*100, "out": ts*100})
                      for group in sampler.groups.values() for key in group.values()}
                     for ts in (1, 2, 5, 6))
    captures = []

    async def sample():
        return next(responses)

    class Reader:
        closed = False
        def close(self):
            self.closed = True
    reader = Reader()
    sampler.readers["seed-a"] = reader
    monkeypatch.setattr(sampler, "_sample", sample)
    monkeypatch.setattr(sampling, "assess_route_evidence",
                        lambda *args, **kw: captures.append((deepcopy(args), kw)) or {"status": "partial"})

    async def scenario():
        try:
            assert await sampler.begin()
            result = await sampler.finish({
                "request": {"direction": "receive"},
                "directions": {"receive": {"summary": {"received_bytes": 128000, "seconds": 3}}},
            })
            assert result["status"] == "partial"
            assert captures[0][0][-1] == {"receive": 128000}
            assert captures[0][1]["duration"] == 3
        finally:
            await sampler.close()
        assert reader.closed
    asyncio.run(scenario())
