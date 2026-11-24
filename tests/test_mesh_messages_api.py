"""Meshtastic messages in the real app, over the real hub with boards that are stand-ins.

Each board is a connection the test drives: the hub's own Meshtastic backend is fed the frames a
node sends. No port is opened. A write the app makes goes through the device manager, whose
``send_bytes`` notes each write with its origin before the real one runs.
"""
from __future__ import annotations

import base64
import json

import pytest

pytest.importorskip("flask")

from src.core import mesh_messages  # noqa: E402
from src.core.device_manager import Origin, PortGated  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.lifecycle import CallbackScope  # noqa: E402
from src.protocols import meshtastic_proto as mp  # noqa: E402
from src.protocols.stream_framer import StreamFramer  # noqa: E402
from src.security.audit_trail import AuditTrail  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.held_clock import HeldClock  # noqa: E402
from tests.test_mesh_messages import an_event  # noqa: E402
from tests.test_mesh_nodes_api import (  # noqa: E402
    ALT,
    KEY,
    LAT,
    LON,
    a_keyed_channel,
    a_node,
    strict_json,
)
from tests.test_mesh_status_api import (  # noqa: E402
    OWN,
    _burst,
    _channel_frame,
    _float,
    _node_frame,
)
from tests.test_meshtastic_hub_wireup import _bare_hub, _plug  # noqa: E402

PORT = "COM-MESH"
PEER = 0x1BA746AC
TOKEN = {"X-CSRF-Token": "tok"}
SENT = "Sent to the node. The mesh does not confirm delivery."
NOT_KNOWN = "The app cannot tell whether the message reached the node."
NAME_THE_NODE = "Name the node by its id, such as !043ae298."
NAME_THE_CHANNEL = "Name the channel by its number, such as 0."


