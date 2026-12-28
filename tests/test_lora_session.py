import gzip
import json
import struct
import sys
from dataclasses import replace
from queue import Empty, Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import self_update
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


def test_transmit_hook_waits_for_an_idle_active_turn(listener, monkeypatch):
    service, _, radio, frames, _ = listener
    clock = Mock(return_value=100)
    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=clock, time=session.time.time))
    offered = Queue()
    receive = radio.receive

    def advance(timeout):
        if radio.receive.call_count == 1:
            return RxFrame(b"busy", -80, 1)
        if radio.receive.call_count == 2:
            clock.return_value = 130
            return None
        clock.return_value = 131
        return receive(timeout)

    def ready(device, turn, remaining):
        service.set_transmit_hook(None)
        offered.put((device, turn, remaining))

    radio.receive = Mock(side_effect=advance)
    service.set_transmit_hook(ready)
    frames.put(None)
    status = service.start(None, {"country": "US"})
    device, turn, remaining = offered.get(timeout=2)
    assert device is radio and turn == status["turns"][1] and remaining == 29
    assert radio.configure.call_count == 2
    assert service.status()["packets"] == 1


def test_echo_reaches_packet_subscribers_but_not_chat(listener, monkeypatch):
    service, ctx, _, frames, _ = listener
    packets = Queue()
    ctx.hub.subscribe("mesh_packet", packets.put)
    channel = next(iter(session.meshtastic_air._PUBLIC_HASHES))
    monkeypatch.setattr(session.meshtastic_air, "_decrypt", lambda *_: b"\x08\x01\x12\x05hello")
    service.start(None, {"country": "US", "networks": ["meshtastic"]})
    service.remember_sent("meshtastic", "0000004d00000001")
    for packet_id in (1, 2):
        raw = struct.pack("<IIIBBxB", 42, 77, packet_id, 0x20, channel, 0xab)
        frames.put(RxFrame(raw + b"body", -90, 3))
        packet = packets.get(timeout=2)
        if packet_id == 1:
            assert packet.decoded["relay"] == "ab" and not service.chat().rows
    assert service.status()["incoming"] == 1
    assert service.chat().rows[0]["text"] == "hello"

    service.stop()
    service.start(None, {"country": "US", "networks": ["meshcore"]})
    text = {"id": "0000004d00000001", "text": "hello"}
    monkeypatch.setattr(session.meshcore, "_public_text", lambda _: text)
    frame = RxFrame(b"\x15\x42\x11\x22\x33\x44body", -90, 3)
    frames.put(frame)
    packets.get(timeout=2)
    assert service.status()["incoming"] == 1
    text["id"] = "0123456789abcdef"
    service.remember_sent("meshcore", text["id"])
    frames.put(frame)
    assert packets.get(timeout=2).decoded["relay"] == "3344"
    assert service.status()["incoming"] == 1


def test_drive_waits_then_keeps_unplaced_sightings(listener):
    service, ctx, _, frames, position = listener
    nodes = Queue()
    ctx.hub.subscribe("mesh_node", nodes.put)
    request = {"country": "US", "networks": ["meshtastic"]}
    hook = Mock()
    service.set_transmit_hook(hook)
    frames.put(None)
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
    hook.assert_not_called()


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


