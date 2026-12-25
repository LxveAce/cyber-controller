"""The one place that knows the old keys of a sighting.

``typed`` reads an old event name and its dict into a record. ``OldView`` gives a record back
to the old route as a name, a dict and the line. Both go when the old event does.
"""
from __future__ import annotations

from collections.abc import Callable

from src.core.ble_numbers import normalize_company
from src.core.observe.feed import Heard
from src.protocols.events import (
    ApListed,
    ApSeen,
    BleReport,
    BleSeen,
    ClientSeen,
    Event,
    Mac,
    ReportForm,
    channel_of,
    name_hex_of,
    number_of,
    rssi_of,
)

__all__ = ["OldView", "typed"]


# The most characters a record keeps of a name, of a word and of a board's word for how a
# network is secured.
_NAME, _WORD, _LABEL = 64, 32, 160
# No number a board gives for how a network is secured comes near it.
_MOST = 999_999_999


def _held(data: dict) -> dict[str, object]:
    """What *data* holds under its text keys. The entries are taken in one step, so a writer
    on another thread is not met part way, and a key of another class is never compared."""
    return {key: value for key, value in tuple(data.items()) if type(key) is str}


def _plain(data: dict) -> dict[str, object]:
    """What *data* holds under its text keys as text, a number or a flag.

    A parser gives values of exactly those classes. One of any other, a class under them
    included, is read as not given, so no method of its own is ever called. Every reader
    below is handed this and never the dict itself.
    """
    plain = {}
    for key, value in _held(data).items():
        kind = type(value)
        if kind is str or kind is int or kind is float or kind is bool:
            plain[key] = value
    return plain


def _name(value: object) -> tuple[str | None, bool]:
    """A name as far as a record keeps one, and whether that is short of the name given. Two
    names that differ only past that length would else arrive as one whole name."""
    if not isinstance(value, str):
        return None, False
    return value[:_NAME], len(value) > _NAME


def _word(value: object) -> str:
    """*value* when it is printable text of at most 32 characters, else empty. The start of a
    longer one would read as another word."""
    if isinstance(value, str) and len(value) <= _WORD and value.isprintable():
        return value
    return ""


def _said(value: object, most: int) -> str:
    """Text a board gave in its own words, whole, or empty when it is no text or more than
    the *most* characters its field keeps."""
    return value if isinstance(value, str) and len(value) <= most else ""


def _given(data: dict, *keys: str) -> object:
    """The first value under *keys* that is not empty, or None."""
    for key in keys:
        value = data.get(key)
        empty = not value.strip() if isinstance(value, str) else not value
        if not empty:
            return value
    return None


def _address(data: dict, *keys: str) -> Mac | None:
    """The first value under *keys* that reads as an address."""
    for key in keys:
        address = Mac.of(data.get(key))
        if address is not None:
            return address
    return None


def _channel(data: dict) -> int | None:
    channel = channel_of(data.get("channel"))
    return channel if channel is not None else channel_of(data.get("ch"))


