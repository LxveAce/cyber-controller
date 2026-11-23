"""The arm gate of a firmware that must be armed before it attacks (LxveOS).

Two things, both pure. The text of each step of the gate, with the code a person typed checked
before it can be sent. And what the board last said of its gate: the state, how old that word is,
and what it means for a person, in words.

The board is the gate. It drops a code after 30 seconds and disarms itself after 2 minutes with
no attack, and says nothing either time, so an old word is said to be old.
"""

from __future__ import annotations

import re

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
ARMED_STALE = ("ARMED when last asked. The board disarms itself after 2 minutes without an attack "
               "and does not say so. Ask it.")
TX_DISABLED = "This build of LxveOS cannot transmit attacks. There is nothing to arm."
NOT_KNOWN = "The board said a state this app does not know. Ask it."
SEEN_RUNNING = "The app saw {} start and has not seen {} stop."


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


def view(device: Device, now: float) -> dict:
    """What *device* last said of its arm gate, as of the monotonic time *now*."""
    at = device.arm_state_at
    age = None if at is None else now - at
    tx = device.telemetry.get("tx")
    running = device.seen_running
    words = _words(device.arm_state, age, device.arm_window_s or CONFIRM_WINDOW_S)
    if running and device.arm_state:
        names = running[0] if len(running) == 1 else f"{', '.join(running[:-1])} and {running[-1]}"
        words += " " + SEEN_RUNNING.format(names, "it" if len(running) == 1 else "them")
    return {
        "supports_arm": supports_arm(device.firmware),
        "state": device.arm_state,
        "age_s": age,
        "can_transmit": tx if isinstance(tx, bool) else None,
        "seen_running": list(running),
        "words": words,
    }


def _words(state: str, age: float | None, window: int) -> str:
    # No age is a word from before this run of the app: never fresh.
    if state == "":
        return UNKNOWN
    if state == "safe":
        return SAFE
    if state == "pending":
        return WAITING.format(window) if age is not None and age < window else LAPSED
    if state == "armed":
        return ARMED if age is not None and age < IDLE_DISARM_S else ARMED_STALE
    if state == "tx_disabled":
        return TX_DISABLED
    return NOT_KNOWN