def a_text(text, *, sender=PEER, to=mp.BROADCAST_NUM, channel=0, packet_id=7, snr=6.25):
    """A text packet as a node hands it to the app."""
    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, text.encode("utf-8"))
    packet = (mp.field_fixed32(1, sender) + mp.field_fixed32(2, to) + mp.field_varint(3, channel)
              + mp.field_bytes(4, data) + mp.field_fixed32(6, packet_id) + _float(8, snr)
              + mp.field_varint(12, (1 << 64) - 90))
    return StreamFramer.frame(mp.field_bytes(2, packet))


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app around the real hub. It keeps the message list the app made."""

    def __init__(self, monkeypatch, request, clock=None, audit=None):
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
                                   audit=self.records if audit is None else audit,
                                   lifecycle=self.scope, clock=clock)
        self.app.config["cc_hub"] = self.hub
        self.events = []
        self.sio = sio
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

    def ready(self, port=PORT, *, others=()):
        """A node on *port* that told the app its settings: itself, a neighbour heard
        directly, a node of number 3, the primary channel 0 and the secondary channel 1."""
        conn = _plug(self.hub, port)
        _burst(conn, others=[_node_frame(PEER, "Hill Relay", hops=0), _node_frame(3, "Low"),
                             _channel_frame(1, "Friends", 2), *others])
        self.writes = Writes(self.hub.dm)
        return conn

    def send(self, headers=TOKEN, **body):
        return self.client.post("/api/mesh/messages", json={"port": PORT, **body},
                                headers=headers)


class Writes:
    """Stands in the place of the device manager's ``send_bytes``. It notes each write with its
    origin, then raises what a test says or makes the real write."""

    def __init__(self, dm):
        self.real, self.tried, self.raises = dm.send_bytes, [], None
        dm.send_bytes = self

    def __call__(self, port, conn, payload, *, origin):
        self.tried.append((port, conn, payload, origin))
        if self.raises is not None:
            raise self.raises
        self.real(port, conn, payload, origin=origin)


def a_rig(monkeypatch, tmp_path, request, clock=None, audit=None):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    return Rig(monkeypatch, request, clock, audit)


@pytest.fixture
def rig(monkeypatch, tmp_path, request):
    return a_rig(monkeypatch, tmp_path, request)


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
    assert {key: r[key] for key in ("port", "limit", "kept", "dropped")} == {
        "port": PORT, "limit": 1000, "kept": 3, "dropped": 0}
    assert r == rig.store.messages(PORT)


def test_a_list_that_let_messages_go_says_how_many_in_words(rig):
    _plug(rig.hub, PORT)
    for _ in range(1000 + 1234):
        rig.store.heard(an_event(port=PORT, packet_id=0))
    r = the_list(rig)
    assert (r["kept"], r["dropped"], r["limit"]) == (1000, 1234, 1000)
    assert r["message"] == (
        "The list holds the 1,000 newest messages of this port. 1,234 older ones have gone from "
        "it since it was last cleared.")
    assert {key: value for key, value in r.items() if key != "message"} == rig.store.messages(PORT)


def test_the_words_of_one_message_that_went_name_the_limit_of_the_list(rig):
    conn = _plug(rig.hub, PORT)
    rig.store.limit = 2
    for n in (1, 2):
        conn.feed(a_text("text", packet_id=n))
    assert "message" not in the_list(rig)
    conn.feed(a_text("text", packet_id=3))
    assert the_list(rig)["message"] == (
        "The list holds the 2 newest messages of this port. 1 older one has gone from it since "
        "it was last cleared.")
    clear(rig, port=PORT, confirm=True)
    assert "message" not in the_list(rig)


def test_a_port_the_app_knows_with_no_message_has_an_empty_list(rig):
    _plug(rig.hub, PORT)
    assert the_list(rig) == {"port": PORT, "messages": [], "limit": 1000, "kept": 0,
                             "dropped": 0}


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


@pytest.mark.parametrize("snr", [float("nan"), float("inf"), float("-inf")])
def test_a_signal_that_is_no_number_is_kept_as_none_and_every_answer_is_json(rig, snr):
    conn = _plug(rig.hub, PORT)
    conn.feed(a_text("hello", snr=snr))
    response = rig.client.get("/api/mesh/messages", query_string={"port": PORT})
    (message,) = strict_json(response.get_data(as_text=True))["messages"]
    assert (message["rx_snr"], message["rx_rssi"], message["text"]) == (None, -90, "hello")
    ((name, payload),) = mesh_events(rig)
    assert name == "mesh_message" and strict_json(json.dumps(payload))["message"] == message
    assert rig.store.messages(PORT)["messages"] == [message]


def test_after_the_app_closes_a_message_is_no_longer_kept(rig):
    conn = _plug(rig.hub, PORT)
    conn.feed(a_text("before", packet_id=1))
    assert "mesh.text" in rig.hub.bus.topics
    rig.scope.close()
    assert "mesh.text" not in rig.hub.bus.topics
    conn.feed(a_text("after", packet_id=2))
    assert [m["text"] for m in rig.store.messages(PORT)["messages"]] == ["before"]


# -- a send ------------------------------------------------------------------------------------


def went_out(rig):
    """The one frame that was written, as the person's own, read back."""
    ((port, conn, frame, origin),) = rig.writes.tried
    assert (port, origin) == (PORT, Origin.PERSON)
    assert conn is rig.hub.dm.get_connection(PORT) and conn.written[-1] == frame
    (payload,) = StreamFramer().feed(frame)
    ((number, _, packet),) = list(mp.iter_fields(payload, strict=True))
    assert number == 1                                    # ToRadio.packet, and nothing else
    fields = {n: value for n, _, value in mp.iter_fields(packet, strict=True)}
    data = {n: value for n, _, value in mp.iter_fields(fields[4], strict=True)}
    assert sorted(fields) == [2, 3, 4] and data[1] == mp.TEXT_MESSAGE_APP
    return {"to": int.from_bytes(fields[2], "little"), "channel": fields[3],
            "text": data[2].decode("utf-8")}


