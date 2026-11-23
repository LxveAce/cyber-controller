"""The host's NodeLink against a model of the node sketch, over a stand-in relay (W1.0).

test_node_contract.py holds the frame, with one raw key on both ends. Here the host's real NodeLink
talks to tests/node_firmware_model.py through a relay that moves base64 lines, as
firmware/relay/relay.ino does, and the keys are the ones each end really uses. Today no message gets
through in either direction, because the keys differ: NodeLink derives two keys from a node's key by
HKDF-SHA256 and the sketch seals and opens with the raw key.

No port is opened and nothing is sent over the air.
"""
from __future__ import annotations

import base64
import binascii
import os

import pytest

from src.core import node_crypto as nc
from src.core import node_link, nodes_controller
from src.core.device_manager import DeviceManager
from src.core.node_link import NodeLink
from src.core.nodes_controller import NodesController
from src.core.serial_handler import ConnectionState
from tests.node_firmware_model import NodeFirmwareModel

NODE_ID = 1


class RelayToNode:
    """The gateway a NodeLink holds, with a relay behind it and a node at the far end. The relay
    does what relay.ino does: it decodes a line from the host into a frame for the air and drops
    what is not base64 or not a frame (43-51), and it encodes a frame from the air into a line for
    the host (32-41)."""

    port = "relay"
    is_connected = True
    state = ConnectionState.CONNECTED

    def __init__(self, node: NodeFirmwareModel) -> None:
        self._node = node
        self._line_callbacks = []

    def on_line(self, cb) -> None:
        self._line_callbacks.append(cb)

    def remove_line_callback(self, cb) -> None:
        self._line_callbacks.remove(cb)

    def write(self, line: str) -> None:
        try:
            frame = base64.b64decode(line, validate=True)
        except binascii.Error:
            return
        if not frame or len(frame) > nc.ESP_NOW_MTU:
            return
        for wire in self._node.receive(frame):
            self.from_the_air(wire)

    def from_the_air(self, frame: bytes) -> None:
        line = base64.b64encode(frame).decode("ascii")
        for cb in list(self._line_callbacks):
            cb(line)


class Ends:
    """A host link and a node that hold the same key, joined by a relay, and what the host heard."""

    def __init__(self) -> None:
        self.key = os.urandom(32)
        self.node = NodeFirmwareModel(self.key, NODE_ID)
        self.relay = RelayToNode(self.node)
        self.link = NodeLink(self.relay, self.key, NODE_ID, epoch=1)
        self.heard: list[str] = []
        self.link.on_line(self.heard.append)

    def host_to_node(self, command: str = "ping") -> None:
        self.link.write(command)

    def node_to_host(self) -> None:
        self.relay.from_the_air(self.node.online())

    def host_key(self, label: bytes) -> bytes:
        return node_link._derive_dir_key(self.key, label, NODE_ID)


@pytest.fixture
def ends() -> Ends:
    return Ends()


def test_a_command_from_the_host_does_not_reach_the_node(ends):
    ends.host_to_node("ping")
    assert ends.node.commands == []
    assert ends.heard == []


def test_a_line_from_the_node_does_not_reach_the_hosts_subscribers(ends):
    ends.node_to_host()
    assert ends.heard == []
    assert ends.link.authenticated_at is None


def test_the_keys_differ_so_nothing_gets_through(ends):
    """The reason for both tests above, in the test's own words: the host seals with a key derived
    from the node's key and the node opens with the node's key as it is, and the other way round.
    Each end is asked for the key it really holds. The comparisons are made before the assertions,
    so that a failure prints no key."""
    host_seals_with = ends.link._sealer._key
    host_opens_with = ends.link._open_key
    node_uses = ends.node.key
    host_seals_with_the_nodes_key = host_seals_with == node_uses
    host_opens_with_the_nodes_key = host_opens_with == node_uses
    host_uses_one_key_both_ways = host_seals_with == host_opens_with
    assert not host_seals_with_the_nodes_key
    assert not host_opens_with_the_nodes_key
    assert not host_uses_one_key_both_ways


def test_the_relay_and_the_model_work_when_the_keys_are_the_ones_each_end_opens_with(ends):
    """Without this the two tests above could be passing because the stand-ins are broken."""
    raw_command = nc.FrameSealer(ends.key, NODE_ID, epoch=1).seal(b"ping")
    ends.relay.write(base64.b64encode(raw_command).decode("ascii"))
    assert ends.node.commands == [b"ping"]

    from_node = nc.FrameSealer(ends.host_key(node_link._LABEL_NODE_TO_HOST), NODE_ID, epoch=1)
    ends.relay.from_the_air(from_node.seal(b"online"))
    assert ends.heard == ["online"]
    assert ends.link.authenticated_at is not None


# ── the reason the app gives and what the two ends do cannot drift apart ─────────────────────────
def ends_agree() -> bool:
    """Whether a command reaches the node and a line from the node reaches the host."""
    pair = Ends()
    pair.host_to_node()
    pair.node_to_host()
    return bool(pair.node.commands) and "online" in pair.heard


def test_the_app_gives_the_firmware_reason_exactly_while_the_two_ends_disagree():
    """When a change to the sketch or to NodeLink makes the ends agree, this fails until the reason
    that the node firmware does not use the app's keys is taken out of REASONS."""
    given = nodes_controller.KEYS_DIFFER in nodes_controller.REASONS
    assert given == (not ends_agree())
    why = NodesController(DeviceManager()).readiness()["why"]
    assert (nodes_controller.KEYS_DIFFER in why) == given


def test_the_two_ends_do_agree_when_the_host_uses_the_nodes_key_as_it_is(monkeypatch):
    """The check above is not vacuous: it sees the ends agree once the host does not derive."""
    monkeypatch.setattr(node_link, "_derive_dir_key", lambda key, label, node_id: bytes(key))
    assert ends_agree()
