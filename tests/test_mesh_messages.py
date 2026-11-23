"""The message store of the Meshtastic node: what came in, what went out, per port, in memory."""

from __future__ import annotations

from src.core.mesh_messages import MeshMessages
from src.protocols import meshtastic_proto as mp

PORT = "COM-MSG"
PEER = 0x1BA746AC


def an_event(**changes) -> dict:
    """The payload of a mesh.text event as the hub publishes it."""
    event = {
        "from_num": PEER, "from_id": mp.node_id_str(PEER), "to_num": mp.BROADCAST_NUM,
        "channel": 0, "text": "hello mesh", "rx_snr": 6.75, "rx_rssi": -81, "packet_id": 4711,
        "port": PORT, "session_id": "session-1", "inventory_revision": 3,
        "inventory_confirmed": True,
    }
    event.update(changes)
    return event


def a_store(**kw) -> MeshMessages:
    return MeshMessages(clock=lambda: 1_700_000_000.9, **kw)


def test_a_broadcast_that_came_in_is_kept_with_every_field():
    store = a_store()
    record = store.heard(an_event())
    assert record == {
        "id": record["id"], "port": PORT, "direction": "in", "at": 1_700_000_000,
        "from_num": PEER, "from_id": "!1ba746ac", "to_num": mp.BROADCAST_NUM,
        "to_id": "broadcast", "direct": False, "channel": 0, "text": "hello mesh",
        "rx_snr": 6.75, "rx_rssi": -81, "packet_id": 4711, "session_id": "session-1",
    }
    assert isinstance(record["id"], str) and record["id"]


def test_a_direct_message_names_the_node_it_was_for():
    store = a_store()
    record = store.heard(an_event(to_num=0x043AE298, channel=1))
    assert record["direct"] is True
    assert record["to_num"] == 0x043AE298
    assert record["to_id"] == "!043ae298"
    assert record["channel"] == 1


def test_the_time_is_the_apps_clock_in_whole_seconds():
    now = [100.0]
    store = MeshMessages(clock=lambda: now[0])
    first = store.heard(an_event(packet_id=1))
    now[0] = 161.99
    second = store.heard(an_event(packet_id=2))
    assert (first["at"], second["at"]) == (100, 161)
    assert type(second["at"]) is int


def test_every_message_has_an_id_of_its_own():
    store = a_store()
    ids = {store.heard(an_event(packet_id=n))["id"] for n in range(1, 50)}
    assert len(ids) == 49


def test_a_message_is_kept_under_the_port_it_came_on():
    store = a_store()
    assert store.heard(an_event(port="COM-A"))["port"] == "COM-A"
    assert store.heard(an_event(port="COM-B", packet_id=5))["port"] == "COM-B"


def test_nothing_of_a_message_reaches_a_log(caplog):
    caplog.set_level("DEBUG")
    store = a_store()
    store.heard(an_event(text="a private sentence"))
    assert "a private sentence" not in caplog.text
    assert not caplog.records


def test_the_same_packet_twice_is_kept_once():
    store = a_store()
    first = store.heard(an_event())
    assert first is not None
    assert store.heard(an_event()) is None
    assert store.heard(an_event(text="same packet, heard again")) is None


def test_the_same_packet_number_from_another_node_is_another_message():
    store = a_store()
    assert store.heard(an_event()) is not None
    assert store.heard(an_event(from_num=0x043AE298, from_id="!043ae298")) is not None


def test_the_same_packet_number_in_a_new_session_is_another_message():
    store = a_store()
    assert store.heard(an_event()) is not None
    assert store.heard(an_event(session_id="session-2")) is not None


def test_the_same_packet_number_on_another_port_is_another_message():
    store = a_store()
    assert store.heard(an_event()) is not None
    assert store.heard(an_event(port="COM-OTHER")) is not None


def test_a_packet_with_no_number_is_never_taken_for_a_repeat():
    store = a_store()
    for packet_id in (0, None):
        assert store.heard(an_event(packet_id=packet_id)) is not None
        assert store.heard(an_event(packet_id=packet_id)) is not None
