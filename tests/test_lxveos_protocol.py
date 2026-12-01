"""Status and info come from a board on COM23 running LxveOS 0.1.0-m0 (bare_esp32_headless). The
single status line and four info lines match lxveos_cli.c.
"""

from __future__ import annotations

import types

from src.core import safety
from src.core.handshake import DEFAULT_PROBE_COMMANDS, detect_firmware, learn_vocabulary
from src.core.quick_commands import quick_commands_for
from src.protocols import get_protocol, resolve_protocol_name
from src.protocols.lxveos import _EVENT_MAP, LxveOSProtocol, _decode_caps

_STATUS = (
    "LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
    "panel=none caps=0x007 ops=12/3/6 heap=184988"
)
_INFO = [
    "fw    : LxveOS 0.1.0-m0", "board : bare_esp32_headless", "chip  : esp32", "ui    : headless",
]

# The help excerpt includes the linenoise prompt that follows the command summaries.
_HELP_REPLY = [
    "help", "help  [<string>] [-v <0|1>]",
    "Print the summary of all registered commands if no arguments are given,",
    "agree", "Accept the authorized-use terms to unlock commands",
    "info", "status", "One machine-readable status line (Cyber Controller bridge format)",
    "caps", "sysinfo", "loglevel", "nvs", "reboot",
    "lxveos>",
]


def test_registry_resolves_lxveos():
    assert get_protocol("lxveos").protocol_name == "lxveos"
    assert resolve_protocol_name("LxveOS") == "lxveos"
    assert resolve_protocol_name("lxveos") == "lxveos"


def test_status_bridge_line_parses_with_typed_fields():
    ev = LxveOSProtocol().parse_line(_STATUS)
    assert ev is not None and ev.event_type == "device_info"
    d = ev.data
    assert d["source"] == "status_line" and d["proto_version"] == 1
    assert d["board"] == "bare_esp32_headless" and d["chip"] == "esp32" and d["ui"] == "headless"
    assert d["fw"] == "0.1.0-m0" and d["panel"] == "none"
    assert d["caps"] == 0x007 and isinstance(d["caps"], int)
    assert d["caps_tokens"] == ["wifi", "ble", "bt_classic"]
    assert d["ops"] == {"ready": 12, "planned": 3, "attachable_unavailable": 6}
    assert d["heap"] == 184988 and isinstance(d["heap"], int)


def test_status_ops_attach_field_typed():
    # The third ops count includes attachable operations for compatibility with older hosts.
    # ops_attach reports that subset separately.
    p = LxveOSProtocol()
    d = p.parse_line(_STATUS + " ops_attach=2").data
    assert d["ops"] == {"ready": 12, "planned": 3, "attachable_unavailable": 6}
    assert d["ops_attach"] == 2 and isinstance(d["ops_attach"], int)
    assert p.parse_line(_STATUS + " ops_attach=x").data["ops_attach"] == "x"
    assert p.parse_line(_STATUS + f" ops_attach={'9' * 40}").data["ops_attach"] == "9" * 40


def test_sniff_event_counts_are_typed_ints():
    # The dashboard needs integer counts for each frame type and channel dwell.
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 sniff total=210 mgmt=140 data=55 ctrl=10 misc=5 dwells=8")
    assert ev is not None and ev.event_type == "wifi_sniff"
    d = ev.data
    for key, want in {"total": 210, "mgmt": 140, "data": 55,
                      "ctrl": 10, "misc": 5, "dwells": 8}.items():
        assert d[key] == want and isinstance(d[key], int), f"{key} should be int, got {d[key]!r}"


def test_sta_random_mac_field_typed():
    # cmd_stations reports random=1 only when the locally administered bit is set.
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 sta mac=da:a1:19:22:33:44 ap=de:ad:be:ef:00:01 rssi=-40 frames=12 random=1")
    assert ev is not None and ev.event_type == "client_found"
    assert ev.data["random"] == 1 and isinstance(ev.data["random"], int)
    ev = p.parse_line("LXVEOS/1 sta mac=24:0a:c4:11:22:33 ap=de:ad:be:ef:00:01 rssi=-40 frames=3")
    assert ev is not None and ev.event_type == "client_found"
    assert "random" not in ev.data


