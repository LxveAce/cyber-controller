"""The bridge reads an old name and its dict into a record, and gives a record back to the old
route as a name, a dict and the line. It is the one place that knows the old keys, and it never
raises for what a board gave.
"""
from __future__ import annotations

import collections
import dataclasses
import logging

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.observe import bridge
from src.core.observe.bridge import OldView, typed
from src.core.observe.feed import Heard, Link
from src.core.target_ingest import TargetIngestor
from src.protocols import events
from src.protocols.base import ParsedEvent
from src.protocols.events import (
    ApListed,
    ApSeen,
    BleReport,
    BleSeen,
    ClientSeen,
    LineKind,
    Mac,
    ReportForm,
    TextLine,
)

AP = Mac("AA:BB:CC:DD:EE:FF")
STATION = Mac("11:22:33:44:55:66")


def fields(made) -> dict:
    return dataclasses.asdict(made)


class Refusals:
    """What the records module has logged as refused while a test ran."""

    def __init__(self, caplog) -> None:
        self._caplog = caplog
        #: Set by the test that makes a record refuse on purpose.
        self.meant = False

    def __call__(self) -> list[str]:
        return [entry.getMessage() for entry in self._caplog.get_records("call")
                if entry.name == events.__name__]


@pytest.fixture(autouse=True)
def refusals(monkeypatch, caplog):
    """The refusals logged in this test alone. A reader that hands a record what it refuses
    has missed a bound, so every test here but the one that means it ends with none."""
    monkeypatch.setattr(events, "_told", set())
    caplog.set_level(logging.ERROR, logger=events.__name__)
    said = Refusals(caplog)
    yield said
    assert said.meant or said() == [], "a reader handed a record a value it refuses"


def test_an_access_point_is_read_field_by_field():
    given = {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Home", "channel": 6, "rssi": -42,
             "encryption": "WPA2", "band": "2.4", "run": 3, "index": 7, "name_incomplete": True}

    made = typed("ap_found", given)

    assert type(made) is ApSeen
    assert fields(made) == dict(address=AP, name="Home", name_incomplete=True, channel=6,
                                rssi=-42, auth="WPA2", band="2.4", rogue=False, run=3, number=7)


def test_an_access_point_with_little_said_has_none_where_nothing_was_given():
    made = typed("ap_found", {"bssid": "AA-BB-CC-DD-EE-FF"})

    assert fields(made) == dict(address=AP, name=None, name_incomplete=False, channel=None,
                                rssi=None, auth="", band="", rogue=False, run=None, number=None)


def test_a_rogue_access_point_is_an_access_point_marked_rogue():
    made = typed("rogue_ap", {"bssid": "aabbccddeeff", "ssid": "Evil Twin", "rssi": "-30"})

    assert type(made) is ApSeen and made.rogue is True and made.event_type == "rogue_ap"
    assert (made.address, made.name, made.rssi) == (AP, "Evil Twin", -30)
    assert typed("rogue_ap", {"ssid": "Evil Twin", "index": 1, "run": 1}) is None


def test_an_access_point_with_a_number_a_run_and_no_address_is_listed():
    given = {"ssid": "Listed", "index": 4, "run": 2, "said_bssid": "aa:bb", "channel": 11,
             "rssi": -70, "doubt": "address"}

    made = typed("ap_found", given)

    assert type(made) is ApListed
    assert fields(made) == dict(run=2, number=4, name="Listed", name_incomplete=False,
                                said_address="aa:bb", channel=11, rssi=-70)
    assert fields(typed("ap_found", {"index": 0, "run": 0})) == dict(
        run=0, number=0, name="", name_incomplete=False, said_address="", channel=None,
        rssi=None)


@pytest.mark.parametrize("given", [
    {"ssid": "Listed", "index": 4}, {"ssid": "Listed", "run": 2},
    {"ssid": "Listed", "index": 4, "run": None}, {"ssid": "Listed", "index": True, "run": 2},
    {"ssid": "Listed", "index": 4, "run": -1}, {"ssid": "Listed"}, {},
    {"bssid": "aa:bb:cc:dd:ee", "ssid": "Short address"},
    {"bssid": "", "index": 4, "run": 2.5},
], ids=repr)
def test_an_access_point_with_no_address_and_not_both_numbers_is_nothing(given):
    assert typed("ap_found", given) is None


def test_an_access_point_with_an_address_a_number_and_no_run_has_neither():
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "index": 5})
    other = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "run": 5, "index": "x"})

    assert type(made) is ApSeen and (made.run, made.number) == (None, None)
    assert type(other) is ApSeen and (other.run, other.number) == (None, None)


