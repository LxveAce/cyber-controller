"""Each sighting the ingestor reads under one of five old names is also published once on its
feed: a record nobody can change, with the attachment that heard it and its number there. The
old route runs as it did, and the record leaves after the lock all ports share is released.

No test here sleeps. A mailbox is waited for with ``EventFeed.idle``.
"""
from __future__ import annotations

import dataclasses
import logging
import re
import threading
from typing import Annotated, NamedTuple

import pytest

from src.core import target_ingest
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.drive.board_feed import BoardSource
from src.core.node_link import NodeLink
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose, EventFeed, Link
from src.core.serial_handler import _CappedLine
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol
from src.protocols.base import ParsedEvent
from src.protocols.events import (
    ApSeen,
    BleReport,
    BleSeen,
    BoardSaid,
    ClientSeen,
    Length,
    Mac,
    ReportForm,
    record,
)

#: Longer than anything here takes unless it is broken. Nothing waits this long when it works.
PATIENCE = 10.0
PORT = "SYNTHETIC_A"

AP_LINE = "AP: MyLab BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42"
ROGUE_LINE = "[GUARDIAN] ROGUE AP: EvilTwin | BSSID: 11:22:33:44:55:66 | CH: 6 | RSSI: -30"
CLIENT_LINE = "Client: 11:22:33:44:55:66 AP: AA:BB:CC:DD:EE:FF"
BLE_LINE = "BLE: 02:00:00:00:00:01 Name: Watch RSSI: -60"
LIVE_LINE = "-60 Device: Watch"
LIST_LINE = "[0][RSSI:-60] Watch"

AP_FIELDS = dict(address=Mac("DE:AD:BE:EF:00:11"), name="MyLab", name_incomplete=False,
                 channel=6, rssi=-42, auth="", band="", rogue=False, run=None, number=None)


@record
class Stopped(BoardSaid):
    """Something a board says of itself. No such record is declared outside the tests yet."""

    OLD = "stopped"
    OLD_KEYS = {"word": "message"}
    word: Annotated[str, Length(0, 32)]


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True

    def __init__(self, port: str = PORT) -> None:
        self.port = port
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)

    def feed(self, line) -> None:
        for callback in list(self.callbacks):
            callback(line)


class StuckOnce(FakeConnection):
    """A connection that fails the first time a callback is taken off it."""

    def __init__(self, port: str = PORT) -> None:
        super().__init__(port)
        self.stuck = True

    def remove_line_callback(self, callback) -> None:
        if self.stuck:
            self.stuck = False
            raise RuntimeError("the connection would not let go")
        super().remove_line_callback(callback)


class HeldBeforePublishing(FakeConnection):
    """A connection whose reader's stamp the test can hold. The ingestor reads the stamp
    after a line's parser has returned and just before the line's record is published, so a
    record waits there. Taking a callback off it can be held too, which the ingestor does
    with the lock all ports share held, once the attachment is no longer the port's."""

    def __init__(self, port: str = PORT) -> None:
        super().__init__(port)
        self.hold = False
        self.made = threading.Event()
        self.publish = threading.Event()
        self.gone = threading.Event()
        self.let_go = threading.Event()

    @property
    def heard_at(self) -> float:
        if self.hold:
            self.made.set()
            assert self.publish.wait(PATIENCE), "the test never let its record go"
        return 1.0

    def remove_line_callback(self, callback) -> None:
        if self.hold:
            self.gone.set()
            assert self.let_go.wait(PATIENCE), "the test never let the port go"
        super().remove_line_callback(callback)


class HeldOnInstall(FakeConnection):
    """A connection that holds whoever gives it a callback. The ingestor gives it one with
    the lock all ports share held, before the attachment is the port's."""

    def __init__(self, port: str = PORT) -> None:
        super().__init__(port)
        self.installing = threading.Event()
        self.install = threading.Event()

    def on_line(self, callback) -> None:
        self.installing.set()
        assert self.install.wait(PATIENCE), "the test never let the attach go on"
        super().on_line(callback)


class NodeConnection(NodeLink):
    """A node link as far as its class goes. It is made with no gateway and no key."""

    def __init__(self, port: str) -> None:
        self.port = port
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)

    def feed(self, line) -> None:
        for callback in list(self.callbacks):
            callback(line)


class Says:
    """A parser made in the test. It gives each line what the test named for it, and calls
    what it named when that is a function."""

    protocol_name = "made-in-test"

    def __init__(self, said: dict) -> None:
        self.said = said

    def parse_line(self, line):
        given = self.said.get(line)
        return given() if callable(given) else given


class Inbox:
    """A handler that keeps each record with where it was heard, and its line when it asked."""

    def __init__(self) -> None:
        self.got = []
        self.listening = None

    def __call__(self, event, heard, *line) -> None:
        self.got.append((event, heard, *line))

    @property
    def records(self) -> list:
        return [each[0] for each in self.got]

    @property
    def heards(self) -> list:
        return [each[1] for each in self.got]

    @property
    def lines(self) -> list:
        return [each[2] for each in self.got]

    def only(self) -> tuple:
        assert len(self.got) == 1, f"the handler was handed {len(self.got)} records, not one"
        return self.got[0]


class Clock:
    """The ingestor's clock, moved by the test."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 1_000_000.0 + self.now


class Rig:
    """The ingestors one test made, closed when it ends so no mailbox's thread outlives it."""

    def __init__(self) -> None:
        self.pool = TargetPool(EventBus())
        self.made = []

    def ingestor(self) -> TargetIngestor:
        self.made.append(TargetIngestor(self.pool))
        return self.made[-1]

    def wire(self, protocol=None, connection=None):
        ingestor = self.ingestor()
        connection = connection or FakeConnection()
        ingestor.attach(connection, protocol or get_protocol("marauder"))
        return ingestor, connection


@pytest.fixture
def rig():
    rig = Rig()
    yield rig
    for ingestor in rig.made:
        ingestor.close()


def listen(feed: EventFeed, *types, raw: bool = False) -> Inbox:
    inbox = Inbox()
    inbox.listening = feed.on(inbox, *types, name="a test's mailbox", queue=64,
                              at_close=AtClose.DROP, raw=raw)
    return inbox


def settle(feed: EventFeed) -> None:
    assert feed.idle(PATIENCE), "the mailbox never emptied"


def fields(made) -> dict:
    return dataclasses.asdict(made)


def ap_event(**more) -> ParsedEvent:
    return ParsedEvent("ap_found", {"bssid": "DE:AD:BE:EF:00:11", "ssid": "MyLab", "channel": 6,
                                    "rssi": -42, **more})


def ap_record() -> ApSeen:
    return ApSeen(**{**AP_FIELDS, "auth": "WPA2"})


#: What the ingestor logs of a fault beside a record: its kind and where it rose. A fault's
#: own words may quote the line or a field, and so may a traceback.
RECORD_FAULT = (rf"TargetIngestor: record error on {PORT}: RuntimeError at "
                r"test_feed_tap\.py:\d+ in broken")
