"""Target actions must correspond to commands the firmware actually accepts."""

from __future__ import annotations


def test_phantom_target_actions_removed():
    from src.models.target import TargetType
    from src.protocols import flipper, halehound, meshtastic
    assert not halehound.TARGET_ACTIONS.get(TargetType.AP)
    assert not meshtastic.TARGET_ACTIONS.get(TargetType.AP)
    assert not flipper.TARGET_ACTIONS.get(TargetType.BLE)


def test_flipper_ble_spam_broadcast_removed():
    from src.core.broadcast import BroadcastVerb
    from src.protocols import flipper
    assert BroadcastVerb.BLE_SPAM not in flipper.BROADCAST_CAPABILITIES


def test_flipper_ble_scan_broadcast_removed():
    # Stock Flipper reports adapter information here. It does not scan for nearby devices.
    from src.core.broadcast import BroadcastVerb
    from src.protocols import flipper
    assert BroadcastVerb.BLE_SCAN not in flipper.BROADCAST_CAPABILITIES
    assert BroadcastVerb.SUBGHZ_SCAN in flipper.BROADCAST_CAPABILITIES


def test_surviving_flipper_actions_intact():
    """Flipper NFC emulation needs the interactive prompt (nfc_cli.c:107). A target action can send
    only a single line.
    """
    from src.models.target import TargetType
    from src.protocols import flipper
    assert flipper.TARGET_ACTIONS.get(TargetType.SUBGHZ)
    assert flipper.TARGET_ACTIONS.get(TargetType.RFID)
    assert not flipper.TARGET_ACTIONS.get(TargetType.NFC)
