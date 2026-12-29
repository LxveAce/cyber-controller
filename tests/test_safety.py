"""The gate reads plain settings dictionaries, so these tests need no hardware or Qt."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

safety = pytest.importorskip("src.core.safety")

from src.core.safety import (  # noqa: E402  (after importorskip)
    ILLEGAL_TX,
    LAB_ONLY,
    SAFE,
    classify,
    lab_only_warning_text,
    legal_disclaimer_text,
    needs_first_run_disclaimer,
    should_confirm,
    worst_of,
)
from src.protocols.base import CommandInfo  # noqa: E402
from tests import test_web_send_gate as send_gate  # noqa: E402

_creds, rig, settings = send_gate._creds, send_gate.rig, send_gate.settings


def test_level_constants() -> None:
    assert SAFE == ""
    assert LAB_ONLY == "lab-only"
    assert ILLEGAL_TX == "illegal-tx"


# Some keywords also require illegal-tx. Lab-only is the minimum here.
_LAB_ONLY_KEYWORDS = [
    "deauth",
    "jam",
    "beacon",
    "spam",
    "brute",
    "sourapple",
    "sour_apple",
    "attack",
]


@pytest.mark.parametrize("kw", _LAB_ONLY_KEYWORDS)
def test_keyword_classifies_at_least_lab_only(kw: str) -> None:
    level = classify(kw)
    assert level in (LAB_ONLY, ILLEGAL_TX)
    assert level != SAFE


@pytest.mark.parametrize("name", [
    "sniffbt -t ibeacon", "sniffbeacon", "capture -beacon", "monitor beacon", "beaconwatch",
])
def test_passive_beacon_names_do_not_imply_transmission(name):
    assert classify(name) == SAFE
    assert safety.command_danger(name.upper(), "marauder") == SAFE
    assert classify(name, CommandInfo(name, "Monitor", danger=LAB_ONLY)) == LAB_ONLY


def test_beacon_controls_keep_their_warning_in_every_catalog():
    from src.protocols import PROTOCOLS, get_protocol

    for firmware in PROTOCOLS:
        for info in get_protocol(firmware).cached_commands():
            if info.category != "Offensive" or "beacon" not in info.name.lower():
                continue
            assert classify(info.name, info) == LAB_ONLY, (firmware, info.name)
            assert classify(info.name.upper()) == LAB_ONLY, (firmware, info.name)
            assert safety.command_danger("help; " + info.name, firmware) == LAB_ONLY


@pytest.mark.parametrize("command", [
    "join -s", "pingscan", "arpscan -f", "portscan -s ssh", "portscan -a -t 0",
])
def test_marauder_network_warnings_reach_the_consent_gate(command):
    for text in (command, command.upper().replace(" ", "  ")):
        level = safety.command_danger(text, "marauder")
        assert level == LAB_ONLY
        assert safety.command_danger(text, "lxvenode", "marauder") == level
        assert safety.confirmation_required(level, None)
        assert "network traffic" in lab_only_warning_text(text, level).lower()
        assert not safety.tx_hard_block(level, False, "")


def test_nfc_clone_command_is_lab_only() -> None:
    # Copying an NFC credential on LxveOS requires confirmation.
    assert classify("nfc read begin 21 22 clone 04AABBCC11") == LAB_ONLY


@pytest.mark.parametrize(
    "kw, expected",
    [
        ("deauth", LAB_ONLY),
        ("beacon", LAB_ONLY),
        ("spam", LAB_ONLY),
        ("brute", LAB_ONLY),
        ("sourapple", LAB_ONLY),
        ("sour_apple", LAB_ONLY),
        ("attack", LAB_ONLY),
    ],
)
def test_lab_only_keywords_exact_level(kw: str, expected: str) -> None:
    assert classify(kw) == expected


@pytest.mark.parametrize(
    "kw",
    [
        "broadband", "jammer", "jam_reader", "tag_disrupt", "protokill",
        # Jamming requires illegal-tx under the disclaimer (47 U.S.C. 333 / FCC).
        "jam", "jamming", "signal_jam", "rf_jam", "ble_jam",
    ],
)
def test_illegal_tx_keywords(kw: str) -> None:
    assert classify(kw) == ILLEGAL_TX


def test_illegal_keyword_is_not_downgraded_when_also_lab_keyword() -> None:
    # 'jammer' contains 'jam' (lab-only) but must resolve to the worse level.
    assert classify("jammer") == ILLEGAL_TX
    # 'protokill' is in both tables; illegal-tx must win.
    assert classify("protokill") == ILLEGAL_TX


@pytest.mark.parametrize(
    "cmd, expected",
    [
        ("attack -t deauth", LAB_ONLY),
        ("attack -t beacon -r", LAB_ONLY),
        ("wifi_deauth", LAB_ONLY),
        ("blespam -t apple", LAB_ONLY),
        ("subghz_brute", LAB_ONLY),
        ("subghz_replay", LAB_ONLY),
        ("broadband_jam", ILLEGAL_TX),
        ("tag_disrupt", ILLEGAL_TX),
    ],
)
def test_classify_realistic_commands(cmd: str, expected: str) -> None:
    assert classify(cmd) == expected


def test_classification_is_case_insensitive() -> None:
    assert classify("DEAUTH") == LAB_ONLY
    assert classify("Attack -T Deauth") == LAB_ONLY
    assert classify("BROADBAND") == ILLEGAL_TX


@pytest.mark.parametrize(
    "cmd",
    [
        "",
        "   ",
        "scanap",
        "list -a",
        "status",
        "info",
        "version",
        "help",
        "channel 6",
        "reboot",
        "nfc_scan",
        "wifi_scan",
        "guardian",
    ],
)
def test_benign_commands_classify_safe(cmd: str) -> None:
    assert classify(cmd) == SAFE


def test_classify_prefers_commandinfo_danger() -> None:
    info = CommandInfo("scanap", "Scanning", "scan", danger=LAB_ONLY)
    assert classify("scanap", info) == LAB_ONLY


def test_classify_commandinfo_illegal_overrides_safe_string() -> None:
    info = CommandInfo("mystery_cmd", "X", "y", danger=ILLEGAL_TX)
    assert classify("mystery_cmd", info) == ILLEGAL_TX


def test_classify_empty_commandinfo_danger_falls_back_to_keywords() -> None:
    info = CommandInfo("attack -t deauth", "Attack", "deauth", danger="")
    assert classify("attack -t deauth", info) == LAB_ONLY


def test_classify_commandinfo_danger_is_stripped() -> None:
    info = CommandInfo("x", danger="  lab-only  ")
    assert classify("benign", info) == LAB_ONLY


def test_classify_none_info_uses_keywords() -> None:
    assert classify("attack", None) == LAB_ONLY


def test_worst_of_picks_highest_severity() -> None:
    assert worst_of(SAFE, LAB_ONLY) == LAB_ONLY
    assert worst_of(LAB_ONLY, ILLEGAL_TX) == ILLEGAL_TX
    assert worst_of(SAFE, SAFE) == SAFE
    assert worst_of() == SAFE


def test_worst_of_treats_unknown_as_most_severe() -> None:
    # Treat unknown levels as the most severe so a batch can't bypass confirmation.
    assert worst_of("bogus") == "bogus"
    assert worst_of("bogus", LAB_ONLY) == "bogus"
    assert worst_of(SAFE, "future-tx-tier") == "future-tx-tier"
    assert should_confirm(worst_of(SAFE, "future-tx-tier"), None) is True


def _settings(confirm: bool, suppress: bool, ack: bool = True) -> dict:
    return {
        "safety": {
            "confirm_dangerous": confirm,
            "suppress_all_warnings": suppress,
        },
        "_disclaimer_ack": ack,
    }


@pytest.mark.parametrize("member", ["confirm", "suppress", "acknowledged"])
@pytest.mark.parametrize("value", [None, 0, 1, "", "true", "false", [], {}])
def test_only_boolean_choices_can_silence_a_warning(member, value, rig, settings):
    conn = rig.open()
    rig.start()
    choices = dict(confirm=True, suppress=member == "acknowledged", acknowledged=True)
    choices[member] = value
    settings(**choices)
    view = _settings(choices["confirm"], choices["suppress"], choices["acknowledged"])
    response = rig.post("/api/command", {"port": "COM7", "command": "test replay"})
    assert safety.confirmation_required(LAB_ONLY, view)
    assert response.status_code == 403 and response.get_json()["needs_confirm"]
    assert conn.wire == []


def test_should_confirm_safe_command_never_confirms() -> None:
    for confirm in (True, False):
        for suppress in (True, False):
            assert should_confirm(SAFE, _settings(confirm, suppress)) is False


@pytest.mark.parametrize("danger", [LAB_ONLY, ILLEGAL_TX])
@pytest.mark.parametrize(
    "confirm, suppress, expected",
    [
        (True, False, True),
        (True, True, False),
        (False, False, False),
        (False, True, False),
    ],
)
def test_should_confirm_truth_table(
    danger: str, confirm: bool, suppress: bool, expected: bool
) -> None:
    assert should_confirm(danger, _settings(confirm, suppress)) is expected


def test_should_confirm_missing_section_fails_toward_warning() -> None:
    # Missing settings must still gate dangerous commands.
    assert should_confirm(LAB_ONLY, {}) is True
    assert should_confirm(ILLEGAL_TX, {"safety": {}}) is True
    assert should_confirm(SAFE, {}) is False


def test_should_confirm_tolerates_none_and_garbage() -> None:
    assert should_confirm(LAB_ONLY, None) is True
    assert should_confirm(LAB_ONLY, {"safety": "not-a-dict"}) is True
    assert should_confirm(SAFE, None) is False


def test_needs_first_run_disclaimer_true_when_unacked() -> None:
    assert needs_first_run_disclaimer({"_disclaimer_ack": False}) is True
    assert needs_first_run_disclaimer({}) is True
    assert needs_first_run_disclaimer(None) is True


def test_needs_first_run_disclaimer_false_when_acked() -> None:
    assert needs_first_run_disclaimer({"_disclaimer_ack": True}) is False


def test_disclaimer_is_independent_of_suppress_all_warnings() -> None:
    # Suppressing per-command warnings never waives the first-run disclaimer.
    suppressed_unacked = {
        "safety": {"confirm_dangerous": False, "suppress_all_warnings": True},
        "_disclaimer_ack": False,
    }
    assert needs_first_run_disclaimer(suppressed_unacked) is True
    suppressed_acked = dict(suppressed_unacked)
    suppressed_acked["_disclaimer_ack"] = True
    assert needs_first_run_disclaimer(suppressed_acked) is False


def test_disclaimer_and_confirm_are_orthogonal() -> None:
    s = {
        "safety": {"confirm_dangerous": True, "suppress_all_warnings": True},
        "_disclaimer_ack": False,
    }
    assert should_confirm(LAB_ONLY, s) is False
    assert needs_first_run_disclaimer(s) is True


def test_legal_disclaimer_text_mentions_key_terms() -> None:
    text = legal_disclaimer_text()
    assert isinstance(text, str)
    assert text.strip()
    lower = text.lower()
    assert "47 u.s.c. 333" in lower
    assert "fcc" in lower
    assert "authorized" in lower
    assert "lab" in lower
    assert "responsible" in lower


@pytest.mark.parametrize("danger", [LAB_ONLY, ILLEGAL_TX])
def test_lab_only_warning_text_non_empty_and_names_command(danger: str) -> None:
    cmd = "attack -t deauth"
    text = lab_only_warning_text(cmd, danger)
    assert isinstance(text, str)
    assert text.strip()
    assert cmd in text


def test_lab_only_warning_text_lab_mentions_authorization() -> None:
    text = lab_only_warning_text("attack -t deauth", LAB_ONLY).lower()
    assert "lab" in text
    assert "authoriz" in text  # authorized / authorization


def test_lab_only_warning_text_illegal_mentions_illegality() -> None:
    text = lab_only_warning_text("broadband_jam", ILLEGAL_TX).lower()
    assert "illegal" in text
    assert "47 u.s.c. 333" in text or "fcc" in text


def test_lab_only_warning_text_handles_empty_command() -> None:
    text = lab_only_warning_text("", LAB_ONLY)
    assert text.strip()


def _ci(name, category="", description="", danger=""):
    return CommandInfo(name=name, category=category, description=description, danger=danger)


def test_metadata_flags_offensive_named_without_keyword():
    assert classify("probe", _ci("probe", "Attack", "Probe request flood")) == LAB_ONLY
    assert classify("startportal", _ci("startportal", "Portal", "Start evil portal")) == LAB_ONLY
    assert classify("iot_recon", _ci("iot_recon", "IoT", "automated LAN scan + credential brute force")) == LAB_ONLY
    assert classify("sniffpwn", _ci("sniffpwn", "Sniffing", "Sniff-then-deauth for handshakes")) == LAB_ONLY


def test_metadata_does_not_over_flag_cease_commands():
    # Stop commands share vocabulary with the operation they end.
    assert classify("stopscan", _ci("stopscan", "Attack", "Stop current attack")) == SAFE
    assert classify("stopportal", _ci("stopportal", "Portal", "Stop evil portal")) == SAFE
    assert classify("stop", _ci("stop", "Attack", "Stop current attack")) == SAFE
    assert classify("clearlist", _ci("clearlist", "Attack", "Clear the attack list")) == SAFE


def test_metadata_does_not_over_flag_passive_listen():
    # A passive listener can mention beacons or AirTags in its description.
    assert classify("sniffbt -t airtag", _ci("sniffbt -t airtag", "BLE",
                    "Sniff for AirTag / tracker beacons")) == SAFE
    assert classify("scanap", _ci("scanap", "Scanning", "Scan for access points")) == SAFE


def test_explicit_annotation_still_authoritative():
    assert classify("whatever", _ci("whatever", "Attack", "evil portal brute deauth", danger="lab-only")) == LAB_ONLY
    assert classify("x", _ci("x", "Scanning", "harmless", danger="illegal-tx")) == ILLEGAL_TX


def test_metadata_illegal_from_description_upgrades():
    assert classify("wide", _ci("wide", "Jamming", "broadband RF jam sweep")) == ILLEGAL_TX


def test_raw_command_without_info_unchanged():
    assert classify("probe") == SAFE
    assert classify("scanall") == SAFE
    assert classify("attack -t deauth") == LAB_ONLY


def test_hardening_never_downgrades_any_real_command():
    """Metadata must never lower a shipped command's danger level outside the passive allowlist."""
    from src.core.safety import _SEVERITY, _is_passive_rx, _keyword_level
    from src.protocols import PROTOCOLS, get_protocol

    def _old(ci):
        d = (getattr(ci, "danger", "") or "").strip()
        return d if d else _keyword_level(ci.name)

    changed = 0
    for pname in PROTOCOLS:
        if pname in ("generic", "raw"):
            continue
        for ci in get_protocol(pname).get_commands():
            # Only exact names whose handlers send nothing qualify for the passive exception.
            if _is_passive_rx(ci.name):
                assert classify(ci.name, ci) == safety.SAFE, f"{pname}/{ci.name}: must be SAFE"
                continue
            old, new = _old(ci), classify(ci.name, ci)
            assert _SEVERITY.get(new, 0) >= _SEVERITY.get(old, 0), f"{pname}/{ci.name}: {old} -> {new} DOWNGRADE"
            changed += old != new
    # Shipped offensive commands declare danger explicitly, so the category fallback needs a
    # synthetic case.
    assert changed >= 1, "description-keyword escalation must still fire on a real command"