FEED_FAULT = RECORD_FAULT.replace("record error", "feed error")


def logged(caplog, level: int = logging.ERROR) -> list[str]:
    """Each thing the ingestor logged from *level* up, as a log file holds it: the words with
    their values in place, and under them whatever the logging system adds of an error."""
    whole = logging.Formatter("%(message)s")
    return [whole.format(entry) for entry in caplog.records
            if entry.name == target_ingest.__name__ and entry.levelno >= level]


def holds_nothing_of(texts: list[str], *private: str) -> bool:
    return not any(value in text for text in texts for value in private)


def drain(feed: EventFeed) -> Inbox:
    """A mailbox that hands over what it accepted, whatever became of the session since."""
    inbox = Inbox()
    inbox.listening = feed.on(inbox, name="a test's drain", queue=8, at_close=AtClose.DRAIN)
    return inbox


def published_while_its_port_is_given_up(ingestor, old: HeldBeforePublishing, give_up,
                                         monkeypatch) -> None:
    """Hold the record of the line ``held`` after its parser returned. Start *give_up*, which
    replaces or removes *old*'s attachment, and hold it where the attachment is no longer the
    port's and the lock all ports share is still held, so nothing has yet waited for the old
    session's handlers. Publish the record there, then let both go on."""
    real, published = ingestor.feed.publish, threading.Event()

    def publish(event, heard, raw):
        real(event, heard, raw)
        published.set()

    old.hold = True
    reader = threading.Thread(target=old.feed, args=("held",), daemon=True)
    reader.start()
    assert old.made.wait(PATIENCE), "the record was never made"
    giving_up = threading.Thread(target=give_up, daemon=True)
    giving_up.start()
    assert old.gone.wait(PATIENCE), "the port was never given up"
    monkeypatch.setattr(ingestor.feed, "publish", publish)
    old.publish.set()
    assert published.wait(PATIENCE), "the record was never published"
    old.let_go.set()
    for thread in (reader, giving_up):
        thread.join(PATIENCE)
        assert not thread.is_alive()


def ble_line(last: int) -> str:
    return f"BLE: 02:00:00:00:00:0{last} Name: Watch RSSI: -60"


@pytest.mark.parametrize("firmware, line, old_name, kind, expected", [
    ("marauder", AP_LINE, "ap_found", ApSeen, AP_FIELDS),
    ("halehound", ROGUE_LINE, "rogue_ap", ApSeen,
     dict(address=Mac("11:22:33:44:55:66"), name="EvilTwin", name_incomplete=False, channel=6,
          rssi=-30, auth="", band="", rogue=True, run=None, number=None)),
    ("marauder", CLIENT_LINE, "client_found", ClientSeen,
     dict(address=Mac("11:22:33:44:55:66"), ap=Mac("AA:BB:CC:DD:EE:FF"), channel=None,
          rssi=None, run=None, number=None)),
    ("marauder", BLE_LINE, "ble_found", BleSeen,
     dict(address=Mac("02:00:00:00:00:01"), address_type="", name="Watch", name_hex=None,
          name_incomplete=False, label="", label_incomplete=False, rssi=-60, company=None,
          appearance=None, seen_as="", tracker=False)),
    ("marauder", LIVE_LINE, "ble_observation", BleReport,
     dict(label="Watch", rssi=-60, form=ReportForm.LIVE, run=None, number=None,
          label_truncated=False)),
], ids=["ap_found", "rogue_ap", "client_found", "ble_found", "ble_observation"])
def test_a_line_under_each_old_name_reaches_a_mailbox_once_as_its_record(
        rig, firmware, line, old_name, kind, expected):
    protocol = get_protocol(firmware)
    ingestor, connection = rig.wire(protocol)
    inbox = listen(ingestor.feed, raw=True)

    connection.feed(line)
    settle(ingestor.feed)

    made, heard, handed = inbox.only()
    assert type(made) is kind and made.event_type == old_name
    assert fields(made) == expected
    assert (heard.seq, heard.port, heard.firmware, heard.link) == (
        1, PORT, protocol.protocol_name, Link.WIRED)
    assert type(handed) is str and handed == line


def test_a_listed_report_carries_the_run_and_the_session_its_row_in_the_list_has(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)

    connection.feed(LIST_LINE)
    settle(ingestor.feed)

    made, heard = inbox.only()
    (row,) = ingestor.ble_observations()
    assert fields(made) == dict(label="Watch", rssi=-60, form=ReportForm.LIST,
                                run=int(row["scan_epoch"]), number=0, label_truncated=False)
    assert heard.session == int(row["connection_epoch"])


def test_a_line_the_reader_cut_at_its_cap_is_handed_on_as_plain_text(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed, raw=True)

    connection.feed(_CappedLine(AP_LINE))
    settle(ingestor.feed)

    made, _, handed = inbox.only()
    assert type(made) is ApSeen
    assert type(handed) is str, "the mailbox was handed the reader's own class of line"
    assert handed == AP_LINE


def test_a_line_with_no_room_arrives_as_none_and_is_counted_apart_from_records(
        rig, monkeypatch):
    # Room for one sighting of any bridged class, and so for no line that many characters long.
    room = EventFeed.MAILBOX_BYTES // 4096
    monkeypatch.setattr(EventFeed, "MAILBOX_BYTES", room)
    short, long = "a line there is room for", "x" * room
    ingestor, connection = rig.wire(Says({short: ap_event(), long: ap_event()}))
    inbox = listen(ingestor.feed, raw=True)

    connection.feed(short)
    settle(ingestor.feed)
    connection.feed(long)
    settle(ingestor.feed)

    assert [type(made) for made in inbox.records] == [ApSeen, ApSeen]
    assert inbox.lines == [short, None]
    state = inbox.listening.state()
    assert state.raw_dropped == 1, "the line that had no room is counted as a line"
    assert (state.dropped, state.late, state.lost) == (0, 0, 0), "no record was lost with it"
    assert (state.waiting, state.waiting_bytes) == (0, 0)
    assert EventFeed.MAILBOX_BYTES == room


class Read(NamedTuple):
    """How one field of a record is read from the dict a parser gives the old route."""

    #: The old key the record's ``data`` gives the field back under.
    key: str
    #: The old keys it is read from. The first that gives a value is taken.
    chain: tuple[str, ...]
    #: An ``address``; a ``name`` or a ``label``, which are cut at 64; other ``text``; a
    #: ``number``; a ``place`` in a board's list, given with its run or not at all; a ``flag``.
    kind: str
    #: For a flag, the key of the text it marks as cut.
    marks: str = ""