def test_status_tx_and_arm_fields_typed():
    # The UI needs tx to distinguish a safe board from one built without transmit support.
    p = LxveOSProtocol()
    d = p.parse_line(_STATUS + " arm=safe tx=1").data
    assert d["arm"] == "safe" and d["tx"] is True
    d = p.parse_line(_STATUS + " arm=safe tx=0").data
    assert d["tx"] is False
    d = p.parse_line(_STATUS + " tx=x").data
    assert d["tx"] == "x"
    d = p.parse_line(_STATUS + " arm=armed tx=1").data
    assert d["arm"] == "armed" and d["tx"] == 1
    d = p.parse_line(_STATUS + " arm=bogus").data
    assert d["arm"] == "bogus"


def test_surveil_alert_subcounts_are_typed_ints():
    p = LxveOSProtocol()
    ev = p.parse_line(
        "LXVEOS/1 alert kind=surveil count=3 tracker=1 flock=0 meta=1 flipper=0 skimmer=1"
    )
    assert ev is not None and ev.event_type == "alert"
    d = ev.data
    assert d["kind"] == "surveil"
    for key, want in {"count": 3, "tracker": 1, "flock": 0,
                      "meta": 1, "flipper": 0, "skimmer": 1}.items():
        assert d[key] == want and isinstance(d[key], int), f"{key} should be int, got {d[key]!r}"


def test_snapshot_counts_are_typed_ints():
    # The firmware snapshot omits station and alert counts (lxveos_cli.c).
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 snapshot aps=12 open=3 wps=1 bles=7 trackers=2")
    assert ev is not None and ev.event_type == "snapshot"
    d = ev.data
    for key, want in {"aps": 12, "open": 3, "wps": 1, "bles": 7, "trackers": 2}.items():
        assert d[key] == want and isinstance(d[key], int)


def test_caps_bitmask_decodes_in_firmware_bit_order():
    # The bit order follows lxveos_cap_t. IR receive keeps bit 6 and transmit uses bit 11.
    assert _decode_caps(0x000) == []
    assert _decode_caps(0x007) == ["wifi", "ble", "bt_classic"]
    assert _decode_caps(0x0a0) == ["gps", "subghz"]
    assert _decode_caps(0xc00) == ["wifi_5ghz", "ir_tx"]
    assert _decode_caps(0xfff) == [
        "wifi", "ble", "bt_classic", "display", "storage", "gps", "ir_rx", "subghz", "nrf24", "nfc",
        "wifi_5ghz", "ir_tx",
    ]


def test_caps_decode_surfaces_unknown_future_bits():
    # Unknown bits must stay visible as capN so users can see capabilities added by newer
    # firmware.
    assert _decode_caps(0x1000) == ["cap12"]
    assert _decode_caps(0x1001) == ["wifi", "cap12"]


def test_status_tolerates_unknown_future_keys():
    # cmd_status allows new fields. Keep their values as raw strings.
    ev = LxveOSProtocol().parse_line(_STATUS + " region=us newfield=abc123")
    assert ev.data["region"] == "us" and ev.data["newfield"] == "abc123"


def test_hostile_long_digit_runs_never_crash_the_parser():
    # A long digit run can exceed Python's integer conversion limit and interrupt the serial
    # reader.
    p = LxveOSProtocol()
    big = "1" * 4301
    ev = p.parse_line(f"LXVEOS/{big} status")
    assert ev is None or ev.event_type == "info"
    ev = p.parse_line(f"LXVEOS/1 status board=b chip=esp32 ui=headless ops={big}/2/3 heap=100")
    assert ev is not None and ev.event_type == "device_info"
    assert ev.data["ops"] == f"{big}/2/3"
    # The firmware prints at most ten digits with %u.
    ev = p.parse_line(f"arm requested. Confirm within 30s:  arm {big}")
    assert ev is not None and ev.event_type == "info"
    ev = p.parse_line("arm requested. Confirm within 30s:  arm " + "9" * 20)
    assert ev.event_type == "arm_state" and ev.data["token"] == 10**20 - 1


def test_info_block_accumulates_to_one_device_info():
    p = LxveOSProtocol()
    assert p.parse_line(_INFO[0]) is None
    assert p.parse_line(_INFO[1]) is None
    assert p.parse_line(_INFO[2]) is None
    ev = p.parse_line(_INFO[3])
    assert ev is not None and ev.event_type == "device_info"
    assert ev.data == {
        "fw": "0.1.0-m0", "source": "info_cmd",
        "board": "bare_esp32_headless", "chip": "esp32", "ui": "headless",
    }


