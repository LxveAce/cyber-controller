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


def test_the_list_is_read_whole_oldest_first():
    store = a_store(limit=50)
    kept = [store.heard(an_event(packet_id=n, text=f"message {n}")) for n in (7, 5, 9)]
    seen = store.messages(PORT)
    assert seen == {"port": PORT, "messages": kept, "limit": 50, "kept": 3, "not_kept": 0}
    assert [m["text"] for m in seen["messages"]] == ["message 7", "message 5", "message 9"]


def test_a_port_with_no_message_has_an_empty_list():
    assert a_store().messages("COM-NONE") == {
        "port": "COM-NONE", "messages": [], "limit": 1000, "kept": 0, "not_kept": 0}


def test_each_port_has_its_own_list():
    store = a_store()
    store.heard(an_event(port="COM-A"))
    store.heard(an_event(port="COM-B", text="other"))
    assert [m["text"] for m in store.messages("COM-A")["messages"]] == ["hello mesh"]
    assert [m["text"] for m in store.messages("COM-B")["messages"]] == ["other"]


def test_what_is_read_is_a_copy():
    store = a_store()
    store.heard(an_event())
    seen = store.messages(PORT)
    seen["messages"][0]["text"] = "changed"
    seen["messages"].clear()
    assert store.messages(PORT)["messages"][0]["text"] == "hello mesh"


def test_a_repeat_is_not_in_the_list_twice():
    store = a_store()
    store.heard(an_event())
    store.heard(an_event())
    assert store.messages(PORT)["kept"] == 1


def test_a_full_list_keeps_every_earlier_message_and_counts_the_one_it_refused():
    store = a_store(limit=3)
    first = [store.heard(an_event(packet_id=n, text=f"message {n}")) for n in (1, 2, 3)]
    assert all(first)
    assert store.heard(an_event(packet_id=4, text="one too many")) is None
    assert store.heard(an_event(packet_id=5, text="and another")) is None
    seen = store.messages(PORT)
    assert seen["messages"] == first
    assert (seen["kept"], seen["not_kept"], seen["limit"]) == (3, 2, 3)


def test_a_list_one_short_of_full_takes_one_more():
    store = a_store(limit=3)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    assert store.heard(an_event(packet_id=3)) is not None
    assert store.messages(PORT)["not_kept"] == 0


def test_a_full_list_is_full_for_its_own_port_only():
    store = a_store(limit=1)
    store.heard(an_event(packet_id=1))
    assert store.heard(an_event(packet_id=2, port="COM-OTHER")) is not None
    assert store.messages("COM-OTHER")["not_kept"] == 0
    assert store.heard(an_event(packet_id=3)) is None
    assert store.messages("COM-OTHER")["not_kept"] == 0
    assert store.messages(PORT)["not_kept"] == 1


def test_a_repeat_of_a_kept_packet_at_the_limit_is_no_loss():
    store = a_store(limit=1)
    store.heard(an_event())
    assert store.heard(an_event()) is None
    assert store.messages(PORT)["not_kept"] == 0


def test_a_message_that_is_there_is_deleted_and_the_others_stay():
    store = a_store()
    first, second, third = (store.heard(an_event(packet_id=n)) for n in (1, 2, 3))
    assert store.delete(PORT, second["id"]) is True
    assert store.messages(PORT)["messages"] == [first, third]


def test_a_message_that_is_not_there_is_not_deleted():
    store = a_store()
    kept = store.heard(an_event())
    assert store.delete(PORT, "no-such-id") is False
    assert store.delete("COM-OTHER", kept["id"]) is False
    assert store.messages(PORT)["messages"] == [kept]
    assert store.delete(PORT, kept["id"]) is True
    assert store.delete(PORT, kept["id"]) is False


def test_a_deleted_message_leaves_room():
    store = a_store(limit=2)
    first = store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    assert store.heard(an_event(packet_id=3)) is None
    store.delete(PORT, first["id"])
    assert store.heard(an_event(packet_id=3)) is not None


def test_clear_gives_the_count_it_removed_and_empties_the_count_not_kept():
    store = a_store(limit=2)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    store.heard(an_event(packet_id=3))
    store.heard(an_event(packet_id=4, port="COM-OTHER"))
    assert store.clear(PORT) == 2
    assert store.messages(PORT) == {
        "port": PORT, "messages": [], "limit": 2, "kept": 0, "not_kept": 0}
    assert store.messages("COM-OTHER")["kept"] == 1
    assert store.clear(PORT) == 0


def test_a_packet_that_was_deleted_is_kept_again_when_it_comes_again():
    store = a_store()
    store.delete(PORT, store.heard(an_event())["id"])
    assert store.heard(an_event()) is not None


def test_a_packet_with_no_number_is_never_taken_for_a_repeat():
    store = a_store()
    for packet_id in (0, None):
        assert store.heard(an_event(packet_id=packet_id)) is not None
        assert store.heard(an_event(packet_id=packet_id)) is not None