def test_a_message_to_everyone_is_written_once_as_the_persons_own_send(rig):
    rig.ready()
    response = rig.send(text="hello mesh")
    assert response.status_code == 200
    r = response.get_json()
    assert (r["state"], r["words"]) == ("sent", SENT)
    message = r["message"]
    assert {key: message[key] for key in ("direction", "port", "text", "to_num", "to_id",
                                          "direct", "channel", "state")} == {
        "direction": "out", "port": PORT, "text": "hello mesh", "to_num": mp.BROADCAST_NUM,
        "to_id": "broadcast", "direct": False, "channel": 0, "state": "sent"}
    assert "words" not in message
    assert rig.store.messages(PORT)["messages"] == [message]
    assert went_out(rig) == {"to": mp.BROADCAST_NUM, "channel": 0, "text": "hello mesh"}


@pytest.mark.parametrize("to", ["!1ba746ac", "!1BA746AC", PEER])
def test_a_message_to_one_node_by_its_id_or_its_number_on_a_channel(rig, to):
    rig.ready()
    r = rig.send(text="just you", to=to, channel=1).get_json()
    assert (r["state"], r["message"]["to_id"], r["message"]["direct"]) == (
        "sent", "!1ba746ac", True)
    assert went_out(rig) == {"to": PEER, "channel": 1, "text": "just you"}


def test_a_write_that_fails_halfway_is_kept_as_not_known(rig):
    conn = rig.ready()
    before = list(conn.written)
    rig.writes.raises = OSError("the port went away")
    response = rig.send(text="maybe")
    assert response.status_code == 200
    r = response.get_json()
    assert (r["state"], r["words"], r["message"]["state"]) == ("uncertain", NOT_KNOWN, "uncertain")
    assert len(rig.writes.tried) == 1 and conn.written == before
    assert rig.store.messages(PORT)["kept"] == 1


def refused(rig, status=400, **body):
    """The answer to a send that is refused, after checking that nothing was written or kept."""
    response = rig.send(**body)
    assert response.status_code == status, response.get_json()
    assert rig.writes.tried == []
    assert rig.store.messages(PORT)["kept"] == 0
    return response.get_json()


@pytest.mark.parametrize("body, words", [
    ({"text": ""}, "Type a message first."),
    ({"text": " \n"}, "Type a message first."),
    ({}, "Type a message first."),
    ({"text": 5}, "Type a message first."),
    ({"text": "\U0001F600" * 58 + "ab"}, "A message holds at most 233 bytes. This one has 234."),
    ({"text": "hi \ud83d"}, "That text holds a character that cannot be sent."),
    ({"text": "hi", "channel": 2}, "Channel 2 is not set up on this node."),
    ({"text": "hi", "channel": -1}, "Channel -1 is not set up on this node."),
    ({"text": "hi", "to": "!12345678"}, "Node !12345678 is not in this node's list."),
    ({"text": "hi", "to": OWN}, "That is this node's own number."),
    ({"text": "hi", "to": 3}, "Node !00000003 cannot be written to."),
], ids=["empty", "blank", "no text", "text no string", "too long", "half an emoji",
        "channel not set up", "channel below 0", "node not listed", "own number", "node under 4"])
def test_each_refusal_of_the_core_is_said_in_its_words(rig, body, words):
    rig.ready()
    assert refused(rig, **body) == {"error": words + " Nothing was sent."}


def test_a_port_with_no_node_ready_is_refused_in_the_cores_words(rig):
    _plug(rig.hub, PORT, identify=False)
    _plug(rig.hub, "COM-LATE")                       # asks for the config, gets no answer
    rig.writes = Writes(rig.hub.dm)
    assert refused(rig, text="hi") == {
        "error": "This port has no Meshtastic node that the app has identified. Nothing was sent."}
    assert refused(rig, text="hi", port="COM-LATE") == {
        "error": "The node is still sending its settings and its node list. Nothing was sent."}