def test_an_access_points_name_cut_to_its_bound_is_marked_incomplete():
    one, other = "n" * 64 + " upstairs", "n" * 64 + " downstairs"

    seen = [typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": name})
            for name in (one, other)]
    listed = [typed("ap_found", {"index": 1, "run": 1, "ssid": name}) for name in (one, other)]

    for pair, kind in ((seen, ApSeen), (listed, ApListed)):
        assert [type(made) for made in pair] == [kind, kind]
        assert [made.name for made in pair] == ["n" * 64, "n" * 64]
        assert [made.name_incomplete for made in pair] == [True, True], (
            "two names that differ past the bound arrived as one whole name")
        assert [made.data["name_incomplete"] for made in pair] == [True, True]


@pytest.mark.parametrize("given, expected", [
    ({"ssid": "n" * 64}, False),
    ({"ssid": ""}, False),
    ({}, False),
    ({"ssid": "n" * 64, "name_incomplete": True}, True),
    ({"ssid": "n" * 65, "name_incomplete": False}, True),
    ({"ssid": "short", "name_incomplete": 1}, True),
], ids=repr)
def test_a_whole_name_is_incomplete_only_when_the_board_said_so(given, expected):
    seen = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", **given})
    listed = typed("ap_found", {"index": 1, "run": 1, **given})

    assert (seen.name_incomplete, listed.name_incomplete) == (expected, expected)


def test_a_station_is_read_field_by_field():
    given = {"client_mac": "11:22:33:44:55:66", "ap_mac": "aa:bb:cc:dd:ee:ff", "channel": 1,
             "rssi": -55, "run": 2, "index": 9, "station_index": 4, "vendor": "Someone"}

    made = typed("client_found", given)

    assert type(made) is ClientSeen
    assert fields(made) == dict(address=STATION, ap=AP, channel=1, rssi=-55, run=2, number=9)


@pytest.mark.parametrize("given, address, ap", [
    ({"mac": "11-22-33-44-55-66"}, STATION, None),
    ({"client_mac": "", "mac": "112233445566"}, STATION, None),
    ({"client_mac": "  ", "mac": "11:22:33:44:55:66", "bssid": "aa:bb:cc:dd:ee:ff"}, STATION, AP),
    ({"mac": "11:22:33:44:55:66", "ap_mac": "none", "ap": "AABBCCDDEEFF"}, STATION, AP),
    ({"mac": "11:22:33:44:55:66", "ap_mac": "", "bssid": None, "ap": 5}, STATION, None),
], ids=["mac", "an empty client_mac", "a blank client_mac", "the first ap that reads", "no ap"])
def test_a_station_is_found_under_each_of_its_old_keys(given, address, ap):
    made = typed("client_found", given)

    assert (made.address, made.ap) == (address, ap)
    assert (made.channel, made.rssi, made.run, made.number) == (None, None, None, None)


@pytest.mark.parametrize("given", [
    {}, {"client_mac": "not an address", "mac": "11:22:33:44:55:66"}, {"mac": 17},
    {"ap_mac": "aa:bb:cc:dd:ee:ff"}, {"mac": "11:22:33:44:55"},
], ids=repr)
def test_a_station_with_no_address_is_nothing(given):
    assert typed("client_found", given) is None


def test_a_bluetooth_device_is_read_field_by_field():
    given = {"mac": "aa:bb:cc:dd:ee:ff", "address_type": "random", "name": "Tag", "label": "L",
             "rssi": -61, "mfgr_id": "0x004C", "appr": 512, "kind": " airtag ", "tracker": 1,
             "fp": 99, "total": 3}

    made = typed("ble_found", given)

    assert type(made) is BleSeen
    assert fields(made) == dict(address=AP, address_type="random", name="Tag", name_hex=None,
                                name_incomplete=False, label="L", label_incomplete=False,
                                rssi=-61, company=76, appearance=512, seen_as="airtag",
                                tracker=True)


def test_a_bluetooth_device_with_little_said_has_none_where_nothing_was_given():
    assert fields(typed("ble_found", {"addr": "AABBCCDDEEFF"})) == dict(
        address=AP, address_type="", name=None, name_hex=None, name_incomplete=False, label="",
        label_incomplete=False, rssi=None, company=None, appearance=None, seen_as="",
        tracker=False)


