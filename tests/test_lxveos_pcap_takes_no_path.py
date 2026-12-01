"""An LxveOS ``pcap`` line names no file on this computer.

LxveOS does not print ``pcap`` yet. Its protocol gives the line ``id`` and ``bytes`` and no path
(EVENT-PROTOCOL.md:46): the file is on the board. A ``path`` taken from such a line was joined to
the newest capture as a file of this computer. A network named ``LXVEOS/1 pcap path=C:/x``
(23 bytes) with a line end after it writes a whole line of that form.

A pcap line with no path is then nothing a person can see unless a capture of the board stands
before it: one with no ``id`` is plain text, and one with an ``id`` is joined to the capture
before it or to nothing. ``LXVEOS/1 pcap`` (13 bytes) made an empty row in the capture list.
"""
from __future__ import annotations

import pytest

from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_hs_needs_its_hashline import PMKID
from tests.test_lxveos_read_as_printed import (  # noqa: F401
    _Conn,
    board_after,
    board_time,
    read,
    scan_row,
)

PCAP = "LXVEOS/1 pcap id=3 bytes=10 path=C:/x"
NAME = "LXVEOS/1 pcap path=C:/x"


def paths(captures) -> list:
    """Every path the capture list was handed, by a new capture or a file joined to one."""
    return [c[1]["pcap_path"] if isinstance(c, tuple) else c.pcap_path for c in captures]


def test_a_path_in_an_lxveos_pcap_line_is_dropped_and_its_id_and_bytes_kept():
    assert read([PCAP]) == [("pcap_saved", {"proto_version": 1, "id": "3", "bytes": 10})]


def test_a_key_called_path_of_another_type_is_kept_as_any_unknown_key():
    [(event_type, data)] = read(["LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid= path=x"])
    assert (event_type, data["path"]) == ("ap_found", "x")


def test_no_path_of_a_pcap_line_reaches_the_capture_list():
    _, _, captures = board_after(PMKID, PCAP)
    assert len(captures) == 2 and "C:/x" not in paths(captures)
    _, _, captures = board_after(PCAP)
    assert captures == []


def test_a_network_named_like_a_pcap_line_hands_no_path_to_the_capture_list():
    assert len(NAME.encode()) <= 32
    assert [event_type for event_type, _ in read(scan_row(NAME))] == ["info"]
    for lines in (scan_row(NAME), scan_row(NAME + "\n"), scan_row("\n" + NAME + "\n")):
        _, _, captures = board_after(PMKID, *lines)
        assert "C:/x" not in paths(captures), lines


#: The planned line (EVENT-PROTOCOL.md:46), with no capture of the board's before it.
SEGMENT = "LXVEOS/1 pcap id=3 bytes=10"


@pytest.mark.parametrize("line", ["LXVEOS/1 pcap", "LXVEOS/1 pcap bytes=10",
                                  "LXVEOS/1 pcap id= bytes=10"])
def test_a_pcap_line_with_no_id_is_plain_text(line):
    assert read([line]) == [("info", {"message": line})]


def listed():
    """A person's capture list, and the connection of an LxveOS board that feeds it."""
    store = CaptureStore(EventBus())
    conn = _Conn("NO-SUCH-PORT-FOR-A-TEST")
    TargetIngestor(TargetPool(EventBus()), captures=store).attach(conn, LxveOSProtocol())
    return store, conn


def kept_after(*lines) -> list:
    """The rows of a person's capture list after an LxveOS board printed *lines*."""
    store, conn = listed()
    for line in lines:
        conn.feed(line)
    return [c.to_dict() for c in store.all()]


@pytest.mark.parametrize("line", [SEGMENT, "LXVEOS/1 pcap", "LXVEOS/1 pcap id=3"])
def test_a_pcap_line_with_no_capture_before_it_makes_no_row(line):
    assert kept_after(line) == []
    assert kept_after(line, line) == []


def test_a_pcap_line_after_a_capture_leaves_that_capture_as_it_was():
    store, conn = listed()
    conn.feed(PMKID)
    alone = [c.to_dict() for c in store.all()]
    conn.feed(SEGMENT)
    conn.feed(SEGMENT)
    assert [c.to_dict() for c in store.all()] == alone and len(alone) == 1


@pytest.mark.parametrize("name", ["LXVEOS/1 pcap", "LXVEOS/1 pcap id=3"])
def test_a_network_named_like_a_bare_pcap_line_makes_no_row(name):
    for lines in (scan_row(name), scan_row(name + "\n"), scan_row("\n" + name + "\n")):
        assert kept_after(*lines) == [], lines