ROADS = {
    ApSeen: (
        Read("bssid", ("bssid",), "address"), Read("ssid", ("ssid",), "name"),
        Read("name_incomplete", ("name_incomplete",), "flag", "ssid"),
        Read("channel", ("channel", "ch"), "number"), Read("rssi", ("rssi",), "number"),
        Read("encryption", ("encryption", "enc", "auth"), "text"),
        Read("band", ("band",), "text"),
        Read("run", ("run",), "place"), Read("index", ("index",), "place")),
    ClientSeen: (
        Read("client_mac", ("client_mac", "mac"), "address"),
        Read("ap_mac", ("ap_mac", "bssid", "ap"), "address"),
        Read("channel", ("channel", "ch"), "number"), Read("rssi", ("rssi",), "number"),
        Read("run", ("run",), "place"), Read("index", ("index",), "place")),
    BleSeen: (
        Read("mac", ("mac", "addr", "address"), "address"),
        Read("type", ("address_type", "type"), "text"), Read("name", ("name",), "name"),
        Read("name_hex", ("name_hex",), "bytes"),
        Read("name_incomplete", ("name_incomplete",), "flag", "name"),
        Read("label", ("label",), "label"),
        Read("label_incomplete", ("label_incomplete",), "flag", "label"),
        Read("rssi", ("rssi",), "number"), Read("company", ("mfgr_id", "company"), "number"),
        Read("appr", ("appr",), "number"), Read("kind", ("kind",), "text"),
        Read("tracker", ("tracker",), "flag")),
    BleReport: (
        Read("label", ("label",), "text"), Read("rssi", ("rssi",), "number"),
        Read("format", ("format",), "text"),
        Read("reported_index", ("reported_index",), "number"),
        Read("label_truncated", ("label_truncated",), "flag"),
        Read("addressable", ("addressable",), "flag")),
}


def found(given: dict, chain: tuple[str, ...]):
    """The first value *chain* finds in the dict a parser gave, or None."""
    for key in chain:
        value = given.get(key)
        if value is not None and value != "":
            return value
    return None


def roads_agree(made, given: dict) -> None:
    """Hold each field of a record's ``data`` beside what its chain finds in the old dict."""
    data, reads = made.data, ROADS[type(made)]
    chains = {read.key: read.chain for read in reads}
    assert set(data) <= set(chains), "the record gives the old route a key no chain reads"
    place = [found(given, chains[key]) for key in ("run", "index") if key in chains]
    for read in reads:
        value, where = found(given, read.chain), f"{type(made).__name__}.data[{read.key!r}]"
        if read.kind == "address":
            assert data.get(read.key) == (None if value is None else Mac.of(value)), where
        elif read.kind == "name":
            assert data.get(read.key) == (None if value is None else value[:64]), where
        elif read.kind == "label":
            assert data[read.key] == (value or "")[:64], where
        elif read.kind == "text":
            assert data[read.key] == (value or ""), where
        elif read.kind in ("number", "bytes"):
            assert data.get(read.key) == value, where
        elif read.kind == "place":
            assert data.get(read.key) == (None if None in place else value), where
        else:
            marked = found(given, chains[read.marks]) if read.marks else None
            cut = isinstance(marked, str) and len(marked) > 64
            assert data[read.key] is (bool(value) or cut), where


def both_roads(rig, protocol, line):
    """Feed one line, and give its record with the name and the dict the old route was given."""
    ingestor, connection = rig.wire(protocol)
    old = []
    ingestor.add_event_observer(lambda event, port: old.append((event.event_type,
                                                                dict(event.data))))
    inbox = listen(ingestor.feed)
    connection.feed(line)
    settle(ingestor.feed)
    ((name, given),) = old
    made = inbox.only()[0]
    assert made.event_type == name
    return made, given


@pytest.mark.parametrize("firmware, line", [
    ("marauder", AP_LINE), ("halehound", ROGUE_LINE), ("marauder", CLIENT_LINE),
    ("marauder", BLE_LINE), ("marauder", LIVE_LINE), ("marauder", LIST_LINE),
    ("marauder", "-60 Device: " + "L" * 300),
    ("lxveos", "LXVEOS/1 ap bssid=de:ad:be:ef:00:02 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2"),
    ("lxveos", "LXVEOS/1 sta mac=aa:bb:cc:00:11:22 ap=de:ad:be:ef:00:01 rssi=-58 frames=42 "
               "essid=4d794e6574"),
    ("lxveos", "LXVEOS/1 ble addr=aa:bb:cc:dd:ee:ff type=random rssi=-55 name=4d79 company=76 "
               "fp=1 appr=64 tracker=1"),
], ids=["marauder ap", "halehound rogue", "marauder client", "marauder ble", "marauder live",
        "marauder list", "marauder long label", "lxveos ap", "lxveos sta", "lxveos ble"])
def test_both_roads_carry_what_a_firmware_printed_field_by_field(rig, firmware, line):
    made, given = both_roads(rig, get_protocol(firmware), line)

    roads_agree(made, given)


def test_a_field_the_old_dict_lacks_is_still_given_as_empty_or_as_false(rig):
    seen, seen_as = both_roads(rig, None, AP_LINE)
    device, device_as = both_roads(rig, None, BLE_LINE)

    assert not {"name_incomplete", "encryption", "band"} & set(seen_as)
    assert (seen.data["name_incomplete"], seen.data["encryption"], seen.data["band"]) == (
        False, "", "")
    assert not {"name_incomplete", "label_incomplete", "label", "type", "kind"} & set(device_as)
    assert (device.data["name_incomplete"], device.data["label_incomplete"]) == (False, False)
    assert (device.data["label"], device.data["type"], device.data["kind"]) == ("", "", "")


@pytest.mark.parametrize("name, given, flags, texts", [
    ("ap_found", {"bssid": "DE:AD:BE:EF:00:11", "ssid": "n" * 70},
     {"name_incomplete": True}, {"ssid": "n" * 64}),
    ("ap_found", {"bssid": "DE:AD:BE:EF:00:11", "ssid": "n" * 64},
     {"name_incomplete": False}, {"ssid": "n" * 64}),
    ("ap_found", {"bssid": "DE:AD:BE:EF:00:11", "ssid": "Part of", "name_incomplete": True},
     {"name_incomplete": True}, {"ssid": "Part of"}),
    ("ble_found", {"mac": "02:00:00:00:00:01", "name": "n" * 70, "label": "Tag"},
     {"name_incomplete": True, "label_incomplete": False}, {"name": "n" * 64, "label": "Tag"}),
    ("ble_found", {"mac": "02:00:00:00:00:01", "name": "Watch", "label": "l" * 65},
     {"name_incomplete": False, "label_incomplete": True},
     {"name": "Watch", "label": "l" * 64}),
    ("ble_found", {"mac": "02:00:00:00:00:01", "name": "n" * 64, "label": "l" * 64},
     {"name_incomplete": False, "label_incomplete": False},
     {"name": "n" * 64, "label": "l" * 64}),
], ids=["long name", "name at the bound", "name marked by the parser", "long device name",
        "long label", "both at the bound"])
def test_a_flag_is_true_only_where_the_old_one_was_or_the_text_was_cut_to_64(
        rig, name, given, flags, texts):
    made, old = both_roads(rig, Says({"a line": ParsedEvent(name, dict(given))}), "a line")

    roads_agree(made, old)
    assert {key: made.data[key] for key in flags} == flags
    assert {key: made.data[key] for key in texts} == texts


