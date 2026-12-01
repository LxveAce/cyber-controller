"""The grammar of an LxveOS event line takes every value the firmware prints.

An event line is read only when the whole line is ``LXVEOS/<v> <type>`` and then ` key=value`
tokens (lxveos.py ``_RE_GRAMMAR``). A value the grammar turned away would turn a real line of
the board's into plain text. For ``status`` and ``arm`` that is the unsafe side: the card would
not know the board's state. So one line of each thing the kept source prints, and each value
class it prints, is written here as the source prints it with its values filled in, and read.

The values hold more than letters and digits: ``panel=ILI9341|ST7789`` (the build's placeholder
until the display probe has run, lxveos_board.c:49, :69-72, :220-222), ``auth=?`` and
``auth=wpa2/3`` (lxveos_wifi_labels.c:14-27), ``type=rnd-id`` (lxveos_ble.c:53-62), a tracker's
``vendor=AirTag/FindMy`` (lxveos_ble_labels.c:71-82), a hashline full of ``*`` and an empty
value (``essid=``, ``ssid=``).

Each line is as LxveOS 3b1c401 prints it. ``cli`` is lxveos_cli.c.
"""
from __future__ import annotations

import pytest

from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_read_as_printed import board_time  # noqa: F401

MAC = "de:ad:be:ef:00:01"
PMKID_LINE = "WPA*01*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122*4d794e6574***"
PMKID_HIDDEN = "WPA*01*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122****"
EAPOL_LINE = ("WPA*02*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122*4d794e6574*"
              + "ab" * 32 + "*0103007502010a0000000000000000000100" + "*02")
STATUS_DATA = {"proto_version": 1, "source": "status_line", "board": "cyd_2432S028_classic",
               "chip": "esp32", "ui": "touch_gui", "fw": "0.1.0-m0", "panel": "none", "caps": 11,
               "ops": {"ready": 17, "planned": 7, "attachable_unavailable": 12}, "ops_attach": 2,
               "heap": 157244, "arm": "safe", "tx": True, "caps_tokens": ["wifi", "ble", "display"]}


def ev(**fields) -> dict:
    return {"proto_version": 1, **fields}


def status_line(panel: str, arm: str, tx: int) -> str:
    return ("LXVEOS/1 status board=cyd_2432S028_classic chip=esp32 ui=touch_gui fw=0.1.0-m0 "
            f"panel={panel} caps=0x00b ops=17/7/12 ops_attach=2 heap=157244 arm={arm} tx={tx}")