def test_a_bluetooth_name_or_label_cut_to_its_bound_is_marked_incomplete():
    one, other = "n" * 64 + " left", "n" * 64 + " right"

    by_name = [typed("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", "name": text})
               for text in (one, other)]
    by_label = [typed("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", "label": text})
                for text in (one, other)]

    assert [made.name for made in by_name] == ["n" * 64, "n" * 64]
    assert [made.name_incomplete for made in by_name] == [True, True], (
        "two names that differ past the bound arrived as one whole name")
    assert [made.label_incomplete for made in by_name] == [False, False]
    assert [made.label for made in by_label] == ["n" * 64, "n" * 64]
    assert [made.label_incomplete for made in by_label] == [True, True]
    assert [made.name_incomplete for made in by_label] == [False, False]


@pytest.mark.parametrize("given, field, expected", [
    ({"address": "aa-bb-cc-dd-ee-ff"}, "address", AP),
    ({"mac": "", "addr": " aa:bb:cc:dd:ee:ff "}, "address", AP),
    ({"type": "public"}, "address_type", "public"),
    ({"address_type": "", "type": "random"}, "address_type", "random"),
    ({"type": "x" * 33}, "address_type", ""),
    ({"type": "two\nlines"}, "address_type", ""),
    ({"type": 1}, "address_type", ""),
    ({"name": "n" * 70}, "name", "n" * 64),
    ({"name": "n" * 64}, "name_incomplete", False),
    ({"name": "n", "name_incomplete": True}, "name_incomplete", True),
    ({"name_incomplete": 1}, "name_incomplete", True),
    ({"name": ""}, "name", ""),
    ({"name": 5}, "name", None),
    ({"name": 5}, "name_incomplete", False),
    ({"name_hex": "0aF1" * 32}, "name_hex", "0aF1" * 32),
    ({"name_hex": "00" * 65}, "name_hex", None),
    ({"name_hex": "ABC"}, "name_hex", None),
    ({"name_hex": "0z"}, "name_hex", None),
    ({"name_hex": "ff  ab"}, "name_hex", None),
    ({"name_hex": 1234}, "name_hex", None),
    ({"label": "l" * 70}, "label", "l" * 64),
    ({"label": "l" * 64}, "label_incomplete", False),
    ({"label": "l", "label_incomplete": True}, "label_incomplete", True),
    ({"label": None}, "label", ""),
    ({"company": 76}, "company", 76),
    ({"company": "76"}, "company", 76),
    ({"company": "004c"}, "company", 76),
    ({"mfgr_id": "junk", "company": 6}, "company", 6),
    ({"company": 65536}, "company", None),
    ({"company": True}, "company", None),
    ({"appr": "64"}, "appearance", 64),
    ({"appr": 65535}, "appearance", 65535),
    ({"appr": 65536}, "appearance", None),
    ({"appr": 64.5}, "appearance", None),
    ({"kind": "flipper"}, "seen_as", "flipper"),
    ({"kind": "k" * 33}, "seen_as", ""),
    ({"kind": "bell\x07"}, "seen_as", ""),
    ({"kind": ["airtag"]}, "seen_as", ""),
    ({"tracker": True}, "tracker", True),
    ({"tracker": "yes"}, "tracker", True),
    ({"tracker": " ON "}, "tracker", True),
    ({"tracker": 2.0}, "tracker", True),
    ({"tracker": 0}, "tracker", False),
    ({"tracker": "no"}, "tracker", False),
    ({"tracker": [1]}, "tracker", False),
    ({"rssi": -61.0}, "rssi", -61),
    ({"rssi": 0}, "rssi", 0),
    ({"rssi": -200}, "rssi", None),
    ({"rssi": True}, "rssi", None),
], ids=repr)
def test_each_bluetooth_field_is_read_by_its_rule(given, field, expected):
    made = typed("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", **given})

    assert getattr(made, field) == expected and type(getattr(made, field)) is type(expected)