def test_stray_info_line_without_record_is_benign_info():
    # Without a preceding fw line, the rest of the info block cannot establish identity.
    p = LxveOSProtocol()
    ev = p.parse_line("ui    : headless")
    assert ev is not None and ev.event_type == "info"
    assert ev.data["message"] == "ui    : headless"


def test_prompt_is_a_readiness_status_not_noise():
    ev = LxveOSProtocol().parse_line("lxveos>")
    assert ev is not None and ev.event_type == "status" and ev.data == {"prompt": True}


def test_identify_matches_lxveos_output_only():
    p = LxveOSProtocol()
    assert p.identify(_STATUS) is True
    assert p.identify("lxveos>") is True
    # The `info` lines name nothing: identify asks `help` and `status`, and a name can hold it.
    assert p.identify("fw    : LxveOS 0.1.0-m0") is False
    assert p.identify("I (27) boot: ESP-IDF v6.0.2 2nd stage bootloader") is False
    assert p.identify("-22 Ch: 1 b4:bf:e9:11:19:ad ESSID: ESP_1119AD") is False  # Marauder AP line


def test_command_catalog_full_surface_with_danger_flags():
    # Offensive operations are lab-only. LxveOS ships no interference emitter. Recon and defence
    # are passive (LXVEOS-CC-CONTROL-SPEC §5).
    cmds = {c.name: c for c in LxveOSProtocol().get_commands()}
    assert {
        "help", "agree", "info", "status", "bridge", "caps", "features", "sysinfo",
        "scan", "sniff", "stations", "probes", "capture", "wardrive",
        "blescan", "blewardrive", "subghz", "nrf24", "nfc", "ir",
        "defend", "pwnwatch", "eviltwin", "apaudit", "bleflood", "btracker",
        "flipper", "meta", "skimmer", "flock", "surveil", "blehid", "airspace", "watch",
        "arm", "disarm", "evilportal", "badble",
    } <= set(cmds)
    assert cmds["evilportal"].danger == "lab-only"
    assert cmds["badble"].danger == "lab-only"
    assert all(c.danger in ("", "lab-only") for c in cmds.values())
    assert not any(c.danger == "illegal-tx" for c in cmds.values())  # no emitter shipped
    assert cmds["scan"].danger == "" and cmds["defend"].danger == "" and cmds["blescan"].danger == ""
    assert cmds["arm"].danger == ""  # the gate itself transmits nothing
    assert cmds["airspace"].danger == ""  # passive occupancy summary, transmits nothing
    # These detectors only listen.
    for name in (
        "pwnwatch", "blewardrive", "flipper", "meta", "skimmer", "flock", "surveil", "watch",
    ):
        assert cmds[name].danger == "", f"{name} is a passive detector — must be danger-free"


def test_stopping_a_portal_or_a_ble_keyboard_asks_nothing():
    # lxveos_cli.c: `evilportal stop` and `badble stop` end what they started, armed or not.
    cmds = {c.name: c for c in LxveOSProtocol().get_commands()}

    assert safety.command_danger("evilportal stop", "lxveos") == ""
    assert safety.command_danger("badble stop", "lxveos") == ""
    assert (cmds["evilportal stop"].category, cmds["evilportal stop"].description) == (
        "Offensive", "Stop the evil portal")
    assert (cmds["badble stop"].category, cmds["badble stop"].description) == (
        "Offensive", "Stop BLE HID injection")
    assert {(q.command, q.danger) for q in quick_commands_for("lxveos")} >= {
        ("evilportal stop", ""), ("badble stop", "")}


def test_starting_a_portal_or_a_ble_keyboard_still_reads_lab_only():
    for line in ("evilportal", "evilportal MyNet", "evilportal karma", "evilportal stopper",
                 "evilportal stop now", 'badble "STRING hi;ENTER"', "badble stopping"):
        assert safety.command_danger(line, "lxveos") == "lab-only", line


def test_ap_event_parses_to_ap_found_with_decoded_ssid():
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2"
    )
    assert ev is not None and ev.event_type == "ap_found"
    d = ev.data
    assert d["bssid"] == "de:ad:be:ef:00:01"
    assert d["ssid"] == "MyNet" and d["ssid_hex"] == "4d794e6574"
    assert d["ch"] == 6 and d["rssi"] == -42 and d["auth"] == "wpa2"