def test_an_app_with_no_hub_refuses_a_send_as_it_refuses_a_port_with_no_node(rig):
    rig.ready()
    del rig.app.config["cc_hub"]
    assert refused(rig, text="hi") == {
        "error": "This port has no Meshtastic node that the app has identified. Nothing was sent."}


def test_a_send_to_a_list_at_its_limit_goes_out_and_the_oldest_goes(rig):
    rig.ready()
    rig.store.limit = 2
    for n in (1, 2):
        rig.store.heard(an_event(port=PORT, packet_id=n))
    response = rig.send(text="one more")
    assert response.status_code == 200
    r = response.get_json()
    assert (r["state"], r["words"]) == ("sent", SENT)
    assert went_out(rig) == {"to": mp.BROADCAST_NUM, "channel": 0, "text": "one more"}
    kept = rig.store.messages(PORT)
    assert [m.get("packet_id") for m in kept["messages"]] == [2, None]
    assert kept["messages"][-1] == r["message"] and kept["dropped"] == 1


@pytest.mark.parametrize("erase_asked, words", [
    (False, f"{PORT} is waiting at its Dead Man's Switch prompt. Unlock the board first."),
    (True, f"{PORT} is asking for its password to confirm an erase. "
           "Restart the board to get its unlock prompt back."),
])
def test_a_board_at_its_gate_is_409_in_the_gates_words(rig, erase_asked, words):
    conn = rig.ready()
    before = list(conn.written)
    rig.writes.raises = PortGated(PORT, erase_asked=erase_asked)
    response = rig.send(text="hi")
    assert response.status_code == 409
    assert response.get_json() == {"error": words + " Nothing was sent.", "gated": True}
    assert conn.written == before and rig.store.messages(PORT)["kept"] == 0


def test_a_refusal_of_the_device_manager_that_is_not_the_gate_is_400(rig):
    from src.core.device_manager import SendRefused

    rig.ready()
    rig.writes.raises = SendRefused(f"The device on {PORT} has no byte channel.")
    response = rig.send(text="hi")
    assert response.status_code == 400
    assert response.get_json() == {
        "error": f"The device on {PORT} has no byte channel. Nothing was sent."}


@pytest.mark.parametrize("to", ["043ae298", "!43ae298", "!1ba746ac0", "!1ba746ag", "", " !1ba746ac",
                                "1ba746ac", "463947436", True, -1, 1 << 32, 1.5, [PEER],
                                {"num": PEER}])
def test_a_node_named_in_another_shape_is_refused(rig, to):
    rig.ready()
    assert refused(rig, text="hi", to=to) == {"error": NAME_THE_NODE}


@pytest.mark.parametrize("channel", ["1", True, 1.5, [1], {"index": 1}])
def test_a_channel_named_in_another_shape_is_refused(rig, channel):
    rig.ready()
    assert refused(rig, text="hi", channel=channel) == {"error": NAME_THE_CHANNEL}


def test_a_send_without_the_pages_token_is_refused_and_nothing_is_written(rig):
    rig.ready()
    refused(rig, 403, headers={}, text="hi")
    refused(rig, 403, headers={"X-CSRF-Token": "not-the-token"}, text="hi")
    response = rig.app.test_client().post("/api/mesh/messages", json={"port": PORT, "text": "hi"},
                                          headers=TOKEN)
    assert response.status_code == 401 and rig.writes.tried == []


def test_a_send_to_a_port_the_app_does_not_know_is_refused(rig):
    rig.ready()
    assert refused(rig, text="hi", port="COM-NOWHERE") == {
        "error": "Unknown/unregistered port: COM-NOWHERE"}
    assert refused(rig, text="hi", port=None) == {"error": "port is required"}


def test_a_send_past_the_limit_on_requests_is_refused(monkeypatch, tmp_path, request):
    clock = HeldClock()
    rig = a_rig(monkeypatch, tmp_path, request, clock)
    rig.ready()
    for _ in range(60):
        assert rig.send(text="").status_code == 400
    assert refused(rig, 429, text="hi") == {"error": "rate limited"}
    clock.now += 11
    assert rig.send(text="").status_code == 400


