from types import SimpleNamespace

import pytest
from flask import Flask

from src.core.field.hub import FieldHub
from src.core.qmnode import feed, registry, wire
from src.core.stop_order import StopOrder
from src.ui.web import scanners_api
from src.ui.web.workspace.kit.routes import discover

HUB = "aaaa00000001"
EAST = "bbbb00000002"
WEST = "cccc00000003"
PORT = "fixture"
MAC = "02:00:00:00:00:01"


def test_scanner_page_discovers_the_count_guide():
    page, = (item for item in discover() if item["slug"] == "scanner-nodes")
    assert "pages/devices/scanner-nodes/node-stats.js" in page["extensions"]
    assert {"name": "node-stats", "title": "Reading board counts"} in page["panels"]


def hello(key):
    return wire.Hello(1, key, "1.3.0", "1.0", 4, 0, "c3", ("wifi", "ble"), "US", 0, "idle")


def sighting(seq, age=0, signal=-60):
    return wire.BleSeen(seq, age, MAC, 1, signal, 0, None, "Sample")


@pytest.fixture
def desk(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(registry, "time", SimpleNamespace(monotonic=lambda: clock.now))
    saved = [{"id": HUB, "hub": True}, {"id": EAST, "wireless": True}]
    nodes = registry.NodeRegistry(lambda: {"scanners": {"nodes": saved}}, None)
    hub, seen = FieldHub(), []
    hub.subscribe("observation", seen.append)
    publisher = feed.NodeFeed(hub, None)
    app = Flask(__name__)
    links = SimpleNamespace(links=list, candidates=list, on_record=lambda callback: None)
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          loaded_service=lambda key: None, admit=StopOrder().admit,
                          service={"node_registry": nodes, "qm_links": links}.get)
    monkeypatch.setattr(scanners_api.firmware, "offered", lambda: {"version": "1.3.0"})
    scanners_api.register(app, ctx)
    client = app.test_client()

    def rows():
        state = client.get("/api/scanners/state").get_json()
        return {row["id"]: row for row in state["nodes"]}

    def send(record, key=None):
        if key:
            record = wire.Relayed(key, record)
        source = nodes.apply(PORT, record, clock.now)
        if source is not None:
            publisher.on_record(source, record, clock.now)
        return source

    assert rows() == {}
    assert client.post("/api/scanners/nodes", json={"action": "load"}).get_json()["ok"]
    return SimpleNamespace(rows=rows, send=send, nodes=nodes, seen=seen, clock=clock)


def test_only_status_proves_board_counts_and_drops_never_mean_suppression(desk):
    assert desk.rows()[HUB]["stats"] is None
    desk.send(hello(HUB))
    row = desk.rows()[HUB]
    for name in ("sweeps", "networks", "devices", "board_dropped"):
        assert row["health"][name] is None
    assert row["stats"]["board_suppressed"] is None
    assert row["stats"]["retries"] is None
    desk.send(wire.Status(1, 100, 0, 0, 0, 0, 4, 0, 9000, "idle"))
    row = desk.rows()[HUB]
    assert row["health"]["devices"] == 0
    assert row["health"]["board_dropped"] == 4
    assert row["stats"]["board_suppressed"] is None


def test_replay_does_not_rewind_the_origin_or_refresh_its_age(desk):
    desk.send(hello(HUB))
    desk.send(sighting(0xFFFFFFFF), EAST)
    desk.send(sighting(0), EAST)
    desk.send(sighting(0), WEST)
    desk.clock.now += 2
    assert desk.send(sighting(0), EAST) is None
    assert desk.send(sighting(0xFFFFFFFF), EAST) is None
    assert desk.rows()[EAST]["stats"]["age_ms"] == 2000
    desk.send(sighting(3), EAST)
    desk.send(sighting(1), WEST)
    assert [s.source.id for s in desk.seen] == [EAST, EAST, WEST, EAST, WEST]
    rows = desk.rows()
    east = rows[EAST]["stats"]
    assert (east["replays"], east["seq_lost"], east["sightings"]) == (2, 2, 3)
    for key in (WEST, HUB):
        assert rows[key]["stats"]["replays"] == rows[key]["stats"]["seq_lost"] == 0


def test_verified_envelope_and_damaged_usb_line_have_different_owners(desk):
    desk.send(hello(HUB))
    desk.send(hello(EAST), EAST)
    desk.send(wire.parse(f"@R,{EAST},@B,9*XX"))
    desk.send(wire.parse(wire.encode("R", EAST, "@B", "9").replace("#", "@")))
    desk.send(wire.parse(wire.encode("R", WEST, "@B", "9").replace("#", "@")))
    rows = desk.rows()
    assert WEST not in rows
    assert rows[HUB]["stats"]["bad_lines"] == 2
    assert rows[EAST]["stats"]["bad_lines"] == 1
    assert not desk.seen


