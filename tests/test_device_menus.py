"""Device menus share the safety classifier across skins."""
from __future__ import annotations

from src.core.device_menus import SKINS, menu_tree, resolve_skin


def _leaves(nodes):
    for n in nodes:
        if "children" in n:
            yield from _leaves(n["children"])
        else:
            yield n


def test_resolve_skin_tolerates_separator_drift():
    assert resolve_skin("marauder") == "marauder"
    assert resolve_skin("ghost-esp") == "ghostesp"   # device_detect emits a different separator
    assert resolve_skin("esp32-div") == "esp32div"
    assert resolve_skin("GHOSTESP") == "ghostesp"
    assert resolve_skin("flipper") is None           # real firmware, but no reconstructed skin
    assert resolve_skin(None) is None and resolve_skin("") is None


def test_menu_tree_shape_and_realness():
    for fw in SKINS:
        tree = menu_tree(fw)
        assert tree["firmware"] == fw and tree["title"] and tree["root"]
        for leaf in _leaves(tree["root"]):
            assert "label" in leaf and "command" in leaf and "needs_arg" in leaf and "danger" in leaf
            assert leaf["danger"] in ("", "lab-only", "illegal-tx")


def test_marauder_board_controls_match_the_quick_commands():
    from src.core.quick_commands import quick_commands_for

    expected = {"brightness", "brightness -c", "led -p rainbow", "ls /", "backupstatus",
                "gps -g fix", "gps -g sat", "gps -g accuracy", "gps -g date"}
    quick = {item.command for item in quick_commands_for("marauder")}
    leaves = {leaf["command"] for leaf in _leaves(menu_tree("marauder")["root"])
              if not leaf["needs_arg"]}
    assert expected <= quick & leaves
    assert not quick.intersection({"save", "load", "protocolinfo"})


def test_menu_tree_unknown_firmware_is_none():
    assert menu_tree("no-such-fw") is None
    assert menu_tree(None) is None


def test_needs_arg_leaves_preserved():
    bruce = {leaf["command"]: leaf for leaf in _leaves(menu_tree("bruce")["root"])}
    assert bruce["subghz tx_from_file"]["needs_arg"] is True
    assert bruce["badusb run_from_file <script>"]["needs_arg"] is True
    assert bruce["info"]["needs_arg"] is False


def test_danger_tags_flag_offensive_not_passive():
    # GhostESP has command leaves. Stock ESP32-DIV is touch-only.
    ghost = {leaf["command"]: leaf["danger"] for leaf in _leaves(menu_tree("ghostesp")["root"])}
    assert ghost["attack -d"] == "lab-only"
    assert ghost["startportal"] == "lab-only"          # danger via the protocol's CommandInfo/category
    assert ghost["stopportal"] == "" and ghost["scanap"] == ""   # cease + scan stay safe


def test_menu_tree_command_parity_with_builders():
    """Menu serialization must preserve every command and its name."""
    def builder_leaves(nodes):
        for n in nodes:
            if n.is_menu:
                yield from builder_leaves(n.children)
            else:
                yield (n.command, n.needs_arg)
    for fw, (_title, factory) in SKINS.items():
        from_builder = sorted(builder_leaves(factory()))
        from_tree = sorted((leaf["command"], leaf["needs_arg"]) for leaf in _leaves(menu_tree(fw)["root"]))
        assert from_tree == from_builder, f"{fw}: menu_tree drifted from the builder"


def test_every_offensive_leaf_across_all_skins_is_flagged():
    """Every skin must label dangerous commands without blocking them."""
    offensive = {
        "attack -t deauth", "attack -t beacon -r", "attack -t rickroll", "attack -t probe", "blespam -t all",
        "attack -d", "beaconspam -r", "beaconspam -rr", "probe", "startportal",
        "deauth", "deauth all", "beacon", "rickroll", "blespam", "nrf jam",
    }
    for fw in SKINS:
        by = {leaf["command"]: leaf["danger"] for leaf in _leaves(menu_tree(fw)["root"])}
        for cmd, dng in by.items():
            if cmd in offensive:
                assert dng, f"{fw}: offensive command {cmd!r} is unflagged (label fail-open)"