# -- delete one, clear all -----------------------------------------------------------------------


def two_messages(rig):
    conn = _plug(rig.hub, PORT)
    _plug(rig.hub, "COM-OTHER").feed(a_text("elsewhere", packet_id=9))
    conn.feed(a_text("first", packet_id=1))
    conn.feed(a_text("second", packet_id=2))
    return [m["id"] for m in rig.store.messages(PORT)["messages"]]


def delete(rig, message_id, port=PORT, headers=TOKEN):
    return rig.client.delete(f"/api/mesh/messages/{message_id}", query_string={"port": port},
                             headers=headers)


def texts(rig, port=PORT):
    return [m["text"] for m in rig.store.messages(port)["messages"]]


def test_a_message_that_is_there_is_deleted(rig):
    first, _ = two_messages(rig)
    response = delete(rig, first)
    assert (response.status_code, response.get_json()) == (200, {"deleted": True})
    assert texts(rig) == ["second"] and texts(rig, "COM-OTHER") == ["elsewhere"]


def test_a_message_that_is_not_there_is_404(rig):
    first, _ = two_messages(rig)
    elsewhere = rig.store.messages("COM-OTHER")["messages"][0]["id"]
    delete(rig, first)
    for message_id, port in ((first, PORT), ("999", PORT), (elsewhere, PORT), (first, "COM-GONE")):
        response = delete(rig, message_id, port)
        assert response.status_code == 404
        assert response.get_json() == {"error": "That message is not in the list."}
    assert texts(rig) == ["second"] and texts(rig, "COM-OTHER") == ["elsewhere"]


def test_a_message_of_a_board_that_is_gone_can_still_be_deleted(rig):
    gone = rig.store.heard(an_event(port="COM-GONE"))
    response = delete(rig, gone["id"], "COM-GONE")
    assert (response.status_code, response.get_json()) == (200, {"deleted": True})
    assert texts(rig, "COM-GONE") == []


def clear(rig, headers=TOKEN, **body):
    return rig.client.post("/api/mesh/messages/clear", json=body, headers=headers)


ASK = {"error": "confirm_required", "what": "clear-messages",
       "message": f"This removes every message of {PORT} from the app. "
                  "Send it again with confirm to go on."}


@pytest.mark.parametrize("confirm", [None, False, "true", 1, [True]])
def test_a_clear_that_does_not_say_it_is_meant_asks_and_removes_nothing(rig, confirm):
    two_messages(rig)
    body = {"port": PORT} if confirm is None else {"port": PORT, "confirm": confirm}
    response = clear(rig, **body)
    assert (response.status_code, response.get_json()) == (409, ASK)
    assert texts(rig) == ["first", "second"]


def test_a_clear_that_is_meant_removes_every_message_of_the_port_and_says_how_many(rig):
    two_messages(rig)
    response = clear(rig, port=PORT, confirm=True)
    assert (response.status_code, response.get_json()) == (200, {"removed": 2})
    assert rig.store.messages(PORT) == {"port": PORT, "messages": [], "limit": 1000, "kept": 0,
                                        "dropped": 0}
    assert texts(rig, "COM-OTHER") == ["elsewhere"]
    response = clear(rig, port="COM-GONE", confirm=True)
    assert (response.status_code, response.get_json()) == (200, {"removed": 0})


def test_a_clear_needs_a_port_a_session_and_the_pages_token(rig):
    two_messages(rig)
    for port in ("", None):
        response = clear(rig, port=port, confirm=True)
        assert (response.status_code, response.get_json()) == (400, {"error": "port is required"})
    assert clear(rig, headers={}, port=PORT, confirm=True).status_code == 403
    stranger = rig.app.test_client()
    assert stranger.post("/api/mesh/messages/clear", json={"port": PORT, "confirm": True},
                         headers=TOKEN).status_code == 401
    assert texts(rig) == ["first", "second"]