def _auth(data: dict) -> str:
    """The board's word for how a network is secured, under the first old key that gives one.
    Text longer than a record keeps is no word, and the next key is asked."""
    for key in ("encryption", "enc", "auth"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() and _said(value, _LABEL):
            return value
        if type(value) is int and value and -_MOST <= value <= _MOST:
            return str(value)
    return ""


def _company(data: dict) -> int | None:
    for key in ("mfgr_id", "company"):
        number = normalize_company(data.get(key))
        if number is not None:
            return int(number, 16)
    return None


def _flag(value: object) -> bool:
    """A flag that one firmware gives as a bool, another as a number and another as a word."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def _place(data: dict) -> tuple[int | None, int | None]:
    """The run of a board's list and the place in it. A place with no run names no row, so
    one that comes alone is given as neither."""
    run, number = number_of(data.get("run")), number_of(data.get("index"))
    return (run, number) if run is not None and number is not None else (None, None)


def _access_point(name: str, data: dict) -> ApSeen | ApListed | None:
    address = Mac.of(data.get("bssid"))
    run, number = _place(data)
    said, cut = _name(data.get("ssid"))
    incomplete = cut or bool(data.get("name_incomplete"))
    channel, rssi = _channel(data), rssi_of(data.get("rssi"))
    if address is not None:
        return ApSeen.of(name, address=address, name=said, name_incomplete=incomplete,
                         channel=channel, rssi=rssi, auth=_auth(data),
                         band=_said(data.get("band"), _WORD), rogue=name == "rogue_ap", run=run,
                         number=number)
    # With no address, the run and the place are all that tell one listed row from another.
    if name == "rogue_ap" or run is None:
        return None
    return ApListed.of(name, run=run, number=number, name=said or "",
                       name_incomplete=incomplete, said_address=_word(data.get("said_bssid")),
                       channel=channel, rssi=rssi)


def _station(name: str, data: dict) -> ClientSeen | None:
    address = Mac.of(_given(data, "client_mac", "mac"))
    if address is None:
        return None
    run, number = _place(data)
    return ClientSeen.of(name, address=address, ap=_address(data, "ap_mac", "bssid", "ap"),
                         channel=_channel(data), rssi=rssi_of(data.get("rssi")), run=run,
                         number=number)


def _bluetooth(name: str, data: dict) -> BleSeen | None:
    address = Mac.of(_given(data, "mac", "addr", "address"))
    if address is None:
        return None
    appearance = number_of(data.get("appr"))
    kind = data.get("kind")
    said, said_cut = _name(data.get("name"))
    label, label_cut = _name(data.get("label"))
    return BleSeen.of(name, address=address,
                      address_type=_word(data.get("address_type")) or _word(data.get("type")),
                      name=said, name_incomplete=said_cut or bool(data.get("name_incomplete")),
                      name_hex=name_hex_of(data.get("name_hex")), label=label or "",
                      label_incomplete=label_cut or bool(data.get("label_incomplete")),
                      rssi=rssi_of(data.get("rssi")), company=_company(data),
                      appearance=appearance if appearance is not None and appearance <= 65535
                      else None,
                      seen_as=_word(kind.strip()) if isinstance(kind, str) else "",
                      tracker=_flag(data.get("tracker")))


def _report(data: dict[str, object], report_run: int | None) -> BleReport | None:
    """A report the board could not address. It is read by the checks the list of reports
    makes before it keeps one (``TargetIngestor._retain_ble_observation``), which take a
    number only as an ``int`` and a flag only as a ``bool``, so the two agree on every dict."""
    label, rssi = data.get("label"), data.get("rssi")
    number, form = data.get("reported_index"), data.get("format")
    truncated = data.get("label_truncated", False)
    if (type(label) is not str or not label or len(label) > 256
            or type(rssi) is not int or not -128 <= rssi <= 127
            or type(truncated) is not bool or data.get("addressable") is not False
            or type(form) is not str or form not in ("live", "list")
            or (number is not None
                and (type(number) is not int or not 0 <= number <= 999_999_999))
            or (form == "list") is (number is None)):
        return None
    listed = form == "list"
    if listed:
        # The caller gave the run, so a run no record takes is the caller's to hear of.
        if report_run is None:
            raise ValueError("a listed report needs report_run, the run of the list it was "
                             "read in")
        if type(report_run) is not int:
            raise TypeError("report_run is a whole number")
        if number_of(report_run) is None:
            raise ValueError("report_run is outside the runs a record takes")
    return BleReport.of("ble_observation", label=label, rssi=rssi, form=ReportForm(form),
                        run=report_run if listed else None, number=number,
                        label_truncated=truncated)


_READERS: dict[str, Callable[[str, dict], Event | None]] = {
    "ap_found": _access_point, "rogue_ap": _access_point, "client_found": _station,
    "ble_found": _bluetooth,
}


def typed(name: str, data: object, report_run: int | None = None) -> Event | None:
    """The record an old event name and its dict stand for, or None.

    It reads ``ap_found``, ``rogue_ap``, ``client_found``, ``ble_found`` and
    ``ble_observation``, and gives None for any other name and for *data* that is no dict.
    Every value is copied out of the dict and a key no record names is left behind. A value is
    carried whole or given as unknown: None, empty or false, as its field has it. Only a name
    or a label longer than a record keeps is cut, and its record says so. A row with no
    usable identity is None.

    A parser gives a ``str`` for the name, a ``dict`` for the data and text, numbers and
    flags in it, each of exactly that class. Anything of a class under one of those is read
    as not given, a name or a dict included, and none of its methods is called.

    Args:
        report_run: The run of the board's list a listed ``ble_observation`` was read in.

    Nothing a board gave raises. Each reader bounds what it hands its record, and builds
    it through ``Event.of``: should a record refuse a value all the same, that row is None
    and the refusal is logged once.

    Raises:
        ValueError: A listed report came with no *report_run*, or one outside the runs a
            record takes. That is the caller's omission.
        TypeError: *report_run* is no whole number.
    """
    if type(name) is not str or type(data) is not dict:
        return None
    if name == "ble_observation":
        return _report(_held(data), report_run)
    read = _READERS.get(name)
    return None if read is None else read(name, _plain(data))


class OldView:
    """A record as the old route reads one: a name, a dict and the line.

    The name and the dict are read from the record once, here. The old route may change them
    and the line as it changes an old event, and nothing reads them back into the record.
    A record whose mailbox kept no line has an empty one, as an old event with no line has.
    """

    def __init__(self, event: Event, heard: Heard, raw: str | None) -> None:
        self.event = event
        self.heard = heard
        self.event_type = event.event_type
        self.data = event.data
        self.raw = "" if raw is None else raw
