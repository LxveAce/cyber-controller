import gzip
import json
import struct
from dataclasses import replace
from queue import Empty, Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.lora import files, session
from src.core.lora.sx1262 import RxFrame


@pytest.fixture
def listener(monkeypatch):
    frames = Queue()

    def receive(timeout):
        try:
            return frames.get(timeout=timeout)
        except Empty:
            return None

    radio = Mock(receive=receive)
    info = {"port": "1-2", "bus": 1, "address": 4}
    monkeypatch.setattr(session.radios, "list_radios", lambda: [info])
    monkeypatch.setattr(session.radios, "open_radio", lambda device, owner: radio)
    ctx = SimpleNamespace(hub=FieldHub(), event_bus=Mock(), load_settings=lambda: {},
                          service=Mock(return_value=Mock()))
    position = Mock()
    position.current.return_value = None
    position.status.return_value = {}
    service = session.LoraService(object(), position, ctx)
    try:
        yield service, ctx, radio, frames, position
    finally:
        service.close()


def test_public_feed_and_stop(listener, monkeypatch):
    service, ctx, radio, frames, _ = listener
    packets = Queue()
    ctx.hub.subscribe("mesh_packet", packets.put)
    assert not service.start(None, {"country": "?"})["ok"]
    assert not service.start(None, {"country": "US", "radio_id": "other"})["ok"]
    request = {"radio_id": "lora:1-4", "country": "US", "networks": ["meshtastic"]}
    assert service.start(None, request)["ok"]
    assert service.start(None, {})["running"]
    assert service.radio() is radio
    radio.configure.assert_called_once()

    channel = next(iter(session.meshtastic_air._PUBLIC_HASHES))
    monkeypatch.setattr(session.meshtastic_air, "_decrypt", lambda *_: b"\x08\x01\x12\x05hello")
    for flags in (0x21, 0x31):
        raw = struct.pack("<IIIBB2x", 42, 77, 1, flags, channel) + b"body"
        frames.put(RxFrame(raw, -91, 1.25))
        packet = packets.get(timeout=2)
        assert packet.kind == "Message" and "hello" not in str(packet.to_json())
    assert service.nodes().rows[0]["heard"] == 1
    assert service.packets(0, 1).rows[0]["kind"] == "Message"
    assert service.packets(2).rows == []
    message, = service.chat().rows
    assert (message["text"], message["to"]) == ("hello", "0000002a")
    service.stop()
    radio.close.assert_called_once()
    ctx.service.return_value.cancel_all.assert_called_once()
    assert not service.chat().rows and service.radio() is None


def test_drive_waits_then_keeps_unplaced_sightings(listener):
    service, ctx, _, frames, position = listener
    nodes = Queue()
    ctx.hub.subscribe("mesh_node", nodes.put)
    request = {"country": "US", "networks": ["meshtastic"]}
    assert service.start("trip", request)["waiting_for_fix"]
    assert service.radio() is None
    position.current.return_value = Fix(1, 12, 13, None, None, None, None, 5,
                                       "3d", 8, "gpsd", True)
    for flags, strength in ((0x40, -60), (0x21, -80), (0x21, -95), (0x21, -55)):
        if strength == -55:
            position.current.return_value = None
        raw = struct.pack("<IIIBB2x", 42, 77, 1, flags, 0) + b"x"
        frames.put(RxFrame(raw, strength, 1))
        node = nodes.get(timeout=2)
    assert node.heard == 4
    assert node.best.lat is None and node.best.rssi == -55
    assert node.closest.rssi == -80 and node.furthest.rssi == -95
    assert node.closest.lat == 12


def test_companion_cap_and_unsubscribe(listener):
    service, ctx, *_ = listener
    published = []
    ctx.hub.subscribe("mesh_node", published.append)
    topic, callback = ctx.event_bus.subscribe.call_args.args
    assert topic == "mesh.node"
    callback(topic, {"num": 42, "long_name": "Trail", "last_heard": 1234})
    peer, = published
    assert (peer.origin, peer.node_id, peer.name) == ("companion", "0000002a", "Trail")
    for index in range(1, 20_002):
        service._companion(replace(peer, node_id=f"{index:08x}"))
    assert service.status()["nodes"] == 20_000
    assert service.status()["dropped"] == 1
    callback(topic, {"num": 42, "last_heard": 1235})
    assert service.nodes(20_001, 1).rows[0]["heard"] == 3
    service.close()
    ctx.event_bus.unsubscribe.assert_called_once_with(topic, callback)


def test_operator_uplink_is_separate_from_mesh():
    feed = session._Feed()
    turn = session.plans.plan_for("US", ["lorawan"])[-1]
    frame = RxFrame(bytes.fromhex("400000002600000000000000"), -90, 3)
    packet, peer = feed.receive(frame, turn, 1234, None, False)
    assert packet.network == "lorawan" and packet.decoded["net_id"] == "000013"
    assert feed.operators["000013"].confirmed and peer is None


def test_mesh_files_round_trip_and_skip_damage(monkeypatch):
    turn = session.plans.plan_for("US", ["meshcore"])[0]
    advert = {"node": "a1" * 8, "name": "Roof, east", "position": (51, -1), "hops": 0}
    monkeypatch.setattr(session.meshcore, "decode", lambda _: advert)
    fix = Fix(1234, 50, -2, None, None, None, None, 6, "3d", 8, "gpsd", True)
    _, peer = session._Feed().receive(RxFrame(b"\x11\0x", -95, 2.5), turn, 1234, fix, False)
    saved = files.write_mesh_files([peer], ["MeshCore Public", "LoRaWAN"], "trip")
    doc = json.loads(gzip.decompress(saved["trip.mesh.json.gz"]))
    assert doc["format"] == "quartermaster-mesh-1" and doc["listened"] == ["MeshCore Public"]
    doc["nodes"].append(dict(doc["nodes"][0], heard=False))
    restored, = files.read_mesh_gz(gzip.compress(json.dumps(doc).encode()))
    assert restored.closest == peer.closest and restored.reported["lat"] == 51
    summary, = files.read_mesh_csv(saved["trip.mesh.csv"].decode() + "broken\n")
    assert summary.name == peer.name and summary.closest.lat == 50
    with pytest.raises(ValueError):
        files.read_mesh_gz(gzip.compress(b"{}"))