@pytest.mark.parametrize("given, field, expected", [
    ({"ch": 11}, "channel", 11),
    ({"channel": "junk", "ch": "36"}, "channel", 36),
    ({"channel": 0, "ch": 0}, "channel", None),
    ({"channel": 6.5}, "channel", None),
    ({"rssi": "-42"}, "rssi", -42),
    ({"rssi": "-42dBm"}, "rssi", None),
    ({"rssi": 0}, "rssi", 0),
    ({"enc": "WEP"}, "auth", "WEP"),
    ({"encryption": "", "enc": "", "auth": " WPA3 "}, "auth", " WPA3 "),
    ({"encryption": 3}, "auth", "3"),
    ({"encryption": 0, "auth": "OPEN"}, "auth", "OPEN"),
    ({"encryption": ["WPA2"], "auth": True}, "auth", ""),
    ({"encryption": ["WPA2"], "enc": 2.5, "auth": "WPA2"}, "auth", "WPA2"),
    ({"band": 5}, "band", ""),
    ({"ssid": ""}, "name", ""),
    ({"ssid": "s" * 70}, "name", "s" * 64),
    ({"ssid": 5}, "name", None),
    ({"name_incomplete": 0}, "name_incomplete", False),
    ({"name_incomplete": 1}, "name_incomplete", True),
    ({"run": "3", "index": 4.0}, "number", 4),
    ({"run": 3, "index": 1_000_000_000}, "run", None),
], ids=repr)
def test_each_access_point_field_is_read_by_its_rule(given, field, expected):
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", **given})

    assert getattr(made, field) == expected and type(getattr(made, field)) is type(expected)


@pytest.mark.parametrize("given, field, expected", [
    ({"auth": "x" * 161}, "auth", ""),
    ({"auth": "x" * 160}, "auth", "x" * 160),
    ({"encryption": "x" * 161, "enc": "WPA2"}, "auth", "WPA2"),
    ({"encryption": 10 ** 5000}, "auth", ""),
    ({"encryption": 10 ** 5000, "auth": "WEP"}, "auth", "WEP"),
    ({"encryption": -3}, "auth", "-3"),
    ({"band": "x" * 33}, "band", ""),
    ({"band": "x" * 32}, "band", "x" * 32),
], ids=["auth over", "auth at its bound", "the next key's word", "a number past any word",
        "a word behind such a number", "a negative number", "band over", "band at its bound"])
def test_a_word_longer_than_its_field_is_unknown_and_the_record_is_kept(given, field, expected):
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Home", **given})

    assert type(made) is ApSeen and made.name == "Home", "the sighting went with its word"
    assert getattr(made, field) == expected


@pytest.mark.parametrize("said, expected", [
    ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff"), ("a" * 32, "a" * 32), ("a" * 33, ""),
    ("two\nrows", ""), (17, ""),
], ids=["an address", "at its bound", "over its bound", "not printable", "no text"])
def test_text_where_an_address_goes_is_kept_whole_or_not_at_all(said, expected):
    made = typed("ap_found", {"index": 1, "run": 1, "said_bssid": said})

    assert type(made) is ApListed and made.said_address == expected


def _refuses(*args, **kwargs):
    raise RuntimeError("a method of the value's own class was called")


def odd(base: type, *methods: str) -> type:
    """A class under *base* whose *methods* raise, with the comparisons and the ways of
    reading one as text, as a number or as a flag raising too."""
    always = ("__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__", "__bool__", "__str__",
              "__repr__", "__format__", "__int__", "__index__", "__float__", "__len__")
    return type("Odd" + base.__name__.title(), (base,), dict.fromkeys(always + methods, _refuses))


OddText = odd(str, "strip", "lower", "upper", "replace", "isprintable", "__getitem__",
              "__iter__", "__contains__")
OddWhole = odd(int, "__abs__", "__neg__", "__trunc__")
OddFraction = odd(float, "is_integer", "__abs__", "__neg__", "__trunc__")


class OddDict(dict):
    get = items = keys = values = __getitem__ = __iter__ = __contains__ = __len__ = _refuses


class OddKey:
    """A key that lands where *text* does in a dict and raises when it is compared there."""

    compared = False

    def __init__(self, text: str) -> None:
        self.text = text

    def __hash__(self) -> int:
        return hash(self.text)

    def __eq__(self, other: object) -> bool:
        if OddKey.compared:
            raise RuntimeError("a key of another class was compared")
        return False


ODD = {"text": lambda: OddText("aa:bb:cc:dd:ee:ff"), "a number": lambda: OddWhole(1),
       "a fraction": lambda: OddFraction(1.0), "a thing": odd(object)}
