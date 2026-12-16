"""Only complete catalog commands can run with one tap."""
from __future__ import annotations

from src.core.quick_commands import (
    CANONICAL_GROUPS,
    QuickCommand,
    canonical_group,
    canonical_grouped_quick_commands,
    grouped_quick_commands,
    quick_commands_for,
)
from src.protocols import get_protocol


def _real_names(firmware):
    return {getattr(c, "name", "") for c in get_protocol(firmware).get_commands()}


def test_marauder_catalog_is_real_one_tap_and_classified():
    qs = quick_commands_for("marauder")
    assert qs, "marauder should surface one-tap commands"
    real = _real_names("marauder")
    for q in qs:
        assert q.command in real, f"phantom command: {q.command}"
        assert "<" not in q.command and q.command
    by_cmd = {q.command: q for q in qs}
    assert by_cmd["scanall"].danger == ""
    assert by_cmd["attack -t deauth"].danger == "lab-only"
    assert by_cmd["attack -t beacon -l"].danger == "lab-only"


def test_no_arg_commands_leak_across_firmwares():
    for fw in ("marauder", "bruce", "flipper", "esp32div", "ghostesp", "halehound", "meshtastic"):
        for q in quick_commands_for(fw):
            assert "<" not in q.command
            assert q.command in _real_names(fw), f"{fw}: phantom {q.command}"


def test_unknown_firmware_is_empty_not_error():
    assert quick_commands_for("no-such-fw") == []
    assert grouped_quick_commands("no-such-fw") == []
    assert quick_commands_for("") == []


def test_ghostesp_resolves_despite_naming_mismatch():
    # Detection and the registry spell the Ghost ESP identifier differently.
    qs = quick_commands_for("ghostesp")
    assert qs, "ghostesp must resolve to GhostESP's real command set"
    assert all(q.command in _real_names("ghostesp") for q in qs)


def test_offensive_commands_flagged_even_when_name_lacks_keyword():
    # A harmless-looking name can hide a warning in the description or category.
    cases = {"marauder": "evilportal -c start", "esp32-div-serial": "probe",
             "ghostesp": "startportal"}
    for fw, cmd in cases.items():
        by = {q.command: q.danger for q in quick_commands_for(fw)}
        assert by.get(cmd), f"{fw}/{cmd} must be flagged (label-never-block), got {by.get(cmd)!r}"


def test_passive_commands_not_over_flagged():
    by = {q.command: q.danger for q in quick_commands_for("marauder")}
    assert by.get("scanall") == "" and by.get("list -a") == "" and by.get("stopscan") == ""


def test_grouping_preserves_categories_and_membership():
    groups = grouped_quick_commands("marauder")
    assert groups, "expected grouped commands"
    seen = set()
    for category, cmds in groups:
        assert category and cmds
        assert category not in seen, "categories must not repeat"
        seen.add(category)
        for c in cmds:
            assert isinstance(c, QuickCommand) and c.category == category
    flat = [c.command for _cat, cmds in groups for c in cmds]
    assert sorted(flat) == sorted(q.command for q in quick_commands_for("marauder"))


def test_canonical_group_forces_dangerous_into_attack():
    # The safety verdict takes precedence over the display category.
    assert canonical_group("startportal", "General", danger="lab-only") == "Attack"
    assert canonical_group("literally_anything", "", danger="illegal-tx") == "Attack"


def test_canonical_group_keyword_mapping():
    assert canonical_group("attack -t deauth", "Attack") == "Attack"
    assert canonical_group("sniffbeacon", "WiFi") == "Scanning"
    assert canonical_group("sniffbt -t ibeacon", "BLE") == "Scanning"
    assert canonical_group("scanall", "WiFi") == "Scanning"
    assert canonical_group("list -a", "WiFi") == "Scanning"
    assert canonical_group("sniffraw", "WiFi") == "Scanning"
    assert canonical_group("connect", "WiFi") == "Network"
    assert canonical_group("dhcpstart", "Network") == "Network"
    assert canonical_group("reboot", "System") == "Other"


def test_canonical_groups_cover_all_commands_in_canonical_order():
    groups = canonical_grouped_quick_commands("marauder")
    assert groups, "expected canonical groups for marauder"
    names = [g for g, _ in groups]
    assert names == [g for g in CANONICAL_GROUPS if g in names]
    for _g, cmds in groups:
        assert cmds
    flat = [c.command for _g, cmds in groups for c in cmds]
    assert sorted(flat) == sorted(q.command for q in quick_commands_for("marauder"))


def test_canonical_attack_bucket_holds_every_dangerous_command():
    groups = dict(canonical_grouped_quick_commands("marauder"))
    attack = {c.command for c in groups.get("Attack", [])}
    for q in quick_commands_for("marauder"):
        if q.danger:
            assert q.command in attack, f"dangerous {q.command!r} not grouped under Attack"
