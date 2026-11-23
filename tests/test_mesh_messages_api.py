"""Meshtastic messages in the real app, over the real hub with boards that are stand-ins.

Each board is a connection the test drives: the hub's own Meshtastic backend is fed the frames a
node sends. No port is opened. A write the app makes goes through the device manager, whose
``send_bytes`` notes each write with its origin before the real one runs.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import mesh_messages  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.lifecycle import CallbackScope  # noqa: E402
from src.protocols import meshtastic_proto as mp  # noqa: E402
from src.protocols.stream_framer import StreamFramer  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.test_mesh_status_api import _float  # noqa: E402
from tests.test_meshtastic_hub_wireup import _bare_hub, _plug  # noqa: E402

PORT = "COM-MESH"
PEER = 0x1BA746AC


def a_text(text, *, sender=PEER, to=mp.BROADCAST_NUM, channel=0, packet_id=7):
    """A text packet as a node hands it to the app."""
    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, text.encode("utf-8"))
    packet = (mp.field_fixed32(1, sender) + mp.field_fixed32(2, to) + mp.field_varint(3, channel)
              + mp.field_bytes(4, data) + mp.field_fixed32(6, packet_id) + _float(8, 6.25)
              + mp.field_varint(12, (1 << 64) - 90))
    return StreamFramer.frame(mp.field_bytes(2, packet))


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app around the real hub. It keeps the message list the app made."""

    def __init__(self, monkeypatch, request):
        self.stores = []
        made = self.stores

        class Kept(mesh_messages.MeshMessages):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                made.append(self)

        monkeypatch.setattr(mesh_messages, "MeshMessages", Kept)
        self.hub = _bare_hub(request)
        self.scope = CallbackScope()
        request.addfinalizer(self.scope.close)
        self.records = Records()
        self.app, sio = create_app(self.hub.dm, FlashEngine(), self.hub.bus, self.hub.pool,
                                   audit=self.records, lifecycle=self.scope)
        self.app.config["cc_hub"] = self.hub
        self.events = []
        sio.emit = lambda name, payload=None, **_how: self.events.append((name, payload))
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
            session["user"] = "admin"

    @property
    def store(self):
        (store,) = self.stores
        return store


@pytest.fixture
def rig(monkeypatch, tmp_path, request):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    return Rig(monkeypatch, request)


# -- the bus -----------------------------------------------------------------------------------


def test_the_app_makes_one_message_list_and_it_keeps_what_the_node_hands_in(rig):
    conn = _plug(rig.hub, PORT)
    conn.feed(a_text("hello mesh"))
    kept = rig.store.messages(PORT)
    assert kept["kept"] == 1
    (message,) = kept["messages"]
    assert (message["text"], message["from_num"], message["direction"]) == (
        "hello mesh", PEER, "in")
    assert (message["rx_snr"], message["rx_rssi"], message["packet_id"]) == (6.25, -90, 7)


def the_list(rig, port=PORT):
    response = rig.client.get("/api/mesh/messages", query_string={"port": port})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()


def test_the_list_of_a_port_is_read_oldest_first_with_its_counts(rig):
    conn = _plug(rig.hub, PORT)
    for n, text in enumerate(["first", "second", "third"], start=1):
        conn.feed(a_text(text, packet_id=n))
    r = the_list(rig)
    assert [m["text"] for m in r["messages"]] == ["first", "second", "third"]
    assert {key: r[key] for key in ("port", "limit", "kept", "not_kept")} == {
        "port": PORT, "limit": 1000, "kept": 3, "not_kept": 0}
    assert r == rig.store.messages(PORT)


def test_a_port_the_app_knows_with_no_message_has_an_empty_list(rig):
    _plug(rig.hub, PORT)
    assert the_list(rig) == {"port": PORT, "messages": [], "limit": 1000, "kept": 0,
                             "not_kept": 0}


def test_a_port_the_app_does_not_know_is_refused_as_the_other_routes_refuse_it(rig):
    _plug(rig.hub, PORT)
    response = rig.client.get("/api/mesh/messages", query_string={"port": "COM-NOWHERE"})
    assert response.status_code == 400
    assert response.get_json() == {"error": "Unknown/unregistered port: COM-NOWHERE"}
    for query in ({}, {"port": ""}):
        response = rig.client.get("/api/mesh/messages", query_string=query)
        assert response.status_code == 400
        assert response.get_json() == {"error": "port is required"}


def test_the_list_needs_a_signed_in_session(rig):
    _plug(rig.hub, PORT)
    response = rig.app.test_client().get("/api/mesh/messages", query_string={"port": PORT})
    assert response.status_code == 401


def test_after_the_app_closes_a_message_is_no_longer_kept(rig):
    conn = _plug(rig.hub, PORT)
    conn.feed(a_text("before", packet_id=1))
    rig.scope.close()
    conn.feed(a_text("after", packet_id=2))
    assert [m["text"] for m in rig.store.messages(PORT)["messages"]] == ["before"]
