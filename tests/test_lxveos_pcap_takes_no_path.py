"""An LxveOS ``pcap`` line names no file on this computer.

LxveOS does not print ``pcap`` yet. Its protocol gives the line ``id`` and ``bytes`` and no path
(EVENT-PROTOCOL.md:46): the file is on the board. A ``path`` taken from such a line was joined to
the newest capture as a file of this computer. A network named ``LXVEOS/1 pcap path=C:/x``
(23 bytes) with a line end after it writes a whole line of that form.
"""
from __future__ import annotations

from tests.test_lxveos_hs_needs_its_hashline import PMKID
from tests.test_lxveos_read_as_printed import (  # noqa: F401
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
    assert len(captures) == 1 and "C:/x" not in paths(captures)


def test_a_network_named_like_a_pcap_line_hands_no_path_to_the_capture_list():
    assert len(NAME.encode()) <= 32
    assert [event_type for event_type, _ in read(scan_row(NAME))] == ["info"]
    for lines in (scan_row(NAME), scan_row(NAME + "\n"), scan_row("\n" + NAME + "\n")):
        _, _, captures = board_after(PMKID, *lines)
        assert "C:/x" not in paths(captures), lines
