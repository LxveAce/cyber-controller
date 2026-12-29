"""One odd value from a radio or a device costs nothing but itself.

Each test hands one value the app takes as it comes to the path a person uses, and checks that
the path returns, carries the value as it does today, and still handles the next good value.
"""

import struct
import sys
import time
from functools import reduce
from operator import xor
from queue import Empty, Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from src.core import tool_process
from src.core.field.hub import FieldHub
from src.core.hostradio import deepscan
from src.core.lora import session
from src.core.lora.sx1262 import RxFrame
from src.core.qmnode import registry, wire

ODD = "abcdef000001"
GOOD = "abcdef000002"


def _hello_line(node_id, *, firmware="1.2.0", chip="1.0", board="c3"):
    body = f"H,1,{node_id},{firmware},{chip},4,0,{board},wifi,US,0,idle"
    return f"@{body}*{reduce(xor, body.encode('ascii'), 0):02X}\n"


def _registries(odd_line):
    saved = {"scanners": {"nodes": [{"id": ODD, "name": "", "ble": False},
                                    {"id": GOOD, "name": "", "ble": False}]}}
    found = registry.NodeRegistry(lambda: {}, Mock())
    kept = registry.NodeRegistry(lambda: saved, Mock())
    for nodes in (found, kept):
        for port, line in (("COM8", odd_line), ("COM9", _hello_line(GOOD))):
            frame = wire.parse(line)
            assert frame is not None and frame.sum_ok
            nodes.apply(port, frame, time.time())
    return found.found(), kept.saved()


def test_an_unlisted_board_does_not_empty_the_scanner_lists():
    for nodes in _registries(_hello_line(ODD, board="s2")):
        by_id = {node.id: node for node in nodes}
        assert set(by_id) == {ODD, GOOD}
        assert by_id[ODD].link_state == "unsupported"
        assert by_id[ODD].board == "s2"
        assert by_id[GOOD].board == "c3"


@pytest.mark.parametrize("word", ["firmware", "chip"])
def test_a_long_firmware_or_chip_word_does_not_empty_the_scanner_lists(word):
    # The chip word must read as digits, a dot and digits to pass the wire.
    long = "1." + "0" * 63
    for nodes in _registries(_hello_line(ODD, **{word: long})):
        by_id = {node.id: node for node in nodes}
        assert set(by_id) == {ODD, GOOD}
        assert getattr(by_id[ODD], word) == long


def _probe(sender, elements):
    radiotap = bytes.fromhex("00000800") + bytes(4)
    header = (bytes.fromhex("4000" "0000") + b"\xff" * 6 + bytes.fromhex(sender.replace(":", ""))
              + b"\xff" * 6 + bytes(2))
    raw = radiotap + header + bytes.fromhex("0000") + elements
    return "\t".join(("1700000000", "0x04", "FF:FF:FF:FF:FF:FF", sender, "FF:FF:FF:FF:FF:FF",
                      "2412", "-50", "", "0", raw.hex()))


def test_a_probe_with_many_vendor_elements_keeps_its_event(monkeypatch):
    vendors = [bytes.fromhex("0050f204000000") + bytes([n]) for n in range(9)]
    crowded = _probe("70:C9:4E:00:00:01", b"".join(b"\xdd\x08" + v for v in vendors))
    plain = _probe("70:C9:4E:00:00:02", b"")
    fingerprint = ",".join("221:" + v.hex() for v in vendors)
    assert len(fingerprint) > 160
    script = (f"import time\nprint({crowded!r}, flush=True)\nprint({plain!r}, flush=True)\n"
              "time.sleep(1.5)\n")
    owned_tree = tool_process.OwnedTree
    # The capture tool is the fake: a child that prints what tshark would print.
    monkeypatch.setattr(deepscan.tool_process, "OwnedTree",
                        lambda argv, env, *, own: owned_tree([sys.executable, "-c", script], None))
    monkeypatch.setattr(deepscan.service._owners, "claim", lambda radio, owner: None)
    monkeypatch.setattr(deepscan._Listener, "mode", lambda self: SimpleNamespace(name="managed"))
    monkeypatch.setattr(deepscan._Listener, "restore",
                        lambda self, *calls: self.release("verified"))
    hub = FieldHub()
    events = []
    hub.subscribe("frame", events.append)
    scan = deepscan.DeepScan(SimpleNamespace(hub=hub))
    worker = deepscan._Listener(dict(interface="wlan1", bands=["2.4"]), [])
    scan._run(worker, "tshark", None)
    assert worker.error == "Capture process stopped"
    assert worker.frames == 2
    probes = [event for event in events if event.rule == "probe"]
    assert [event.address for event in probes] == ["70:C9:4E:00:00:01", "70:C9:4E:00:00:02"]
    assert probes[0].detail["fingerprint"] == fingerprint
    assert probes[1].detail["fingerprint"] == ""


def _advert(key, position=None):
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    stamp = struct.pack("<I", 1700000000)
    app = b""
    if position is not None:
        app = bytes([0x11]) + struct.pack("<ii", *(round(v * 1_000_000) for v in position))
    signature = key.sign(public + stamp + app)
    # A flooded advert with an empty path.
    return RxFrame(bytes([0x11, 0x00]) + public + stamp + signature + app, -90.0, 4.0)


@pytest.fixture
def listener(monkeypatch):
    frames = Queue()

    def receive(timeout):
        try:
            return frames.get(timeout=timeout)
        except Empty:
            return None

    radio = Mock(receive=receive)
    monkeypatch.setattr(session.radios, "list_radios",
                        lambda: [{"port": "1-2", "bus": 1, "address": 4}])
    monkeypatch.setattr(session.radios, "open_radio", lambda device, owner: radio)
    position = Mock()
    position.current.return_value = None
    position.status.return_value = {}
    ctx = SimpleNamespace(hub=FieldHub(), event_bus=Mock(), load_settings=lambda: {},
                          service=Mock(return_value=Mock()))
    service = session.LoraService(object(), position, ctx)
    try:
        yield service, ctx.hub, frames
    finally:
        service.close()


def test_a_reported_position_keeps_the_listener_listening(listener):
    service, hub, frames = listener
    packets, peers = Queue(), Queue()
    hub.subscribe("mesh_packet", packets.put)
    hub.subscribe("mesh_node", peers.put)
    assert service.start(None, {"country": "US", "networks": ["meshcore"]})["ok"]

    frames.put(_advert(Ed25519PrivateKey.generate(), position=(1.5, 2.5)))
    packet = packets.get(timeout=2)
    peer = peers.get(timeout=2)
    assert tuple(packet.decoded["position"]) == (1.5, 2.5)
    assert peer.reported == {"lat": 1.5, "lon": 2.5, "time": packet.time_utc}

    frames.put(_advert(Ed25519PrivateKey.generate()))
    after = packets.get(timeout=2)
    assert after.kind == "Advert" and "position" not in after.decoded
    assert service.status()["running"]

