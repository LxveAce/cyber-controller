"""The message store of the Meshtastic node: what came in, what went out, per port, in memory."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass

import pytest

from src.core.device_manager import Origin, PortGated, SendRefused
from src.core.mesh_messages import MeshMessages, MessageRefused, send
from src.protocols import meshtastic_proto as mp
from src.protocols.meshtastic_stream import MeshtasticBackend
from src.protocols.stream_framer import StreamFramer
from tests.test_meshtastic_stream import (
    _framed_channel,
    _framed_config_complete,
    _framed_my_info,
    _framed_node_info,
)

PORT = "COM-MSG"
PEER = 0x1BA746AC
OWN = 0x043AE298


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
    assert seen == {"port": PORT, "messages": kept, "limit": 50, "kept": 3, "dropped": 0}
    assert [m["text"] for m in seen["messages"]] == ["message 7", "message 5", "message 9"]


def test_a_port_with_no_message_has_an_empty_list():
    assert a_store().messages("COM-NONE") == {
        "port": "COM-NONE", "messages": [], "limit": 1000, "kept": 0, "dropped": 0}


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


def test_at_the_limit_a_message_that_comes_in_is_kept_and_the_oldest_goes():
    store = a_store(limit=3)
    first = [store.heard(an_event(packet_id=n, text=f"message {n}")) for n in (1, 2, 3)]
    newest = store.heard(an_event(packet_id=4, text="one more"))
    assert newest is not None and newest["text"] == "one more"
    seen = store.messages(PORT)
    assert seen["messages"] == [*first[1:], newest]
    assert (seen["kept"], seen["dropped"], seen["limit"]) == (3, 1, 3)


def test_a_thousand_messages_from_one_sender_and_then_one_from_another_keep_the_last():
    store = a_store()
    for n in range(1, 1001):
        store.heard(an_event(packet_id=n))
    other = store.heard(an_event(packet_id=1, from_num=0x0BADCAFE, from_id="!0badcafe",
                                 text="from someone else"))
    seen = store.messages(PORT)
    assert seen["messages"][-1] == other
    assert [m["packet_id"] for m in seen["messages"][:-1]] == list(range(2, 1001))
    assert (seen["kept"], seen["dropped"], seen["limit"]) == (1000, 1, 1000)


def test_every_message_past_the_limit_lets_one_go_and_is_counted():
    store = a_store(limit=2)
    for n in range(1, 8):
        assert store.heard(an_event(packet_id=n)) is not None
    seen = store.messages(PORT)
    assert [m["packet_id"] for m in seen["messages"]] == [6, 7]
    assert (seen["kept"], seen["dropped"]) == (2, 5)


def test_a_list_one_short_of_full_takes_one_more_and_lets_none_go():
    store = a_store(limit=3)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    assert store.heard(an_event(packet_id=3)) is not None
    assert store.messages(PORT)["dropped"] == 0
    assert [m["packet_id"] for m in store.messages(PORT)["messages"]] == [1, 2, 3]


def test_a_list_at_its_limit_lets_its_own_oldest_go_and_none_of_another_port():
    store = a_store(limit=1)
    store.heard(an_event(packet_id=1))
    other = store.heard(an_event(packet_id=2, port="COM-OTHER"))
    newest = store.heard(an_event(packet_id=3))
    assert store.messages(PORT)["messages"] == [newest]
    assert store.messages("COM-OTHER")["messages"] == [other]
    assert (store.messages(PORT)["dropped"], store.messages("COM-OTHER")["dropped"]) == (1, 0)


def test_a_repeat_of_a_kept_packet_at_the_limit_is_no_loss():
    store = a_store(limit=1)
    kept = store.heard(an_event())
    assert store.heard(an_event()) is None
    assert store.messages(PORT)["messages"] == [kept]
    assert store.messages(PORT)["dropped"] == 0


def test_a_repeat_of_a_packet_whose_record_went_is_not_kept_again_and_not_counted_again():
    store = a_store(limit=2)
    second, third = [store.heard(an_event(packet_id=n)) for n in (1, 2, 3)][1:]
    assert store.heard(an_event(packet_id=1)) is None
    assert store.heard(an_event(packet_id=1, text="the same packet, heard again")) is None
    seen = store.messages(PORT)
    assert seen["messages"] == [second, third]
    assert seen["dropped"] == 1


@pytest.mark.parametrize("other", [
    {"from_num": OWN, "from_id": "!043ae298"}, {"session_id": "session-2"}, {"port": "COM-OTHER"}],
    ids=["another node", "another session", "another port"])
def test_the_packet_number_of_one_that_went_from_another_node_session_or_port_is_new(other):
    store = a_store(limit=1)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    assert store.heard(an_event(packet_id=1, **other)) is not None
    assert store.heard(an_event(packet_id=1)) is None            # the one that went is remembered


def test_a_packet_with_no_number_that_went_is_never_taken_for_a_repeat():
    store = a_store(limit=1)
    for packet_id in (0, None, 0, None):
        assert store.heard(an_event(packet_id=packet_id)) is not None
    assert store.messages(PORT)["dropped"] == 3


def test_a_flood_the_size_of_the_list_does_not_bring_an_old_message_back_as_new():
    store = a_store(limit=2)
    for n in (1, 2, 3, 4, 5):
        store.heard(an_event(packet_id=n))
    assert store.heard(an_event(packet_id=1)) is None
    assert [m["packet_id"] for m in store.messages(PORT)["messages"]] == [4, 5]
    assert store.messages(PORT)["dropped"] == 3


def test_a_list_remembers_the_newest_packets_that_went_ten_times_its_limit():
    store = a_store(limit=2)
    for n in range(1, 23):                            # 20 went: packets 1 to 20
        store.heard(an_event(packet_id=n))
    assert store.heard(an_event(packet_id=1)) is None
    store.heard(an_event(packet_id=23))               # 21 went, and 1 is forgotten
    assert store.heard(an_event(packet_id=2)) is None
    assert store.heard(an_event(packet_id=1)) is not None
    assert store.messages(PORT)["dropped"] == 22


def test_clear_forgets_the_packets_that_went():
    store = a_store(limit=1)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    store.clear(PORT)
    assert store.heard(an_event(packet_id=1)) is not None
    assert store.heard(an_event(packet_id=2)) is not None


def test_the_store_tells_of_each_message_that_went_with_its_port_id_and_the_count():
    store = a_store(limit=2)
    told: list = []

    def tell(*what):
        assert store._lock.acquire(blocking=False), "told while the list is locked"
        store._lock.release()
        told.append(what)

    store.on_dropped = tell
    made = [store.heard(an_event(packet_id=n)) for n in (1, 2, 3)]
    store.heard(an_event(packet_id=9, port="COM-OTHER"))
    store.delete(PORT, made[1]["id"])
    store.heard(an_event(packet_id=4))
    assert told == [(PORT, made[0]["id"])]
    store.heard(an_event(packet_id=5))
    assert told == [(PORT, made[0]["id"]), (PORT, made[2]["id"])]


def test_two_messages_that_make_room_at_once_are_each_told_once_and_the_count_is_right():
    store = a_store(limit=1)
    first = store.heard(an_event(packet_id=1))
    a_is_telling, b_is_done = threading.Event(), threading.Event()
    told: list = []
    wrong: list = []

    def tell(*what):
        if not store._lock.acquire(blocking=False):
            wrong.append(("told while the list is locked", what))
            return
        store._lock.release()
        told.append(what)
        if threading.current_thread() is a and not a_is_telling.is_set():
            a_is_telling.set()                        # the first holds until the second is done
            b_is_done.wait()

    def keep(packet_id, done):
        try:
            kept[packet_id] = store.heard(an_event(packet_id=packet_id))
        finally:
            done.set()

    store.on_dropped = tell
    kept: dict = {}
    a = threading.Thread(target=keep, args=(2, a_is_telling))
    b = threading.Thread(target=keep, args=(3, b_is_done))
    a.start()
    a_is_telling.wait()
    b.start()
    b.join()
    a.join()
    assert wrong == []
    assert sorted(told) == sorted([(PORT, first["id"]), (PORT, kept[2]["id"])])
    seen = store.messages(PORT)
    assert (seen["messages"], seen["dropped"]) == ([kept[3]], 2)


def test_the_message_kept_longest_ago_goes_first_whatever_its_time_and_its_direction():
    now = [500.0]
    store = MeshMessages(limit=2, clock=lambda: now[0])
    first = store.heard(an_event(packet_id=1))
    now[0] = 100.0                                    # the clock was set back
    sent = store.sent(PORT, text="out", state="sent")
    later = store.heard(an_event(packet_id=2))
    assert store.messages(PORT)["messages"] == [sent, later]
    assert first["at"] > sent["at"]
    last = store.heard(an_event(packet_id=3))
    assert store.messages(PORT)["messages"] == [later, last]
    assert store.messages(PORT)["dropped"] == 2


def test_a_store_that_nobody_listens_to_lets_messages_go_all_the_same(caplog):
    caplog.set_level("DEBUG")
    store = a_store(limit=1)
    store.heard(an_event(packet_id=1))
    assert store.heard(an_event(packet_id=2)) is not None
    assert store.messages(PORT)["dropped"] == 1
    assert not caplog.records                         # no listener is no listener that failed


def a_listener_that_fails(*_told):
    raise RuntimeError("the page went away")


def test_a_listener_that_fails_changes_nothing_of_what_was_kept_and_logs_no_text(caplog):
    caplog.set_level("DEBUG")
    store = a_store(limit=1)
    store.on_dropped = a_listener_that_fails
    store.heard(an_event(packet_id=1, text="a private sentence"))
    kept = store.heard(an_event(packet_id=2, text="a private sentence"))
    assert kept is not None and kept["text"] == "a private sentence"
    seen = store.messages(PORT)
    assert (seen["messages"], seen["dropped"]) == ([kept], 1)
    assert [r.getMessage() for r in caplog.records] == [
        f"Telling of a message that went from the list of {PORT} failed (RuntimeError)"]
    assert "a private sentence" not in caplog.text and "went away" not in caplog.text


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


def test_a_deleted_message_leaves_room_and_the_next_lets_none_go():
    store = a_store(limit=2)
    first = store.heard(an_event(packet_id=1))
    second = store.heard(an_event(packet_id=2))
    store.delete(PORT, first["id"])
    third = store.heard(an_event(packet_id=3))
    assert store.messages(PORT)["messages"] == [second, third]
    assert store.messages(PORT)["dropped"] == 0


def test_clear_gives_the_count_it_removed_and_empties_the_count_dropped():
    store = a_store(limit=2)
    store.heard(an_event(packet_id=1))
    store.heard(an_event(packet_id=2))
    store.heard(an_event(packet_id=3))
    store.heard(an_event(packet_id=4, port="COM-OTHER"))
    assert store.messages(PORT)["dropped"] == 1
    assert store.clear(PORT) == 2
    assert store.messages(PORT) == {
        "port": PORT, "messages": [], "limit": 2, "kept": 0, "dropped": 0}
    assert store.messages("COM-OTHER")["kept"] == 1
    assert store.clear(PORT) == 0


def test_a_delete_is_not_counted_among_the_messages_that_went():
    store = a_store(limit=3)
    made = [store.heard(an_event(packet_id=n)) for n in (1, 2, 3, 4)]
    assert store.delete(PORT, made[1]["id"]) and store.delete(PORT, made[2]["id"])
    assert store.messages(PORT)["dropped"] == 1
    store.heard(an_event(packet_id=5))
    seen = store.messages(PORT)
    assert ([m["packet_id"] for m in seen["messages"]], seen["dropped"]) == ([4, 5], 1)


def test_after_a_clear_the_count_of_what_went_starts_again_from_0():
    store = a_store(limit=1)
    for n in (1, 2, 3):
        store.heard(an_event(packet_id=n))
    assert store.messages(PORT)["dropped"] == 2
    store.clear(PORT)
    assert store.messages(PORT)["dropped"] == 0
    store.heard(an_event(packet_id=4))
    store.heard(an_event(packet_id=5))
    assert store.messages(PORT)["dropped"] == 1


def test_a_packet_that_was_deleted_is_kept_again_when_it_comes_again():
    store = a_store()
    store.delete(PORT, store.heard(an_event())["id"])
    assert store.heard(an_event()) is not None


def test_a_packet_with_no_number_is_never_taken_for_a_repeat():
    store = a_store()
    for packet_id in (0, None):
        assert store.heard(an_event(packet_id=packet_id)) is not None
        assert store.heard(an_event(packet_id=packet_id)) is not None


# A send, against a real backend that was fed a configuration burst.

CHANNELS = ((0, "LongFast", 1), (1, "Friends", 2), (2, "", 0))


class FakeConnection:
    def __init__(self, backend) -> None:
        self.mesh_backend = backend


class FakeHub:
    def __init__(self) -> None:
        self.backends: dict = {}

    def mesh_backend(self, port):
        return self.backends.get(port)


class FakeDeviceManager:
    """Records each write with its origin, and raises where a test says."""

    def __init__(self) -> None:
        self.connections: dict = {}
        self.writes: list[tuple] = []
        self.raises: BaseException | None = None
        self.before_write = None
        self.attempts = 0

    def get_connection(self, port):
        return self.connections.get(port)

    def send_bytes(self, port, conn, payload, *, origin):
        self.attempts += 1
        if self.before_write is not None:
            self.before_write()
        if self.raises is not None:
            raise self.raises
        self.writes.append((port, conn, payload, origin))


@dataclass
class Rig:
    dm: FakeDeviceManager
    hub: FakeHub
    store: MeshMessages
    backend: MeshtasticBackend
    conn: FakeConnection

    def send(self, text="hi", **kw):
        return send(self.dm, self.hub, self.store, PORT, text, **kw)


def a_rig(*, confirmed=True, channels=CHANNELS, neighbors=(PEER,), limit=1000) -> Rig:
    """A node that told its settings: the node itself and its neighbors, and its channels."""
    asked: list[bytes] = []
    backend = MeshtasticBackend(asked.append)
    backend.start()
    request_id = mp.parse(StreamFramer().feed(asked[-1])[0])[3][0]
    stream = _framed_my_info(OWN) + _framed_node_info(OWN, "Local", "LCL", 43, 0.0)
    stream += b"".join(_framed_node_info(num, "Neighbor", "nbr", 110, 6.75) for num in neighbors)
    stream += b"".join(_framed_channel(*channel) for channel in channels)
    if confirmed:
        stream += _framed_config_complete(request_id)
    backend.feed_bytes(stream)
    dm, hub, conn = FakeDeviceManager(), FakeHub(), FakeConnection(backend)
    dm.connections[PORT] = conn
    hub.backends[PORT] = backend
    return Rig(dm, hub, MeshMessages(limit=limit, clock=lambda: 1_700_000_000.9), backend, conn)


def a_burst_the_app_lost_part_of() -> Rig:
    rig = a_rig()
    rig.backend.feed_bytes(bytes(70_000))
    return rig


def refused(rig: Rig, text="hi", **kw) -> str:
    """The words of a refusal, after checking that nothing was written and nothing was kept."""
    before = rig.store.messages(PORT)
    with pytest.raises(MessageRefused) as caught:
        rig.send(text, **kw)
    assert rig.dm.writes == []
    assert rig.store.messages(PORT) == before
    return str(caught.value)


def test_a_port_with_no_node_the_app_has_identified_is_refused():
    rig = a_rig()
    rig.hub.backends.clear()
    assert refused(rig) == (
        "This port has no Meshtastic node that the app has identified. Nothing was sent.")


def test_a_node_that_is_still_sending_its_settings_is_refused():
    assert refused(a_rig(confirmed=False)) == (
        "The node is still sending its settings and its node list. Nothing was sent.")


def test_a_burst_the_app_lost_part_of_says_to_connect_again():
    assert refused(a_burst_the_app_lost_part_of()) == (
        "The app lost part of what the node sent. Disconnect the node and connect it again. "
        "Nothing was sent.")


@pytest.mark.parametrize("text", ["", "   ", "\n\t "])
def test_a_blank_message_is_refused(text):
    assert refused(a_rig(), text) == "Type a message first. Nothing was sent."


def test_a_message_of_more_than_233_bytes_is_refused_by_its_bytes_and_not_its_letters():
    text = "\U0001F600" * 58 + "ab"
    assert len(text) == 60 and len(text.encode("utf-8")) == 234
    assert refused(a_rig(), text) == (
        "A message holds at most 233 bytes. This one has 234. Nothing was sent.")


@pytest.mark.parametrize(
    "text", ["hi \ud83d", "\udc00", "a" * 300 + "\ud800"],
    ids=["half an emoji", "a lone low half", "too long and half an emoji"])
def test_text_that_cannot_be_sent_is_refused_in_words_and_no_exception_carries_it(text):
    rig = a_rig()
    with pytest.raises(MessageRefused) as caught:
        rig.send(text)
    try:
        raise LookupError("what else the thread was handling")
    except LookupError:
        with pytest.raises(MessageRefused) as amid_another:
            rig.send(text)
    for refusal in (caught.value, amid_another.value):
        assert str(refusal) == "That text holds a character that cannot be sent. Nothing was sent."
        chain = [refusal]
        while (link := chain[-1].__cause__ or chain[-1].__context__) is not None:
            chain.append(link)
        for exception in chain:
            assert not any(isinstance(arg, str) and text in arg for arg in exception.args)
    assert rig.dm.writes == [] and rig.store.messages(PORT)["kept"] == 0


@pytest.mark.parametrize("channel", [2, 5, 8])
def test_a_channel_that_is_not_set_up_is_refused(channel):
    assert refused(a_rig(), channel=channel) == (
        f"Channel {channel} is not set up on this node. Nothing was sent.")


def test_a_node_that_is_not_in_the_list_is_refused():
    assert refused(a_rig(), to=0x12345678) == (
        "Node !12345678 is not in this node's list. Nothing was sent.")


@pytest.mark.parametrize("num", [1, 2, 3])
def test_a_node_of_the_list_that_the_encoder_cannot_address_is_refused_not_raised(num):
    rig = a_rig(neighbors=(PEER, num))
    assert refused(rig, to=num) == (
        f"Node !{num:08x} cannot be written to. Nothing was sent.")


def test_the_lowest_node_number_the_encoder_takes_is_sent_to():
    rig = a_rig(neighbors=(PEER, 3, 4))
    rig.send(to=4)
    assert what_went_out(rig)["packet"][2] == (mp.WT_I32, (4).to_bytes(4, "little"))


def test_the_nodes_own_number_is_refused():
    assert refused(a_rig(), to=OWN) == "That is this node's own number. Nothing was sent."


def test_at_the_limit_a_send_goes_out_is_kept_and_the_oldest_goes():
    rig = a_rig(limit=3)
    first = [rig.store.heard(an_event(packet_id=n)) for n in (1, 2, 3)]
    done = rig.send("past the limit")
    assert done["state"] == "sent"
    assert what_went_out(rig)["data"][2] == (mp.WT_LEN, b"past the limit")
    seen = rig.store.messages(PORT)
    assert seen["messages"] == [*first[1:], {k: v for k, v in done.items() if k != "words"}]
    assert (seen["kept"], seen["dropped"]) == (3, 1)


def test_a_send_at_the_limit_whose_listener_fails_is_answered_as_sent_and_kept():
    rig = a_rig(limit=1)
    rig.store.heard(an_event())
    rig.store.on_dropped = a_listener_that_fails
    done = rig.send("it went")
    assert (done["state"], done["words"]) == (
        "sent", "Sent to the node. The mesh does not confirm delivery.")
    assert what_went_out(rig)["data"][2] == (mp.WT_LEN, b"it went")
    assert rig.store.messages(PORT)["messages"] == [
        {k: v for k, v in done.items() if k != "words"}]


def a_full_rig(**kw) -> Rig:
    rig = a_rig(**kw)
    for n in range(1, 1001):
        rig.store.heard(an_event(packet_id=n))
    return rig


def test_every_fault_at_once_is_refused_for_the_first_the_person_can_mend():
    wrong = {"channel": 2, "to": 0x12345678}
    no_node = a_full_rig()
    no_node.hub.backends.clear()
    unfinished = a_full_rig(confirmed=False)
    assert refused(no_node, " ", **wrong).startswith("This port has no Meshtastic node")
    assert refused(unfinished, " ", **wrong).startswith("The node is still sending")
    assert refused(a_full_rig(), " ", **wrong).startswith("Type a message first.")
    assert refused(a_full_rig(), "hi", **wrong).startswith("Channel 2 is not set up")
    assert refused(a_full_rig(), "hi", to=0x12345678).startswith("Node !12345678 is not")
    assert a_full_rig().send("hi")["state"] == "sent"


def test_a_burst_the_app_lost_part_of_is_told_before_one_not_finished():
    rig = a_rig(confirmed=False)
    rig.backend.feed_bytes(bytes(70_000))
    assert refused(rig).startswith("The app lost part of what the node sent.")


def what_went_out(rig: Rig) -> dict:
    """The one frame that was written, read back field by field as (wire type, value)."""
    assert len(rig.dm.writes) == 1
    frame = rig.dm.writes[0][2]
    payloads = StreamFramer().feed(frame)
    assert len(payloads) == 1 and frame == StreamFramer.frame(payloads[0])
    to_radio = list(mp.iter_fields(payloads[0], strict=True))
    assert [number for number, _, _ in to_radio] == [1]  # packet; no want_config, no disconnect
    packet = {number: (wire, value) for number, wire, value in mp.iter_fields(
        to_radio[0][2], strict=True)}
    data = {number: (wire, value) for number, wire, value in mp.iter_fields(
        packet[4][1], strict=True)}
    return {"packet": packet, "data": data}


def test_a_message_to_everyone_goes_out_on_the_primary_channel():
    rig = a_rig()
    rig.send("hello everyone")
    sent = what_went_out(rig)
    # to = 2 (fixed32), channel = 3 (varint), decoded = 4 (Data). No from, no id, no want_ack.
    assert sorted(sent["packet"]) == [2, 3, 4]
    assert sent["packet"][2] == (mp.WT_I32, mp.BROADCAST_NUM.to_bytes(4, "little"))
    assert sent["packet"][3] == (mp.WT_VARINT, 0)
    assert sent["data"] == {1: (mp.WT_VARINT, 1), 2: (mp.WT_LEN, b"hello everyone")}


def test_none_named_is_the_channel_the_node_calls_primary():
    rig = a_rig(channels=((0, "Old", 2), (3, "Main", 1)))
    rig.send("on the primary")
    assert what_went_out(rig)["packet"][3] == (mp.WT_VARINT, 3)


def test_a_direct_message_on_channel_1_goes_to_that_node_on_that_channel():
    rig = a_rig()
    rig.send("just you", channel=1, to=PEER)
    sent = what_went_out(rig)
    assert sorted(sent["packet"]) == [2, 3, 4]
    assert sent["packet"][2] == (mp.WT_I32, PEER.to_bytes(4, "little"))
    assert sent["packet"][3] == (mp.WT_VARINT, 1)
    assert sent["data"] == {1: (mp.WT_VARINT, 1), 2: (mp.WT_LEN, b"just you")}


def test_a_message_of_233_bytes_made_of_emoji_goes_out_whole():
    rig = a_rig()
    text = "\U0001F600" * 58 + "a"
    assert len(text.encode("utf-8")) == 233
    rig.send(text)
    assert what_went_out(rig)["data"][2] == (mp.WT_LEN, text.encode("utf-8"))


def test_the_text_is_sent_as_it_was_typed_with_no_trimming():
    rig = a_rig()
    done = rig.send("  two spaces, a newline\n")
    assert what_went_out(rig)["data"][2][1] == b"  two spaces, a newline\n"
    assert done["text"] == "  two spaces, a newline\n"
    assert rig.store.messages(PORT)["messages"][0]["text"] == "  two spaces, a newline\n"


def test_a_message_goes_out_as_the_persons_own_send_on_the_connection_of_the_node():
    rig = a_rig()
    rig.send("from a person")
    [(port, conn, _, origin)] = rig.dm.writes
    assert (port, conn, origin) == (PORT, rig.conn, Origin.PERSON)


def test_a_board_at_its_dead_mans_switch_prompt_is_told_so_in_the_gates_words():
    rig = a_rig()
    rig.dm.raises = PortGated(PORT)
    assert refused(rig) == (
        f"{PORT} is waiting at its Dead Man's Switch prompt. Unlock the board first. "
        "Nothing was sent.")


def test_a_board_asking_to_confirm_an_erase_is_not_said_to_wait_at_its_unlock_prompt():
    rig = a_rig()
    rig.dm.raises = PortGated(PORT, erase_asked=True)
    words = refused(rig)
    assert words == (
        f"{PORT} is asking for its password to confirm an erase. "
        "Restart the board to get its unlock prompt back. Nothing was sent.")
    assert "waiting" not in words and "Unlock" not in words


@pytest.mark.parametrize("erase_asked", [False, True])
def test_the_gates_words_are_the_device_managers_and_nothing_was_sent_is_said_once(erase_asked):
    rig = a_rig()
    rig.dm.raises = PortGated(PORT, erase_asked=erase_asked)
    gate = str(rig.dm.raises)
    words = refused(rig)
    assert words.count("Nothing was sent.") == 1 and words.endswith("Nothing was sent.")
    assert words.replace(" Nothing was sent.", "") == gate.replace(" Nothing was sent.", "")


def test_a_refusal_of_the_device_manager_is_said_in_its_own_words_once():
    rig = a_rig()
    rig.dm.raises = SendRefused("The device on COM-MSG has no byte channel.")
    assert refused(rig) == "The device on COM-MSG has no byte channel. Nothing was sent."
    rig.dm.raises = SendRefused("The connection is shut. Nothing was sent.")
    assert refused(rig) == "The connection is shut. Nothing was sent."


def test_a_refusal_with_no_full_stop_gets_one_before_nothing_was_sent():
    rig = a_rig()
    rig.dm.raises = SendRefused("No active connection on COM-MSG")
    assert refused(rig) == "No active connection on COM-MSG. Nothing was sent."


def test_a_connection_replaced_between_the_check_and_the_write_is_told_so():
    rig = a_rig()

    def another_connection_takes_the_port():
        rig.dm.connections[PORT] = FakeConnection(rig.backend)

    rig.dm.before_write = another_connection_takes_the_port
    rig.dm.raises = SendRefused("The connection on COM-MSG was closed. Nothing was sent.")
    assert refused(rig) == "The connection on this port changed. Nothing was sent."


def test_a_port_that_has_another_connection_now_is_not_written_to():
    rig = a_rig()
    rig.dm.connections[PORT] = FakeConnection(None)
    assert refused(rig) == "The connection on this port changed. Nothing was sent."
    assert rig.dm.attempts == 0
    del rig.dm.connections[PORT]
    assert refused(rig) == "The connection on this port changed. Nothing was sent."
    assert rig.dm.attempts == 0


def test_what_went_out_is_kept_and_handed_back_with_its_words():
    rig = a_rig()
    done = rig.send("hello everyone")
    kept = rig.store.messages(PORT)["messages"]
    assert kept == [{
        "id": done["id"], "port": PORT, "direction": "out", "at": 1_700_000_000,
        "to_num": mp.BROADCAST_NUM, "to_id": "broadcast", "direct": False, "channel": 0,
        "text": "hello everyone", "state": "sent", "session_id": rig.backend.session_id,
    }]
    assert done == {**kept[0], "words": "Sent to the node. The mesh does not confirm delivery."}


def test_a_direct_message_is_kept_with_the_node_and_the_channel_it_was_for():
    rig = a_rig()
    rig.send("just you", channel=1, to=PEER)
    [kept] = rig.store.messages(PORT)["messages"]
    assert (kept["to_num"], kept["to_id"], kept["direct"], kept["channel"]) == (
        PEER, "!1ba746ac", True, 1)


def test_a_message_that_went_out_sits_in_the_list_among_those_that_came_in():
    rig = a_rig()
    rig.store.heard(an_event(text="first in"))
    rig.send("then out")
    rig.store.heard(an_event(packet_id=9, text="then in"))
    seen = rig.store.messages(PORT)["messages"]
    assert [(m["direction"], m["text"]) for m in seen] == [
        ("in", "first in"), ("out", "then out"), ("in", "then in")]


def test_a_write_that_fails_for_another_reason_is_kept_as_uncertain():
    rig = a_rig()
    rig.dm.raises = OSError("the port went away")
    done = rig.send("did it go")
    assert done["state"] == "uncertain"
    assert done["words"] == "The app cannot tell whether the message reached the node."
    [kept] = rig.store.messages(PORT)["messages"]
    assert (kept["state"], kept["text"], kept["direction"]) == ("uncertain", "did it go", "out")
    assert rig.dm.attempts == 1


def test_a_list_at_its_limit_takes_sends_and_messages_that_come_in_alike():
    rig = a_rig(limit=2)
    rig.store.heard(an_event(packet_id=1))
    rig.send("first out")
    assert rig.store.messages(PORT)["kept"] == 2
    assert rig.store.heard(an_event(packet_id=2)) is not None
    rig.send("second out")
    seen = rig.store.messages(PORT)
    assert [(m["direction"], m.get("packet_id"), m["text"]) for m in seen["messages"]] == [
        ("in", 2, "hello mesh"), ("out", None, "second out")]
    assert (seen["kept"], seen["dropped"]) == (2, 2)
    assert len(rig.dm.writes) == 2


def test_a_refused_write_at_the_limit_keeps_nothing_and_lets_nothing_go():
    rig = a_rig(limit=1)
    rig.store.heard(an_event())
    rig.dm.raises = PortGated(PORT)
    refused(rig)
    rig.dm.raises = SendRefused("no")
    refused(rig)
    rig.dm.raises = None
    assert rig.send()["state"] == "sent"
    assert (rig.store.messages(PORT)["kept"], rig.store.messages(PORT)["dropped"]) == (1, 1)


def test_a_message_that_comes_in_while_one_is_written_is_kept_first_and_goes_first():
    rig = a_rig(limit=1)
    during: list = []
    rig.dm.before_write = lambda: during.append(rig.store.heard(an_event()))
    rig.send("goes out")
    assert during[0]["text"] == "hello mesh"
    seen = rig.store.messages(PORT)
    assert [m["text"] for m in seen["messages"]] == ["goes out"]
    assert seen["dropped"] == 1


def test_nothing_of_a_message_reaches_a_log_or_an_exception(caplog):
    caplog.set_level("DEBUG")
    rig = a_rig()
    secret = "a private sentence"
    rig.dm.raises = OSError("the port went away")
    rig.send(secret)
    rig.dm.raises = PortGated(PORT)
    with pytest.raises(MessageRefused) as caught:
        rig.send(secret)
    assert secret not in str(caught.value) and secret not in caplog.text
    assert not caplog.records


@pytest.fixture
def threads_that_switch_often():
    """Make one thread give way to the other often, so that a missing lock shows."""
    was = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(was)


def test_a_thousand_sends_and_a_thousand_arrivals_at_once_lose_and_miscount_nothing(
        threads_that_switch_often):
    rig = a_rig(limit=5000)
    gate = threading.Barrier(2)
    failures: list = []

    def arrive():
        gate.wait()
        for n in range(1, 1001):
            if rig.store.heard(an_event(packet_id=n, text=f"in {n}")) is None:
                failures.append(("not kept", n))

    def go_out():
        gate.wait()
        for n in range(1000):
            try:
                rig.send(f"out {n}")
            except MessageRefused as refusal:
                failures.append((str(refusal), n))

    threads = [threading.Thread(target=arrive), threading.Thread(target=go_out)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seen = rig.store.messages(PORT)
    assert failures == []
    assert (seen["kept"], seen["dropped"]) == (2000, 0)
    assert len({m["id"] for m in seen["messages"]}) == 2000
    assert sorted(int(m["text"][3:]) for m in seen["messages"] if m["direction"] == "in") == list(
        range(1, 1001))
    assert len(rig.dm.writes) == 1000


def test_arrivals_and_sends_at_the_limit_never_hold_more_than_the_limit(
        threads_that_switch_often):
    rig = a_rig(limit=1000)
    gate = threading.Barrier(2)
    outcomes = {"in": 0, "out": 0, "refused": 0}

    def arrive():
        gate.wait()
        for n in range(1, 1001):
            outcomes["in"] += rig.store.heard(an_event(packet_id=n)) is not None

    def go_out():
        gate.wait()
        for _ in range(1000):
            try:
                rig.send()
                outcomes["out"] += 1
            except MessageRefused:
                outcomes["refused"] += 1

    threads = [threading.Thread(target=arrive), threading.Thread(target=go_out)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seen = rig.store.messages(PORT)
    assert outcomes == {"in": 1000, "out": 1000, "refused": 0}
    assert (seen["kept"], seen["dropped"]) == (1000, 1000)
    assert len({m["id"] for m in seen["messages"]}) == 1000
    assert len(rig.dm.writes) == 1000


def test_a_node_asked_for_its_settings_again_is_not_ready_though_it_was_confirmed():
    rig = a_rig()
    assert rig.backend.request_config().accepted
    status = rig.backend.snapshot()["config_status"]
    assert status["inventory_confirmed"] and status["state"] != "ready"
    assert refused(rig) == (
        "The node is still sending its settings and its node list. Nothing was sent.")


def test_a_node_that_names_no_primary_channel_is_sent_on_channel_0_if_that_is_set_up():
    rig = a_rig(channels=((0, "Only", 2), (1, "Other", 2)))
    rig.send()
    assert what_went_out(rig)["packet"][3] == (mp.WT_VARINT, 0)


def test_a_node_that_names_no_primary_channel_and_has_no_channel_0_refuses():
    rig = a_rig(channels=((1, "Friends", 2),))
    assert refused(rig) == "Channel 0 is not set up on this node. Nothing was sent."


def test_the_record_handed_back_for_a_message_that_came_in_is_a_copy():
    store = a_store()
    store.heard(an_event())["text"] = "changed"
    assert store.messages(PORT)["messages"][0]["text"] == "hello mesh"


def test_a_list_takes_as_many_sends_as_its_limit():
    rig = a_rig(limit=3)
    for _ in range(3):
        rig.send()
    assert rig.store.messages(PORT)["kept"] == 3
    assert rig.store.heard(an_event()) is not None
    assert (rig.store.messages(PORT)["kept"], rig.store.messages(PORT)["dropped"]) == (3, 1)


def test_a_send_that_is_cut_short_keeps_nothing_and_lets_nothing_go():
    rig = a_rig(limit=1)
    kept = rig.store.heard(an_event())
    rig.dm.raises = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        rig.send()
    assert rig.store.messages(PORT)["messages"] == [kept]
    rig.dm.raises = None
    rig.send()
    assert rig.store.messages(PORT)["kept"] == 1


def test_the_text_of_a_message_that_came_in_is_kept_as_it_came():
    assert a_store().heard(an_event(text="  padded\n"))["text"] == "  padded\n"


def test_a_message_that_comes_in_after_one_went_out_in_the_same_session_is_kept():
    rig = a_rig()
    rig.send("going out")
    session = rig.backend.session_id
    kept = rig.store.heard(an_event(session_id=session))
    assert kept is not None and kept["direction"] == "in"
    assert rig.store.heard(an_event(session_id=session)) is None
    assert rig.store.messages(PORT)["kept"] == 2


def test_clear_of_a_port_that_was_never_heard_of_removes_nothing():
    assert a_store().clear("COM-NEVER") == 0


def test_a_node_that_says_ready_and_not_confirmed_is_not_taken_for_ready():
    rig = a_rig()
    real = rig.backend.snapshot

    def snapshot():
        seen = real()
        return {**seen, "config_status": {**seen["config_status"], "inventory_confirmed": False}}

    rig.backend.snapshot = snapshot
    assert refused(rig) == (
        "The node is still sending its settings and its node list. Nothing was sent.")


def test_two_messages_that_arrive_at_once_for_the_last_place_take_one(monkeypatch):
    real_lock = threading.Lock
    first_is_inside, second_is_waiting = threading.Event(), threading.Event()
    clock_calls: list = []

    class LockThatSaysWhenAThreadWaits:
        def __init__(self) -> None:
            self._lock = real_lock()

        def __enter__(self):
            if not self._lock.acquire(blocking=False):
                second_is_waiting.set()
                self._lock.acquire()

        def __exit__(self, *exc) -> None:
            self._lock.release()

    def a_clock_that_holds_the_first():
        clock_calls.append(1)
        if len(clock_calls) == 1:
            first_is_inside.set()
            second_is_waiting.wait(timeout=5)
        return 1_700_000_000.0

    with monkeypatch.context() as patched:
        patched.setattr(threading, "Lock", LockThatSaysWhenAThreadWaits)
        store = MeshMessages(limit=1, clock=a_clock_that_holds_the_first)
    first = threading.Thread(target=store.heard, args=(an_event(packet_id=1),))
    second = threading.Thread(target=store.heard, args=(an_event(packet_id=2),))
    first.start()
    assert first_is_inside.wait(timeout=5)
    second.start()
    first.join()
    second.join()
    seen = store.messages(PORT)
    assert (seen["kept"], seen["dropped"]) == (1, 1)


def test_a_store_with_no_clock_given_stamps_the_real_time_in_whole_seconds():
    at = MeshMessages().heard(an_event())["at"]
    assert type(at) is int
    assert abs(at - time.time()) < 5


def test_no_two_messages_of_the_run_share_an_id_across_ports_deletes_and_clears():
    store = a_store()
    made = [store.heard(an_event(port="COM-A", packet_id=n))["id"] for n in (1, 2, 3)]
    made.append(store.heard(an_event(port="COM-B"))["id"])
    store.delete("COM-A", made[1])
    made.append(store.heard(an_event(port="COM-A", packet_id=4))["id"])
    store.clear("COM-B")
    made.append(store.heard(an_event(port="COM-B", packet_id=9))["id"])
    assert len(set(made)) == len(made)
    kept = [m["id"] for port in ("COM-A", "COM-B") for m in store.messages(port)["messages"]]
    assert len(set(kept)) == len(kept) == 4


def test_a_message_that_went_out_has_an_id_of_its_own_among_those_that_came_in():
    rig = a_rig()
    ids = [rig.store.heard(an_event(packet_id=1))["id"], rig.send()["id"],
           rig.store.heard(an_event(packet_id=2))["id"], rig.send()["id"]]
    assert len(set(ids)) == 4


def test_a_clear_while_a_message_is_written_leaves_the_message_and_never_overfills_the_list():
    rig = a_rig(limit=2)
    rig.dm.before_write = lambda: rig.store.clear(PORT)
    rig.send("goes out")
    rig.dm.before_write = None
    assert rig.store.heard(an_event(packet_id=1)) is not None
    seen = rig.store.messages(PORT)
    assert [m["text"] for m in seen["messages"]] == ["goes out", "hello mesh"]
    assert (seen["kept"], seen["dropped"]) == (2, 0)
    assert rig.store.heard(an_event(packet_id=2)) is not None
    assert rig.store.messages(PORT)["kept"] == 2


def test_a_delete_while_a_message_is_written_leaves_the_message_and_its_place():
    rig = a_rig(limit=2)
    old = rig.store.heard(an_event(packet_id=1))
    rig.dm.before_write = lambda: rig.store.delete(PORT, old["id"])
    rig.send("goes out")
    rig.dm.before_write = None
    assert rig.store.heard(an_event(packet_id=2)) is not None
    seen = rig.store.messages(PORT)
    assert [m["text"] for m in seen["messages"]][0] == "goes out"
    assert (seen["kept"], seen["dropped"]) == (2, 0)


def test_a_named_channel_0_is_used_as_named_and_is_not_taken_for_none_named():
    rig = a_rig(channels=((0, "Old", 2), (3, "Main", 1)))
    rig.send(channel=0)
    assert what_went_out(rig)["packet"][3] == (mp.WT_VARINT, 0)
    assert rig.store.messages(PORT)["messages"][0]["channel"] == 0


def test_a_named_channel_0_that_is_not_set_up_is_refused_not_sent_on_the_primary():
    rig = a_rig(channels=((3, "Main", 1),))
    assert refused(rig, channel=0) == "Channel 0 is not set up on this node. Nothing was sent."


def test_a_named_node_0_is_refused_as_not_in_the_list_not_sent_to_everyone():
    assert refused(a_rig(), to=0) == (
        "Node !00000000 is not in this node's list. Nothing was sent.")


HALF_AN_EMOJI = "hi " + chr(0xD83D)
WRONG_CHANNEL = {"channel": 5}
WRONG_NODE = {"to": 0x12345678}


@pytest.mark.parametrize("rig, text, kw, begins", [
    (a_full_rig, " " * 300, {}, "Type a message first."),
    (a_full_rig, " " * 300, WRONG_CHANNEL, "Type a message first."),
    (a_full_rig, "a" * 300, WRONG_CHANNEL, "A message holds at most 233 bytes. This one has 300."),
    (a_full_rig, "a" * 300, WRONG_NODE, "A message holds at most 233 bytes. This one has 300."),
    (a_full_rig, "a" * 300, {}, "A message holds at most 233 bytes. This one has 300."),
    (a_full_rig, HALF_AN_EMOJI, WRONG_CHANNEL, "That text holds a character"),
    (a_full_rig, HALF_AN_EMOJI, WRONG_NODE, "That text holds a character"),
    (a_full_rig, HALF_AN_EMOJI, {}, "That text holds a character"),
    (lambda: a_full_rig(confirmed=False), HALF_AN_EMOJI, {}, "The node is still sending"),
    (lambda: a_full_rig(confirmed=False), "a" * 300, {}, "The node is still sending"),
    (lambda: a_full_rig(neighbors=(PEER, 2)), "hi", {"to": 2}, "Node !00000002 cannot be written"),
    (a_full_rig, "hi", {"to": 2}, "Node !00000002 is not in this node's list."),
    (a_full_rig, "hi", {"to": OWN, "channel": 5}, "Channel 5 is not set up"),
    (a_full_rig, "hi", {"to": OWN}, "That is this node's own number."),
], ids=[
    "blank at the limit", "blank before a channel", "bytes before a channel",
    "bytes before a node", "bytes at the limit", "unsendable before a channel",
    "unsendable before a node", "unsendable at the limit", "unfinished before unsendable",
    "unfinished before bytes", "a low node at the limit", "not in the list before a low node",
    "a channel before the node's own number", "the node's own number at the limit",
])
def test_the_checks_of_a_send_run_in_their_order(rig, text, kw, begins):
    assert refused(rig(), text, **kw).startswith(begins)


def test_a_text_packet_of_a_real_backend_is_kept_as_the_hub_publishes_it():
    events: list = []
    backend = MeshtasticBackend(lambda frame: None, on_event=lambda kind, data: events.append(
        (kind, data)))
    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, b"hi there")
    packet = (mp.field_fixed32(1, PEER) + mp.field_fixed32(2, OWN) + mp.field_varint(3, 1)
              + mp.field_bytes(4, data) + mp.field_fixed32(6, 4711))
    backend.feed_bytes(StreamFramer.frame(mp.field_bytes(2, packet)))
    [(kind, payload)] = [event for event in events if event[0] == "mesh_text"]
    published = {**payload, "port": PORT, "session_id": backend.session_id}
    assert "mesh." + kind[5:] == "mesh.text"
    record = MeshMessages().heard(published)
    assert (record["from_num"], record["from_id"], record["to_num"], record["to_id"]) == (
        PEER, "!1ba746ac", OWN, "!043ae298")
    assert (record["direct"], record["channel"], record["text"], record["packet_id"]) == (
        True, 1, "hi there", 4711)
    assert (record["port"], record["session_id"]) == (PORT, backend.session_id)
