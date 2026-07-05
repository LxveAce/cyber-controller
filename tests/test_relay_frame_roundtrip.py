"""The relay converts between base64 serial lines and raw ESP-NOW frames without opening the sealed
payload. These tests use the host crypto and simulate the conversions in
firmware/relay/relay.ino. They do not run the firmware.
"""
import base64

import pytest

from src.core import node_crypto as nc

KEY = bytes(range(32))
NODE_ID = 7


def test_downlink_host_line_decodes_to_a_frame_the_node_unseals():
    sealer = nc.FrameSealer(KEY, NODE_ID)
    frame = sealer.seal(b"scanap")
    host_line = base64.b64encode(frame).decode("ascii")

    raw = base64.b64decode(host_line, validate=True)
    assert raw == frame
    assert len(raw) <= nc.ESP_NOW_MTU                     # fits a single ESP-NOW frame

    node_frame, plaintext = nc.unseal(KEY, raw, replay=nc.ReplayWindow())
    assert plaintext == b"scanap" and node_frame.node_id == NODE_ID


def test_uplink_node_frame_encodes_to_a_line_the_host_unseals():
    sealer = nc.FrameSealer(KEY, NODE_ID)
    frame = sealer.seal(b"AP found: 00:11:22:33:44:55")

    host_line = base64.b64encode(frame).decode("ascii")
    raw = base64.b64decode(host_line, validate=True)
    _, plaintext = nc.unseal(KEY, raw, replay=nc.ReplayWindow())
    assert plaintext == b"AP found: 00:11:22:33:44:55"


def test_broadcast_downlink_is_safe_wrong_key_drops():
    # The relay broadcasts each downlink, so a different node key must fail to open it.
    frame = nc.FrameSealer(KEY, NODE_ID).seal(b"reboot")
    other_key = bytes([0xAA]) * 32
    with pytest.raises(nc.AuthenticationError):
        nc.unseal(other_key, frame, replay=nc.ReplayWindow())


def test_max_plaintext_frame_exactly_fills_the_espnow_budget():
    pt = b"x" * nc.max_plaintext(nc.ESP_NOW_MTU)
    frame = nc.FrameSealer(KEY, NODE_ID).seal(pt)
    assert len(frame) == nc.ESP_NOW_MTU                   # largest single-frame payload fits, no fragmentation
