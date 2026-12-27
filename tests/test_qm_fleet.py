from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.field.geo import Fix, FixHistory
from src.core.field.hub import FieldHub
from src.core.field.node import ScannerNode
from src.core.field.observation import Observation
from src.core.qmnode import feed, registry, wire

BOARD = "00112233abcd"
CHILD = "11223344abcd"
PORT = "test-port"
MAC = "00:11:22:33:44:55"


def hello(key=BOARD):
    return wire.Hello(1, key, "1.2.9", "1.0", 4, 0, "c3", ("wifi", "ble"), "US", 0, "idle")


def fleet(rows=()):
    patches = []
    initial = {"scanners": {"nodes": list(rows)}}
    ctx = SimpleNamespace(load_settings=lambda: patches[-1] if patches else initial, patch_settings=patches.append)
    return registry.build(ctx), patches


def test_saved_node_before_first_report_and_worldwide_country_round_trip():
    nodes, _ = fleet([{"id": BOARD, "name": "Front"}])
    absent, = nodes.saved()
    assert nodes.snapshot() == [absent]
    assert (absent.id, absent.link_state, absent.last_heard_at) == (BOARD, "unplugged", None)
    assert absent.board == absent.country == ""
    assert ScannerNode.from_json(absent.to_json()) == absent

    nodes.apply(PORT, replace(hello(), country="01"), 100)
    heard, = nodes.snapshot()
    assert (heard.id, heard.name, heard.country, heard.board) == (BOARD, "Front", "01", "c3")
    assert ScannerNode.from_json(heard.to_json()) == heard


def test_plan_result_belongs_to_one_connection_and_boot():
    nodes, patches = fleet([{"id": BOARD}])
    nodes.apply(PORT, hello(), 100)
    nodes.apply(PORT, wire.Ack(7, "HELLO", "ok", ""), 101)
    nodes.set_plan_state(CHILD, 1, "sent")
    for version, state in ((1, "sent"), (1, "accepted"), (2, "rejected:country")):
        nodes.set_plan_state(BOARD, version, state)
        nodes.apply(PORT, hello(), 102)
        node, = nodes.snapshot()
        assert (node.health.plan_version, node.health.plan_state) == (version, state)

    nodes.apply(PORT, wire.Status(8, 5000, 1, 100, 2, 0, 0, 1, 51000, "run"), 103)
    assert nodes.snapshot()[0].health.plan_version == 2
    nodes.apply(PORT, wire.Note(0, "boot"), 104)
    health = nodes.snapshot()[0].health
    assert (health.plan_version, health.plan_state) == (None, "none")

    nodes.set_plan_state(BOARD, 3, "sent")
    nodes.disconnect(PORT)
    nodes.set_plan_state(BOARD, 3, "accepted")
    health = nodes.snapshot()[0].health
    assert (health.plan_version, health.plan_state) == (None, "none")
    assert not patches


def test_hub_switch_and_disable_remember_the_last_wired_node():
    nodes, patches = fleet([{"id": BOARD, "name": "Front", "ble": True}])
    nodes.set_hub(BOARD)
    assert nodes.snapshot()[0].is_hub and nodes.last_hub() == BOARD
    nodes.apply(PORT, hello(CHILD), 100)
    nodes.set_hub(CHILD)
    first, second = nodes.snapshot()
    assert not first.is_hub and first.name == "Front" and first.ble_enabled
    assert second.is_hub and second.role == "hub"
    restored = registry.NodeRegistry(lambda: patches[-1], patches.append)
    assert [n.id for n in restored.saved() if n.is_hub] == [CHILD]
    restored.set_hub(None)
    assert restored.last_hub() == CHILD
    restarted = registry.NodeRegistry(lambda: patches[-1], patches.append)
    assert restarted.last_hub() == CHILD and not any(n.is_hub for n in restarted.snapshot())


