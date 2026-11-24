"""The node list of a connected Meshtastic node, in the real app over the real hub.

The hub's own backend is fed the frames a node sends after the config request. Rows carry a
position and channels carry a key, as a node sends them, and no answer may hold either.
"""
from __future__ import annotations

import json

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
           battery=None, voltage=None, hops=None, mqtt=False, node_id=None):
    """A NodeInfo as a node sends it, with a position and an altitude."""
    user = (mp.field_bytes(1, (node_id or mp.node_id_str(num)).encode())
            + mp.field_bytes(2, long_name.encode())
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


# -- what another radio sends -------------------------------------------------------------------


def strict_json(text):
    """What a page's JSON reader reads: NaN and infinity are no JSON."""
    def refuse(token):
        raise ValueError(f"{token} is not JSON")

    return json.loads(text, parse_constant=refuse)


def the_list_as_a_page_reads_it(client):
    response = client.get("/api/mesh/nodes")
    assert response.status_code == 200
    return strict_json(response.get_data(as_text=True))


@pytest.mark.parametrize("snr", [float("nan"), float("inf"), float("-inf")])
def test_a_signal_that_is_no_number_is_none_and_the_answer_is_json(mesh_app, snr):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), others=[a_node(PEER, "Hill Relay", "HR", snr=snr, hops=2)])
    (near,) = [n for n in the_list_as_a_page_reads_it(client)["nodes"] if n["num"] == PEER]
    assert (near["snr_db"], near["hops_away"], near["long_name"]) == (None, 2, "Hill Relay")
    status = client.get("/api/mesh/status")
    assert strict_json(status.get_data(as_text=True))["mesh"] == {
        "nodes_known": 1, "heard_directly": 0}


def _row_of(client, num):
    (row,) = [n for n in the_list_as_a_page_reads_it(client)["nodes"] if n["num"] == num]
    return row


def test_a_node_that_sends_numbers_and_names_out_of_range_is_given_with_none_for_each(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), others=[
        a_node(PEER, "L" * 257, "HR", hops=256, snr=6.5),
        a_node(FAR, "Far", "S" * 257),
        a_node(0x2222, "Id", "ID", node_id="!" + "f" * 256)])
    near, far, odd = (_row_of(client, num) for num in (PEER, FAR, 0x2222))
    assert (near["long_name"], near["hops_away"], near["snr_db"]) == (None, None, 6.5)
    assert (far["short_name"], far["long_name"]) == (None, "Far")
    assert (odd["node_id"], odd["short_name"]) == (None, "ID")


def test_a_name_of_the_longest_length_and_hops_of_the_most_are_given(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), others=[a_node(PEER, "L" * 256, "HR", hops=255),
                                           a_node(FAR, "Far", "S" * 256)])
    near, far = _row_of(client, PEER), _row_of(client, FAR)
    assert (near["long_name"], near["hops_away"], far["short_name"]) == ("L" * 256, 255, "S" * 256)


def test_a_channel_named_at_length_is_given_with_no_name(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"), others=[a_keyed_channel(1, "C" * 257, 2)])
    channel = the_list_as_a_page_reads_it(client)["channels"][1]
    assert channel == {"index": 1, "name": None, "role": "SECONDARY"}


def _row(num, *, battery=None, heard=0, own=False):
    return {"num": num, "node_id": mp.node_id_str(num), "long_name": "Own" if own else "Far",
            "short_name": "O", "hw_model": None, "role": None, "snr": None, "last_heard": heard,
            "battery": battery, "voltage": None, "hops_away": None, "via_mqtt": False,
            "is_local": own}


class _Hub:
    """A hub that holds one node's snapshot, with the rows in the order they are given."""

    def __init__(self, *rows):
        self.rows = list(rows)

    def mesh_ports(self):
        return ["COM-MESH"]

    def mesh_snapshot(self, port):
        return {"my_node_num": 7, "config_complete": True, "retired": False,
                "config_status": {"state": "ready", "inventory_stale": False,
                                  "resync_required": False, "inventory_confirmed": True},
                "transport_status": {"bound": True, "retired": False, "cleanup_pending": False,
                                     "input_lost": False},
                "nodes": self.rows, "channels": [], "last_word_epoch": 1}


@pytest.mark.parametrize("heard, said", [
    (1_700_000_000, 1_700_000_000), (0, None), (None, None), (float("nan"), None),
    (float("inf"), None), (-5, None), (1 << 32, None), (True, None), ("later", None)])
def test_the_time_a_node_was_heard_is_a_whole_second_in_range_or_none(heard, said):
    from src.ui.web.mesh_status_api import nodes_for

    answer = nodes_for(_Hub(_row(7, own=True), _row(9, heard=heard)), None, now=10)
    assert answer["nodes"][1]["last_heard_epoch"] == said


def test_the_status_reads_the_owners_row_wherever_it_stands_in_the_list():
    from src.ui.web.mesh_status_api import status_for

    hub = _Hub(_row(9, battery=10), _row(7, battery=80, own=True))
    answer = status_for(hub, None, now=10)
    assert (answer["identity"]["num"], answer["battery"]["percent"]) == (7, 80)


def test_a_row_the_mapper_cannot_read_is_an_unread_status_and_not_a_server_error(monkeypatch):
    from src.ui.web import mesh_status_api

    def fails(_node):
        raise ValueError("a row of another shape")

    monkeypatch.setattr(mesh_status_api, "node_to_readings", fails)
    answer = mesh_status_api.status_for(_Hub(_row(7, own=True)), None, now=10)
    assert (answer["available"], answer["reason"]) == (False, "provider-error")