def test_hidden_ssid_ap_event_has_empty_ssid():
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 ap bssid=aa:bb:cc:dd:ee:ff ssid= ch=1 rssi=-70 auth=open"
    )
    assert ev.event_type == "ap_found" and ev.data["ssid"] == "" and ev.data["ssid_hex"] == ""


def test_sta_event_parses_client_with_typed_fields():
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 sta mac=aa:bb:cc:00:11:22 ap=de:ad:be:ef:00:01 rssi=-58 frames=42 essid=4d794e6574"
    )
    assert ev is not None and ev.event_type == "client_found"
    d = ev.data
    assert d["mac"] == "aa:bb:cc:00:11:22" and d["ap"] == "de:ad:be:ef:00:01"
    assert d["rssi"] == -58 and d["frames"] == 42
    assert d["essid"] == "MyNet" and d["essid_hex"] == "4d794e6574"


def test_probe_event_parses_directed_ssid_with_typed_fields():
    # Probe records group observations by SSID, so there is no client MAC.
    ev = LxveOSProtocol().parse_line("LXVEOS/1 probe ssid=4d794e6574 seen=7 rssi=-63")
    assert ev is not None and ev.event_type == "probe_request"
    d = ev.data
    assert d["ssid"] == "MyNet" and d["ssid_hex"] == "4d794e6574"
    assert d["seen"] == 7 and d["rssi"] == -63
    assert "mac" not in d


def test_done_markers_for_stations_and_probes():
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 done of=stations n=3")
    assert ev.event_type == "batch_done" and ev.data["of"] == "stations" and ev.data["n"] == 3
    ev = p.parse_line("LXVEOS/1 done of=probes n=0")
    assert ev.event_type == "batch_done" and ev.data["of"] == "probes" and ev.data["n"] == 0


def test_bridge_and_done_events():
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 bridge state=on")
    assert ev.event_type == "bridge_state" and ev.data["state"] == "on"
    ev = p.parse_line("LXVEOS/1 done of=scan n=5")
    assert ev.event_type == "batch_done" and ev.data["of"] == "scan" and ev.data["n"] == 5


def test_alert_events_from_all_six_detectors():
    p = LxveOSProtocol()
    d = p.parse_line("LXVEOS/1 alert kind=deauth bssid=de:ad:be:ef:00:01 count=27 deauth=20 disassoc=7").data
    assert d["kind"] == "deauth" and d["bssid"] == "de:ad:be:ef:00:01"
    assert d["count"] == 27 and d["deauth"] == 20 and d["disassoc"] == 7
    d = p.parse_line("LXVEOS/1 alert kind=eviltwin ssid=4d794e6574 bssids=2 open=1 enc=1").data
    assert d["kind"] == "eviltwin" and d["ssid"] == "MyNet" and d["bssids"] == 2 and d["open"] == 1 and d["enc"] == 1
    d = p.parse_line("LXVEOS/1 alert kind=weak bssid=aa:bb:cc:00:11:22 ssid=4d794e6574 grade=0").data
    assert d["kind"] == "weak" and d["grade"] == 0 and d["ssid"] == "MyNet"
    d = p.parse_line("LXVEOS/1 alert kind=wps bssid=aa:bb:cc:00:11:22 ssid=4d794e6574 grade=3 wps=1").data
    assert d["kind"] == "wps" and d["grade"] == 3 and d["wps"] == 1
    d = p.parse_line("LXVEOS/1 alert kind=bleflood rate=15 uniq=92 vendor=Apple").data
    assert d["kind"] == "bleflood" and d["rate"] == 15 and d["uniq"] == 92 and d["vendor"] == "Apple"
    d = p.parse_line("LXVEOS/1 alert kind=tracker addr=11:22:33:44:55:66 vendor=AirTag rssi=-40 name=4d79").data
    assert d["kind"] == "tracker" and d["vendor"] == "AirTag" and d["rssi"] == -40 and d["name"] == "My"
    d = p.parse_line("LXVEOS/1 alert kind=blehid addr=11:22:33:44:55:66 rssi=-50 name=4b6579").data
    assert d["kind"] == "blehid" and d["rssi"] == -50 and d["name"] == "Key"
    d = p.parse_line("LXVEOS/1 alert kind=watch mac=de:ad:be:ef:00:01 rssi=-42 band=wifi").data
    assert d["kind"] == "watch" and d["mac"] == "de:ad:be:ef:00:01" and d["rssi"] == -42 and d["band"] == "wifi"
    d = p.parse_line("LXVEOS/1 alert kind=watch mac=11:22:33:44:55:66 rssi=-70 band=ble").data
    assert d["kind"] == "watch" and d["band"] == "ble" and d["rssi"] == -70
    d = p.parse_line("LXVEOS/1 alert kind=pwnagotchi count=3 handshakes=12").data
    assert d["kind"] == "pwnagotchi" and d["count"] == 3 and d["handshakes"] == 12
    d = p.parse_line("LXVEOS/1 alert kind=flock count=4 likely=2").data
    assert d["kind"] == "flock" and d["count"] == 4 and d["likely"] == 2


