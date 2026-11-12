from __future__ import annotations

import asyncio
from copy import deepcopy
import os
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from watch_me import network_path


SOURCE_IP = "192.0.2.10"
TARGET_IP = "192.0.2.20"
SOURCE_MAC = "02:00:00:00:00:10"
SOURCE = {"name": "Mac watch.me", "ip": SOURCE_IP, "interface": "en7", "mac": SOURCE_MAC}
IFCONFIG = b"""lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:99
\tinet 198.51.100.4 netmask 0xffffff00 broadcast 198.51.100.255
en7: flags=8863<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:10
\tinet6 fe80::1234%en7 prefixlen 64 scopeid 0x12
\tinet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255
"""


def device(node_id, ip=None, device_type="switch", **extra):
    return {"id": node_id, "name": node_id, "ip": ip, "status": "up", "device_type": device_type, **extra}


def link(link_id, a, b, **extra):
    return {
        "id": link_id, "from": a, "to": b, "status": "confirmed", "confidence": 100,
        "directness": "direct", "evidence": "LLDP both sides",
        "evidence_sources": [{"source": "lldp", "direction": "both", "weight": 100}], **extra,
    }


@pytest.fixture
def topology():
    return [
        device("mac", SOURCE_IP, "endpoint", asset_mac=SOURCE_MAC, layout={"x": 9, "y": 21, "locked": True}),
        device("switch", "192.0.2.1", layout={"x": 250, "y": -12.5}),
        device("target", TARGET_IP, "media-server"),
    ], [link("mac-switch", "switch", "mac"), link("switch-target", "switch", "target")]


def build(topology, source=None, target=TARGET_IP):
    return network_path.build_network_path(*topology, SOURCE if source is None else source, target)


def test_valid_path_is_a_sanitized_copy_of_saved_topology(topology):
    topology[0][0]["secret"] = "do not expose"
    topology[1][0]["credentials"] = {"community": "do not expose"}
    original, source = deepcopy(topology), deepcopy(SOURCE)
    result = build(topology)
    assert topology == original and SOURCE == source
    assert result["source_node_id"] == "mac" and result["target_node_id"] == "target"
    assert result["path_node_ids"] == ["mac", "switch", "target"]
    assert result["path_link_ids"] == ["mac-switch", "switch-target"]
    assert result["status"] == "inferred" and result["alternatives"] == 0
    assert set(result) == {"nodes", "links", "source_node_id", "target_node_id", "path_node_ids", "path_link_ids", "status", "reason", "warnings", "alternatives", "candidates", "search_limited"}
    assert result["candidates"] == [
        {"node_ids": result["path_node_ids"], "link_ids": result["path_link_ids"], "complete": True},
    ]
    assert all(set(node) == {"id", "name", "ip", "device_type", "status", "x", "y", "mac"} for node in result["nodes"])
    assert all(set(edge) == {"id", "from_device_id", "to_device_id", "status", "confidence", "directness", "stale", "evidence", "source"} for edge in result["links"])
    mac = next(node for node in result["nodes"] if node["id"] == "mac")
    assert (mac["x"], mac["y"], mac["mac"]) == (9, 21, SOURCE_MAC)
    assert result["links"][0]["source"] == "lldp (both)"
    assert any("not a packet trace" in warning for warning in result["warnings"])
    assert any("iperf does not trace L2" in warning for warning in result["warnings"])
    result["nodes"][0]["x"] = -999
    result["links"][0]["evidence"] = "changed"
    result["path_node_ids"].clear()
    assert topology == original


def test_chained_star_uses_real_inter_switch_links():
    devices = [device("mac", SOURCE_IP, "endpoint"), device("target", TARGET_IP, "endpoint")]
    devices += [device(name) for name in ("left", "core", "right", "side-a", "side-b")]
    links = [link("ml", "left", "mac"), link("lc", "core", "left"), link("cr", "core", "right"),
             link("rt", "right", "target"), link("ca", "core", "side-a"), link("rb", "right", "side-b")]
    result = build((devices, links))
    assert result["path_node_ids"] == ["mac", "left", "core", "right", "target"]
    assert result["status"] == "inferred"
    assert len(result["nodes"]) == len(devices) and len(result["links"]) == len(links)