# -- the socket events -----------------------------------------------------------------------------


def mesh_events(rig):
    return [(name, payload) for name, payload in rig.events if name.startswith("mesh_")]


def test_each_message_that_comes_in_and_is_kept_goes_out_as_an_event(rig):
    conn = _plug(rig.hub, PORT)
    conn.feed(a_text("first", packet_id=1))
    conn.feed(a_text("first", packet_id=1))           # the same packet again
    conn.feed(a_text("second", packet_id=2))
    kept = rig.store.messages(PORT)["messages"]
    assert mesh_events(rig) == [("mesh_message", {"port": PORT, "message": kept[0]}),
                                ("mesh_message", {"port": PORT, "message": kept[1]})]


def test_a_message_that_comes_to_a_list_at_its_limit_is_kept_and_goes_out(rig):
    conn = _plug(rig.hub, PORT)
    rig.store.limit = 2
    for n, text in enumerate(["first", "second", "third"], start=1):
        conn.feed(a_text(text, packet_id=n))
    conn.feed(a_text("third", packet_id=3))           # a repeat of one it kept: no loss
    kept = rig.store.messages(PORT)
    assert [m["text"] for m in kept["messages"]] == ["second", "third"]
    assert kept["dropped"] == 1
    assert [name for name, _ in mesh_events(rig)] == [
        "mesh_message", "mesh_message", "mesh_message_dropped", "mesh_message"]
    newest = kept["messages"][-1]
    assert mesh_events(rig)[-1] == ("mesh_message", {"port": PORT, "message": newest})


def test_a_message_that_goes_from_the_list_to_make_room_goes_out_as_an_event(rig):
    conn = _plug(rig.hub, PORT)
    rig.store.limit = 2
    for n, text in enumerate(["first", "second", "third", "fourth"], start=1):
        conn.feed(a_text(text, packet_id=n))
    conn.feed(a_text("first", packet_id=1))           # a repeat of one that went: nothing
    events = mesh_events(rig)
    ids = [payload["message"]["id"] for name, payload in events if name == "mesh_message"]
    assert [name for name, _ in events] == [
        "mesh_message", "mesh_message", "mesh_message_dropped", "mesh_message",
        "mesh_message_dropped", "mesh_message"]
    assert events[2] == ("mesh_message_dropped", {"port": PORT, "id": ids[0], "dropped": 1})
    assert events[4] == ("mesh_message_dropped", {"port": PORT, "id": ids[1], "dropped": 2})
    assert [m["id"] for m in rig.store.messages(PORT)["messages"]] == ids[2:]


def test_a_send_that_makes_room_says_which_message_went_before_it_goes_out(rig):
    rig.ready()
    rig.store.limit = 1
    oldest = rig.store.heard(an_event(port=PORT, packet_id=1))
    sent = rig.send(text="hello").get_json()["message"]
    assert mesh_events(rig) == [
        ("mesh_message_dropped", {"port": PORT, "id": oldest["id"], "dropped": 1}),
        ("mesh_message", {"port": PORT, "message": sent})]


def test_a_page_that_cannot_be_told_of_a_message_that_went_changes_no_answer_and_no_event(rig):
    conn = rig.ready()
    rig.store.limit = 1
    rig.store.heard(an_event(port=PORT, packet_id=1))

    def emit(name, payload=None, **_how):
        if name == "mesh_message_dropped":
            raise RuntimeError("the socket is gone")
        rig.events.append((name, payload))

    rig.sio.emit = emit
    response = rig.send(text="it went")
    assert response.status_code == 200
    r = response.get_json()
    assert (r["state"], r["words"]) == ("sent", SENT)
    assert went_out(rig)["text"] == "it went"
    assert rig.store.messages(PORT)["messages"] == [r["message"]]
    assert rig.records.made == [("mesh_message_sent", {
        "user": "admin", "port": PORT, "channel": 0, "direct": False, "state": "sent"})]
    conn.feed(a_text("came in", packet_id=9))
    (arrived,) = rig.store.messages(PORT)["messages"]
    assert arrived["text"] == "came in"
    assert mesh_events(rig) == [("mesh_message", {"port": PORT, "message": r["message"]}),
                                ("mesh_message", {"port": PORT, "message": arrived})]