class Hub:
    """The hub a board source publishes to, as far as it is used here."""

    def __init__(self) -> None:
        self.published = []

    def publish(self, topic, item) -> None:
        self.published.append((topic, item))


def test_the_two_roads_differ_on_purpose_for_a_security_word_past_160_characters(rig):
    whole, long = "W" * 160, "W" * 161
    ingestor, connection = rig.wire(Says({"whole": ap_event(encryption=whole),
                                          "long": ap_event(encryption=long)}))
    inbox = listen(ingestor.feed)
    hub = Hub()
    road = BoardSource(ingestor, hub)
    assert road.start(None, {})["running"]

    connection.feed("whole")
    settle(ingestor.feed)

    assert inbox.only()[0].auth == whole
    ((topic, row),) = hub.published
    assert (topic, row.auth, road.status()["dropped"]) == ("observation", whole, 0)

    connection.feed("long")
    settle(ingestor.feed)

    # The feed keeps the sighting, and its word is unknown.
    assert fields(inbox.records[1]) == AP_FIELDS
    _, (topic, row) = hub.published
    assert (topic, row.auth, road.status()["dropped"]) == ("observation", "", 0)


def test_one_sessions_records_are_numbered_from_one_each_one_more_than_the_last(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)

    # The reports come last: once this parser has read one, it takes a later sighting's
    # line for a name heard on the air.
    for line in (AP_LINE, "a line that is no sighting", BLE_LINE, CLIENT_LINE, LIVE_LINE,
                 LIST_LINE):
        connection.feed(line)
    settle(ingestor.feed)

    assert [type(made) for made in inbox.records] == [ApSeen, BleSeen, ClientSeen, BleReport,
                                                      BleReport]
    assert [heard.seq for heard in inbox.heards] == [1, 2, 3, 4, 5]
    assert len({heard.session for heard in inbox.heards}) == 1


def test_a_line_parsed_for_an_attachment_that_is_no_longer_current_takes_no_number(rig):
    current = [True]

    def lapse():
        # The attachment stops being the port's while this line is parsed.
        current[0] = False
        return ap_event()

    ingestor, connection = rig.ingestor(), FakeConnection()
    parser = Says({"first": ap_event(), "lapsed": lapse, "back": ap_event()})
    ingestor.reconcile(connection, parser, is_current=lambda: current[0])
    inbox = listen(ingestor.feed, raw=True)

    connection.feed("first")
    connection.feed("lapsed")
    current[0] = True
    connection.feed("back")
    settle(ingestor.feed)

    assert inbox.lines == ["first", "back"]
    assert [heard.seq for heard in inbox.heards] == [1, 2]


def test_a_record_the_parser_made_as_its_link_lapsed_is_still_of_its_open_session(rig):
    """Nothing tells the ingestor that a link dropped, so the session of such a port stays
    open. A record its parser made from a line read before the drop is published there. The
    old route asks the port's owner about the link once more and refuses the record, and the
    feed has no such instant to refuse it at."""
    current = [True]

    def lapse():
        current[0] = False
        return Stopped(word="last")

    ingestor, connection = rig.ingestor(), FakeConnection()
    ingestor.reconcile(connection, Says({"lapsed": lapse}), is_current=lambda: current[0])
    routed = []
    ingestor.add_event_observer(lambda event, port: routed.append(event.event_type))
    box = drain(ingestor.feed)

    connection.feed("lapsed")
    settle(ingestor.feed)

    assert [(made.word, heard.seq) for made, heard in box.got] == [("last", 1)]
    assert routed == [] and box.listening.state().late == 0


def test_each_record_cut_from_one_line_has_its_own_number_in_the_order_of_the_cut(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed, raw=True)

    connection.feed("-60 Device: Watch-61 Device: Phone-62 Device: Tag")
    settle(ingestor.feed)

    assert [(made.label, heard.seq, handed) for made, heard, handed in inbox.got] == [
        ("Watch", 1, "-60 Device: Watch"), ("Phone", 2, "-61 Device: Phone"),
        ("Tag", 3, "-62 Device: Tag")]


def test_a_second_attachment_on_the_port_has_a_higher_session_and_starts_again_at_one(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)

    connection.feed(AP_LINE)
    connection.feed(AP_LINE)
    # A mailbox that drops at a close lets go of what still waits from a session that closes.
    settle(ingestor.feed)
    ingestor.attach(connection, get_protocol("marauder"))
    connection.feed(AP_LINE)
    settle(ingestor.feed)

    first, second, third = inbox.heards
    assert (first.seq, second.seq, third.seq) == (1, 2, 1)
    assert first.session == second.session < third.session


def test_after_a_replaced_sessions_close_returned_nothing_of_it_reaches_a_handler(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)
    told = []
    inline = ingestor.feed.on(lambda event, heard: told.append(heard.session), Stopped,
                              name="a test's handler")
    connection.feed(AP_LINE)
    settle(ingestor.feed)
    old_callback, old = connection.callbacks[0], inbox.only()[1]

    ingestor.attach(connection, get_protocol("marauder"))
    # A reader that still holds the old callback, and a record that was already on its way.
    old_callback(AP_LINE)
    ingestor.feed.publish(Stopped(word="late"), dataclasses.replace(old, seq=2), "")
    settle(ingestor.feed)

    assert len(inbox.got) == 1 and told == []
    assert (inline.state().late, inbox.listening.state().late) == (1, 1)


GIVE_UP = {
    "taken again": lambda ingestor, old: ingestor.attach(FakeConnection(), Says({})),
    "detached": lambda ingestor, old: ingestor.detach(old),
}


@pytest.mark.parametrize("how", GIVE_UP)
def test_a_record_made_before_its_port_was_given_up_and_published_after_reaches_nobody(
        rig, monkeypatch, how):
    """The feed ends a session inside the lock in which its attachment stops being the
    port's. A record the old parser had already made is then for a closed session, before
    anything has waited for that session's handlers, and the old route refuses it as well."""
    old = HeldBeforePublishing()
    ingestor, _ = rig.wire(
        Says({"before": Stopped(word="before"), "held": Stopped(word="held")}), old)
    told, routed = [], []
    inline = ingestor.feed.on(lambda event, heard: told.append(event.word), Stopped,
                              name="a test's handler")
    box = drain(ingestor.feed)
    ingestor.add_event_observer(lambda event, port: routed.append(event.data["message"]))
    old.feed("before")
    settle(ingestor.feed)

    published_while_its_port_is_given_up(
        ingestor, old, lambda: GIVE_UP[how](ingestor, old), monkeypatch)
    settle(ingestor.feed)

    assert told == ["before"] and [made.word for made in box.records] == ["before"], (
        "a record reached a handler after its attachment stopped being the port's")
    assert routed == ["before"], "the old route took what the feed refused"
    assert (inline.state().late, box.listening.state().late) == (1, 1)