# Every key each reader reads, with a value it takes.
READ = {
    "an access point": ("ap_found", {
        "bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Home", "name_incomplete": True, "channel": 6,
        "ch": 11, "rssi": -42, "encryption": "WPA2", "enc": "WEP", "auth": "OPEN", "band": "5",
        "run": 3, "index": 7}),
    "a rogue one": ("rogue_ap", {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Evil", "channel": 6,
                                 "rssi": -42, "encryption": 3}),
    "a listed one": ("ap_found", {
        "run": 3, "index": 7, "ssid": "Listed", "name_incomplete": True, "said_bssid": "aa:bb",
        "channel": 6, "ch": 11, "rssi": -70}),
    "a station": ("client_found", {
        "client_mac": "11:22:33:44:55:66", "mac": "11:22:33:44:55:77",
        "ap_mac": "aa:bb:cc:dd:ee:ff", "bssid": "aa:bb:cc:dd:ee:01", "ap": "aa:bb:cc:dd:ee:02",
        "channel": 6, "ch": 11, "rssi": -55, "run": 2, "index": 9}),
    "a bluetooth device": ("ble_found", {
        "mac": "aa:bb:cc:dd:ee:ff", "addr": "aa:bb:cc:dd:ee:01", "address": "aa:bb:cc:dd:ee:02",
        "address_type": "random", "type": "public", "name": "Tag", "name_incomplete": True,
        "label": "L", "label_incomplete": True, "rssi": -61, "mfgr_id": "0x004C", "company": 6,
        "appr": 512, "kind": "airtag", "tracker": True}),
}


@pytest.mark.parametrize("reader", READ)
@pytest.mark.parametrize("kind", ODD)
def test_a_value_of_a_class_of_its_own_reads_as_one_not_given(reader, kind):
    name, good = READ[reader]

    for key in good:
        without = typed(name, {k: v for k, v in good.items() if k != key})
        assert typed(name, {**good, key: ODD[kind]()}) == without, key
        assert typed(name, {key: ODD[kind]()}) == typed(name, {}), key
    assert typed(name, good) is not None


@pytest.mark.parametrize("kind", ODD)
def test_a_report_with_a_value_of_a_class_of_its_own_is_refused_and_never_asked(kind):
    for key in GOOD_REPORT:
        assert typed("ble_observation", {**GOOD_REPORT, key: ODD[kind]()}, report_run=1) is None


@pytest.mark.parametrize("reader", READ)
def test_a_name_or_a_dict_of_a_class_of_its_own_gives_nothing_and_is_never_asked(reader):
    name, good = READ[reader]

    assert typed(OddText(name), good) is None
    assert typed(name, OddDict(good)) is None
    assert typed("ble_observation", OddDict(GOOD_REPORT), report_run=1) is None
    assert typed(OddText("ble_observation"), GOOD_REPORT, report_run=1) is None


@pytest.mark.parametrize("reader", READ)
def test_a_key_that_is_no_text_is_never_compared(reader, monkeypatch):
    name, good = READ[reader]
    given = {**{OddKey(key): "junk" for key in good}, **good}
    report = {**{OddKey(key): "junk" for key in GOOD_REPORT}, **GOOD_REPORT}
    monkeypatch.setattr(OddKey, "compared", True)

    assert typed(name, given) == typed(name, good)
    assert typed("ble_observation", report, report_run=1) == typed(
        "ble_observation", GOOD_REPORT, report_run=1)


def test_text_of_a_class_under_str_reads_as_not_given_however_plain_it_is():
    class Text(str):
        """Text that is more than a str. No reader puts one in a dict."""

    given = {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": Text("Home"), "encryption": Text("WPA2"),
             "band": Text("5")}

    made = typed("ap_found", given)
    given.clear()

    assert (made.name, made.auth, made.band) == (None, "", "")
    assert typed("ap_found", {"bssid": Text("aa:bb:cc:dd:ee:ff")}) is None


@pytest.mark.parametrize("name", ["ap_found", "rogue_ap", "client_found", "ble_found",
                                  "ble_observation"])
@pytest.mark.parametrize("data", [
    None, "a line", 5, [], [("bssid", "aa:bb:cc:dd:ee:ff")], ("mac",), b"bytes", object(),
], ids=repr)
def test_data_that_is_not_a_dict_gives_nothing(name, data):
    assert typed(name, data, report_run=1) is None


@pytest.mark.parametrize("name", [
    "info", "status", "warning", "error", "alpr_found", "subghz_found", "nfc_found", "rfid_found",
    "probe_request", "", "AP_FOUND", "ap_found ", None, 5, ("ap_found",), ["ap_found"],
], ids=repr)
def test_any_other_name_gives_nothing(name):
    assert typed(name, {"bssid": "aa:bb:cc:dd:ee:ff", "mac": "aa:bb:cc:dd:ee:ff"}) is None


JUNK = [None, True, False, 0, -1, 2 ** 70, 10 ** 5000, 1.5, float("nan"), float("inf"), "", "  ",
        "x" * 70000, b"\xff", [], [1], {}, {"a": 1}, (), object(), "aa:bb:cc:dd:ee:ff", "٣",
        "\x00",
        # One more than each bound a record holds on text.
        "x" * 33, "x" * 65, "x" * 161, "x" * 257]