def test_discovery_preferences_and_disconnect():
    nodes, patches = fleet([{"id": CHILD, "ble": "true"}, {"id": CHILD}, {"id": "bad"}])
    nodes.apply(PORT, hello(), 100)
    new, absent = nodes.snapshot()
    assert (new.id, new.link_state, new.name) == (BOARD, "found", "ABCD")
    assert absent.link_state == "unplugged" and not absent.ble_enabled
    assert nodes.firmware_status(BOARD) == "older"
    assert nodes.firmware_status(BOARD, "v1.2.10") == "older"
    assert nodes.firmware_status(CHILD) == "unknown"
    with pytest.raises(ValueError, match="light"):
        nodes.save(BOARD, name="", ble=False, led="gpio,27,1")
    assert not patches
    nodes.save(BOARD, name="  Front    left  ", ble=True, led="gpio,8,1")
    assert not nodes.found()
    node = nodes.saved()[1]
    assert node.name == "Front left" and node.ble_enabled and not node.health.last_acks
    assert node.led == {"kind": "gpio", "gpio": 8, "active_low": True}
    assert patches[0]["scanners"]["nodes"][1]["name"] == node.name
    nodes.disconnect(PORT)
    offline = nodes.saved()[1]
    assert (offline.link_state, offline.port, offline.firmware) == ("unplugged", "", "1.2.9")
    nodes.apply(PORT, hello(), 105)
    assert nodes.saved()[1].link_state == "connecting"
    nodes.disconnect(PORT)
    nodes.remove(BOARD)
    assert [n.id for n in nodes.snapshot()] == [CHILD]
    assert patches[1]["scanners"]["nodes"] == [{"id": CHILD, "name": "", "ble": False}]


@pytest.mark.parametrize("wired,air,reason", [(8, 0, "wired"), (1, 17, "wireless"), (5, 15, "20")])
def test_limits_apply_on_load_and_save(wired, air, reason):
    rows = [{"id": f"{i:012x}", "wireless": i >= wired, "hub": True} for i in range(wired + air)]
    nodes, patches = fleet([*rows, {"id": "aaaaaaaaaaaa", "wireless": bool(air)}])
    assert len(nodes.saved()) == wired + air
    assert [n.id for n in nodes.saved() if n.is_hub] == [nodes.last_hub()] == [rows[0]["id"]]
    nodes.apply(PORT, hello(), 100)
    if air:
        nodes.apply(PORT, wire.Relayed(CHILD, hello(CHILD)), 100)
    with pytest.raises(ValueError, match=reason):
        nodes.save(CHILD if air else BOARD, name="", ble=False, led=None)
    assert not patches


def test_ack_before_identity_and_independent_health_counters():
    nodes, _ = fleet()
    nodes.apply(PORT, wire.Ack(17, "HELLO", "ok", ""), 100)
    nodes.apply(PORT, hello(), 101)
    nodes.apply(PORT, wire.Status(20, 5000, 3, 1500, 8, 2, 6, 4, 51000, "run"), 102)
    nodes.apply(PORT, wire.Frame("S", (), False, None, None), 103)
    nodes.apply(PORT, wire.Ack(21, "PLAN", "err", "country"), 104)
    node, = nodes.snapshot()
    assert ScannerNode.from_json(node.to_json()) == node
    assert node.link_state == "ready"
    h = node.health
    assert (h.sweeps, h.networks, h.devices, h.run_state) == (3, 8, 2, "run")
    assert (h.seq_lost, h.board_dropped, h.bad_lines, h.late) == (2, 6, 1, 0)
    assert h.plan_state == "rejected:country" and h.last_acks["HELLO"]["at"] == 100
    nodes.apply(PORT, wire.Ack(22, "PLAN", "ok", "5"), 105)
    assert nodes.snapshot()[0].health.plan_version == 5
    nodes.apply(PORT, wire.Status(0, 100, 0, 0, 0, 0, 0, 0, 51000, "idle"), 106)
    assert not nodes.snapshot()[0].health.last_acks


def test_relay_uses_child_clock_and_route_and_skips_late_reports():
    nodes, _ = fleet()
    nodes.apply(PORT, hello(), 100)
    nodes.apply(PORT, wire.Ack(1, "HELLO", "ok", ""), 100)
    nodes.apply(PORT, wire.Member(2, CHILD, "up", 0, -66, 2, 0, BOARD, 1), 101)
    nodes.apply(PORT, wire.Relayed(CHILD, hello(CHILD)), 101)
    history = FixHistory()
    history.add(Fix(101, 42, -71, 12, 4, None, 1.2, None, "3d", 7, "gpsd", True))
    history.add(Fix(116, 43, -70, 13, 1, None, 2, None, "3d", 7, "gpsd", True))
    hub, seen = FieldHub(), []
    hub.subscribe("observation", seen.append)
    publisher = feed.build(SimpleNamespace(hub=hub, service={"position": history}.get))
    for seq, age in enumerate((15000, 15001)):
        record = wire.Relayed(CHILD, wire.WifiSeen(seq, age, MAC, -48, 1, 2412, 3, 4, 4, 2, "Lab"))
        origin = nodes.apply(PORT, record, 117)
        publisher.on_record(origin, record, 117)
    sighting, = seen
    assert Observation.from_json(sighting.to_json()) == sighting
    assert (sighting.heard_at, sighting.lat, sighting.accuracy_m) == (102, 42, 60)
    assert sighting.source.air and (sighting.source.id, sighting.source.via) == (CHILD, BOARD)
    assert sighting.auth == "[WPA2-PSK-CCMP][WPS][ESS]"
    parent, child = nodes.snapshot()
    assert parent.health.seq_lost == child.health.seq_lost == 0
    assert (child.health.late, child.link_rssi, child.hops) == (1, -66, 1)