#: The line, what the app reads in it. Where the source prints it is in the comment above.
PRINTED = [
    # cli:200-212, with the panel the build names until the display probe has run
    (status_line("ILI9341|ST7789", "safe", 1), "device_info",
     {**STATUS_DATA, "panel": "ILI9341|ST7789"}),
    (status_line("ST7789", "armed", 1), "device_info",
     {**STATUS_DATA, "panel": "ST7789", "arm": "armed"}),
    (status_line("none", "pending", 0), "device_info",
     {**STATUS_DATA, "arm": "pending", "tx": False}),
    # lxveos_arm.c:44: a state with no name is printed as ?
    (status_line("none", "?", 1), "device_info", {**STATUS_DATA, "arm": "?"}),
    # cli:479-490, a hidden network (an empty value) and each word of lxveos_wifi_labels.c:14-27
    ("LXVEOS/1 ap bssid=de:ad:be:ef:00:02 ssid= ch=11 rssi=-80 auth=open", "ap_found",
     ev(bssid="de:ad:be:ef:00:02", ssid="", ssid_hex="", ch=11, rssi=-80, auth="open")),
    # cli:702-716: no beacon seen, so no essid, and a station with a global address
    (f"LXVEOS/1 sta mac=3c:22:fb:00:11:22 ap={MAC} rssi=-60 frames=3 essid=", "client_found",
     ev(mac="3c:22:fb:00:11:22", ap=MAC, rssi=-60, frames=3, essid="", essid_hex="")),
    # cli:1222-1249: no name, no company, no fast pair, no appearance, no tracker
    ("LXVEOS/1 ble addr=aa:bb:cc:dd:ee:ff type=public rssi=-80", "ble_found",
     ev(addr="aa:bb:cc:dd:ee:ff", type="public", rssi=-80)),
    # cli:584-590
    (f"LXVEOS/1 hs kind=pmkid line={PMKID_HIDDEN}", "handshake_captured",
     ev(kind="pmkid", line=PMKID_HIDDEN)),
    (f"LXVEOS/1 hs kind=eapol line={EAPOL_LINE}", "handshake_captured",
     ev(kind="eapol", line=EAPOL_LINE, essid="MyNet", essid_hex="4d794e6574")),
    # cli:874-883, :944-951, :1006-1016, :1084-1096 (weak, with and without WPS; wps)
    (f"LXVEOS/1 alert kind=deauth bssid={MAC} count=27 deauth=20 disassoc=7", "alert",
     ev(kind="deauth", bssid=MAC, count=27, deauth=20, disassoc=7)),
    ("LXVEOS/1 alert kind=pwnagotchi count=2 handshakes=14", "alert",
     ev(kind="pwnagotchi", count=2, handshakes=14)),
    ("LXVEOS/1 alert kind=eviltwin ssid=4d794e6574 bssids=2 open=1 enc=1", "alert",
     ev(kind="eviltwin", ssid="MyNet", ssid_hex="4d794e6574", bssids=2, open=1, enc=1)),
    (f"LXVEOS/1 alert kind=weak bssid={MAC} ssid=6f70656e grade=0", "alert",
     ev(kind="weak", bssid=MAC, ssid="open", ssid_hex="6f70656e", grade=0)),
    (f"LXVEOS/1 alert kind=weak bssid={MAC} ssid= grade=1 wps=1", "alert",
     ev(kind="weak", bssid=MAC, ssid="", ssid_hex="", grade=1, wps=1)),
    (f"LXVEOS/1 alert kind=wps bssid={MAC} ssid=4d794e6574 grade=3 wps=1", "alert",
     ev(kind="wps", bssid=MAC, ssid="MyNet", ssid_hex="4d794e6574", grade=3, wps=1)),
    # cli:1339-1349, with a dominant vendor and without one
    ("LXVEOS/1 alert kind=bleflood rate=14 uniq=92 vendor=Apple", "alert",
     ev(kind="bleflood", rate=14, uniq=92, vendor="Apple")),
    ("LXVEOS/1 alert kind=bleflood rate=14 uniq=92", "alert",
     ev(kind="bleflood", rate=14, uniq=92)),
    # cli:1401-1413, with the tracker's name and without it
    ("LXVEOS/1 alert kind=tracker addr=aa:bb:cc:dd:ee:ff vendor=AirTag/FindMy rssi=-60 "
     "name=4d79546167", "alert",
     ev(kind="tracker", addr="aa:bb:cc:dd:ee:ff", vendor="AirTag/FindMy", rssi=-60, name="MyTag",
        name_hex="4d79546167")),
    ("LXVEOS/1 alert kind=tracker addr=aa:bb:cc:dd:ee:ff vendor=Tile rssi=-71", "alert",
     ev(kind="tracker", addr="aa:bb:cc:dd:ee:ff", vendor="Tile", rssi=-71)),
    # cli:1573-1577, :1631-1635, :1694-1698, :1764-1769, :1847-1856
    ("LXVEOS/1 alert kind=flipper count=2", "alert", ev(kind="flipper", count=2)),
    ("LXVEOS/1 alert kind=meta count=1", "alert", ev(kind="meta", count=1)),
    ("LXVEOS/1 alert kind=skimmer count=1", "alert", ev(kind="skimmer", count=1)),
    ("LXVEOS/1 alert kind=flock count=3 likely=1", "alert",
     ev(kind="flock", count=3, likely=1)),
    ("LXVEOS/1 alert kind=surveil count=5 tracker=1 flock=1 meta=1 flipper=1 skimmer=1", "alert",
     ev(kind="surveil", count=5, tracker=1, flock=1, meta=1, flipper=1, skimmer=1)),
    # cli:2585-2595, with the device's name and without it
    ("LXVEOS/1 alert kind=blehid addr=aa:bb:cc:dd:ee:ff rssi=-70 name=4b6579626f617264", "alert",
     ev(kind="blehid", addr="aa:bb:cc:dd:ee:ff", rssi=-70, name="Keyboard",
        name_hex="4b6579626f617264")),
    ("LXVEOS/1 alert kind=blehid addr=aa:bb:cc:dd:ee:ff rssi=-70", "alert",
     ev(kind="blehid", addr="aa:bb:cc:dd:ee:ff", rssi=-70)),
    # cli:2872-2880, a Wi-Fi band and a BLE one
    (f"LXVEOS/1 alert kind=watch mac={MAC} rssi=-61 band=wifi", "alert",
     ev(kind="watch", mac=MAC, rssi=-61, band="wifi")),
    (f"LXVEOS/1 alert kind=watch mac={MAC} rssi=-90 band=ble", "alert",
     ev(kind="watch", mac=MAC, rssi=-90, band="ble")),
    # cli:2658-2668, with no BLE radio
    ("LXVEOS/1 snapshot aps=14 open=3 wps=2", "snapshot", ev(aps=14, open=3, wps=2)),
    # cli:491-495, :717-721, :801-805, :1250-1254
    ("LXVEOS/1 done of=stations n=12", "batch_done", ev(of="stations", n=12)),
    ("LXVEOS/1 done of=probes n=0", "batch_done", ev(of="probes", n=0)),
    ("LXVEOS/1 done of=blescan n=31", "batch_done", ev(of="blescan", n=31)),
    # cli:230
    ("LXVEOS/1 bridge state=off", "bridge_state", ev(state="off")),
    # cli:1875, :1883, :1897, :1907
    ("LXVEOS/1 arm state=armed", "arm_state", ev(state="armed")),
    ("LXVEOS/1 arm state=tx_disabled", "arm_state", ev(state="tx_disabled")),
    ("LXVEOS/1 arm state=pending", "arm_state", ev(state="pending")),
]
# Each word the firmware's tables print for one key.
PRINTED += [
    (f"LXVEOS/1 ap bssid={MAC} ssid=4d794e6574 ch=6 rssi=-42 auth={auth}", "ap_found",
     ev(bssid=MAC, ssid="MyNet", ssid_hex="4d794e6574", ch=6, rssi=-42, auth=auth))
    for auth in ("open", "wep", "wpa", "wpa2", "wpa/2", "wpa2-ent", "wpa3", "wpa2/3", "?")]