KEYS = ["bssid", "ssid", "channel", "ch", "rssi", "encryption", "enc", "auth", "band", "run",
        "index", "name_incomplete", "label_incomplete", "said_bssid", "client_mac", "mac",
        "ap_mac", "ap", "addr",
        "address", "address_type", "type", "name", "label", "mfgr_id", "company", "appr", "kind",
        "tracker", "format", "reported_index", "label_truncated", "addressable"]


@pytest.mark.parametrize("name", ["ap_found", "rogue_ap", "client_found", "ble_found",
                                  "ble_observation"])
def test_typed_never_raises_for_what_a_board_gave(name, refusals):
    good = {"bssid": "aa:bb:cc:dd:ee:ff", "mac": "aa:bb:cc:dd:ee:ff", "label": "Watch",
            "rssi": -60, "format": "live", "addressable": False}
    for key in KEYS:
        for value in JUNK:
            made = typed(name, {**good, key: value}, report_run=1)
            assert made is None or made.event_type == name
            made = typed(name, {key: value}, report_run=1)
            assert made is None or made.event_type == name
    assert typed(name, {key: object() for key in KEYS}, report_run=1) is None
    assert refusals() == [], "a reader let a value past a bound its record holds"


def test_a_record_that_refuses_what_a_reader_handed_it_costs_that_row_and_is_said_once(
        monkeypatch, refusals, caplog):
    refusals.meant = True
    monkeypatch.setattr(bridge, "_NAME", 100)
    long = {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Secret Marker " * 5}

    assert typed("ap_found", long) is None
    said = refusals()
    assert len(said) == 1 and "ap_found" in said[0] and "ApSeen.name" in said[0]

    assert typed("ap_found", {**long, "ssid": "n" * 80, "rssi": -40}) is None
    assert refusals() == said, "a board that repeats one line filled the log"
    assert typed("rogue_ap", long) is None
    assert refusals() == said, "the same refusal was said again under another old name"
    assert typed("ap_found", {"index": 1, "run": 1, "ssid": "Secret Marker " * 5}) is None
    assert typed("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", "label": "Secret Marker " * 5}) is None
    assert len(refusals()) == 3
    assert "Secret" not in caplog.text
    assert type(typed("ap_found", {**long, "ssid": "Home"})) is ApSeen, "the next row is read"


def records():
    return [
        ApSeen(address=AP, name="Home", name_incomplete=True, channel=6, rssi=-42, auth="WPA2",
               band="5", run=3, number=7),
        ApSeen(address=AP, name=None, channel=None, rssi=None, auth="", band="", run=None,
               number=None),
        ApSeen(address=AP, name="", channel=1, rssi=0, auth="OPEN", band="", rogue=True,
               run=None, number=None),
        ApListed(run=2, number=4, name="Listed", name_incomplete=True, said_address="aa:bb",
                 channel=11, rssi=-70),
        ApListed(run=0, number=0, name="", said_address="", channel=None, rssi=None),
        ClientSeen(address=STATION, ap=AP, channel=1, rssi=-55, run=2, number=9),
        ClientSeen(address=STATION, ap=None, channel=None, rssi=None, run=None, number=None),
        BleSeen(address=AP, address_type="random", name="Tag", label="L", rssi=-61, company=76,
                name_hex="546167", appearance=512, seen_as="airtag", tracker=True),
        BleSeen(address=AP, address_type="", name=None, label="", rssi=None, company=None,
                name_hex=None, appearance=None, seen_as=""),
        BleSeen(address=AP, address_type="public", name="", label="", rssi=0, company=0,
                name_hex=None, appearance=0, seen_as=""),
        BleSeen(address=AP, address_type="", name="n" * 64, name_incomplete=True,
                label="l" * 64, label_incomplete=True, rssi=None, company=None,
                name_hex=None, appearance=None, seen_as=""),
        BleReport(label="Watch", rssi=-60, form=ReportForm.LIVE, run=None, number=None,
                  label_truncated=False),
        BleReport(label="x" * 256, rssi=127, form=ReportForm.LIST, run=8, number=0,
                  label_truncated=True),
    ]


@pytest.mark.parametrize("made", records(), ids=lambda made: type(made).__name__)
def test_a_records_own_old_name_and_data_give_back_an_equal_record(made):
    run = made.run if isinstance(made, BleReport) else None

    again = typed(made.event_type, made.data, report_run=run)

    assert again == made and again is not made and type(again) is type(made)