def test_a_missing_usb_library_is_said_where_the_radio_would_be(listener, monkeypatch):
    service, _, radio, *_ = listener
    plain = "USB radios need the optional PyUSB package."
    request = {"radio_id": "lora:1-4", "country": "US", "networks": ["meshtastic"]}
    monkeypatch.setitem(sys.modules, "usb", None)
    kind = ["source"]
    monkeypatch.setattr(self_update, "installed_kind", lambda: kind[0])

    def said(platform):
        with monkeypatch.context() as system:
            system.setattr(sys, "platform", platform)
            return service.status()

    # Idle is not a fault, and Setup is named only in the copy Setup installed.
    assert said("linux")["ok"] and said("linux")["reason"] == plain
    assert said("win32")["reason"] == plain
    kind[0] = "onedir"
    assert said("linux")["reason"] == plain
    assert said("win32")["reason"] == (
        "USB radio support is not installed here. Run Setup again and tick USB radio support.")
    kind[0] = "source"

    def no_library(device, owner):
        raise session.radios.RadioOpenError("missing")

    monkeypatch.setattr(session.radios, "open_radio", no_library)
    assert service.start(None, request) == {"ok": False, "reason": plain}

    # A drive waits for a radio that cannot come: the reason is the library, not the wait.
    with monkeypatch.context() as unplugged:
        unplugged.setattr(session.radios, "list_radios", lambda: [])
        assert service.start(7, {"country": "US", "networks": ["meshtastic"]})["reason"] == plain
        unplugged.setattr(session, "find_spec", lambda name: object())
        assert service.status()["reason"] == "waiting for radio"
        service.stop()

    monkeypatch.setattr(session.radios, "open_radio", lambda device, owner: radio)
    assert service.start(None, request)["reason"] == ""
    service.stop()
    monkeypatch.setattr(session, "find_spec", lambda name: object())
    assert service.status()["reason"] == ""


def test_a_library_fault_is_named_with_setup_only_where_setup_installed(listener, monkeypatch):
    service, *_ = listener
    library = ("USB radios need the libusb 1.0 library, and it was not found on this computer. "
               "Add it, then restart Cyber Controller.")
    damaged = "PyUSB is installed here but could not be loaded. Install it again."
    by_setup = ("USB radio support could not be loaded. "
                "Run Setup again and tick USB radio support.")
    monkeypatch.setattr(session, "find_spec", lambda name: object())
    for fault, platform, kind, said in (
            ("backend", "win32", "source", library), ("backend", "linux", "onedir", library),
            ("backend", "win32", "onedir", library + " Setup does not install it."),
            ("broken", "win32", "source", damaged), ("broken", "linux", "onedir", damaged),
            ("broken", "win32", "onedir", by_setup)):
        with monkeypatch.context() as system:
            system.setattr(session.radios, "library_fault", lambda: fault)
            system.setattr(sys, "platform", platform)
            system.setattr(self_update, "installed_kind", lambda: kind)
            assert session._no_usb() == service.status()["reason"] == said


@pytest.mark.parametrize("reason, said", [
    ("backend", "USB radios need the libusb 1.0 library, and it was not found on this computer. "
                "Add it, then restart Cyber Controller."),
    ("driver", "This computer has no driver that lets the app open the radio. "
               "On Windows, bind the WinUSB driver to it, then refresh."),
    ("unsupported", "This USB adapter did not answer as a LoRa radio."),
])
def test_an_open_that_fails_says_why_in_a_sentence(listener, monkeypatch, reason, said):
    service, *_ = listener
    monkeypatch.setattr(session, "find_spec", lambda name: object())
    monkeypatch.setattr(session.radios, "library_fault",
                        lambda: "backend" if reason == "backend" else "")
    monkeypatch.setattr(self_update, "installed_kind", lambda: "source")

    def failing(device, owner):
        raise session.radios.RadioOpenError(reason)

    monkeypatch.setattr(session.radios, "open_radio", failing)
    request = {"radio_id": "lora:1-4", "country": "US", "networks": ["meshtastic"]}
    assert service.start(None, request) == {"ok": False, "reason": said}


@pytest.mark.parametrize("fault, said", [("backend", "libusb 1.0 library"),
                                         ("broken", "could not be loaded"), ("", "absent")])
def test_a_start_with_nothing_listed_names_the_library_and_a_drive_still_waits(
        listener, monkeypatch, fault, said):
    service, *_ = listener
    monkeypatch.setattr(session, "find_spec", lambda name: object())
    monkeypatch.setattr(session.radios, "library_fault", lambda: fault)
    monkeypatch.setattr(session.radios, "list_radios", lambda: [])
    request = {"country": "US", "networks": ["meshtastic"]}
    for radio_id in ("auto", "lora:1-4"):
        refused = service.start(None, dict(request, radio_id=radio_id))
        assert not refused["ok"] and said in refused["reason"]
    assert service.start(7, request)["running"]