def test_unknown_source_keeps_topology_without_fabricating_an_attachment(topology):
    result = build(topology, {"name": "switch", "ip": "203.0.113.10", "mac": None})
    assert result["source_node_id"] is None and result["target_node_id"] == "target"
    assert result["status"] == "unknown" and "Source IP/MAC" in result["reason"]
    assert not result["path_node_ids"] and not result["path_link_ids"]
    assert len(result["nodes"]) == 3 and len(result["links"]) == 2
    assert {edge["id"] for edge in result["links"]} == {edge["id"] for edge in topology[1]}


def test_unknown_target_and_missing_source_are_explicit(topology):
    result = build(topology, {"name": "mac", "ip": None, "mac": None, "error": "route unavailable"}, "203.0.113.2")
    assert result["status"] == "unknown"
    assert result["source_node_id"] is result["target_node_id"] is None
    assert "Source IP/MAC" in result["reason"] and "Target IP" in result["reason"]
    assert any("route unavailable" in warning for warning in result["warnings"])


@pytest.mark.parametrize("field", ["ip", "asset_mac", "mac", "observed_macs", "interface"])
def test_duplicate_source_ip_or_mac_is_ambiguous(topology, field):
    duplicate = device("duplicate")
    if field == "ip":
        duplicate[field] = SOURCE_IP
    elif field == "observed_macs":
        duplicate[field] = [SOURCE_MAC]
    elif field == "interface":
        duplicate["interfaces"] = [{"if_phys_address": SOURCE_MAC}]
    else:
        duplicate[field] = SOURCE_MAC
    topology[0].append(duplicate)
    result = build(topology)
    assert result["status"] == "ambiguous" and result["source_node_id"] is None
    assert result["path_node_ids"] == result["path_link_ids"] == []
    assert result["alternatives"] == 0


def test_duplicate_target_interface_ip_is_ambiguous(topology):
    topology[0].append(device("duplicate", interfaces=[{"ip": TARGET_IP}]))
    result = build(topology)
    assert result["status"] == "ambiguous" and result["target_node_id"] is None
    assert not result["path_node_ids"]


@pytest.mark.parametrize("identity", [
    {"asset_mac": "020000000010"}, {"mac": "02-00-00-00-00-10"}, {"observed_macs": ["0200.0000.0010"]},
    {"interfaces": [{"if_phys_address": SOURCE_MAC}]}, {"interfaces": [{"mac": SOURCE_MAC}]},
    {"interfaces": [{"mac_address": SOURCE_MAC}]}, {"interfaces": [{"ip": SOURCE_IP}]},
])
def test_exact_source_mac_or_interface_ip_can_identify_an_ipless_node(topology, identity):
    topology[0][0].update({"ip": "unknown", "asset_mac": None, **identity})
    result = build(topology)
    assert result["source_node_id"] == "mac" and result["status"] == "inferred"


def test_unique_ip_and_conflicting_unique_mac_are_not_arbitrarily_prioritized(topology):
    topology[0][0].pop("asset_mac")
    topology[0][1]["mac"] = SOURCE_MAC
    result = build(topology)
    assert result["status"] == "ambiguous" and result["source_node_id"] is None


def test_target_is_not_matched_by_name_or_ip_prefix(topology):
    topology[0][-1].update(ip="192.0.2.200", name=TARGET_IP)
    result = build(topology)
    assert result["target_node_id"] is None and result["status"] == "unknown"


def test_target_exact_interface_ip_matches_media_server(topology):
    topology[0][-1].update(ip="198.51.100.1", interfaces=[{"ip": TARGET_IP, "if_phys_address": "02:00:00:00:00:20"}])
    assert build(topology)["target_node_id"] == "target"


def test_disconnected_graph_does_not_fabricate_a_link(topology):
    topology[1].pop()
    result = build(topology)
    assert result["status"] == "unknown" and "No active" in result["reason"]
    assert not result["path_node_ids"] and len(result["links"]) == 1


@pytest.mark.parametrize("kind", ["endpoint", "media-server", "server", "host"])
def test_endpoints_cannot_be_intermediate_forwarders(topology, kind):
    topology[0][1]["device_type"] = kind
    result = build(topology)
    assert result["status"] == "unknown" and not result["path_link_ids"]