@pytest.mark.parametrize("how", GIVE_UP)
def test_a_sighting_the_old_route_took_is_late_when_its_port_is_given_up_before_it_is_published(
        rig, monkeypatch, how):
    """A sighting is published once the lock all ports share is released, so its port can be
    given up in between. The pool then has the sighting and the feed counts it late. The two
    roads differ by the sightings that were on their way at that instant, each one counted."""
    old = HeldBeforePublishing()
    ingestor, _ = rig.wire(Says({"before": ap_event, "held": ap_event}), old)
    routed = []
    ingestor.add_event_observer(lambda event, port: routed.append(event.event_type))
    box = drain(ingestor.feed)
    old.feed("before")
    settle(ingestor.feed)

    published_while_its_port_is_given_up(
        ingestor, old, lambda: GIVE_UP[how](ingestor, old), monkeypatch)
    settle(ingestor.feed)

    assert routed == ["ap_found", "ap_found"], "the old route did not take the sighting"
    assert [heard.seq for heard in box.heards] == [1], (
        "a sighting was delivered for a session whose attachment was no longer the port's")
    assert box.listening.state().late == 1


def test_taking_a_port_again_waits_for_the_old_sessions_handler_only_after_the_shared_lock(rig):
    """A handler on the reader's thread may ask for the lock all ports share. The attach that
    replaces its session ends the session with that lock held, so it waits for nothing
    there. It waits for the handler once the lock is released."""
    old, new = FakeConnection(), HeldOnInstall()
    ingestor, _ = rig.wire(Says({"said": Stopped(word="said")}), old)
    running, ask, order = threading.Event(), threading.Event(), []

    def handler(event, heard):
        running.set()
        assert ask.wait(PATIENCE)
        with ingestor._attachment_lock:
            order.append("the handler took the lock")

    def attach():
        ingestor.attach(new, Says({}))
        order.append("the attach returned")

    ingestor.feed.on(handler, Stopped, name="a test's handler")
    reader = threading.Thread(target=old.feed, args=("said",), daemon=True)
    reader.start()
    assert running.wait(PATIENCE)
    attaching = threading.Thread(target=attach, daemon=True)
    attaching.start()
    assert new.installing.wait(PATIENCE)

    ask.set()
    new.install.set()
    for thread in (attaching, reader):
        thread.join(PATIENCE)

    assert not attaching.is_alive() and not reader.is_alive(), (
        "the attach waited for the handler with the lock all ports share held")
    assert order == ["the handler took the lock", "the attach returned"], (
        "the attach did not wait for the old session's handler")


def test_detaching_a_port_waits_for_its_sessions_handler_only_after_the_shared_lock(rig):
    old = HeldBeforePublishing()
    ingestor, _ = rig.wire(Says({"said": Stopped(word="said")}), old)
    running, ask, order = threading.Event(), threading.Event(), []

    def handler(event, heard):
        running.set()
        # Longer than the test waits for the detach, so a detach that waits here for this
        # handler is what fails the test.
        assert ask.wait(2 * PATIENCE)
        with ingestor._attachment_lock:
            order.append("the handler took the lock")

    def detach():
        ingestor.detach(old)
        order.append("the detach returned")

    ingestor.feed.on(handler, Stopped, name="a test's handler")
    reader = threading.Thread(target=old.feed, args=("said",), daemon=True)
    reader.start()
    assert running.wait(PATIENCE)
    old.hold = True
    detaching = threading.Thread(target=detach, daemon=True)
    detaching.start()
    assert old.gone.wait(PATIENCE), (
        "the detach waited for the handler with the lock all ports share held")

    ask.set()
    old.let_go.set()
    for thread in (detaching, reader):
        thread.join(PATIENCE)

    assert not detaching.is_alive() and not reader.is_alive()
    assert order == ["the handler took the lock", "the detach returned"], (
        "the detach did not wait for its session's handler")


def test_a_board_that_returns_on_a_new_connection_starts_a_session_and_ends_the_old_one(rig):
    """A wired board plugged back is given a new connection object, which is what replaces
    its attachment. Nothing else tells the ingestor that the board had gone."""
    ingestor, gone, back = rig.ingestor(), FakeConnection(), FakeConnection()
    ingestor.reconcile(gone, get_protocol("marauder"), is_current=lambda: True)
    inbox = listen(ingestor.feed)
    gone.feed(AP_LINE)
    settle(ingestor.feed)
    old = inbox.only()[1]

    ingestor.reconcile(back, get_protocol("marauder"), is_current=lambda: True)
    back.feed(AP_LINE)
    ingestor.feed.publish(ap_record(), dataclasses.replace(old, seq=2), "")
    settle(ingestor.feed)

    new = inbox.heards[1]
    assert len(inbox.got) == 2 and (new.seq, new.port) == (1, PORT)
    assert new.session > old.session
    assert inbox.listening.state().late == 1, "the session of the board that left is still open"


@pytest.mark.parametrize("connection, strict", [
    (FakeConnection, False), (StuckOnce, False), (StuckOnce, True),
], ids=["let go", "cleanup failed", "cleanup failed and raised"])
def test_detaching_a_port_closes_its_session_on_every_way_out(rig, connection, strict):
    ingestor, connection = rig.wire(connection=connection())
    inbox = listen(ingestor.feed)
    connection.feed(AP_LINE)
    settle(ingestor.feed)
    old = inbox.only()[1]

    if strict:
        with pytest.raises(RuntimeError, match="would not let go"):
            ingestor.detach(connection, strict=True)
    else:
        ingestor.detach(connection)
    ingestor.feed.publish(ap_record(), dataclasses.replace(old, seq=2), "")
    settle(ingestor.feed)

    assert len(inbox.got) == 1
    assert inbox.listening.state().late == 1, "the detached port's session is still open"


def test_before_the_part_named_session_a_kept_attachment_goes_on_with_its_session_and_count(
        rig):
    """Nothing tells the ingestor that a link dropped. A link that returns on the connection
    object it had, with the parser it had, keeps its attachment here."""
    ingestor, connection = rig.ingestor(), FakeConnection()
    first = ingestor.reconcile(connection, get_protocol("marauder"), is_current=lambda: True)
    inbox = listen(ingestor.feed)

    connection.feed(AP_LINE)
    again = ingestor.reconcile(connection, get_protocol("marauder"), is_current=lambda: True)
    connection.feed(AP_LINE)
    settle(ingestor.feed)

    assert again is first
    one, two = inbox.heards
    assert (one.seq, two.seq) == (1, 2) and one.session == two.session
    assert inbox.listening.state().late == 0


def test_a_reader_of_one_class_gets_each_of_them_in_order_with_gaps_and_none_dropped(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed, BleSeen)

    for line in (AP_LINE, ble_line(1), AP_LINE, AP_LINE, ble_line(2), ble_line(3), AP_LINE,
                 ble_line(4)):
        connection.feed(line)
    settle(ingestor.feed)

    assert [made.address for made in inbox.records] == [
        Mac(f"02:00:00:00:00:0{last}") for last in (1, 2, 3, 4)]
    numbers = [heard.seq for heard in inbox.heards]
    assert numbers == sorted(set(numbers)), "a number came out of order or twice"
    assert numbers[-1] - numbers[0] > len(numbers) - 1, "the access points took no numbers"
    # A gap is another class's number. Loss is what the mailbox counts.
    state = inbox.listening.state()
    assert (state.dropped, state.late, state.lost) == (0, 0, 0)