def test_snapshot_airspace_summary_event():
    d = LxveOSProtocol().parse_line("LXVEOS/1 snapshot aps=14 open=3 wps=2 bles=8 trackers=1").data
    assert d["aps"] == 14 and d["open"] == 3 and d["wps"] == 2
    assert d["bles"] == 8 and d["trackers"] == 1


def test_ble_event_full_fields():
    # Optional BLE fields depend on the advertisement. The company number is a Bluetooth SIG ID.
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 ble addr=aa:bb:cc:dd:ee:ff type=random rssi=-55 name=4d79 company=76 fp=1 appr=64 tracker=1"
    )
    assert ev.event_type == "ble_found"
    d = ev.data
    assert d["addr"] == "aa:bb:cc:dd:ee:ff" and d["type"] == "random" and d["rssi"] == -55
    assert d["name"] == "My" and d["name_hex"] == "4d79"
    assert d["company"] == 76 and d["fp"] == 1 and d["appr"] == 64 and d["tracker"] == 1


def test_ble_event_minimal_has_no_optional_fields():
    ev = LxveOSProtocol().parse_line("LXVEOS/1 ble addr=11:22:33:44:55:66 type=public rssi=-40")
    assert ev.event_type == "ble_found" and ev.data["rssi"] == -40
    for absent in ("name", "company", "fp", "appr", "tracker"):
        assert absent not in ev.data


def test_handshake_event_keeps_hashcat_line_and_extracts_essid():
    # firmware `capture` forwards the raw hashcat-22000 artifact as `line=`; the parser keeps it verbatim
    # for Crack Lab and lifts the ESSID (field 5, hex) out for a display name.
    line = "WPA*01*0102030405060708090a0b0c0d0e0f10*deadbeef0001*aabbcc001122*4d794e6574***"
    ev = LxveOSProtocol().parse_line(f"LXVEOS/1 hs kind=pmkid line={line}")
    assert ev.event_type == "handshake_captured"
    assert ev.data["kind"] == "pmkid"
    assert ev.data["line"] == line
    assert ev.data["essid"] == "MyNet" and ev.data["essid_hex"] == "4d794e6574"
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 hs kind=eapol line=WPA*02*aabb*deadbeef0001*aabbcc001122*4e6574*cc*dd*00"
    )
    assert ev.data["kind"] == "eapol" and ev.data["essid"] == "Net"


def test_unknown_event_type_is_forward_compat_info():
    ev = LxveOSProtocol().parse_line("LXVEOS/1 futurething x=1 y=2")
    assert ev.event_type == "info" and ev.data["lxveos_event"] == "futurething"
    assert ev.data["fields"] == {"x": "1", "y": "2"}


def test_known_event_keeps_unknown_extra_key_as_string():
    # A newer firmware may add fields even to a known event type.
    ev = LxveOSProtocol().parse_line(
        "LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2 vendor=Cisco region=us"
    )
    assert ev is not None and ev.event_type == "ap_found"
    assert ev.data["vendor"] == "Cisco" and ev.data["region"] == "us"
    assert ev.data["ssid"] == "MyNet" and ev.data["ch"] == 6 and ev.data["rssi"] == -42


def test_pcap_event_parses_segment_with_typed_bytes():
    ev = LxveOSProtocol().parse_line("LXVEOS/1 pcap id=seg0007 bytes=4096")
    assert ev is not None and ev.event_type == "pcap_saved"
    assert ev.data["id"] == "seg0007"
    assert ev.data["bytes"] == 4096 and isinstance(ev.data["bytes"], int)


