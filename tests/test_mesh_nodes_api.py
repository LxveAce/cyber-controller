"""The node list of a connected Meshtastic node, in the real app over the real hub.

The hub's own backend is fed the frames a node sends after the config request. Rows carry a
position and channels carry a key, as a node sends them, and no answer may hold either.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.protocols import meshtastic_proto as mp  # noqa: E402
from src.protocols.stream_framer import StreamFramer  # noqa: E402
from tests import test_mesh_api  # noqa: E402
from tests.test_mesh_api import CHOOSE, NO_NODE, NOT_A_MESH_PORT  # noqa: E402
from tests.test_mesh_status_api import (  # noqa: E402
    OWN,
    STILL_SENDING,
    _burst,
    _float,
    _keys_and_strings,
)
from tests.test_meshtastic_hub_wireup import _plug  # noqa: E402

mesh_app = test_mesh_api.mesh_app

PEER, FAR = 0x1BA746AC, 0x0000BEEF
LAT, LON, ALT = 407_000_000, -740_000_000, 1234
KEY = b"\x5a" * 16
NOTES = [
    "snr_db is the signal of the last packet the node heard from that node, on its last hop.",
    "last_heard_epoch is by the node's own clock, and is none when the node has no time.",
]


def a_node(num, long_name, short_name, *, hw=43, role=None, snr=None, last_heard=None,
           battery=None, voltage=None, hops=None, mqtt=False):
    """A NodeInfo as a node sends it, with a position and an altitude."""
    user = (mp.field_bytes(1, mp.node_id_str(num).encode()) + mp.field_bytes(2, long_name.encode())
            + mp.field_bytes(3, short_name.encode()))
    if hw is not None:
        user += mp.field_varint(5, hw)
    if role is not None:
        user += mp.field_varint(7, role)
    position = (mp.field_fixed32(1, LAT) + mp.field_fixed32(2, LON & 0xFFFFFFFF)
                + mp.field_varint(3, ALT))
    info = mp.field_varint(1, num) + mp.field_bytes(2, user) + mp.field_bytes(3, position)
    if snr is not None:
        info += _float(4, snr)
    if last_heard is not None:
        info += mp.field_fixed32(5, last_heard)
    metrics = b""
    if battery is not None:
        metrics += mp.field_varint(1, battery)
    if voltage is not None:
        metrics += _float(2, voltage)
    if metrics:
        info += mp.field_bytes(6, metrics)
    if mqtt:
        info += mp.field_varint(8, 1)
    if hops is not None:
        info += mp.field_varint(9, hops)
    return StreamFramer.frame(mp.field_bytes(4, info))


def a_keyed_channel(index, name, role):
    settings = mp.field_bytes(2, KEY) + mp.field_bytes(3, name.encode())
    channel = mp.field_varint(1, index) + mp.field_bytes(2, settings) + mp.field_varint(3, role)
    return StreamFramer.frame(mp.field_bytes(10, channel))


OWN_ROW = a_node(OWN, "Base Station", "BASE", battery=101, voltage=4.5, last_heard=0)
NEAR = a_node(PEER, "Hill Relay", "HR", hw=9, role=2, snr=6.75, last_heard=1_700_000_123,
              battery=85, voltage=3.5, hops=0)
RELAYED = a_node(FAR, "Far Away", "FAR", hw=None, role=0, snr=-11.5, hops=3, mqtt=True)
CHANNELS = [a_keyed_channel(1, "Friends", 2), a_keyed_channel(2, "Unused", 0),
            a_keyed_channel(3, "", 2)]


def _nodes(client, query=""):
    response = client.get("/api/mesh/nodes" + query)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()


def test_a_node_alone_lists_itself(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), own=OWN_ROW)
    r = _nodes(client)
    assert (r["available"], r["port"], r["my_node_num"]) == (True, "COM-MESH", OWN)
    assert r["nodes"] == [{
        "num": OWN, "node_id": mp.node_id_str(OWN), "long_name": "Base Station",
        "short_name": "BASE", "hardware": "HELTEC_V3", "role": None, "hops_away": None,
        "via_mqtt": False, "snr_db": None, "last_heard_epoch": None,
        "battery": {"state": "external", "percent": None, "voltage": 4.5}, "is_local": True}]
    assert r["channels"] == [{"index": 0, "name": "LongFast", "role": "PRIMARY"}]
    assert r["notes"] == NOTES
    assert _nodes(client, "?port=") == r              # an empty port is no port


def test_each_field_of_a_node_heard_directly_and_of_one_relayed(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), own=OWN_ROW, others=[NEAR, RELAYED])
    own, far, near = _nodes(client, "?port=COM-MESH")["nodes"]     # its own first, then by number
    assert own["is_local"] is True and own["num"] == OWN
    assert near == {
        "num": PEER, "node_id": "!1ba746ac", "long_name": "Hill Relay", "short_name": "HR",
        "hardware": "RAK4631", "role": "ROUTER", "hops_away": 0, "via_mqtt": False,
        "snr_db": 6.75, "last_heard_epoch": 1_700_000_123,
        "battery": {"state": "percent", "percent": 85, "voltage": 3.5}, "is_local": False}
    assert far == {
        "num": FAR, "node_id": "!0000beef", "long_name": "Far Away", "short_name": "FAR",
        "hardware": None, "role": "CLIENT", "hops_away": 3, "via_mqtt": True,
        "snr_db": -11.5, "last_heard_epoch": None,
        "battery": {"state": "unknown", "percent": None, "voltage": None}, "is_local": False}


def test_only_the_active_channels_are_listed(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), others=CHANNELS)
    assert _nodes(client)["channels"] == [
        {"index": 0, "name": "LongFast", "role": "PRIMARY"},
        {"index": 1, "name": "Friends", "role": "SECONDARY"},
        {"index": 3, "name": "", "role": "SECONDARY"}]


def test_no_answer_holds_a_position_an_altitude_or_a_key(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), own=OWN_ROW, others=[NEAR, RELAYED, *CHANNELS])
    _plug(hub, "COM-LATE")                        # still sending: the other answers
    answers = [_nodes(client, "?port=COM-MESH"), _nodes(client), _nodes(client, "?port=COM-LATE"),
               _nodes(client, "?port=COM-NOWHERE")]
    row = hub.mesh_snapshot("COM-MESH")["nodes"][1]                  # the rows carry them
    assert (row["latitude"], row["longitude"], row["altitude"]) == (40.7, -74.0, ALT)
    for answer in answers:
        tokens = [token.lower() for token in _keys_and_strings(answer)]
        for word in ("latitude", "longitude", "altitude", "position", "gps", "psk", "key",
                     KEY.decode().lower()):
            assert not any(word in token for token in tokens), (word, answer)
        assert not {40.7, -74.0, ALT} & set(_numbers(answer)), answer


def _numbers(answer):
    if isinstance(answer, dict):
        return [n for value in answer.values() for n in _numbers(value)]
    if isinstance(answer, list):
        return [n for value in answer for n in _numbers(value)]
    return [answer] if isinstance(answer, (int, float)) and not isinstance(answer, bool) else []


def test_the_port_is_chosen_as_for_the_status(mesh_app):
    app, client, hub = mesh_app
    r = _nodes(client)
    assert (r["available"], r["reason"], r["message"]) == (False, "no-mesh-node", NO_NODE)
    assert "nodes" not in r
    _burst(_plug(hub, "COM-B"))
    _plug(hub, "COM-A")
    r = _nodes(client)
    assert (r["reason"], r["message"], r["ports"]) == ("port-required", CHOOSE, ["COM-A", "COM-B"])
    assert "nodes" not in r and "port" not in r
    r = client.get("/api/mesh/nodes", query_string={"port": "<b>COM-X</b>"})
    assert r.get_json()["reason"] == "not-a-mesh-port"
    assert r.get_json()["message"] == NOT_A_MESH_PORT
    assert "COM-X" not in r.get_data(as_text=True) and "COM-B" not in r.get_data(as_text=True)
    assert _nodes(client, "?port=COM-B")["available"] is True
    del app.config["cc_hub"]
    assert _nodes(client)["reason"] == "no-mesh-node"


def test_a_node_still_sending_its_list_gives_no_list(mesh_app):
    _, client, hub = mesh_app
    _plug(hub, "COM-MESH")
    r = _nodes(client)
    assert (r["available"], r["port"], r["reason"], r["message"]) == (
        False, "COM-MESH", "owner-not-admitted", STILL_SENDING)
    assert "nodes" not in r and "channels" not in r


def test_the_list_needs_a_signed_in_session_and_writes_nothing(mesh_app):
    app, client, hub = mesh_app
    conn = _plug(hub, "COM-MESH")
    _burst(conn)
    written = list(conn.written)
    assert app.test_client().get("/api/mesh/nodes").status_code == 401
    _nodes(client)
    assert client.post("/api/mesh/nodes").status_code in (400, 405)
    assert conn.written == written