def test_a_message_that_went_out_goes_out_as_an_event_and_a_refused_one_does_not(rig):
    rig.ready()
    sent = rig.send(text="hello").get_json()["message"]
    rig.writes.raises = OSError("the port went away")
    maybe = rig.send(text="maybe").get_json()["message"]
    rig.send(text="")
    assert mesh_events(rig) == [("mesh_message", {"port": PORT, "message": sent}),
                                ("mesh_message", {"port": PORT, "message": maybe})]
    assert maybe["state"] == "uncertain"


def test_after_the_app_closes_no_message_goes_out(rig):
    conn = _plug(rig.hub, PORT)
    rig.scope.close()
    conn.feed(a_text("after"))
    assert mesh_events(rig) == []


# -- the activity log and the server's log ---------------------------------------------------------


def test_a_send_is_recorded_with_its_port_channel_and_kind_and_never_its_text(rig):
    rig.ready()
    rig.send(text="SECRET-WORDS everyone")
    rig.send(text="SECRET-WORDS for you", to="!1ba746ac", channel=1)
    rig.writes.raises = OSError("the port went away")
    rig.send(text="SECRET-WORDS maybe")
    rig.writes.raises = None
    rig.send(text="SECRET-WORDS " * 30)               # refused: no record
    rig.send(text="SECRET-WORDS", channel=2)          # refused: no record
    assert rig.records.made == [
        ("mesh_message_sent", {"user": "admin", "port": PORT, "channel": 0, "direct": False,
                               "state": "sent"}),
        ("mesh_message_sent", {"user": "admin", "port": PORT, "channel": 1, "direct": True,
                               "state": "sent"}),
        ("mesh_message_sent", {"user": "admin", "port": PORT, "channel": 0, "direct": False,
                               "state": "uncertain"})]
    assert "SECRET" not in repr(rig.records.made) and "1ba746ac" not in repr(rig.records.made)


def test_a_clear_is_recorded_with_its_port_and_count(rig):
    two_messages(rig)
    clear(rig, port=PORT)                             # not meant: no record
    clear(rig, port=PORT, confirm=True)
    clear(rig, port="COM-GONE", confirm=True)
    assert rig.records.made == [
        ("mesh_messages_cleared", {"user": "admin", "port": PORT, "count": 2}),
        ("mesh_messages_cleared", {"user": "admin", "port": "COM-GONE", "count": 0})]


def test_a_send_and_a_clear_reach_the_apps_activity_log_without_the_text_and_cut_at_its_limit(
        monkeypatch, tmp_path, request):
    trail = AuditTrail(tmp_path / "audit-trail.jsonl")
    rig = a_rig(monkeypatch, tmp_path, request, audit=trail)
    rig.ready()
    assert rig.send(text="SECRET-WORDS for you", to="!1ba746ac", channel=1).status_code == 200
    gone = "COM-GONE-" + "x" * 3000
    assert clear(rig, port=gone, confirm=True).get_json() == {"removed": 0}
    assert clear(rig, port=PORT, confirm=True).get_json() == {"removed": 1}
    assert [(entry.action, entry.details) for entry in trail.entries] == [
        ("mesh_message_sent", {"ip": "127.0.0.1", "user": "admin", "port": PORT, "channel": 1,
                               "direct": True, "state": "sent"}),
        ("mesh_messages_cleared", {"ip": "127.0.0.1", "user": "admin",
                                   "port": gone[:2000] + " [cut]", "count": 0}),
        ("mesh_messages_cleared", {"ip": "127.0.0.1", "user": "admin", "port": PORT,
                                   "count": 1})]
    assert trail.verify_integrity() == (True, -1)
    written = (tmp_path / "audit-trail.jsonl").read_text(encoding="utf-8")
    for private in ("SECRET", "1ba746ac", "Hill Relay"):
        assert private not in written