def test_a_listed_report_after_a_new_scan_carries_a_higher_run_which_is_its_rows(rig):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)

    connection.feed(LIST_LINE)
    ingestor.note_command_sent(PORT, "sniffbt")
    connection.feed(LIST_LINE)
    settle(ingestor.feed)

    before, after = inbox.records
    assert after.run > before.run
    assert [before.run, after.run] == [int(row["scan_epoch"])
                                       for row in ingestor.ble_observations()]


def test_a_scan_an_observer_notes_during_the_route_leaves_the_record_its_rows_run(rig):
    ingestor, connection = rig.wire()
    ingestor.add_event_observer(
        lambda event, port: ingestor.note_command_sent(port, "sniffbt"))
    inbox = listen(ingestor.feed)

    connection.feed(LIST_LINE)
    connection.feed(LIST_LINE)
    settle(ingestor.feed)

    rows = ingestor.ble_observations()
    assert rows[0]["scan_epoch"] != rows[1]["scan_epoch"], "the observer started no new scan"
    assert [made.run for made in inbox.records] == [int(row["scan_epoch"]) for row in rows]


def test_a_report_the_list_refuses_is_published_to_nobody(rig):
    # The list keeps no report from a port named in more than 512 characters. The bridge
    # would make a record of the same dict, so the list's refusal alone holds it back.
    port = "P" * 513
    live = get_protocol("marauder").parse_line(LIVE_LINE)
    assert type(typed("ble_observation", live.data)) is BleReport
    ingestor, connection = rig.wire(Says({"a report": live, "a sighting": ap_event}),
                                    FakeConnection(port))
    inbox = listen(ingestor.feed)

    connection.feed("a report")
    connection.feed("a sighting")
    settle(ingestor.feed)

    assert ingestor.ble_observations() == []
    made, heard = inbox.only()
    assert type(made) is ApSeen and heard.seq == 1, "the refused report took a number"


def test_a_record_from_the_parser_reaches_an_old_observer_under_its_old_name_and_keys(rig):
    given = ap_record()
    ingestor, connection = rig.wire(Says({"a line": given}))
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed, raw=True)

    connection.feed("a line")
    settle(ingestor.feed)

    made, heard, handed = inbox.only()
    assert made is given and (heard.seq, handed) == (1, "a line")
    (view,) = old
    assert view.event_type == "ap_found" and view.raw == "a line"
    assert view.data == {"bssid": "DE:AD:BE:EF:00:11", "ssid": "MyLab",
                         "name_incomplete": False, "channel": 6, "rssi": -42,
                         "encryption": "WPA2", "band": ""}
    assert view.event is given and view.heard == heard
    assert [target.mac.upper() for target in rig.pool.all()] == ["DE:AD:BE:EF:00:11"], (
        "the old route did not pool the record")


def test_what_a_board_says_of_itself_reaches_its_handler_before_the_old_observer(rig):
    said = Stopped(word="stopped")
    ingestor, connection = rig.wire(Says({"a line": said}))
    order = []
    ingestor.feed.on(lambda event, heard: order.append(("handler", event, heard.seq)), Stopped,
                     name="a test's handler")
    ingestor.add_event_observer(
        lambda event, port: order.append(("observer", event.event_type, event.data)))

    connection.feed("a line")

    assert order == [("handler", said, 1), ("observer", "stopped", {"message": "stopped"})]


def test_a_record_the_old_route_cannot_read_costs_that_route_the_record_and_not_the_reader(
        rig, monkeypatch, caplog):
    def broken(event, heard, raw):
        raise RuntimeError(f"no old view of {event!r} from {raw!r}")

    monkeypatch.setattr(target_ingest, "OldView", broken)
    ingestor, connection = rig.wire(Says({"new": ap_record(), "old": ap_event}))
    routed = []
    ingestor.add_event_observer(lambda event, port: routed.append(event.event_type))
    inbox = listen(ingestor.feed)

    with caplog.at_level(logging.ERROR, logger=target_ingest.__name__):
        connection.feed("new")
        connection.feed("old")
    settle(ingestor.feed)

    assert [heard.seq for heard in inbox.heards] == [1, 2], "the record was not published first"
    assert routed == ["ap_found"], "the reader stopped with the record"
    (said,) = logged(caplog)
    assert re.fullmatch(RECORD_FAULT, said), said
    assert holds_nothing_of([said], "MyLab", "DE:AD:BE:EF:00:11", "no old view")


def test_a_records_stamps_are_the_readers_where_the_connection_has_one(rig, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(target_ingest, "time", clock)
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)

    connection.feed(AP_LINE)
    connection.heard_at = 42.5
    connection.feed(AP_LINE)
    connection.heard_at, clock.now = None, 200.0
    connection.feed(AP_LINE)
    settle(ingestor.feed)

    assert [heard.at for heard in inbox.heards] == [100.0, 42.5, 200.0]
    assert [heard.wall for heard in inbox.heards] == [1_000_100.0, 1_000_100.0, 1_000_200.0]


def test_a_record_heard_through_a_node_says_so(rig):
    ingestor, connection = rig.wire(connection=NodeConnection("NODE_A"))
    inbox = listen(ingestor.feed)

    connection.feed(AP_LINE)
    settle(ingestor.feed)

    assert inbox.only()[1].link is Link.NODE


def test_reading_lines_starts_no_thread_while_no_mailbox_is_registered(rig):
    before = set(threading.enumerate())
    ingestor, connection = rig.wire()

    connection.feed(AP_LINE)
    connection.feed(LIST_LINE)

    assert [thread.name for thread in threading.enumerate() if thread not in before] == []
    assert ingestor.feed.handlers() == ()


def test_a_fault_in_making_a_record_costs_the_record_and_not_the_old_route(
        rig, monkeypatch, caplog):
    def broken(*given):
        raise RuntimeError(f"no record of {given!r}")

    monkeypatch.setattr(target_ingest, "typed", broken)
    ingestor, connection = rig.wire()
    routed = []
    ingestor.add_event_observer(lambda event, port: routed.append(event.event_type))
    inbox = listen(ingestor.feed)

    with caplog.at_level(logging.ERROR, logger=target_ingest.__name__):
        connection.feed(AP_LINE)
        connection.feed(LIST_LINE)
    settle(ingestor.feed)

    assert routed == ["ap_found", "ble_observation"], "the old route stopped with the record"
    assert rig.pool.count == 1 and len(ingestor.ble_observations()) == 1
    assert inbox.got == []
    said = logged(caplog)
    assert len(said) == 2 and all(re.fullmatch(RECORD_FAULT, each) for each in said), said
    assert holds_nothing_of(said, "MyLab", "DE:AD:BE:EF:00:11", "Watch", "no record of")


