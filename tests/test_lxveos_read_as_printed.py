"""An LxveOS event line is read only when the whole line is the firmware's own grammar.

The firmware prints each event line as ``LXVEOS/1 <type>`` and then ` key=value` tokens and
nothing else (lxveos_evt.c:37-83, lxveos_cli.c:200-201, :230, :584, :1875-1936). Free text is hex,
and no value holds a space (EVENT-PROTOCOL.md "Framing").

The board also prints a network's name first in its ``scan`` row, as it came (lxveos_cli.c:473-474,
the name copied raw at lxveos_wifi.c:83-84), and a probed name first in its ``probes`` row with
only the control bytes made dots (lxveos_cli.c:778-789). The app's reader cuts the text at every
line end (serial_handler.py) and the parser strips the line, so such a name is the start of a line.
A name is at most 32 bytes. The tests feed every line as a name, the long ones too, to hold each;
which of them a name of 32 bytes can hold is said in the account of this change.

Lines are as LxveOS 3b1c401 prints them (kept source).
"""
from __future__ import annotations

import re

import pytest

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

HASHLINE = ("WPA*01*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122*4d794e6574***")

#: One line of each type the firmware prints, and what the app reads in it.
FIRMWARE = [
    # lxveos_cli.c:200-212
    ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 panel=none "
     "caps=0x007 ops=12/3/6 ops_attach=2 heap=184988 arm=safe tx=1", "device_info",
     {"proto_version": 1, "source": "status_line", "board": "bare_esp32_headless",
      "chip": "esp32", "ui": "headless", "fw": "0.1.0-m0", "panel": "none", "caps": 7,
      "ops": {"ready": 12, "planned": 3, "attachable_unavailable": 6}, "ops_attach": 2,
      "heap": 184988, "arm": "safe", "tx": True, "caps_tokens": ["wifi", "ble", "bt_classic"]}),
    # lxveos_cli.c:479-490
    ("LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2", "ap_found",
     {"proto_version": 1, "bssid": "de:ad:be:ef:00:01", "ssid": "MyNet",
      "ssid_hex": "4d794e6574", "ch": 6, "rssi": -42, "auth": "wpa2"}),
    # a hidden network: an empty value (EVENT-PROTOCOL.md "Escaping"), and an auth with a slash
    # (lxveos_wifi_labels.c:21)
    ("LXVEOS/1 ap bssid=de:ad:be:ef:00:02 ssid= ch=11 rssi=-80 auth=wpa/2", "ap_found",
     {"proto_version": 1, "bssid": "de:ad:be:ef:00:02", "ssid": "", "ssid_hex": "", "ch": 11,
      "rssi": -80, "auth": "wpa/2"}),
    # lxveos_cli.c:702-716
    ("LXVEOS/1 sta mac=da:a1:19:22:33:44 ap=de:ad:be:ef:00:01 rssi=-58 frames=42 "
     "essid=4d794e6574 random=1", "client_found",
     {"proto_version": 1, "mac": "da:a1:19:22:33:44", "ap": "de:ad:be:ef:00:01", "rssi": -58,
      "frames": 42, "essid": "MyNet", "essid_hex": "4d794e6574", "random": 1}),
    # lxveos_cli.c:791-800
    ("LXVEOS/1 probe ssid=4d794e6574 seen=7 rssi=-63", "probe_request",
     {"proto_version": 1, "ssid": "MyNet", "ssid_hex": "4d794e6574", "seen": 7, "rssi": -63}),
    # lxveos_cli.c:560-570
    ("LXVEOS/1 sniff total=210 mgmt=140 data=55 ctrl=10 misc=5 dwells=8", "wifi_sniff",
     {"proto_version": 1, "total": 210, "mgmt": 140, "data": 55, "ctrl": 10, "misc": 5,
      "dwells": 8}),
    # lxveos_cli.c:1222-1249
    ("LXVEOS/1 ble addr=aa:bb:cc:dd:ee:ff type=random rssi=-55 name=4d79 company=76 fp=1 "
     "appr=64 tracker=1", "ble_found",
     {"proto_version": 1, "addr": "aa:bb:cc:dd:ee:ff", "type": "random", "rssi": -55,
      "name": "My", "name_hex": "4d79", "company": 76, "fp": 1, "appr": 64, "tracker": 1}),
    # lxveos_cli.c:584
    (f"LXVEOS/1 hs kind=pmkid line={HASHLINE}", "handshake_captured",
     {"proto_version": 1, "kind": "pmkid", "line": HASHLINE, "essid": "MyNet",
      "essid_hex": "4d794e6574"}),
    # lxveos_cli.c:874-883
    ("LXVEOS/1 alert kind=deauth bssid=de:ad:be:ef:00:01 count=27 deauth=20 disassoc=7", "alert",
     {"proto_version": 1, "kind": "deauth", "bssid": "de:ad:be:ef:00:01", "count": 27,
      "deauth": 20, "disassoc": 7}),
    # lxveos_cli.c:2658-2665
    ("LXVEOS/1 snapshot aps=14 open=3 wps=2 bles=8 trackers=1", "snapshot",
     {"proto_version": 1, "aps": 14, "open": 3, "wps": 2, "bles": 8, "trackers": 1}),
    # lxveos_cli.c:491-495
    ("LXVEOS/1 done of=scan n=5", "batch_done", {"proto_version": 1, "of": "scan", "n": 5}),
    # lxveos_cli.c:230
    ("LXVEOS/1 bridge state=on", "bridge_state", {"proto_version": 1, "state": "on"}),
    # lxveos_cli.c:1920
    ("LXVEOS/1 arm state=pending token=123456789 window=30", "arm_state",
     {"proto_version": 1, "state": "pending", "token": 123456789, "window": 30}),
    # lxveos_cli.c:1936
    ("LXVEOS/1 arm state=safe", "arm_state", {"proto_version": 1, "state": "safe"}),
    # EVENT-PROTOCOL.md:46, planned: `id` and `bytes`
    ("LXVEOS/1 pcap id=3 bytes=10", "pcap_saved", {"proto_version": 1, "id": "3", "bytes": 10}),
]
LINES = [line for line, _, _ in FIRMWARE]
STATUS = LINES[0]