def test_metadata_escalation_mechanism_is_live():
    """Check both metadata fallbacks for commands that omit danger and have neutral names."""
    from src.core.safety import LAB_ONLY, _metadata_level
    from src.protocols.base import CommandInfo

    cat = CommandInfo("frobnicate", "Attack", "does an unspecified thing")
    assert _metadata_level(cat) == LAB_ONLY, "category escalation (_OFFENSIVE_CATEGORIES) went dead"
    desc = CommandInfo("frobnicate", "Misc", "runs a deauth flood against the AP")
    assert _metadata_level(desc) == LAB_ONLY, "description-keyword escalation went dead"
    assert _metadata_level(CommandInfo("ping", "System", "check liveness")) == safety.SAFE


def test_passive_rx_allowlist_ungates_only_proven_passive():
    """Only verified passive commands may bypass the gate."""
    from src.protocols import get_protocol

    def _ci(fw, name):
        return next((c for c in get_protocol(fw).get_commands() if c.name == name), None)

    for fw, name in [
        ("ghost_esp", "capture -deauth"), ("ghost_esp", "capture -beacon"),
        ("ghost_esp", "stopspam"), ("ghost_esp", "stopdeauth"),
        ("ghost_esp", "stopsaeflood"), ("esp32_div_serial", "stopattack"),
        ("ghost_esp", "karma stop"), ("ghost_esp", "blespam -s"),
        ("marauder", "sniffbeacon"), ("marauder", "sniffdeauth"),
        ("lxveos", "bleflood"), ("lxveos", "defend"),
    ]:
        ci = _ci(fw, name)
        assert ci is not None, f"{fw}/{name} not shipped — allowlist entry is stale"
        assert classify(name, ci) == safety.SAFE, f"{fw}/{name} must be SAFE (proven passive)"

    # sniffpwn only listens. blescan -ds sends SCAN_REQ and needs confirmation.
    for fw, name in [
        ("marauder", "attack -t deauth"), ("marauder", "blespam -t all"),
        ("marauder", "spoofat -t <idx>"), ("ghost_esp", "attack -d"),
        ("ghost_esp", "saeflood <password>"), ("ghost_esp", "blescan -ds"),
        ("ghost_esp", "badusb run <file>"), ("esp32_div_serial", "nrf jam"),
        ("ghost_esp", "karma start"), ("ghost_esp", "blespam -random"),
        ("ghost_esp", "dhcpstarve start"), ("ghost_esp", "tplinktest <on|off|loop>"),
        ("bruce", "subghz txp"), ("bruce", "ir tx_raw <freq> <samples>"),
        ("bruce", "RfSend <json>"),
    ]:
        ci = _ci(fw, name)
        got = classify(name, ci) if ci else classify(name)
        assert got != safety.SAFE, f"{fw}/{name} must STAY gated, got SAFE!"


