"""Check how featured actions are chosen from a crowded catalog."""
from __future__ import annotations

from src.protocols.base import CommandInfo
from src.ui.qt.operate_featured import featured_actions


class _Proto:
    def __init__(self, commands):
        self._cmds = commands

    def cached_commands(self):
        return self._cmds


def test_empty_catalog_yields_nothing():
    assert featured_actions(_Proto([])) == []


def test_no_cached_commands_never_raises():
    class _Bad:
        def cached_commands(self):
            raise RuntimeError("no catalog")
    assert featured_actions(_Bad()) == []


def test_caps_at_max_n_and_dedupes():
    cmds = [CommandInfo(f"scan{i}", "WiFi") for i in range(10)]
    out = featured_actions(_Proto(cmds), max_n=5)
    assert len(out) == 5 and len({c.name for c in out}) == 5


def test_breadth_first_one_per_intent():
    # Give each intent a slot before showing a second command for any one intent.
    cmds = [
        CommandInfo("status", "Device"),
        CommandInfo("scanall", "WiFi"),
        CommandInfo("capture -eapol", "WiFi"),
        CommandInfo("attack -t deauth", "Offensive", danger="lab-only"),
        CommandInfo("channel", "WiFi"),
        CommandInfo("scansta", "WiFi"),
    ]
    names = [c.name for c in featured_actions(_Proto(cmds), max_n=5)]
    assert set(names) == {"status", "scanall", "capture -eapol", "attack -t deauth", "channel"}


def test_dangerous_verbs_are_included_owner_optin():
    # The UI labels and gates dangerous commands after selection.
    cmds = [CommandInfo("scanall", "WiFi"), CommandInfo("info", "Device"),
            CommandInfo("attack -t deauth", "Offensive", danger="lab-only")]
    names = [c.name for c in featured_actions(_Proto(cmds), max_n=3)]
    assert "attack -t deauth" in names


def test_featured_flag_takes_precedence():
    cmds = [CommandInfo("scanall", "WiFi"), CommandInfo("my primary", "X", featured=True),
            CommandInfo("status", "Device")]
    assert [c.name for c in featured_actions(_Proto(cmds))] == ["my primary"]


def test_only_intent_verbs_no_noise():
    cmds = [CommandInfo("frobnicate", "Misc"), CommandInfo("wibble", "Misc")]
    assert featured_actions(_Proto(cmds)) == []


def test_real_marauder_catalog_surfaces_scan_and_attack():
    from src.protocols import get_protocol
    out = featured_actions(get_protocol("marauder"))
    assert 0 < len(out) <= 5
    joined = " ".join(c.name for c in out).lower()
    assert "scan" in joined and "attack" in joined
