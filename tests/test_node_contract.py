"""The frame the node firmware speaks, held against the host's frame code (W1.0).

firmware/node/node.ino can't be compiled here, so tests/node_firmware_model.py mirrors it rule by
rule, and these tests prove that a command and a reply in the sketch's frame survive intact through
the host's node_crypto, that replays and stale counters are dropped, and that a frame under the
wrong key is rejected. They hold the frame format and not the keys: both ends here use one raw key,
as the sketch does, and the host's NodeLink does not (see test_node_firmware_agreement.py).
"""
import struct

import pytest

from src.core import node_crypto as nc
from tests.node_firmware_model import NodeFirmwareModel as NodeModel

HOST_KEY = bytes(range(32))     # the key the host's frame code and the model share in these tests
NODE_ID = 1


def test_host_command_reaches_the_node():
    host = nc.FrameSealer(HOST_KEY, NODE_ID)
    node = NodeModel(HOST_KEY, NODE_ID)
    assert node.open(host.seal(b"ping")) == b"ping"


def test_node_reply_reaches_the_host():
    node = NodeModel(HOST_KEY, NODE_ID)
    win = nc.ReplayWindow()
    _, pt = nc.unseal(HOST_KEY, node.seal(b"node 1: pong"), replay=win)
    assert pt == b"node 1: pong"


def test_node_drops_a_replayed_command():
    host = nc.FrameSealer(HOST_KEY, NODE_ID)
    node = NodeModel(HOST_KEY, NODE_ID)
    wire = host.seal(b"reboot")
    assert node.open(wire) == b"reboot"                  # first delivery accepted
    with pytest.raises(nc.ReplayError):
        node.open(wire)                                  # exact replay rejected


def test_node_drops_an_out_of_order_older_command():
    host = nc.FrameSealer(HOST_KEY, NODE_ID)
    node = NodeModel(HOST_KEY, NODE_ID)
    w1 = host.seal(b"first")
    w2 = host.seal(b"second")
    assert node.open(w2) == b"second"                    # newer counter accepted first
    with pytest.raises(nc.ReplayError):
        node.open(w1)                                     # older counter now rejected


def test_node_rejects_a_frame_under_the_wrong_key():
    attacker = nc.FrameSealer(bytes([0xAA]) * 32, NODE_ID)
    node = NodeModel(HOST_KEY, NODE_ID)
    with pytest.raises(nc.AuthenticationError):
        node.open(attacker.seal(b"reboot"))              # wrong key -> tag fails -> dropped


# What the sketch does that a reader would not expect, held in the model so that the tests across it
# and the host's NodeLink say what the sketch says.
def _header_of(wire: bytes) -> tuple[int, int, int]:
    node_id, epoch, counter = struct.unpack(">HIQ", wire[1:15])
    return node_id, epoch, counter


def test_node_seals_at_the_epoch_after_the_stored_one_and_counts_up():
    node = NodeModel(HOST_KEY, NODE_ID, stored_epoch=4)
    assert _header_of(node.seal(b"a")) == (NODE_ID, 5, 0)
    assert _header_of(node.seal(b"b")) == (NODE_ID, 5, 1)


def test_node_forgets_what_it_heard_when_it_boots():
    host = nc.FrameSealer(HOST_KEY, NODE_ID)
    wire = host.seal(b"reboot")
    assert NodeModel(HOST_KEY, NODE_ID).open(wire) == b"reboot"
    assert NodeModel(HOST_KEY, NODE_ID).open(wire) == b"reboot"      # a new boot takes it again


def test_node_takes_a_command_whole_so_ping_with_a_line_ending_is_not_ping():
    node = NodeModel(HOST_KEY, NODE_ID)
    assert node.reply_to(b"ping") == "node 1: pong"
    assert node.reply_to(b"ping\n") == "node 1: ran 'ping\n'"
    assert node.reply_to(b"reboot") == "node 1: ran 'reboot'"


def test_node_answers_a_command_and_drops_a_frame_it_cannot_open_without_a_word():
    host = nc.FrameSealer(HOST_KEY, NODE_ID)
    node = NodeModel(HOST_KEY, NODE_ID)
    replies = node.receive(host.seal(b"ping"))
    assert len(replies) == 1
    assert nc.unseal(HOST_KEY, replies[0])[1] == b"node 1: pong"
    assert node.commands == [b"ping"]
    assert node.receive(nc.FrameSealer(bytes([0xAA]) * 32, NODE_ID).seal(b"ping")) == []
    assert node.receive(nc.FrameSealer(HOST_KEY, NODE_ID + 1).seal(b"ping")) == []
    assert node.receive(b"short") == []
    assert node.commands == [b"ping"]


def test_node_refuses_to_seal_more_than_one_frame_holds():
    node = NodeModel(HOST_KEY, NODE_ID)
    assert len(node.seal(b"x" * nc.max_plaintext(nc.ESP_NOW_MTU))) == nc.ESP_NOW_MTU
    with pytest.raises(ValueError):
        node.seal(b"x" * (nc.max_plaintext(nc.ESP_NOW_MTU) + 1))
