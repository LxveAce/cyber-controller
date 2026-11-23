"""Protocol actions for discovered targets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ActionCategory(Enum):

    ATTACK = "attack"
    SCAN = "scan"
    CAPTURE = "capture"
    MONITOR = "monitor"
    UTILITY = "utility"


@dataclass
class TargetAction:
    """A protocol action with a display name, description and category. The serial
    command_template accepts placeholders. requires_selection means the device needs the
    target selected first. pre_commands run before the main command. chain_events lists
    possible EventBus events for downstream automation.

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
    """

    name: str
    command_template: str
    description: str
    category: ActionCategory = ActionCategory.ATTACK
    requires_selection: bool = False
    pre_commands: list[str] = field(default_factory=list)
    chain_events: list[str] = field(default_factory=list)
    needs_argument: bool = False
