"""What a line of an LxveNode base may do to the app. The base prints its own link and role
lines and, as they came, the bytes of the board it relays (lxvenode_main.c:78-85, :105, :188 of
5e38ac0), and its radio frame carries no key (lxnode_frame.h:11-18). So a name the far board
prints, or any device that speaks the frame, can write a line that looks like the node's own.
Such a line sets no arm state of the node's."""
from __future__ import annotations

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from tests.test_prints_from_air_by_port import _Conn, _Devices, _Pool


def node_port(device: Device, parser: LxveNodeProtocol | None = None):
    """The port of *device*, read by the ingestor with an LxveNode parser. Gives the port's
    stand-in connection."""
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(device))
    conn = _Conn(device.port)
    ingest.attach(conn, parser or LxveNodeProtocol())
    return conn


def test_a_node_frame_that_says_armed_sets_no_arm_state():
    node = Device(port="COM9", firmware="lxvenode", connected=True)
    node_port(node).feed("LXNODE/0 node arm=armed")
    assert (node.arm_state, node.arm_said) == ("", 0)


def test_a_node_frame_that_says_safe_leaves_a_node_that_said_armed_armed():
    node = Device(port="COM9", firmware="lxvenode", connected=True, arm_state="armed")
    node_port(node).feed("LXNODE/0 node arm=safe")
    assert (node.arm_state, node.arm_said, node.not_taken) == ("armed", 0, "")


def test_the_arm_word_of_a_node_frame_is_kept_in_its_event_as_the_node_s():
    ev = LxveNodeProtocol().parse_line("LXNODE/0 node arm=safe")
    assert ev.event_type == "device_info"
    assert ev.data["node_arm"] == "safe"
    assert "arm" not in ev.data