def test_shared_segment_can_be_an_uncertain_l2_junction(topology):
    topology[0][1]["device_type"] = "segment"
    topology[1][0].update(evidence="Shared MAC segment from Q-BRIDGE-MIB", directness="shared-segment", confidence=35,
                          evidence_sources=[{"source": "fdb-segment", "direction": "observed", "weight": 35}])
    result = build(topology)
    assert result["status"] == "inferred" and result["path_node_ids"] == ["mac", "switch", "target"]
    assert any("observed L2 junction" in warning for warning in result["warnings"])
    assert any("weak FDB" in warning for warning in result["warnings"])


def test_unique_source_mac_observed_in_shared_segment_is_not_attached_to_nearest_switch(topology):
    topology[0][0].update(asset_mac=None, ip="unknown")
    topology[0][1].update(device_type="segment", observed_macs=[SOURCE_MAC, "02:00:00:00:00:30"])
    result = build(topology)
    assert result["source_node_id"] == "switch"
    assert result["path_node_ids"] == ["switch", "target"]


@pytest.mark.parametrize("changes", [
    {"status": "down"}, {"status": "pending"}, {"status": "unknown"}, {"stale": True},
    {"needs_confirmation": True}, {"missing_polls": 1}, {"missing_polls": "1"},
    {"link_type": "management"}, {"directness": "management"}, {"direction": "mgmt"},
    {"link_type": "control-plane"}, {"directness": "control_plane"},
    {"evidence": "Management ARP + MAC table Q-BRIDGE-MIB"},
    {"evidence": "control plane LLDP observation"},
    {"evidence_sources": [{"source": "arp", "direction": "management", "weight": 78}, {"source": "fdb", "direction": "observed", "weight": 52}]},
    {"evidence_sources": [{"source": "lldp", "direction": "mgmt", "weight": 100}]},
    {"confidence": 0}, {"confidence": -1}, {"confidence": "not a score"},
    {"evidence": "Port description", "evidence_sources": [{"source": "port-description", "direction": "described", "weight": 25}]},
    {"evidence": "ARP identity", "evidence_sources": [{"source": "arp", "direction": "identity", "weight": 78}]},
])
def test_ineligible_links_remain_visible_but_cannot_form_a_path(topology, changes):
    topology[1][0].update(changes)
    result = build(topology)
    assert result["status"] == "unknown" and not result["path_link_ids"]
    assert len(result["links"]) == 2


@pytest.mark.parametrize("changes", [{"status": "down"}, {"status": "pending"}, {"stale": True}])
def test_inactive_nodes_cannot_form_a_path(topology, changes):
    topology[0][1].update(changes)
    assert build(topology)["status"] == "unknown"


@pytest.mark.parametrize("side,node_index", [("from", 1), ("to", 0)])
@pytest.mark.parametrize("changes", [
    {"oper_status": "down"}, {"oper_status": "lowerLayerDown"}, {"oper_status": "notPresent"},
    {"oper_status": "dormant"}, {"admin_status": "down"}, {"internal_management": True},
])
def test_known_down_or_management_ports_override_retained_lldp_links(topology, side, node_index, changes):
    topology[0][node_index]["interfaces"] = [{"id": "actual-port", "oper_status": "up", "admin_status": "up", **changes}]
    topology[1][0][f"{side}_interface"] = "actual-port"
    result = build(topology)
    assert result["status"] == "unknown" and not result["path_link_ids"]
    assert result["links"][0]["status"] == "confirmed"


def test_down_unrelated_interface_does_not_disable_active_path(topology):
    topology[0][1]["interfaces"] = [
        {"id": "active-port", "oper_status": "up"}, {"id": "unused-port", "oper_status": "down"},
    ]
    topology[1][0]["from_interface"] = "active-port"
    assert build(topology)["status"] == "inferred"


def test_fdb_without_lldp_is_an_uncertain_candidate_not_a_proven_route(topology):
    for edge in topology[1]:
        edge.pop("evidence_sources")
        edge.update(status="observed", evidence="MAC table Q-BRIDGE-MIB", confidence=52, directness="observed-fdb")
    result = build(topology)
    assert result["status"] == "inferred"
    assert any("without LLDP" in warning and "uncertain" in warning for warning in result["warnings"])
    assert all(edge["status"] == "observed" and edge["confidence"] == 52 for edge in result["links"])


def test_missing_evidence_is_not_upgraded_by_confirmed_status(topology):
    topology[1][0].update(evidence="Unverified legacy topology evidence", evidence_sources=[], directness="unknown")
    assert build(topology)["status"] == "unknown"


