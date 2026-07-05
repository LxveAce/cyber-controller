"""Each board needs its own scan command and line ending. Unknown firmware uses Marauder
defaults.
"""
from src.core import wardrive as wd


def test_unknown_firmware_uses_marauder_default():
    default = wd.ScanCommands(("scanap",), "stopscan", "\n")
    assert wd.scan_commands_for("") == default
    assert wd.scan_commands_for("   ") == default
    assert wd.scan_commands_for("no-such-firmware") == default


def test_marauder_resolves_to_its_native_caps():
    from src.core.broadcast import BroadcastVerb
    from src.protocols import get_protocol_module, line_ending_for

    caps = get_protocol_module("marauder").BROADCAST_CAPABILITIES
    sc = wd.scan_commands_for("marauder")
    pre, cmd = caps[BroadcastVerb.FIND_APS]
    assert sc.start == tuple(pre) + (cmd,)
    assert sc.start == ("scanall",)
    assert sc.stop == caps[BroadcastVerb.STOP_ALL][1]
    assert sc.line_ending == line_ending_for("marauder")


def test_a_declaring_firmware_is_not_sent_the_marauder_default():
    from src.core.broadcast import BroadcastVerb
    from src.protocols import get_protocol_module

    checked = 0
    for fw in ("marauder", "ghost_esp", "esp32_div", "bruce", "bw16", "halehound", "flipper", "meshtastic"):
        mod = get_protocol_module(fw)
        caps = getattr(mod, "BROADCAST_CAPABILITIES", {}) if mod else {}
        find = caps.get(BroadcastVerb.FIND_APS)
        if find is None:
            continue
        pre, cmd = find
        assert wd.scan_commands_for(fw).start == tuple(pre) + (cmd,), f"{fw} mis-resolved"
        checked += 1
    assert checked >= 1