def test_usb_ble_without_a_fix_keeps_old_reports_but_ignores_invalid_signal():
    hub, seen = FieldHub(), []
    hub.subscribe("observation", seen.append)
    publisher = feed.NodeFeed(hub, None)
    for signal in ("127", "-85"):
        fields = ("1", "16000", MAC, "1", signal, "03", "002a", "546167ff00")
        publisher.on_record(BOARD, wire.Frame("B", fields, True, None, 1), 100)
    sighting, = seen
    assert (sighting.kind, sighting.address_type, sighting.mfgr_id) == ("ble", "random", 42)
    assert (sighting.name, sighting.name_hex) == ("Tag\ufffd", "546167ff00")
    assert sighting.heard_at == 84 and sighting.lat is sighting.accuracy_m is None


def test_lights_and_slots():
    expected = {
        "c3": ("none", "gpio,8,1", "ws2812,8"),
        "c5": ("none", "gpio,27,1", "gpio,28", "ws2812,27"),
        "c6": ("none", "gpio,15,1", "ws2812,8"),
        "s3": ("none", "gpio,21,1", "ws2812,38", "ws2812,48"),
    }
    expected["stamp-c5"] = expected["c5-8mb"] = expected["c5"]
    for board, choices in expected.items():
        assert registry.light_choices(board) == choices
    assert registry.light_choices("unknown") == ()
    assert "pairing button" in registry.light_warning("stamp-c5", "gpio,28")
    assert not registry.light_warning("c5", "gpio,28")
    nodes, _ = fleet([dict(id=BOARD), dict(id=CHILD, wireless=True)])
    slots = nodes.slots()
    assert (slots.total, slots.wired, slots.wireless) == (2, 1, 1)


def test_restore_row_once_and_leave_a_new_hub_alone():
    nodes, patches = fleet()
    nodes.save(BOARD, name="West", ble=True, led=None)
    nodes.set_light(BOARD, "gpio,8,1")
    nodes.set_hub(BOARD)
    original = patches[-1]
    nodes.remove(BOARD)
    mark = nodes.removal().mark
    nodes.restore(mark)
    assert original == patches[-1] and nodes.removal() is None
    with pytest.raises(registry.Superseded, match="saved again"):
        nodes.restore(mark)
    nodes.remove(BOARD)
    mark = nodes.removal().mark
    nodes.save(CHILD, name="East", ble=False, led=None)
    nodes.set_hub(CHILD)
    nodes.restore(mark)
    assert nodes.last_hub() == CHILD
    assert [n.id for n in nodes.saved() if n.is_hub] == [CHILD]
    assert nodes.saved()[-1].led == registry._light("gpio,8,1")


def test_superseded_mark_save_hub_and_restart():
    nodes, _ = fleet([dict(id=BOARD), dict(id=CHILD)])
    nodes.apply(PORT, hello(), 0)
    nodes.remove(CHILD)
    mark = nodes.removal().mark
    nodes.remove(BOARD)
    with pytest.raises(registry.Superseded, match="Another board"):
        nodes.restore(mark)
    mark = nodes.removal().mark
    nodes.set_hub(BOARD)
    with pytest.raises(registry.Superseded, match="saved again"):
        nodes.restore(mark)
    nodes.remove(BOARD)
    mark = nodes.removal().mark
    nodes.save(BOARD, name="New", ble=False, led=None)
    with pytest.raises(registry.Superseded, match="saved again"):
        nodes.restore(mark)
    with pytest.raises(registry.Superseded, match="Nothing to undo"):
        fleet()[0].restore(mark)


@pytest.mark.parametrize("wireless,limit", [(False, 8), (True, 17)])
def test_restore_needs_room(wireless, limit):
    rows = [dict(id=f"{i:012x}", wireless=wireless) for i in range(limit)]
    nodes, patches = fleet([dict(id=BOARD, wireless=wireless)])
    nodes.remove(BOARD)
    mark = nodes.removal().mark
    patches.append({"scanners": {"nodes": rows}})
    with pytest.raises(ValueError, match=f"At most {limit}"):
        nodes.restore(mark)
    assert nodes.removal().mark == mark and patches[-1]["scanners"]["nodes"] == rows