def test_one_sided_lldp_is_not_a_one_way_forwarding_restriction(topology):
    topology[1][0].update(evidence="LLDP one side", evidence_sources=[{"source": "lldp", "direction": "one", "weight": 85}])
    assert build(topology)["status"] == "inferred"


def test_alternatives_are_deterministic_and_capped_at_three():
    devices = [device("mac", SOURCE_IP, "endpoint"), device("target", TARGET_IP, "endpoint")]
    links = []
    for index in reversed(range(6)):
        node_id = f"switch-{index}"
        devices.append(device(node_id))
        links.extend([link(f"m{index}", "mac", node_id), link(f"t{index}", node_id, "target")])
    result = build((devices, links))
    assert result["status"] == "ambiguous" and result["alternatives"] == 2
    assert result["path_node_ids"] == ["mac", "switch-0", "target"]
    assert result["path_link_ids"] == ["m0", "t0"]
    assert any("VLAN" in warning and "STP" in warning and "LAG" in warning for warning in result["warnings"])
    assert any("additional paths" in warning for warning in result["warnings"])
    assert build((list(reversed(devices)), list(reversed(links)))) == result


def test_one_longer_alternative_is_still_detected(topology):
    topology[0].append(device("detour"))
    topology[1].extend([link("detour-a", "mac", "detour"), link("detour-b", "detour", "switch")])
    result = build(topology)
    assert result["status"] == "ambiguous" and result["alternatives"] == 1
    assert result["path_node_ids"] == ["mac", "switch", "target"]


def test_search_limits_are_explicit_instead_of_claiming_a_unique_path(topology, monkeypatch):
    topology[0].append(device("detour"))
    topology[1].extend([link("detour-a", "mac", "detour"), link("detour-b", "detour", "switch")])
    monkeypatch.setattr(network_path, "_MAX_SEARCH_STATES", 3)
    result = build(topology)
    assert result["status"] in {"unknown", "ambiguous"}
    assert any("search stopped early" in warning for warning in result["warnings"])


def test_path_depth_is_bounded(topology, monkeypatch):
    monkeypatch.setattr(network_path, "_MAX_PATH_NODES", 2)
    result = build(topology)
    assert result["status"] == "unknown"
    assert any("search stopped early" in warning for warning in result["warnings"])


def test_already_matched_same_device_does_not_imply_network_hops(topology):
    result = build(topology, target=SOURCE_IP)
    assert result["status"] == "unknown" and not result["path_node_ids"]
    assert "same inventory node" in result["reason"]


def test_fallback_layout_is_deterministic_finite_and_display_only(topology):
    topology[0][-1]["layout"] = {"x": float("nan"), "y": float("inf")}
    result = build(topology)
    reverse = build((list(reversed(topology[0])), list(reversed(topology[1]))))
    assert result == reverse
    node = next(node for node in result["nodes"] if node["id"] == "target")
    assert (node["x"], node["y"]) == (600, 100)
    assert topology[0][0]["layout"] == {"x": 9, "y": 21, "locked": True}
    assert topology[0][-1]["layout"]["y"] == float("inf")


def test_pre_normalized_edge_fields_are_supported(topology):
    topology[1][0]["from_device_id"] = topology[1][0].pop("from")
    topology[1][0]["to_device_id"] = topology[1][0].pop("to")
    assert build(topology)["status"] == "inferred"


def test_bad_or_duplicate_ids_and_dangling_edges_are_safe(topology):
    topology[0].extend([None, {"id": 3}, device("duplicate"), device("duplicate")])
    topology[1].extend([None, link("bad", "switch", "absent"), link("duplicate", "mac", "target"), link("duplicate", "mac", "target")])
    result = build(topology)
    assert result["status"] == "inferred"
    assert any("duplicate topology IDs" in warning for warning in result["warnings"])
    assert all(node["id"] != "duplicate" for node in result["nodes"])
    assert len(result["links"]) == 3


