"""An LxveOS ``hs`` line makes a capture only with its hashline, and names the network the
hashline names.

The firmware prints ``LXVEOS/1 hs kind=<pmkid|eapol> line=<hashcat-22000 line>`` and nothing else
(lxveos_cli.c:584-590, EVENT-PROTOCOL.md:45). The network's address is inside the hashline. A
network named ``LXVEOS/1 hs bssid=x`` (19 bytes) with a line end after it writes a whole line of
that form, which used to make a row in the person's capture list.

Lines are as LxveOS 3b1c401 prints them (kept source); the reader cuts at every line end.
"""
from __future__ import annotations

import pytest

from tests.test_lxveos_read_as_printed import (  # noqa: F401
    HASHLINE,
    board_after,
    board_time,
    read,
    scan_row,
)

# lxveos_cli.c:584-590, a PMKID (WPA*01) and a handshake (WPA*02)
PMKID = f"LXVEOS/1 hs kind=pmkid line={HASHLINE}"
EAPOL_LINE = "WPA*02*aabb*112233445566*aabbcc001122*4e6574*cc*dd*00"
EAPOL = f"LXVEOS/1 hs kind=eapol line={EAPOL_LINE}"


def captures_after(*lines):
    _, _, captures = board_after(*lines)
    return [(c.bssid, c.capture_type, c.hc22000_line, c.ssid) for c in captures]


@pytest.mark.parametrize("line", [
    "LXVEOS/1 hs bssid=x", "LXVEOS/1 hs kind=pmkid line=junk", "LXVEOS/1 hs kind=pmkid",
    "LXVEOS/1 hs kind=pmkid line=", "LXVEOS/1 hs", "LXVEOS/1 hs bssid=de:ad:be:ef:00:01 kind=eapol",
    "LXVEOS/1 hs kind=pmkid line=WPA*01*zz*deadbeef0001*aabbcc001122*4d79***"])
def test_an_hs_line_without_a_hashline_is_plain_text_and_no_capture(line):
    assert read([line]) == [("info", {"message": line})]
    assert captures_after(line) == []


def test_an_hs_line_with_its_hashline_is_a_capture_of_the_hashline_s_network():
    assert captures_after(PMKID) == [("de:ad:be:ef:00:01", "pmkid", HASHLINE, "MyNet")]
    assert captures_after(EAPOL) == [("11:22:33:44:55:66", "eapol", EAPOL_LINE, "Net")]


def test_a_hidden_network_s_hashline_gives_no_name():
    hidden = "WPA*01*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122****"
    [(event_type, data)] = read([f"LXVEOS/1 hs kind=pmkid line={hidden}"])
    assert event_type == "handshake_captured" and "essid" not in data and "essid_hex" not in data


def test_a_bssid_beside_the_hashline_is_dropped():
    line = f"LXVEOS/1 hs bssid=00:00:00:00:00:99 kind=pmkid line={HASHLINE}"
    [(event_type, data)] = read([line])
    assert event_type == "handshake_captured" and "bssid" not in data
    assert captures_after(line) == [("de:ad:be:ef:00:01", "pmkid", HASHLINE, "MyNet")]


@pytest.mark.parametrize("name", ["LXVEOS/1 hs bssid=x", "LXVEOS/1 hs kind=pmkid line=junk"])
def test_a_network_named_like_an_hs_line_makes_no_capture(name):
    assert captures_after(*scan_row(name)) == []
    assert captures_after(*scan_row(name + "\n")) == []
    assert captures_after(*scan_row("\n" + name + "\n")) == []


def test_a_whole_hs_line_a_name_cuts_out_with_line_ends_is_still_a_capture():
    # Longer than any name of 32 bytes; nothing in the line tells it from the board's own.
    assert len(PMKID.encode()) > 32
    assert captures_after(*scan_row(PMKID)) == []
    assert captures_after(*scan_row(PMKID + "\n")) == [
        ("de:ad:be:ef:00:01", "pmkid", HASHLINE, "MyNet")]