def test_a_fault_in_the_feed_costs_the_record_and_not_the_reader(rig, monkeypatch, caplog):
    def broken(event, heard, raw):
        raise RuntimeError(f"the feed broke on {event!r} from {raw!r}")

    ingestor, connection = rig.wire(Says({"old": ap_event(), "new": ap_record()}))
    monkeypatch.setattr(ingestor.feed, "publish", broken)
    routed = []
    ingestor.add_event_observer(lambda event, port: routed.append(event.event_type))

    with caplog.at_level(logging.ERROR, logger=target_ingest.__name__):
        connection.feed("old")
        connection.feed("new")

    assert routed == ["ap_found", "ap_found"], "the reader stopped with the feed"
    said = logged(caplog)
    assert len(said) == 2 and all(re.fullmatch(FEED_FAULT, each) for each in said), said
    assert holds_nothing_of(said, "MyLab", "DE:AD:BE:EF:00:11", "the feed broke")


def test_an_observer_that_rewrites_the_event_during_the_route_does_not_change_the_record(rig):
    def rewrite(event, port):
        event.event_type = "ble_found"
        event.data.clear()
        event.data.update(mac="02:00:00:00:00:99", name="Rewritten")
        event.raw = "rewritten"

    ingestor, connection = rig.wire()
    ingestor.add_event_observer(rewrite)
    inbox = listen(ingestor.feed, raw=True)

    connection.feed(AP_LINE)
    settle(ingestor.feed)

    made, _, handed = inbox.only()
    assert type(made) is ApSeen and fields(made) == AP_FIELDS
    assert handed == AP_LINE


@pytest.mark.parametrize("line", ["old", "new"], ids=["an old event", "a record"])
def test_another_thread_can_take_the_shared_lock_while_a_record_is_published(
        rig, monkeypatch, line):
    ingestor, connection = rig.wire(Says({"old": ap_event(), "new": ap_record()}))
    real, free = ingestor.feed.publish, {}

    def publish(event, heard, raw):
        def reach():
            for name in ("_attachment_lock", "_ble_lock"):
                lock = getattr(ingestor, name)
                free[name] = lock.acquire(timeout=0.3)
                if free[name]:
                    lock.release()

        other = threading.Thread(target=reach)
        other.start()
        other.join(PATIENCE)
        real(event, heard, raw)

    monkeypatch.setattr(ingestor.feed, "publish", publish)

    connection.feed(line)

    assert free, "nothing was published"
    assert free == {"_attachment_lock": True, "_ble_lock": True}, (
        "a record was published with a lock of the ingestor's held")


def test_a_scan_started_between_the_parse_and_the_lists_read_gives_record_and_row_one_run(
        rig, monkeypatch):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)
    real = ingestor._retain_ble_observation

    def retain(event, port, epoch):
        ingestor.note_command_sent(port, "sniffbt")
        return real(event, port, epoch)

    monkeypatch.setattr(ingestor, "_retain_ble_observation", retain)

    connection.feed(LIST_LINE)
    settle(ingestor.feed)

    (row,) = ingestor.ble_observations()
    assert inbox.only()[0].run == int(row["scan_epoch"])


def test_closing_the_ingestor_shuts_its_feed_to_new_handlers_and_to_later_lines(rig, caplog):
    ingestor, connection = rig.wire()
    inbox = listen(ingestor.feed)
    callback = connection.callbacks[0]
    connection.feed(AP_LINE)
    settle(ingestor.feed)
    assert len(inbox.got) == 1

    assert ingestor.feed_closing is None
    with caplog.at_level(logging.DEBUG, logger=target_ingest.__name__):
        ingestor.close()

    assert_shut(ingestor.feed)
    callback(AP_LINE)
    assert len(inbox.got) == 1
    assert ingestor.feed.handlers() == ()
    left = ingestor.feed_closing
    assert (left.lost, left.in_flight, left.resolved, left.names) == (0, 0, True, ())
    assert logged(caplog, logging.WARNING) == [], "a clean shutdown was logged as a loss"


def assert_shut(feed: EventFeed) -> None:
    with pytest.raises(RuntimeError, match="shut down"):
        feed.on(Inbox(), name="a late mailbox", queue=1, at_close=AtClose.DROP)


def test_a_close_that_runs_out_of_time_on_a_running_callback_still_shuts_the_feed(rig):
    parsing, go_on = threading.Event(), threading.Event()

    def slow():
        parsing.set()
        assert go_on.wait(PATIENCE)
        return ap_event()

    ingestor, connection = rig.wire(Says({"slow": slow}))
    inbox = listen(ingestor.feed)
    reader = threading.Thread(target=connection.feed, args=("slow",), daemon=True)
    reader.start()
    assert parsing.wait(PATIENCE)

    with pytest.raises(TimeoutError, match="callbacks did not finish"):
        ingestor.close(timeout=0.05)

    assert_shut(ingestor.feed)
    assert ingestor.feed_closing.wait(PATIENCE)
    go_on.set()
    reader.join(PATIENCE)
    assert not reader.is_alive() and inbox.got == []


def test_a_close_that_a_connection_would_not_let_go_of_still_shuts_the_feed(rig):
    ingestor, _ = rig.wire(connection=StuckOnce())

    with pytest.raises(RuntimeError, match="would not let go"):
        ingestor.close()

    assert_shut(ingestor.feed)
    assert ingestor.feed_closing.wait(PATIENCE)


def test_a_close_refused_from_inside_a_line_callback_leaves_the_feed_up(rig):
    """The close would wait for the callback that asks. It is refused before anything is
    fenced, lines are still read afterwards, and so their records are still published."""
    ingestor, connection = rig.wire()
    refused = []

    def close(event, port):
        with pytest.raises(RuntimeError, match="the ingestor cannot close from inside"):
            ingestor.close()
        refused.append(port)

    ingestor.add_event_observer(close)
    inbox = listen(ingestor.feed)

    connection.feed(AP_LINE)
    connection.feed(AP_LINE)
    settle(ingestor.feed)

    assert refused == [PORT, PORT] and ingestor.feed_closing is None
    assert [heard.seq for heard in inbox.heards] == [1, 2], "a refused close shut the feed"


@pytest.mark.parametrize("mailbox", [{}, {"queue": 4, "at_close": AtClose.DROP}],
                         ids=["on the reader's thread", "on a mailbox's thread"])
def test_a_close_from_inside_a_handler_of_the_feed_is_refused_before_anything_is_fenced(
        rig, mailbox):
    """A close waits for every call of the feed's handlers, so it cannot be asked for from
    inside one. It is refused before anything is fenced: lines are still read, the feed is
    up, and a close from outside still works."""
    ingestor, connection = rig.wire(Says({"said": Stopped(word="said")}))
    answers = []

    def closer(event, heard):
        try:
            ingestor.close()
        except RuntimeError as refusal:
            answers.append(str(refusal))
        else:
            answers.append("closed")

    ingestor.feed.on(closer, Stopped, name="a handler that closes", **mailbox)
    box = drain(ingestor.feed)

    connection.feed("said")
    settle(ingestor.feed)
    connection.feed("said")
    settle(ingestor.feed)

    assert [heard.seq for heard in box.heards] == [1, 2], "a refused close fenced the lines"
    assert answers == [
        "the ingestor cannot close from inside a callback its close would wait for"] * 2
    assert ingestor.feed_closing is None
    listen(ingestor.feed)

    ingestor.close()

    assert_shut(ingestor.feed)
    assert ingestor.feed_closing is not None and ingestor.feed_closing.wait(PATIENCE)