@pytest.fixture
def local_source_mocks(monkeypatch):
    route_socket = Mock()
    route_socket.__enter__ = Mock(return_value=route_socket)
    route_socket.__exit__ = Mock(return_value=False)
    route_socket.getsockname.return_value = (SOURCE_IP, 43210)
    socket_factory = Mock(return_value=route_socket)
    monkeypatch.setattr(network_path, "socket", SimpleNamespace(
        socket=socket_factory, AF_INET=socket.AF_INET, SOCK_DGRAM=socket.SOCK_DGRAM,
    ))
    monkeypatch.setattr(network_path, "os", SimpleNamespace(
        path=SimpleNamespace(isfile=lambda path: path == "/sbin/ifconfig"),
        access=lambda path, mode: path == "/sbin/ifconfig", X_OK=os.X_OK,
    ))
    process = Mock(returncode=0)
    process.stdout = Mock()
    process.stdout.read = AsyncMock(side_effect=[IFCONFIG[:50], IFCONFIG[50:], b""])
    process.wait = AsyncMock(return_value=0)
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(network_path.asyncio, "create_subprocess_exec", spawn)
    return route_socket, socket_factory, process, spawn


def get_source():
    return asyncio.run(network_path.get_local_source(TARGET_IP))


def test_local_address_exclusions_include_other_nics_and_directed_broadcasts():
    ips, broadcasts = network_path._local_addresses(
        "en0: flags=0\n inet 192.168.0.242 netmask 0xffffff80 broadcast 192.168.0.255\n"
        "en1: flags=0\n inet 10.1.2.3 netmask 255.255.0.0 broadcast 10.1.255.255\n"
        "utun0: flags=0\n inet 172.16.1.2 --> 172.16.1.3 netmask 0xffffffff\n"
    )
    assert ips == ["10.1.2.3", "172.16.1.2", "192.168.0.242"]
    assert broadcasts == ["10.1.255.255", "192.168.0.255"]


@pytest.mark.parametrize("line", ["inet 192.168.0.242 netmask", "inet 192.168.0.242 netmask invalid", "inet 192.168.0.242 broadcast invalid"])
def test_malformed_local_network_exclusions_fail_closed(line):
    with pytest.raises(ValueError):
        network_path._local_addresses(line)


def test_local_source_uses_route_socket_and_exact_matching_interface_without_payload(local_source_mocks):
    route_socket, socket_factory, _, spawn = local_source_mocks
    result = get_source()
    assert {key: result[key] for key in SOURCE} == SOURCE
    assert SOURCE_IP in result["local_ips"]
    assert isinstance(result["broadcasts"], list)
    socket_factory.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
    route_socket.connect.assert_called_once_with((TARGET_IP, 9))
    route_socket.getsockname.assert_called_once_with()
    route_socket.settimeout.assert_called_once_with(2.0)
    route_socket.send.assert_not_called()
    route_socket.sendto.assert_not_called()
    route_socket.sendall.assert_not_called()
    route_socket.__exit__.assert_called_once()
    spawn.assert_awaited_once_with("/sbin/ifconfig", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)


@pytest.mark.parametrize("target", ["localhost", "192.0.2.20; ls", "192.0.2.020", "::1", "", "192.0.2", "256.1.2.3", " 192.0.2.20", None, 123, True])
def test_invalid_source_helper_targets_never_open_sockets_or_subprocesses(local_source_mocks, target):
    _, socket_factory, _, spawn = local_source_mocks
    result = asyncio.run(network_path.get_local_source(target))
    assert result["name"] == "Mac watch.me" and result["ip"] is None
    assert result["interface"] is result["mac"] is None and "numeric IPv4" in result["error"]
    socket_factory.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("error", [OSError("no route"), TimeoutError("route timeout")])
def test_route_socket_failure_returns_explicit_unknown(local_source_mocks, error):
    route_socket, _, _, spawn = local_source_mocks
    route_socket.connect.side_effect = error
    result = get_source()
    assert result["ip"] is result["interface"] is result["mac"] is None
    assert "unknown" in result["error"]
    spawn.assert_not_called()
    route_socket.__exit__.assert_called_once()


@pytest.mark.parametrize("ip", ["0.0.0.0", "224.0.0.1", "not an address", "::1"])
def test_unusable_selected_source_is_not_invented(local_source_mocks, ip):
    route_socket, _, _, spawn = local_source_mocks
    route_socket.getsockname.return_value = (ip, 100)
    result = get_source()
    assert result["ip"] is None and "unknown" in result["error"]
    spawn.assert_not_called()


def test_ifconfig_unavailable_preserves_the_known_route_ip(local_source_mocks, monkeypatch):
    _, _, _, spawn = local_source_mocks
    monkeypatch.setattr(network_path.os.path, "isfile", lambda path: False)
    result = get_source()
    assert result["ip"] == SOURCE_IP and result["interface"] is result["mac"] is None
    assert "unavailable" in result["error"]
    spawn.assert_not_called()


