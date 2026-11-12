from copy import deepcopy

import pytest

from watch_me.network_route_evidence import assess_route_evidence


BYTES = 131_072


def edge(name, *ports, required=None):
    return {"id": name, "required": len(ports) if required is None else required,
            "ports": [{"key": key, "send": channel} for key, channel in ports]}


def candidate(*links, complete=True):
    return {"node_ids": ["source", *(f"switch{i}" for i in range(len(links) - 1)), "target"],
            "link_ids": [link["id"] for link in links], "links": list(links), "complete": complete}


def record(window, key, *, rx=0, tx=0, background=(0, 0), shift=0, gaps=(1, 1, 1)):
    ts = 10 + shift
    counters = [100_000, 200_000]
    for index, batch in enumerate(window):
        if index:
            gap = gaps[index - 1]
            ts += gap
            counters[0] += int(background[0] * gap) + (rx if index == 2 else 0)
            counters[1] += int(background[1] * gap) + (tx if index == 2 else 0)
        batch[key] = {"ts": ts, "in": counters[0], "out": counters[1],
                      "uptime": round(ts * 100) + 1000, "discontinuity": 0}


def assess(routes, window, *, directions=None, duration=1, graph=None):
    return assess_route_evidence(
        graph if graph is not None else {"links": []}, routes, *window,
        {"send": BYTES} if directions is None else directions, duration=duration,
    )


@pytest.fixture
def path():
    return candidate(edge("source-access", ("left:1", "in")),
                     edge("trunk", ("left:2", "out"), ("right:2", "in")),
                     edge("target-access", ("right:3", "out")))


@pytest.fixture
def window():
    data = [{}, {}, {}, {}]
    for key in ("left:1", "right:2"):
        record(data, key, rx=BYTES)
    for key in ("left:2", "right:3"):
        record(data, key, tx=BYTES)
    return data


def test_coherent_route_preserves_snapshot_and_does_not_mutate_inputs(path, window):
    graph = {"search_limited": False, "links": [{"id": "trunk"}], "nodes": [{"id": "source"}]}
    original = deepcopy((graph, path, window))
    result = assess([path], window, graph=graph)
    assert result["status"] == "coherent"
    assert result["graph"] == graph
    assert result["link_ids"] == result["supported_link_ids"] == path["link_ids"]
    assert result["ports_sampled"] == result["ports_supported"] == 4
    assert "not a packet trace" in result["reason"]
    assert (graph, path, window) == original


def test_stable_background_is_scaled_using_each_port_timestamp(path, window):
    record(window, "left:1", rx=BYTES + 6000, background=(37_000, 25_000), shift=-1, gaps=(2, 1.25, 3))
    assert assess([path], window)["status"] == "coherent"


@pytest.mark.parametrize("unstable", [True, False])
def test_background_can_make_an_apparent_match_unreliable(path, window, unstable):
    record(window, "left:1", rx=BYTES, background=(60_000, 0))
    if unstable:
        window[0]["left:1"]["in"] += 59_000
        window[3]["left:1"]["in"] -= 15_000
    result = assess([path], window)
    assert result["status"] == "partial"
    assert "source-access" not in result["supported_link_ids"]


@pytest.mark.parametrize("missing_descriptor", [True, False])
def test_one_side_of_managed_trunk_is_not_enough(path, window, missing_descriptor):
    if missing_descriptor:
        path["links"][1]["ports"].pop()
    else:
        del window[3]["right:2"]
    result = assess([path], window)
    assert result["status"] == "partial"
    assert result["link_ids"] == path["link_ids"]
    assert result["supported_link_ids"] == ["source-access", "target-access"]
    assert result["ports_supported"] == 3


