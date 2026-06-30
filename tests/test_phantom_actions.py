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


def test_surviving_flipper_actions_intact():
    """The real Flipper actions are untouched."""
    from src.models.target import TargetType
    from src.protocols import flipper
    assert flipper.TARGET_ACTIONS.get(TargetType.SUBGHZ)
    assert flipper.TARGET_ACTIONS.get(TargetType.NFC)