@pytest.fixture(autouse=True)
def board_time(monkeypatch):
    """The parser's clock, which stands still."""
    clock = type("Still", (), {"monotonic": staticmethod(lambda: 100.0)})
    monkeypatch.setattr(lxveos, "time", clock)


def reader(text: str) -> list[str]:
    """What the app's reader makes of what the board printed: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def scan_row(name: str) -> list[str]:
    """The row ``scan`` prints for a network called *name* (lxveos_cli.c:473-477)."""
    return reader("  %-32s %4ddB %3u %-8s %s\n" % (name, -42, 6, "wpa2", "aa:bb:cc:dd:ee:ff"))


def probes_row(name: str) -> list[str]:
    """The row ``probes`` prints for a probed *name* (lxveos_cli.c:777-789)."""
    shown = "".join("." if ord(c) < 0x20 or ord(c) == 0x7F else c for c in name[:32])
    return reader("  %-32s %5u %4ddB\n" % (shown, 7, -63))


def read(lines) -> list:
    parser = LxveOSProtocol()
    return [(ev.event_type, ev.data) for ev in map(parser.parse_line, lines) if ev is not None]


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in list(self._callbacks):
            callback(line)


class _Devices:
    def __init__(self, device: Device) -> None:
        self._device = device

    def get_device(self, port: str):
        return self._device if port == self._device.port else None


class _Kept(list):
    """The pool and the capture list: what reached them."""

    def add(self, item) -> None:
        self.append(item)

    def attach_file(self, key, **paths) -> bool:
        self.append((key, paths))
        return True


def board_after(*lines):
    """An LxveOS board after it printed *lines*, its pool and its capture list."""
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    pool, captures = _Kept(), _Kept()
    ingest, conn = TargetIngestor(pool, captures, _Devices(dev)), _Conn(dev.port)
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        conn.feed(line)
    return dev, pool, captures


@pytest.mark.parametrize("line, event_type, data", FIRMWARE)
def test_each_event_line_the_firmware_prints_reads_as_before(line, event_type, data):
    assert read([line]) == [(event_type, data)]


@pytest.mark.parametrize("line", [
    "LXVEOS/1 status tx=0 extra", "LXVEOS/1 status tx=0 -42dB", "LXVEOS/1 status  tx=0",
    "LXVEOS/1  status tx=0", "LXVEOS/1 status\ttx=0", "LXVEOS/1 status tx=0  x=1",
    "LXVEOS/1 status =0", "LXVEOS/1 status tx-x=0", "LXVEOS/1 hs bssid=x 6"])
def test_a_line_with_anything_but_key_value_tokens_after_its_type_is_plain_text(line):
    assert read([line]) == [("info", {"message": line})]


def test_a_newer_major_keeps_its_reading():
    assert read(["LXVEOS/2 status x y"]) == [
        ("info", {"lxveos_event": "status", "fields": {}, "proto_version": 2,
                  "unsupported_major": True})]


@pytest.mark.parametrize("row", [scan_row, probes_row])
@pytest.mark.parametrize("name", [
    "LXVEOS/1 status tx=0", "LXVEOS/1 hs bssid=x", "LXVEOS/1 alert kind=deauth",
    "LXVEOS/1 arm state=safe", "LXVEOS/1 status caps=0x0", "LXVEOS/1 snapshot aps=99"])
def test_a_network_named_like_an_event_line_is_plain_text_in_its_row(row, name):
    assert len(name.encode()) <= 32
    assert [event_type for event_type, _ in read(row(name))] == ["info"]
    before, _, _ = board_after(STATUS)
    dev, pool, captures = board_after(STATUS, *row(name))
    assert dev.to_dict() == before.to_dict()
    assert (dev.telemetry["tx"], len(pool), len(captures)) == (True, 0, 0)


@pytest.mark.parametrize("line", LINES)
def test_each_event_line_a_name_writes_first_in_its_scan_row_is_plain_text(line):
    assert [event_type for event_type, _ in read(scan_row(line))] == ["info"]


@pytest.mark.parametrize("line, event_type, data", FIRMWARE)
def test_each_event_line_a_name_cuts_out_with_line_ends_is_still_read(line, event_type, data):
    # Nothing in the line tells it from the board's own: only the firmware can close this.
    assert read(scan_row(line + "\n"))[0] == (event_type, data)
    assert read(scan_row("\n" + line + "\n"))[0] == (event_type, data)
