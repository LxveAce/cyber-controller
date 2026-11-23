"""Protocol actions for discovered targets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


#: The end of the words of an action with ``needs_argument``.
PRINTS_USAGE = ("As sent here the board only prints how to use it: it needs a saved signal or key "
                "that the app does not fill in.")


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

    With needs_argument, the board prints usage because the app supplies no file or key.
    Don't offer the action if a substituted value would introduce any refuse_value
    character.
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
