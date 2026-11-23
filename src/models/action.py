"""Action model — represents an executable action against a discovered target."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


#: The end of the words of an action with ``needs_argument``.
PRINTS_USAGE = ("As sent here the board only prints how to use it: it needs a saved signal or key "
                "that the app does not fill in.")


class ActionCategory(Enum):
    """Categories of target actions."""

    ATTACK = "attack"
    SCAN = "scan"
    CAPTURE = "capture"
    MONITOR = "monitor"
    UTILITY = "utility"


@dataclass
class TargetAction:
    """An action that can be performed on a target by a specific protocol.

    Attributes:
        name: Human-readable action name (e.g. "Deauth", "Beacon Clone").
        command_template: Serial command with optional placeholders
            (e.g. "attack -t deauth" or "deauth {mac}").
        description: Human-readable description of what the action does.
        category: Functional category of the action.
        requires_selection: Whether the target must be "selected" first
            on the device (e.g. Marauder's ``select -a`` step).
        pre_commands: Commands to run before the main command
            (e.g. ``["select -a {index}"]``).
        chain_events: Event types this action might produce on the
            EventBus, enabling downstream automation.
        needs_argument: The command as written makes the board print its
            usage, because it needs a file or a key the app does not fill in.
        refuse_value: Characters a value filled into the lines may not
            carry. The action is not offered for a target whose value would
            bring one in.
    """

    name: str
    command_template: str
    description: str
    category: ActionCategory = ActionCategory.ATTACK
    requires_selection: bool = False
    pre_commands: list[str] = field(default_factory=list)
    chain_events: list[str] = field(default_factory=list)
    needs_argument: bool = False
    refuse_value: str = ""