def test_a_second_close_does_not_log_the_first_ones_loss_again(rig, caplog):
    inside, free = threading.Event(), threading.Event()

    def slow(event, heard):
        inside.set()
        assert free.wait(PATIENCE)

    ingestor, connection = rig.wire()
    ingestor.feed.on(slow, name="a slow drain", queue=8, at_close=AtClose.DRAIN)
    connection.feed(AP_LINE)
    assert inside.wait(PATIENCE)
    connection.feed(AP_LINE)

    with caplog.at_level(logging.DEBUG, logger=target_ingest.__name__):
        ingestor.close(timeout=0.05)
        left = ingestor.feed_closing
        ingestor.close(timeout=0.05)

    assert ingestor.feed_closing is left and left.lost == 1
    assert len(logged(caplog, logging.WARNING)) == 1
    free.set()
    assert left.wait(PATIENCE)


def test_a_fault_in_shutting_the_feed_does_not_take_the_place_of_the_closes_own(
        rig, monkeypatch):
    def broken(deadline_s):
        raise ValueError("the feed would not shut")

    ingestor, _ = rig.wire(connection=StuckOnce())
    with monkeypatch.context() as patched:
        patched.setattr(ingestor.feed, "shutdown", broken)

        with pytest.raises(RuntimeError, match="would not let go") as raised:
            ingestor.close()

    assert type(raised.value.__cause__) is ValueError
    assert ingestor.feed_closing is None


def test_what_shutting_the_feed_lost_is_kept_and_logged_by_its_counts_and_handler_names(
        rig, caplog):
    inside, free, handed = threading.Event(), threading.Event(), []

    def slow(event, heard):
        handed.append(heard.seq)
        inside.set()
        assert free.wait(PATIENCE)

    ingestor, connection = rig.wire()
    ingestor.feed.on(slow, name="a slow drain", queue=8, at_close=AtClose.DRAIN)
    connection.feed(AP_LINE)
    assert inside.wait(PATIENCE)
    connection.feed(AP_LINE)
    connection.feed(CLIENT_LINE)

    with caplog.at_level(logging.DEBUG, logger=target_ingest.__name__):
        ingestor.close(timeout=0.2)

    left = ingestor.feed_closing
    assert (left.lost, left.in_flight, left.resolved, left.names) == (
        2, 1, False, ("a slow drain",))
    said = logged(caplog, logging.WARNING)
    assert said == ["TargetIngestor: the feed shut down with 2 records lost and 1 calls "
                    "still running, not resolved: a slow drain"]
    assert holds_nothing_of(said, "MyLab", "DE:AD:BE:EF:00:11", "11:22:33:44:55:66")
    free.set()
    assert left.wait(PATIENCE) and handed == [1]


@pytest.mark.parametrize("timeout, left", [(None, 5.0), (2.0, 1.25), (0.5, 0.0)],
                         ids=["no deadline", "time left", "none left"])
def test_the_feed_is_shut_with_what_is_left_of_the_ingestors_one_deadline(
        rig, monkeypatch, timeout, left):
    clock = Clock()
    monkeypatch.setattr(target_ingest, "time", clock)

    class Slow(FakeConnection):
        def remove_line_callback(self, callback) -> None:
            clock.now += 0.75
            super().remove_line_callback(callback)

    ingestor, _ = rig.wire(connection=Slow())
    real, asked = ingestor.feed.shutdown, []
    monkeypatch.setattr(ingestor.feed, "shutdown",
                        lambda deadline_s: asked.append(deadline_s) or real(deadline_s))

    ingestor.close(timeout)

    assert asked == [left]


@pytest.mark.parametrize("mailbox", [{}, {"queue": 4, "at_close": AtClose.DROP}],
                         ids=["on the reader's thread", "on a mailbox's thread"])
def test_a_close_of_the_hub_from_inside_a_handler_of_the_feed_is_refused_before_it_fences(
        mailbox, monkeypatch):
    """The hub fences its ingestor before it closes it, so the ingestor's own refusal would
    come with the fences closed. The hub refuses first: it still routes a line of a board it
    has and takes a new board, the feed is up, and a close from outside still works."""
    monkeypatch.setattr("src.protocols.get_protocol", lambda name: Says(
        {"said": Stopped(word="said"), AP_LINE: ap_event}))
    manager = DeviceManager()
    hub = CrossCommHub(manager)
    answers = []

    def closer(event, heard):
        try:
            hub.close()
        except RuntimeError as refusal:
            answers.append(str(refusal))
        else:
            answers.append("closed")

    try:
        hub.feed.on(closer, Stopped, name="a handler that closes", **mailbox)
        box = drain(hub.feed)
        first, second = FakeConnection("COM_W"), FakeConnection("COM_X")
        manager.attach_connection(Device(port="COM_W", name="A board", firmware="marauder"),
                                  first)
        first.feed("said")
        settle(hub.feed)
        first.feed(AP_LINE)
        manager.attach_connection(Device(port="COM_X", name="Another", firmware="marauder"),
                                  second)
        second.feed("said")
        settle(hub.feed)

        assert [target.mac.upper() for target in hub.pool.all()] == ["DE:AD:BE:EF:00:11"], (
            "a refused close stopped the hub's route")
        assert [(heard.port, heard.seq) for heard in box.heards] == [
            ("COM_W", 1), ("COM_W", 2), ("COM_X", 1)], "a refused close fenced the hub"
        assert answers == [
            "the hub cannot close from inside a callback its close would wait for"] * 2
        assert hub.ingestor.feed_closing is None
        listen(hub.feed)
    finally:
        hub.close()

    assert_shut(hub.feed)
    assert hub.ingestor.feed_closing is not None and hub.ingestor.feed_closing.wait(PATIENCE)


def test_a_hub_that_never_started_has_no_feed_to_ask_and_still_closes():
    hub = CrossCommHub(DeviceManager(), defer=True)

    hub.close()

    assert hub.ingestor is None


def test_the_hub_gives_the_ingestors_own_feed():
    manager = DeviceManager()
    hub = CrossCommHub(manager)
    try:
        assert hub.feed is hub.ingestor.feed and type(hub.feed) is EventFeed
        inbox = listen(hub.feed)
        connection = FakeConnection("COM_W")
        manager.attach_connection(Device(port="COM_W", name="A board", firmware="marauder"),
                                  connection)

        connection.feed(AP_LINE)
        settle(hub.feed)

        made, heard = inbox.only()
        assert type(made) is ApSeen and (heard.port, heard.seq) == ("COM_W", 1)
    finally:
        hub.close()
