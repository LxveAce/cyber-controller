def test_ble_analyzer_sends_only_lines_of_no_danger(monkeypatch):
    """The BLE Analyzer sends without confirmation. If any planned scan or stop becomes dangerous,
    the analyzer must ask first.
    """
    from src.core.broadcast import BroadcastEngine, BroadcastVerb
    from src.protocols import PROTOCOLS, get_protocol_module
    from tests.test_web_send_gate import Rig

    planned = 0
    for firmware in sorted(PROTOCOLS):
        capable = getattr(get_protocol_module(firmware), "BROADCAST_CAPABILITIES", {})
        for verb in (BroadcastVerb.BLE_SCAN, BroadcastVerb.STOP_ALL):
            if verb not in capable:
                continue
            rig = Rig(monkeypatch, [])
            rig.open("COM3", firmware)
            plan = BroadcastEngine(rig.dm, rig.bus).plan(verb)
            rig.dm.close_connection("COM3")
            assert [c.firmware for c in plan.concrete] == [firmware], (firmware, plan.skipped)
            assert plan.worst_danger == "", (firmware, verb, plan.concrete[0].lines)
            planned += 1
    assert planned