def test_trunk_sides_must_match_each_other_as_well_as_transfer(path, window):
    record(window, "left:2", tx=BYTES * 4 // 5 + 1)
    record(window, "right:2", rx=BYTES * 13 // 10)
    result = assess([path], window)
    assert result["status"] == "partial"
    assert result["ports_supported"] == 4
    assert "trunk" not in result["supported_link_ids"]


@pytest.mark.parametrize("alternative_state", ["matching", "unread", "quiet", "conflicting"])
def test_plausible_union_excludes_only_credible_contradictions(path, window, alternative_state):
    alternate = candidate(path["links"][0], edge("alternate", ("left:4", "out"), ("right:4", "in")),
                          path["links"][2])
    if alternative_state != "unread":
        signal = BYTES if alternative_state != "quiet" else 0
        record(window, "left:4", tx=signal, background=(2000, 5000))
        record(window, "right:4", rx=signal if alternative_state != "conflicting" else 0)
    result = assess([path, alternate], window)
    assert result["status"] == ("coherent" if alternative_state == "quiet" else "ambiguous")
    assert ("alternate" in result["link_ids"]) == (alternative_state != "quiet")
    assert ("alternate" in result["supported_link_ids"]) == (alternative_state == "matching")
    assert result["ports_supported"] >= 4


def test_all_contradicted_paths_are_not_drawn(path, window):
    record(window, "left:1")
    result = assess([path], window)
    assert result["status"] == "ambiguous"
    assert not result["link_ids"] and not result["supported_link_ids"]


def test_quiet_alternative_with_off_window_readings_is_not_ruled_out(path, window):
    alternate = candidate(edge("alternate", ("quiet", "out")))
    record(window, "quiet", gaps=(1, 10, 1))
    result = assess([path, alternate], window)
    assert result["status"] == "ambiguous"
    assert result["link_ids"] == [*path["link_ids"], "alternate"]
    assert result["supported_link_ids"] == path["link_ids"]


@pytest.mark.parametrize("bidirectional", [False, True])
def test_reverse_channel_and_distinct_receiver_measurements(path, window, bidirectional):
    reverse_bytes = BYTES * 2
    for link in path["links"]:
        for port in link["ports"]:
            send, receive = (BYTES if bidirectional else 0), reverse_bytes
            rx, tx = (send, receive) if port["send"] == "in" else (receive, send)
            record(window, port["key"], rx=rx, tx=tx)
    directions = {"send": BYTES, "receive": reverse_bytes} if bidirectional else {"receive": reverse_bytes}
    assert assess([path], window, directions=directions)["status"] == "coherent"


def test_bidirectional_split_across_two_routes_stays_ambiguous():
    forward = candidate(edge("forward", ("port1", "in")))
    reverse = candidate(edge("reverse", ("port2", "in")))
    data = [{}, {}, {}, {}]
    record(data, "port1", rx=BYTES)
    record(data, "port2", tx=BYTES)
    result = assess([forward, reverse], data, directions={"send": BYTES, "receive": BYTES})
    assert result["status"] == "ambiguous"
    assert result["link_ids"] == ["forward", "reverse"]
    assert not result["supported_link_ids"]


@pytest.mark.parametrize("directions", [
    {}, {"send": None}, {"send": 200}, {"send": float("inf")},
    {"send": BYTES, "receive": None}, {"send": BYTES, "receive": 0},
])
def test_missing_or_weak_receiver_signal_does_not_promote_path(path, window, directions):
    result = assess([path], window, directions=directions)
    assert result["status"] == "partial"
    assert result["supported_link_ids"] == []


@pytest.mark.parametrize("field,value", [
    ("in", 0), ("out", -1), ("in", 1 << 64), ("out", float("nan")),
    ("uptime", 500), ("uptime", 900_000), ("discontinuity", 1050),
    ("ts", float("nan")), ("ts", float("inf")), ("ts", 11),
])
def test_reset_inconsistent_time_or_invalid_counter_never_supports_a_port(path, window, field, value):
    window[2]["left:1"][field] = value
    result = assess([path], window)
    assert result["status"] == "partial"
    assert result["ports_supported"] == 3
    assert "source-access" not in result["supported_link_ids"]


@pytest.mark.parametrize("gaps", [(1, 0.5, 1), (1, 4, 1), (0.1, 1, 1), (1, 1, 10)])
def test_transfer_and_background_windows_must_be_bounded(path, window, gaps):
    record(window, "left:1", rx=BYTES, gaps=gaps)
    result = assess([path], window)
    assert result["status"] == "partial"
    assert "source-access" not in result["supported_link_ids"]


def test_individually_valid_samples_shifted_from_the_batch_are_not_combined(path, window):
    record(window, "left:1", rx=BYTES, shift=3)
    result = assess([path], window)
    assert result["status"] == "partial"
    assert result["ports_supported"] == 0


@pytest.mark.parametrize("duration", [0.2, float("nan"), float("inf"), -1, 300])
def test_invalid_duration_never_supports_a_path(path, window, duration):
    result = assess([path], window, duration=duration)
    assert result["status"] == "partial"
    assert not result["supported_link_ids"]


def test_no_port_reads_or_candidates_are_unavailable(path, window):
    for result in (assess([path], [{}, {}, {}, {}]), assess([], window)):
        assert result["status"] == "unavailable"
        assert result["ports_sampled"] == result["ports_supported"] == 0
        assert result["link_ids"] == result["supported_link_ids"] == []


def test_a_single_read_counts_as_sampled_but_is_not_evidence(path, window):
    result = assess([path], [window[0], {}, {}, {}])
    assert result["status"] == "partial"
    assert result["ports_sampled"] == 4 and result["ports_supported"] == 0


@pytest.mark.parametrize("incomplete", [
    "topology", "search", "truncated", "repeated_node", "duplicate_port", "shared_port", "trunk_direction",
])
def test_incomplete_or_bounded_search_never_reports_coherence(path, window, incomplete):
    graph, routes = {}, [path]
    if incomplete == "topology":
        path["complete"] = False
    elif incomplete == "search":
        graph["search_limited"] = True
    elif incomplete == "truncated":
        routes.extend(candidate(edge(f"quiet-{i}", ("quiet", "in"))) for i in range(50))
        record(window, "quiet")
    elif incomplete == "repeated_node":
        path["node_ids"][1] = path["node_ids"][0]
    elif incomplete == "duplicate_port":
        path["links"][1]["ports"][1]["key"] = path["links"][1]["ports"][0]["key"]
    elif incomplete == "shared_port":
        path["links"][2]["ports"][0]["key"] = path["links"][1]["ports"][0]["key"]
    else:
        path["links"][1]["ports"][0]["send"] = "in"
    result = assess(routes, window, graph=graph)
    assert result["status"] == "partial"
    assert result["link_ids"] == path["link_ids"]


def test_empty_alternative_cannot_establish_uniqueness(path, window):
    result = assess([path, candidate(complete=False)], window)
    assert result["status"] == "partial"
    assert result["link_ids"] == path["link_ids"]


def test_excessively_long_candidate_has_bounded_highlights(window):
    long = candidate(*(edge(f"long-{i}", ("left:1", "in")) for i in range(200)))
    result = assess([long], window)
    assert result["status"] == "partial"
    assert result["link_ids"] == [f"long-{i}" for i in range(63)]
    assert result["ports_sampled"] == result["ports_supported"] == 1