def test_passive_rx_allowlist_is_narrow_and_exact():
    """A shared prefix says nothing about whether the command transmits."""
    from src.core.safety import _is_passive_rx
    assert _is_passive_rx("stopspam") and _is_passive_rx("Capture -Deauth".lower())
    # sniffpwn relies on its description alone.
    assert not _is_passive_rx("sniffpwn")
    assert not _is_passive_rx("sniffbeaconflood") and not _is_passive_rx("stopspam-and-attack")


GHOST_STOPS = ("karma stop", "blespam -s", "dhcpstarve stop")


@pytest.mark.parametrize("board,readings", [
    (dict(firmware="ghost-esp"), (SAFE, SAFE, SAFE, LAB_ONLY)),
    (dict(firmware="lxvenode", relays="ghost-esp"), (SAFE, SAFE, SAFE, LAB_ONLY)),
    (dict(name="Ghost ESP"), (LAB_ONLY, LAB_ONLY, SAFE, LAB_ONLY)),
    (dict(firmware="marauder"), (LAB_ONLY, LAB_ONLY, SAFE)),
    ({}, (LAB_ONLY, LAB_ONLY, SAFE)),
    (None, (LAB_ONLY, LAB_ONLY, SAFE)),
    (dict(firmware="lxvenode"), (LAB_ONLY, LAB_ONLY, SAFE, LAB_ONLY)),
])
def test_ghost_esp_stops_go_unasked_only_where_ghost_esp_is_known(board, readings):
    device = None if board is None else SimpleNamespace(
        **{"firmware": "", "name": "", "relays": ""} | board)
    for line, danger in zip((*GHOST_STOPS, "tplinktest off"), readings):
        assert safety.device_danger(line, device) == danger, line