def test_arm_state_from_structured_event_and_from_prose():
    p = LxveOSProtocol()
    ev = p.parse_line("LXVEOS/1 arm state=pending token=123 window=30")
    assert ev.event_type == "arm_state" and ev.data["state"] == "pending" and ev.data["token"] == 123
    for state in ("armed", "safe", "tx_disabled"):
        ev = p.parse_line(f"LXVEOS/1 arm state={state}")
        assert ev.event_type == "arm_state" and ev.data["state"] == state
    ev = p.parse_line("arm requested. Confirm within 30s:  arm 3735928559")
    assert ev.event_type == "arm_state" and ev.data["state"] == "pending" and ev.data["token"] == 3735928559
    ev = p.parse_line("ARMED - offensive-TX ops permitted until 'disarm' or inactivity timeout.")
    assert ev.event_type == "arm_state" and ev.data["state"] == "armed"
    ev = p.parse_line("arm state: safe")
    assert ev.event_type == "arm_state" and ev.data["state"] == "safe"
    ev = p.parse_line("offensive TX is compiled OUT of this build (LXVEOS_TX_DISABLE set) "
                      "— nothing to arm.")
    assert ev.event_type == "arm_state" and ev.data["state"] == "tx_disabled"


def test_default_probe_reply_auto_detects_lxveos():
    # Identification relies on the help and status replies and the console prompt.
    assert DEFAULT_PROBE_COMMANDS == ("help", "status")
    assert detect_firmware(_HELP_REPLY) == "lxveos"


def test_status_line_alone_auto_detects_lxveos():
    assert detect_firmware([_STATUS]) == "lxveos"


def test_learn_vocabulary_confirms_lxveos_commands_from_help():
    # The command catalog must agree with the names advertised in help.
    dev = types.SimpleNamespace(firmware="lxveos", driver_type="text-cli")
    vocab = learn_vocabulary(_HELP_REPLY, dev)
    assert {"info", "status", "caps", "sysinfo", "reboot"} <= vocab


# Types come from lxveos_evt_begin calls in lxveos_evt and the lines printed directly by
# lxveos_cli.c. The firmware test type x has no production emitter.
_FIRMWARE_EMITTED_TYPES = frozenset({
    "ap", "sta", "probe", "sniff", "ble", "alert", "done", "snapshot", "status", "bridge", "hs", "arm",
})


def test_parser_maps_every_firmware_emitted_event_type():
    # A known event must not fall through to generic info. An hs event needs its hashline to count
    # as a capture.
    proto = LxveOSProtocol()
    fields = {"hs": " kind=pmkid line=WPA*01*0102*deadbeef0001*aabbcc001122*4d79***"}
    for etype in sorted(_FIRMWARE_EMITTED_TYPES):
        ev = proto.parse_line(f"LXVEOS/1 {etype}{fields.get(etype, '')}")
        assert ev is not None, f"LXVEOS/1 {etype!r} produced no event"
        assert ev.event_type != "info", (
            f"LXVEOS/1 {etype!r} falls through to a generic `info` event — map it in _EVENT_MAP "
            f"(or special-case it), or a real firmware event is being silently untyped."
        )
        assert "lxveos_event" not in (ev.data or {}), (
            f"LXVEOS/1 {etype!r} hit the forward-compat unknown-type path instead of a real mapping."
        )


def test_event_map_covers_the_firmware_types_at_the_map_level():
    # `status` is special-cased in _parse_event (-> device_info); every other emitted type is in _EVENT_MAP.
    mapped = set(_EVENT_MAP) | {"status"}
    missing = _FIRMWARE_EMITTED_TYPES - mapped
    assert not missing, f"firmware-emitted LXVEOS/1 types with no parser mapping: {sorted(missing)}"


def test_newer_major_version_is_refused_not_misparsed():
    # A new major version may repurpose fields. EVENT-PROTOCOL.md reserves additive changes for
    # the same major, so applying v1 types to a newer major is unsafe.
    p = LxveOSProtocol()
    assert p.parse_line("LXVEOS/1 ap bssid=aa:bb:cc:dd:ee:01 ssid=4d79 ch=6 rssi=-42 auth=wpa2"
                        ).event_type == "ap_found"
    ev = p.parse_line("LXVEOS/2 ap bssid=aa:bb:cc:dd:ee:01 repurposed=x")
    assert ev.event_type == "info"
    assert ev.data.get("unsupported_major") is True and ev.data.get("proto_version") == 2


def test_arm_event_has_no_phantom_idle_field():
    # cmd_arm and cmd_disarm never report an idle field.
    assert "idle" not in _EVENT_MAP["arm"][1]
