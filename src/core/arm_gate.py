"""The arm gate of a firmware that must be armed before it attacks (LxveOS).

The text of each step of the gate, with the code a person typed checked before it can be sent.
What the board last said of its gate: the state, how old that word is, and what it means for a
person, in words. Both are pure. And the time of an attack the app sent to an armed board, kept
on the device.

The board is the gate. It drops a code after 30 seconds and disarms itself after 2 minutes with
no attack, and says nothing either time: it goes on saying pending and armed until a command finds
them over. So what lapses goes by when the state began, not by when the board last said it, and
an attack the app sent while the board was armed starts its 2 minutes again.
"""

from __future__ import annotations

import re

from src.core import safety
from src.models.device import Device
from src.protocols import get_protocol

STEPS = ("request", "confirm", "status", "disarm")

_COMMANDS = {"request": "arm", "status": "arm status", "disarm": "disarm"}

# The firmware reads the code with strtoul(..., 10) into 32 bits and never makes it 0.
_CODE = re.compile(r"[0-9]{1,10}")
_CODE_MAX = 4294967295
CODE_REFUSED = "The code is the number the board printed after arm: 1 to 10 digits."
NO_SUCH_STEP = "There is no such step."

# lxveos_arm.c: CONFIRM_WINDOW_US and ARM_TIMEOUT_US.
CONFIRM_WINDOW_S = 30
IDLE_DISARM_S = 120

UNKNOWN = "The board has not said whether it is armed. Ask it."
# The board checks the gate when an attack starts, and a disarm stops nothing that runs.
SAFE = ("SAFE. The board refuses a new attack until it is armed. Disarming does not end an attack "
        "that is already running: stop it by its own command.")
WAITING = ("Waiting for the code. Type the number the board printed after arm "
           "within {} seconds.")
LAPSED = "The code has lapsed. The board is SAFE again. Ask for a new code."
ARMED = ("ARMED. The board takes attacks until it is disarmed, "
         "or until it has sent none for 2 minutes.")
ARMED_STALE = ("ARMED when last asked. The board disarms itself after 2 minutes without an attack, "
               "and its status line keeps saying armed until then. Ask it, or arm again.")
TX_DISABLED = "This build of LxveOS cannot transmit attacks. There is nothing to arm."
NOT_KNOWN = "The board said a state this app does not know. Ask it."
SEEN_RUNNING = "The app saw {} start and has not seen {} stop."
# Said beside the consent of an attack to a board that did not say it is armed. It is sent all
# the same: the board refuses it itself, and what the app last heard can be old.
NOT_ARMED = "The board last said {}. It refuses attacks until it is armed."
NOT_SAID = "The board has not said whether it is armed. It refuses attacks until it is armed."


def not_armed(state: str) -> str:
    """What the consent of an attack adds for a board whose last word on its gate is *state*,
    not armed."""
    return NOT_ARMED.format(state) if state else NOT_SAID


def command_for(step: str, code: str | None = None) -> str:
    """The line a board takes for one of ``STEPS``. Only ``confirm`` takes a code, and only one
    the board can read. Raises ``ValueError`` with words for a person otherwise."""
    if step == "confirm":
        if not (isinstance(code, str) and _CODE.fullmatch(code) and 0 < int(code) <= _CODE_MAX):
            raise ValueError(CODE_REFUSED)
        return f"arm {code}"
    command = _COMMANDS.get(step)
    if command is None:
        raise ValueError(NO_SUCH_STEP)
    if code is not None:
        raise ValueError(CODE_REFUSED)
    return command


def supports_arm(firmware: str) -> bool:
    """Whether a firmware gates its attacks behind an arm the board keeps."""
    return get_protocol(firmware).supports_arm


def _armed_from(device: Device) -> float | None:
    """When the board's 2 minutes without an attack last began: when it was armed, or the last
    attack the app sent it since. None when the app did not see it armed."""
    since, attack = device.arm_state_since, device.attack_sent_at
    # An attack is kept only once the app saw the board armed, so then since is a time too.
    return since if attack is None else max(since, attack)


def note_sent(device: Device, command: str, now: float) -> None:
    """Keep *now* as the time of an attack sent to *device* if it finds the board armed within
    its 2 minutes. An attack starts them again, and one that finds them over disarms the board
    (lxveos_arm.c, lxveos_arm_can_emit)."""
    began = _armed_from(device)
    if (device.arm_state == "armed" and began is not None and now - began < IDLE_DISARM_S
            and safety.command_danger(command, device.firmware)):
        device.attack_sent_at = now


def _age(at: float | None, now: float) -> float | None:
    return None if at is None else now - at


def view(device: Device, now: float) -> dict:
    """What *device* last said of its arm gate, as of the monotonic time *now*. ``age_s`` is
    the time since the board last said it, ``since_s`` the time since the state began."""
    since = _age(device.arm_state_since, now)
    tx = device.telemetry.get("tx")
    running = device.seen_running
    words = _words(device.arm_state, since, _age(_armed_from(device), now),
                   device.arm_window_s or CONFIRM_WINDOW_S)
    if running and device.arm_state:
        names = running[0] if len(running) == 1 else f"{', '.join(running[:-1])} and {running[-1]}"
        words += " " + SEEN_RUNNING.format(names, "it" if len(running) == 1 else "them")
    return {
        "supports_arm": supports_arm(device.firmware),
        "state": device.arm_state,
        "age_s": _age(device.arm_state_at, now),
        "since_s": since,
        "can_transmit": tx if isinstance(tx, bool) else None,
        "seen_running": list(running),
        "words": words,
    }


def _words(state: str, since: float | None, idle: float | None, window: int) -> str:
    # No time is a state the app did not see begin: never fresh.
    if state == "":
        return UNKNOWN
    if state == "safe":
        return SAFE
    if state == "pending":
        return WAITING.format(window) if since is not None and since < window else LAPSED
    if state == "armed":
        return ARMED if idle is not None and idle < IDLE_DISARM_S else ARMED_STALE
    if state == "tx_disabled":
        return TX_DISABLED
    return NOT_KNOWN