def test_subprocess_start_failure_does_not_erase_route_ip(local_source_mocks):
    _, _, _, spawn = local_source_mocks
    spawn.side_effect = OSError("permission denied")
    result = get_source()
    assert result["ip"] == SOURCE_IP and result["interface"] is result["mac"] is None
    assert "permission denied" in result["error"]


def test_ifconfig_nonzero_status_is_unknown(local_source_mocks):
    _, _, process, _ = local_source_mocks
    process.wait.return_value = 1
    result = get_source()
    assert result["ip"] == SOURCE_IP and result["interface"] is result["mac"] is None
    assert "could not inspect" in result["error"]


def test_ifconfig_output_is_bounded_and_process_reaped(local_source_mocks, monkeypatch):
    _, _, process, _ = local_source_mocks
    monkeypatch.setattr(network_path, "_MAX_IFCONFIG_BYTES", 16)
    process.stdout.read.side_effect = [b"x" * 17]
    process.returncode = None
    result = get_source()
    process.stdout.read.assert_awaited_once_with(17)
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()
    assert result["ip"] == SOURCE_IP and result["mac"] is None
    assert "inspection limit" in result["error"]


def test_ifconfig_timeout_is_two_seconds_and_process_reaped(local_source_mocks, monkeypatch):
    _, _, process, _ = local_source_mocks
    process.returncode = None
    original_wait_for = asyncio.wait_for

    async def stall(size):
        await asyncio.Future()

    process.stdout.read.side_effect = stall

    async def timeout(awaitable, *, timeout):
        assert timeout == 2.0
        return await original_wait_for(awaitable, timeout=0.01)

    monkeypatch.setattr(network_path.asyncio, "wait_for", timeout)
    result = get_source()
    assert result["ip"] == SOURCE_IP and result["interface"] is result["mac"] is None
    assert "2 seconds" in result["error"]
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


def test_ifconfig_spawn_is_also_covered_by_timeout(local_source_mocks, monkeypatch):
    _, _, process, spawn = local_source_mocks
    original_wait_for = asyncio.wait_for

    async def stall_spawn(*args, **kwargs):
        await asyncio.Future()

    async def timeout(awaitable, *, timeout):
        assert timeout == 2.0
        return await original_wait_for(awaitable, timeout=0.01)

    spawn.side_effect = stall_spawn
    monkeypatch.setattr(network_path.asyncio, "wait_for", timeout)
    result = get_source()
    assert result["ip"] == SOURCE_IP and "2 seconds" in result["error"]
    process.kill.assert_not_called()


def test_cancellation_reaps_ifconfig_and_propagates(local_source_mocks):
    _, _, process, _ = local_source_mocks
    process.returncode = None
    process.stdout.read.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        get_source()
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


@pytest.mark.parametrize("output,expected_interface", [
    (IFCONFIG.replace(b"192.0.2.10 ", b"192.0.2.100 "), None),
    (IFCONFIG + b"en8: flags=UP\n\tinet 192.0.2.10 netmask 0xffffff00\n\tether 02:00:00:00:00:11\n", None),
    (IFCONFIG.replace(b"\tether 02:00:00:00:00:10\n", b""), "en7"),
    (IFCONFIG.replace(b"02:00:00:00:00:10", b"00:00:00:00:00:00"), "en7"),
    (IFCONFIG.replace(b"\tether 02:00:00:00:00:10\n", b"\tether 02:00:00:00:00:10\n\tether 02:00:00:00:00:11\n"), "en7"),
])
def test_interface_or_mac_not_uniquely_observed_is_unknown(local_source_mocks, output, expected_interface):
    _, _, process, _ = local_source_mocks
    process.stdout.read.side_effect = [output, b""]
    result = get_source()
    assert result["ip"] == SOURCE_IP and result["interface"] == expected_interface
    assert result["mac"] is None and "unknown or ambiguous" in result["error"]


def test_loopback_has_no_invented_ethernet_mac(local_source_mocks):
    route_socket, _, _, _ = local_source_mocks
    route_socket.getsockname.return_value = ("127.0.0.1", 100)
    result = get_source()
    assert result["ip"] == "127.0.0.1" and result["interface"] == "lo0"
    assert result["mac"] is None and "unknown" in result["error"]