def test_filter_reasons_match_what_reaches_the_feed(desk):
    desk.send(hello(HUB))
    desk.send(sighting(1, 15001))
    desk.send(sighting(2, 101000))
    desk.send(sighting(1, 15000), EAST)
    desk.send(sighting(2, 15001), EAST)
    desk.send(sighting(3, signal=127), EAST)
    desk.send(sighting(3, signal=127), EAST)
    assert [s.source.id for s in desk.seen] == [HUB, EAST]
    rows = desk.rows()
    wired, child = rows[HUB]["stats"], rows[EAST]["stats"]
    assert (wired["host_filtered"], wired["invalid_time"], wired["late"]) == (1, 1, 0)
    assert (child["host_filtered"], child["invalid_signal"], child["late"]) == (2, 1, 1)
    assert child["replays"] == 1
    assert child["seq_lost"] == 0


def test_wired_replay_does_not_duplicate_wifi_or_move_the_gap(desk):
    desk.send(hello(HUB))
    wifi = wire.WifiSeen(33, 0, MAC, -51, 6, 2437, 0, 0, 0, 0, "Sample")
    desk.send(wifi)
    desk.send(wifi)
    desk.send(sighting(36))
    stats = desk.rows()[HUB]["stats"]
    assert (stats["replays"], stats["seq_lost"]) == (1, 2)
    assert [s.kind for s in desk.seen] == ["wifi", "ble"]


def test_member_counts_are_snapshots_and_route_report_ages_independently(desk):
    desk.send(hello(HUB))
    desk.send(wire.Cluster(1, 1, 0, 2, "run", 60, 9))
    desk.send(wire.Member(2, EAST, "up", 350, -60, 40, 8, WEST, 2))
    desk.send(wire.Member(3, WEST, "up", 0, -65, 20, 0, None, 1))
    desk.send(wire.Member(4, EAST, "up", 350, -60, 40, 8, WEST, 2))
    desk.clock.now += 2
    desk.send(sighting(700), EAST)
    desk.send(wire.Member(2, EAST, "up", 0, -60, 3, 1, HUB, 1))
    rows = desk.rows()
    east = rows[EAST]["stats"]
    assert (east["via"], east["hops"], east["frames"], east["retries"]) == (WEST, 2, 40, 8)
    assert (east["route_age_ms"], east["age_ms"]) == (2350, 0)
    west = rows[WEST]["stats"]
    assert (west["via"], west["route_age_ms"], west["retries"]) == (HUB, 2000, 0)
    assert rows[HUB]["stats"]["hub_dropped"] == 9
    assert rows[HUB]["stats"]["hub_relayed"] == 60
    assert rows[HUB]["stats"]["age_ms"] == 2000
    assert east["hub_dropped"] is None


def test_reconnect_resets_host_and_relay_evidence(desk):
    desk.send(hello(HUB))
    desk.send(wire.Member(1, EAST, "up", 0, -60, 3, 1, HUB, 1))
    desk.send(sighting(10), EAST)
    desk.send(sighting(14), EAST)
    desk.send(sighting(14), EAST)
    desk.nodes.disconnect(PORT)
    assert desk.rows()[EAST]["stats"]["seq_lost"] == 3
    desk.clock.now += 10
    assert desk.rows()[EAST]["stats"]["age_ms"] == 0
    desk.send(hello(HUB))
    desk.send(sighting(14), EAST)
    stats = desk.rows()[EAST]["stats"]
    assert (stats["sightings"], stats["replays"], stats["seq_lost"]) == (1, 0, 0)
    assert stats["retries"] is stats["route_age_ms"] is stats["hops"] is None
    assert len(desk.seen) == 3


def test_radio_rejoin_starts_a_new_interval_for_that_member_only(desk):
    desk.send(hello(HUB))
    desk.send(sighting(3), EAST)
    desk.send(sighting(7), EAST)
    desk.send(sighting(3), WEST)
    desk.send(wire.Member(1, EAST, "lost", 2000, -60, 3, 1, HUB, 1))
    desk.send(wire.Member(2, EAST, "up", 0, -60, 0, 0, HUB, 1))
    desk.send(sighting(7), EAST)
    desk.send(sighting(7), WEST)
    rows = desk.rows()
    assert rows[EAST]["stats"]["seq_lost"] == 0
    assert rows[WEST]["stats"]["seq_lost"] == 3
    assert len(desk.seen) == 5