def test_every_bridged_old_name_is_given_back():
    assert {made.event_type for made in records()} == {
        "ap_found", "rogue_ap", "client_found", "ble_found", "ble_observation"}


GOOD_REPORT = {"label": "Label", "rssi": -60, "reported_index": None, "format": "live",
               "label_truncated": False, "addressable": False}
LISTED = {**GOOD_REPORT, "format": "list", "reported_index": 3}


def _without(data: dict, key: str) -> dict:
    return {name: value for name, value in data.items() if name != key}


#: A report dict and whether today's check of a report keeps it, one for each part of the check.
REPORTS = [
    ("a live report", GOOD_REPORT, True),
    ("a listed report", LISTED, True),
    ("the longest label", {**GOOD_REPORT, "label": "x" * 256}, True),
    ("the weakest signal", {**GOOD_REPORT, "rssi": -128}, True),
    ("the strongest signal", {**GOOD_REPORT, "rssi": 127}, True),
    ("a truncated label", {**GOOD_REPORT, "label_truncated": True}, True),
    ("no word on truncation", _without(GOOD_REPORT, "label_truncated"), True),
    ("no index in a live report", _without(GOOD_REPORT, "reported_index"), True),
    ("the first place in a list", {**LISTED, "reported_index": 0}, True),
    ("the last place in a list", {**LISTED, "reported_index": 999_999_999}, True),
    ("a label that looks like an address", {**GOOD_REPORT, "label": "02:00:00:00:00:01"}, True),
    ("keys it does not know", {**GOOD_REPORT, "mac": "aa:bb:cc:dd:ee:ff", "more": 1}, True),
    ("a label that is no text", {**GOOD_REPORT, "label": []}, False),
    ("a label that is bytes", {**GOOD_REPORT, "label": b"Label"}, False),
    ("no label", _without(GOOD_REPORT, "label"), False),
    ("an empty label", {**GOOD_REPORT, "label": ""}, False),
    ("a label too long", {**GOOD_REPORT, "label": "x" * 257}, False),
    ("a signal that is a flag", {**GOOD_REPORT, "rssi": True}, False),
    ("a signal in text", {**GOOD_REPORT, "rssi": "-60"}, False),
    ("a signal as a whole float", {**GOOD_REPORT, "rssi": -60.0}, False),
    ("a signal that is not a number", {**GOOD_REPORT, "rssi": float("nan")}, False),
    ("no signal", _without(GOOD_REPORT, "rssi"), False),
    ("a signal too weak", {**GOOD_REPORT, "rssi": -129}, False),
    ("a signal too strong", {**GOOD_REPORT, "rssi": 128}, False),
    ("truncation as a number", {**GOOD_REPORT, "label_truncated": 1}, False),
    ("truncation as nothing", {**GOOD_REPORT, "label_truncated": None}, False),
    ("addressable as a number", {**GOOD_REPORT, "addressable": 0}, False),
    ("addressable", {**GOOD_REPORT, "addressable": True}, False),
    ("no word on being addressable", _without(GOOD_REPORT, "addressable"), False),
    ("another form", {**GOOD_REPORT, "format": "other"}, False),
    ("a form in capitals", {**GOOD_REPORT, "format": "LIVE"}, False),
    ("a form that is no text", {**GOOD_REPORT, "format": 1}, False),
    ("a form that is a list", {**GOOD_REPORT, "format": ["live"]}, False),
    ("no form", _without(GOOD_REPORT, "format"), False),
    ("an index that is a flag", {**LISTED, "reported_index": True}, False),
    ("an index in text", {**LISTED, "reported_index": "3"}, False),
    ("an index as a whole float", {**LISTED, "reported_index": 3.0}, False),
    ("an index below nought", {**LISTED, "reported_index": -1}, False),
    ("an index too high", {**LISTED, "reported_index": 1_000_000_000}, False),
    ("a live report with an index", {**GOOD_REPORT, "reported_index": 0}, False),
    ("a listed report with no index", {**LISTED, "reported_index": None}, False),
    ("a dict of another class", collections.OrderedDict(GOOD_REPORT), False),
]


class FakeConnection:
    def __init__(self, port):
        self.port = port
        self.callbacks = []

    def on_line(self, callback):
        self.callbacks.append(callback)

    def remove_line_callback(self, callback):
        self.callbacks.remove(callback)

    def feed(self, line):
        for callback in list(self.callbacks):
            callback(line)


