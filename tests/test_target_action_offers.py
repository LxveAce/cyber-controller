"""What each connected board offers for a found network, station or device, with every line it
would write and how dangerous the action is."""
from __future__ import annotations

from src.models.action import TargetAction


def test_an_action_needs_no_argument_unless_it_says_so():
    plain = TargetAction("Sniff PMKID", "sniffpmkid", "Capture PMKID handshakes")
    bare = TargetAction("SubGHz Replay", "subghz tx", "Replay a signal", needs_argument=True)
    assert plain.needs_argument is False
    assert bare.needs_argument is True