def test_no_text_of_a_message_reaches_the_servers_log(rig, caplog):
    caplog.set_level("DEBUG")
    conn = rig.ready()
    conn.feed(a_text("SECRET-WORDS in", packet_id=1))
    rig.send(text="SECRET-WORDS out")
    rig.send(text="SECRET-WORDS " * 30)
    rig.send(text="SECRET-WORDS \ud83d")
    rig.writes.raises = PortGated(PORT)
    rig.send(text="SECRET-WORDS gated")
    rig.writes.raises = OSError("the port went away")
    rig.send(text="SECRET-WORDS maybe")
    assert len(rig.store.messages(PORT)["messages"]) == 3
    assert "SECRET" not in caplog.text


def test_a_delete_needs_a_port_a_session_and_the_pages_token(rig):
    first, _ = two_messages(rig)
    for port in ("", None):
        response = delete(rig, first, port)
        assert (response.status_code, response.get_json()) == (400, {"error": "port is required"})
    assert delete(rig, first, headers={}).status_code == 403
    stranger = rig.app.test_client()
    assert stranger.delete(f"/api/mesh/messages/{first}", query_string={"port": PORT},
                           headers=TOKEN).status_code == 401
    assert texts(rig) == ["first", "second"]


# -- what no answer and no event holds -----------------------------------------------------------


def test_no_answer_and_no_event_of_the_routes_holds_a_position_an_altitude_or_a_key(rig):
    from tests.test_mesh_nodes_api import _numbers

    rig.ready(others=[a_node(0x77, "Out There", "OT", snr=3.5, hops=1),
                      a_keyed_channel(2, "Secret", 2)])
    row = next(r for r in rig.hub.mesh_snapshot(PORT)["nodes"] if r["num"] == 0x77)
    assert (row["latitude"], row["longitude"], row["altitude"]) == (40.7, -74.0, ALT)
    rig.store.limit = 2                               # so that one message goes, and says so
    answers = []

    def got(response):
        answers.append(response.get_data(as_text=True))

    got(rig.client.get("/api/mesh/status"))
    got(rig.client.get("/api/mesh/nodes"))
    got(rig.send(text="to everyone"))
    got(rig.send(text="to you", to=0x77, channel=2))
    rig.writes.raises = PortGated(PORT)
    got(rig.send(text="gated"))
    rig.writes.raises = OSError("the port went away")
    got(rig.send(text="maybe"))
    rig.writes.raises = None
    got(rig.send(text=""))
    got(rig.client.get("/api/mesh/messages", query_string={"port": PORT}))
    assert "older one has gone" in answers[-1]
    first = rig.store.messages(PORT)["messages"][0]["id"]
    got(clear(rig, port=PORT))
    got(delete(rig, first))
    got(delete(rig, "999"))
    got(clear(rig, port=PORT, confirm=True))
    got(rig.client.get("/api/mesh/messages", query_string={"port": PORT}))
    events = mesh_events(rig)
    assert [name for name, _ in events] == [
        "mesh_message", "mesh_message", "mesh_message_dropped", "mesh_message"]
    bodies = answers + [json.dumps(payload) for _name, payload in events]
    bodies.append(repr(rig.records.made))
    spellings = [form(raw) for raw in (b"" * 16, KEY) for form in (
        lambda b: b.hex(), lambda b: base64.b64encode(b).decode(), lambda b: b.decode("latin-1"))]
    for body in bodies:
        lowered = body.lower()
        for word in ("latitude", "longitude", "altitude", "position", "gps", "psk", "key"):
            assert word not in lowered, (word, body)
        for spelling in spellings:
            assert spelling not in body, (spelling, body)
    for body in bodies[:-1]:
        assert not {40.7, -74.0, ALT, LAT, LON} & set(_numbers(json.loads(body))), body