def kept_by_an_ingestor(data) -> bool:
    """Whether today's ingestor keeps a report a parser gave as *data*."""
    ingestor = TargetIngestor(TargetPool(EventBus()))
    connection = FakeConnection("SYNTHETIC_A")

    class FixtureProtocol:
        def parse_line(self, line):
            return ParsedEvent("ble_observation", data)

    ingestor.attach(connection, FixtureProtocol())
    connection.feed("synthetic input")
    return ingestor.ble_observations() != []


@pytest.mark.parametrize("data, kept", [(data, kept) for _, data, kept in REPORTS],
                         ids=[said for said, _, _ in REPORTS])
def test_a_report_is_typed_exactly_where_an_ingestor_keeps_it(data, kept):
    before = repr(data)

    made = typed("ble_observation", data, report_run=4)

    assert repr(data) == before, "the dict a parser gave was changed"
    assert kept_by_an_ingestor(data) is kept
    assert (made is not None) is kept


def test_a_report_is_read_field_by_field():
    live = typed("ble_observation", GOOD_REPORT, report_run=4)
    listed = typed("ble_observation", {**LISTED, "label_truncated": True}, report_run=4)

    assert type(live) is BleReport
    assert fields(live) == dict(label="Label", rssi=-60, form=ReportForm.LIVE, run=None,
                                number=None, label_truncated=False)
    assert fields(listed) == dict(label="Label", rssi=-60, form=ReportForm.LIST, run=4,
                                  number=3, label_truncated=True)
    assert typed("ble_observation", GOOD_REPORT) == live, "a live report needs no run"


def test_a_listed_report_with_no_run_is_the_callers_omission():
    with pytest.raises(ValueError, match="report_run"):
        typed("ble_observation", LISTED)
    with pytest.raises(ValueError, match="report_run"):
        typed("ble_observation", LISTED, report_run=None)

    assert typed("ble_observation", {**LISTED, "label": ""}) is None, "the board's fault is first"
    for wrong in (-1, 1_000_000_000):
        with pytest.raises(ValueError):
            typed("ble_observation", LISTED, report_run=wrong)
    for wrong in (True, "4", 4.0):
        with pytest.raises(TypeError):
            typed("ble_observation", LISTED, report_run=wrong)


def heard() -> Heard:
    return Heard(session=1, seq=1, port="PORT_A", firmware="marauder", link=Link.WIRED, at=0.0,
                 wall=0.0)


def test_an_old_view_gives_the_old_name_the_old_keys_and_the_line():
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Home", "ch": 6})
    where = heard()

    view = OldView(made, where, "the line as read")

    assert (view.event, view.heard, view.raw) == (made, where, "the line as read")
    assert view.event is made and view.heard is where
    assert view.event_type == "ap_found"
    assert view.data == {"bssid": "AA:BB:CC:DD:EE:FF", "ssid": "Home", "name_incomplete": False,
                         "channel": 6, "encryption": "", "band": ""}
    assert not isinstance(view.data["bssid"], Mac)


def test_an_old_view_of_a_record_that_came_without_its_line_has_an_empty_one():
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff"})

    assert OldView(made, heard(), None).raw == "", "the old route strips the line it reads"


def test_a_change_to_an_old_views_data_does_not_reach_the_record():
    made = typed("ap_found", {"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "Home", "rssi": -42})
    view = OldView(made, heard(), "the line")
    before = fields(made)

    view.data["ssid"] = "Changed"
    view.data["more"] = [1]
    view.event_type = "rogue_ap"
    view.raw = "another line"
    del view.data["rssi"]

    assert fields(made) == before and made.event_type == "ap_found"
    assert made.data["ssid"] == "Home" and made.data["rssi"] == -42
    assert view.data == {"bssid": "AA:BB:CC:DD:EE:FF", "ssid": "Changed", "more": [1],
                         "name_incomplete": False, "encryption": "", "band": ""}
    assert (view.event_type, view.raw) == ("rogue_ap", "another line")


def test_an_old_view_reads_the_record_once():
    made = TextLine(text="hello", kind=LineKind.WARNING)
    view = OldView(made, heard(), "hello")

    assert view.data is view.data, "the view keeps one dict, as the old event did"
    assert (view.event_type, view.data) == ("warning", {"message": "hello"})
    rogue = OldView(typed("rogue_ap", {"bssid": "aa:bb:cc:dd:ee:ff"}), heard(), "")
    assert rogue.event_type == "rogue_ap"
    report = OldView(typed("ble_observation", GOOD_REPORT), heard(), "")
    assert report.data["addressable"] is False and report.data["format"] == "live"