@pytest.mark.parametrize("line", [
    "KARMA  STOP", "Blespam  -S", "karma stop x", "blespam -s -apple", "help; karma stop",
])
def test_a_ghost_esp_stop_written_another_way_still_asks(line):
    device = SimpleNamespace(firmware="ghost-esp", name="", relays="")
    assert safety.device_danger(line, device) == LAB_ONLY


@pytest.mark.parametrize("line", GHOST_STOPS)
def test_a_ghost_esp_stop_may_follow_stop_all(line):
    assert safety.ends_something(line)


def test_real_cease_command_in_offensive_category_stays_safe():
    assert classify("stopscan", _ci("stopscan", "Attack", "Stop current attack")) == SAFE
    # An "off" prefix alone doesn't establish that the command stops anything.
    assert classify("offense_probe", _ci("offense_probe", "Attack", "probe request flood")) == LAB_ONLY


def test_tx_hard_block_only_when_arming_firmware_not_armed():
    assert safety.tx_hard_block("lab-only", supports_arm=True, arm_state="safe") is True
    assert safety.tx_hard_block("illegal-tx", supports_arm=True, arm_state="") is True
    assert safety.tx_hard_block("lab-only", supports_arm=True, arm_state="armed") is False


def test_tx_hard_block_never_blocks_firmware_without_arm():
    # Marauder, DIV, GhostESP and Bruce lack arming. They still require confirmation.
    assert safety.tx_hard_block("lab-only", supports_arm=False, arm_state="") is False
    assert safety.tx_hard_block("illegal-tx", supports_arm=False, arm_state="safe") is False


def test_tx_hard_block_ignores_safe_commands():
    assert safety.tx_hard_block("", supports_arm=True, arm_state="safe") is False
    assert safety.tx_hard_block("", supports_arm=False, arm_state="") is False
