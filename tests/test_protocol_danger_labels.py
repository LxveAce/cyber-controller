"""Flipper and Marauder commands need an explicit danger label or a matching keyword. The Offensive
category alone doesn't require confirmation.
"""
from __future__ import annotations

from src.core import safety
from src.protocols import get_protocol


def _by_name(fw):
    return {c.name: c for c in get_protocol(fw).get_commands()}


def _assert_lab_only(byname, names):
    for nm in names:
        assert nm in byname, f"missing offensive verb: {nm}"
        assert safety.classify(nm, byname[nm]) == "lab-only", f"{nm} classified as {safety.classify(nm, byname[nm])!r}, not lab-only"


def test_flipper_offensive_verbs_gated():
    b = _by_name("flipper")
    _assert_lab_only(b, [
        "subghz tx <key_hex> <freq_hz> <te_us> <repeat> <device>",
        "rfid emulate <key_type> <key_data>",
        "rfid write <key_type> <key_data>",
        "rfid raw_emulate <file>",
        "ir tx <protocol> <address> <command>",
        "ir universal <remote> <signal>",
    ])


def test_marauder_offensive_verbs_gated():
    b = _by_name("marauder")
    _assert_lab_only(b, ["attack -t funny", "findmy -t <idx>"])


def test_ghost_esp_offensive_verbs_gated():
    b = _by_name("ghost_esp")
    _assert_lab_only(b, [
        "blespam -random", "blespam -apple", "blespam -samsung", "blespam -google", "blespam -ms",
        "attack -hsd",
        "aerialspoof <id> <lat> <lon> <alt>",
        "ir send <path> <button>", "ir inline", "ir universals send <index>",
        "ir universals sendall <file> <button> <delay>", "ir dazzler",
        "nfc emulate uid <uid>", "nfc emulate ndef url <url>", "nfc emulate file <path>",
        "nfc hardnested known <blk> <ab> <key> target <tblk> <tab>", "nfctest",
        "ethpoison start",
        "chameleon emulator",
    ])


def test_ghost_esp_chameleon_label_is_per_verb():
    # Neither NFC nor the emulator name triggers the gate. The sibling reads isolate the effect
    # of the explicit danger label.
    b = _by_name("ghost_esp")
    assert safety.classify("chameleon emulator", b["chameleon emulator"]) == "lab-only"
    assert safety.classify("chameleon connect", b["chameleon connect"]) == ""
    assert safety.classify("ir dazzler stop", b["ir dazzler stop"]) == ""


def test_esp_at_offensive_verbs_gated():
    b = _by_name("esp_at")
    _assert_lab_only(b, [
        'AT+CWSAP="<ssid>","<pwd>",<chl>,<ecn>',
        'AT+BLEADVDATA="<hex>"',
        "AT+BLEADVSTART",
        'AT+BLEADVDATAEX="<name>","<uuid>","<mfr_hex>",<incl_pwr>',
        'AT+BLESCANRSPDATA="<hex>"',
        'AT+BLEADDR=<type>,"<addr>"',
        'AT+BLENAME="<name>"',
        "AT+BLEADVPARAM=<int_min>,<int_max>,<adv_type>,<own_addr>,<chan_map>",
    ])


def test_bw16_deauthall_gated():
    b = _by_name("bw16")
    assert "AT+DEAUTHALL" in b, "AT+DEAUTHALL not surfaced"
    assert safety.classify("AT+DEAUTHALL", b["AT+DEAUTHALL"]) == "lab-only"


def test_bruce_autotest_labeled_lab_only():
    b = _by_name("bruce")
    assert safety.classify("rfid autotest [mode] [timeout]", b["rfid autotest [mode] [timeout]"]) == "lab-only"


def test_esp32_div_offensive_verbs_gated():
    b = _by_name("esp32_div_serial")
    _assert_lab_only(b, ["evilportal start", "evilportal clone <n>", "blespam sourapple"])
    assert safety.classify("evilportal stop", b["evilportal stop"]) == ""