PRINTED += [
    (f"LXVEOS/1 ble addr=aa:bb:cc:dd:ee:ff type={kind} rssi=-55 name=4d79 company=76 fp=1 "
     "appr=64 tracker=1", "ble_found",
     ev(addr="aa:bb:cc:dd:ee:ff", type=kind, rssi=-55, name="My", name_hex="4d79", company=76,
        fp=1, appr=64, tracker=1))
    for kind in ("public", "random", "pub-id", "rnd-id", "?")]
PRINTED += [
    (f"LXVEOS/1 alert kind=tracker addr=aa:bb:cc:dd:ee:ff vendor={vendor} rssi=-60", "alert",
     ev(kind="tracker", addr="aa:bb:cc:dd:ee:ff", vendor=vendor, rssi=-60))
    for vendor in ("AirTag/FindMy", "Tile", "SmartTag", "Chipolo", "PebbleBee", "GoogleFMN")]
PRINTED += [
    (f"LXVEOS/1 alert kind=bleflood rate=14 uniq=92 vendor={vendor}", "alert",
     ev(kind="bleflood", rate=14, uniq=92, vendor=vendor))
    for vendor in ("Apple", "Microsoft", "Google", "Samsung")]
PRINTED += [
    (f"LXVEOS/1 hs kind=pmkid line={PMKID_LINE}", "handshake_captured",
     ev(kind="pmkid", line=PMKID_LINE, essid="MyNet", essid_hex="4d794e6574"))]

#: Every kind of alert EVENT-PROTOCOL.md lists for the firmware.
ALERT_KINDS = {"deauth", "pwnagotchi", "eviltwin", "weak", "wps", "tracker", "flipper", "meta",
               "skimmer", "flock", "surveil", "bleflood", "blehid", "watch"}


def read(line: str):
    event = LxveOSProtocol().parse_line(line)
    return event.event_type, event.data


@pytest.mark.parametrize("line, event_type, data", PRINTED, ids=[p[0][:70] for p in PRINTED])
def test_a_line_as_the_firmware_prints_it_is_read_whole(line, event_type, data):
    assert read(line) == (event_type, data)


def test_every_kind_of_alert_the_firmware_prints_is_among_the_lines():
    kinds = {data["kind"] for _, event_type, data in PRINTED if event_type == "alert"}
    assert kinds == ALERT_KINDS


def test_the_lines_hold_values_that_are_more_than_a_word():
    values = {token.partition("=")[2] for line, _, _ in PRINTED for token in line.split()[2:]}
    assert {"ILI9341|ST7789", "?", "wpa/2", "wpa2-ent", "AirTag/FindMy", "pub-id", "0.1.0-m0",
            "17/7/12", MAC, PMKID_LINE, EAPOL_LINE, ""} <= values


@pytest.mark.parametrize("digits", ["1", "01", "001", "0" * 19 + "1"])
def test_a_version_of_up_to_twenty_digits_is_read_as_its_number(digits):
    line = f"LXVEOS/{digits} status arm=safe tx=1"
    assert read(line) == ("device_info", {"proto_version": 1, "source": "status_line",
                                          "arm": "safe", "tx": True})
    assert LxveOSProtocol().identify(line) is True


@pytest.mark.parametrize("version", ["", "0" * 20 + "1"])
def test_a_version_of_no_digits_or_of_more_than_twenty_is_no_event_line(version):
    line = f"LXVEOS/{version} status arm=safe tx=1"
    assert read(line) == ("info", {"message": line})
    assert LxveOSProtocol().identify(line) is False
