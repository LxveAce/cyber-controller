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
import time
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timezone

from src.core import safety
from src.core.command_secrets import without_secrets
from src.core.esp_console import console_words
from src.core.hearing import Hears
from src.models.device import AppWork, Device
from src.protocols import PROTOCOLS, get_protocol, resolve_protocol_name

_TABLES = [cls.HEARS for cls in PROTOCOLS.values() if cls.HEARS is not None]
#: The firmwares that answer the app on the line on which they print, as it came, what devices
#: nearby send, as each one's table says and why. A word of such a board that would make the
#: app less careful is said as its last word, and the app is never sure of it.
AIR_WRITES = frozenset(name for name, cls in PROTOCOLS.items()
                       if cls.HEARS is not None and cls.HEARS.air_writes)
#: What a board runs that prints what other devices send, and the line that stops each thing a
#: board runs, by its name, of every firmware's table. They are read for a device whose firmware
#: has no table: what it was seen to run was said by a parser it relays (an LxveNode whose far
#: board's firmware nobody chose). A device whose firmware has a table is read in that table
#: alone (:func:`_table`).
PRINTS_FROM_AIR = frozenset().union(*(table.from_air for table in _TABLES))
STOP_LINE = {name: line for table in _TABLES for name, line in table.stop_lines.items()}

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
SEEN_RUNNING = "The app saw {} start and has not seen {} stop. Type {} in its terminal."
# What the board last said of its gate, when that is lower than armed. Said beside the consent
# of an attack, which is sent all the same once it is confirmed, and in the lamp's words.
LAST_SAID = {"safe": "The board last said it is not armed.",
             "pending": "The board last said it is waiting for its arm code.",
             "tx_disabled": "The board last said this build cannot transmit attacks."}
REFUSES = "It refuses this command until it is armed."
MAY_TRANSMIT = ("The app has not read that the board holds this command to its arm gate, so it "
                "may transmit.")
WHEN_CONFIRMED = "It may transmit when you confirm."
DOES_NOT_KNOW = "The app does not know whether this board is armed. " + WHEN_CONFIRMED
# A word lower than armed of a board whose firmware is in AIR_WRITES: what it last said, why the
# app cannot be sure of it, and then how to be sure (the lamp) or what the attack may do.
UNSURE = ("{} This firmware prints names and text from nearby devices as they come, so a device "
          "near it can write that line. The app cannot be sure. {}")
TO_BE_SURE = "Disarm it at the board, or unplug it, to be sure."
# The status line omits running operations (lxveos_cli.c:200-212). Another console can arm the
# board.
NOT_SAID_YET = "{} has not said whether it is armed since it was connected. Ask it."
SAID_UNKNOWN = "{} said a state this app does not know. Ask it."
NOT_READ = ("{} is an LxveNode. The app does not know what the board behind it runs, so it "
            "cannot say whether that board is armed. Name that board's firmware if it is one the "
            "app knows. If it is not, or no board is behind the node, the app cannot say, and "
            "this stays.")
# LxveNode relay lines are unauthenticated (lxnode_frame.h). Neither a query nor a stop can
# justify lowering the displayed warning.
BEHIND_SAID_NOTHING = ("The board behind {} has not said whether it is armed since it was "
                       "connected.")
BEHIND_ARMED = "The board behind {} said it is armed."
BEHIND_RUNNING = "The app saw {} start on the board behind {}. Type {} in its terminal to stop {}."
STAYS = "What that board said that calls for care stays until {} is disconnected."
NOT_TAKEN_BEHIND = ("The app does not take the word of a board behind an LxveNode that it is safe "
                    "or that something stopped, since anyone near either board can write that "
                    "line. Check the board itself.")
ENDED_ARMED = "{} said it was armed when its connection ended. The app cannot see it now."
ENDED_RUNNING = ("{} was running {} when its connection ended, and the app did not see {} stop. "
                 "It may still be sending.{}")
STOP_AWAY = "Stop {} at the board, or connect it again."
STOP_HERE = "Type {} in its terminal."
MAY_BE_ANOTHER = "The port went away in between, so the board on it now may be another one."
# How a warning kept for a board that may be another one goes, since its stop may never come.
LET_GO = ("This warning goes when the app is started again, or when you remove it in the "
          "app.")
# Why the app does not take a board's word that would make it less careful (Device.not_taken).
AIRBORNE = ("{} is running something that prints what other devices send ({}). A name sent by a "
            "device nearby can look like the board's own line, so the app does not take its word "
            "about its arm gate until that has stopped. Type {} in its terminal, then ask again.")
WAS_PRINTING = ("{} was printing when it was asked, so the app does not take that answer. Ask "
                "again when it is quiet.")
_KNOWN = ("safe", "pending", "armed", "tx_disabled")

#: The events of a board's line that can move what the lamp says, and the topic of the bus on
#: which the hub says that a board said one, with its port.
SAID_EVENTS = frozenset({"arm_state", "attack_seen", "device_info"})
SAID = "device.gate_said"


def gate_holds(command: str) -> bool:
    """Whether the firmware asks its gate before *command* starts anything (lxveos_cli.c: the
    evil portal at :1999 and :2020, the BLE keyboard at :2068), read in the words its console
    splits it into. Their stop, creds, templates, template <id> and status start nothing and
    ask nothing (:1965-1993, :2048-2063). What other commands do, and a line the app cannot
    split as the console does, is not read."""
    words = console_words(command) or []
    if words[:1] == ["evilportal"]:
        return (words[1:2] not in (["stop"], ["creds"], ["templates"])
                and not (len(words) >= 3 and words[1] == "template"))
    if words[:1] == ["badble"]:
        return len(words) >= 2 and words[1] not in ("stop", "status")
    return False


def before_attack(device: Device, command: str, now: float) -> str:
    """What the consent of *command* to *device* adds, by what the board said of its gate in
    this connection, as of *now*: nothing for a board armed within its 2 minutes."""
    if _not_taken(device) is not None:
        return DOES_NOT_KNOW
    state = device.arm_state
    if _unsure(device):
        return UNSURE.format(LAST_SAID[state], WHEN_CONFIRMED)
    if state == "tx_disabled":
        return TX_DISABLED
    if state in LAST_SAID:
        return LAST_SAID[state] + " " + (REFUSES if gate_holds(command) else MAY_TRANSMIT)
    idle = _age(_armed_from(device), now)
    if state == "armed" and idle is not None and idle < IDLE_DISARM_S:
        return ""
    return DOES_NOT_KNOW


def command_for(step: str, code: str | None = None) -> str:
    """The line a board takes for one of ``STEPS``. Only ``confirm`` takes a code, and only one
    the board can read: ``ValueError`` with words for a person otherwise. Another step's line
    has no code."""
    if step == "confirm":
        if not (isinstance(code, str) and _CODE.fullmatch(code) and 0 < int(code) <= _CODE_MAX):
            raise ValueError(CODE_REFUSED)
        return f"arm {code}"
    command = _COMMANDS.get(step)
    if command is None:
        raise ValueError(NO_SUCH_STEP)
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
    danger = safety.command_danger(command, device.firmware, device.relays)
    if danger:
        shown, _ = without_secrets(command)
        previous = device.app_work
        sent_time = time.time()
        device.app_work = AppWork(
            first_sent_at=previous.first_sent_at if previous else now,
            last_sent_at=now,
            first_sent_time=previous.first_sent_time if previous else sent_time,
            last_sent_time=sent_time,
            last_command=shown,
            stop_sent_time=None,
        )
    began = _armed_from(device)
    if (device.arm_state == "armed" and began is not None and now - began < IDLE_DISARM_S
            and danger):
        device.attack_sent_at = now


def note_stop_written(device: Device, when: float | None = None) -> bool:
    if device.app_work is None:
        return False
    device.app_work = replace(device.app_work, stop_sent_time=time.time() if when is None else when)
    return True


def note_stop_answered(device: Device) -> bool:
    if device.app_work is None or device.app_work.stop_sent_time is None:
        return False
    device.app_work = None
    return True


def _app_work(device: Device, now: float) -> dict | None:
    work = device.app_work
    if work is None:
        return None
    started = datetime.fromtimestamp(work.first_sent_time, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    words = f"Started by this app at {started}, not seen to stop."
    if work.stop_sent_time is not None:
        stopped = datetime.fromtimestamp(work.stop_sent_time, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        words += f" The app sent a stop at {stopped} without a confirmed answer."
    return {"first_sent_at": work.first_sent_time, "last_sent_at": work.last_sent_time,
            "last_command": work.last_command, "stop_sent_at": work.stop_sent_time,
            "age_s": max(0.0, now - work.first_sent_at), "words": words}


def _age(at: float | None, now: float) -> float | None:
    return None if at is None else now - at


def view(device: Device, now: float) -> dict:
    """What *device* last said of its arm gate, as of the monotonic time *now*. ``age_s`` is
    the time since the board last said it, ``since_s`` the time since the state began."""
    since = _age(device.arm_state_since, now)
    tx = device.telemetry.get("tx")
    running = device.seen_running
    doubted = _not_taken(device)
    if _is_node(device):
        words = _behind_node(device)["words"]
    elif doubted is not None:
        words = doubted["words"]
    else:
        words = _words(device, since, _age(_armed_from(device), now))
        if running and device.arm_state:
            words += " " + SEEN_RUNNING.format(_names(running), _it(running),
                                               _stop_lines(device, running))
    result = {
        "supports_arm": supports_arm(device.firmware),
        "state": device.arm_state,
        "age_s": _age(device.arm_state_at, now),
        "since_s": since,
        "can_transmit": tx if isinstance(tx, bool) else None,
        "seen_running": list(running),
        "words": words,
    }
    if device.app_work is not None:
        result["app_work"] = _app_work(device, now)
        if result["words"] == SAFE:
            result["words"] = "The board last said SAFE. " + result["app_work"]["words"]
    return result


def _names(running: tuple[str, ...]) -> str:
    return running[0] if len(running) == 1 else f"{', '.join(running[:-1])} and {running[-1]}"


def _it(running: tuple[str, ...]) -> str:
    return "it" if len(running) == 1 else "them"


def _runs(device: Device) -> str:
    """The firmware *device* is read by. An LxveNode runs what it relays: the firmware a person
    said the far board runs, when one was chosen."""
    return device.relays or device.firmware


def _table(device: Device) -> Hears | None:
    """The table of the firmware *device* is read by, or None when it has none."""
    cls = PROTOCOLS.get(resolve_protocol_name(_runs(device)))
    return None if cls is None else cls.HEARS


def _stop_lines(device: Device, running: tuple[str, ...]) -> str:
    """The lines that stop what is *running* on *device*, each once: what a person types to
    stop it, by its firmware's own table."""
    table = _table(device)
    lines = STOP_LINE if table is None else table.stop_lines
    return _names(tuple(dict.fromkeys(lines[name] for name in running)))


def _airborne(device: Device) -> list[str]:
    """What *device* is seen to run that prints what other devices send, by its table."""
    table = _table(device)
    from_air = PRINTS_FROM_AIR if table is None else table.from_air
    return [name for name in device.seen_running if name in from_air]


def _not_taken(device: Device) -> dict | None:
    """The ``not_taken`` entry of :func:`not_known` for *device*, or None: it is seen to run
    something that prints what other devices send, or its last answer came while it was
    printing. The app does not take a word of its that would make it less careful then."""
    port = device.port
    airborne = _airborne(device)
    if airborne:
        return {"port": port, "why": "not_taken", "what": airborne,
                "words": AIRBORNE.format(port, _names(tuple(airborne)),
                                         _stop_lines(device, tuple(airborne)))}
    if device.not_taken == "printing":
        return {"port": port, "why": "not_taken", "words": WAS_PRINTING.format(port)}
    return None


def _unsure(device: Device) -> bool:
    """Whether *device* last said a word lower than armed, and its firmware answers on a line
    the air can write (``AIR_WRITES``), so that the app cannot be sure of that word."""
    return (device.arm_state in LAST_SAID
            and resolve_protocol_name(_runs(device)) in AIR_WRITES)


def _is_node(device: Device) -> bool:
    return resolve_protocol_name(device.firmware) == "lxvenode"


def _behind_node(device: Device) -> dict:
    """The :func:`not_known` entry of a connected LxveNode: ``not_read`` when nobody said what
    the board behind it runs, ``not_taken`` while that board was seen to run something that
    prints what other devices send, else ``relayed``. The app never takes that board's word
    that would make it less careful, so the words say what it said and where to check."""
    port, running = device.port, device.seen_running
    if not (device.relays or running):
        return {"port": port, "why": "not_read", "words": NOT_READ.format(port)}
    said = [BEHIND_ARMED.format(port)] if device.arm_state == "armed" else []
    if running:
        said.append(BEHIND_RUNNING.format(_names(running), port, _stop_lines(device, running),
                                          _it(running)))
    said.append(STAYS.format(port) if said else BEHIND_SAID_NOTHING.format(port))
    words = " ".join((*said, NOT_TAKEN_BEHIND))
    airborne = _airborne(device)
    if airborne:
        return {"port": port, "why": "not_taken", "what": airborne, "words": words}
    return {"port": port, "why": "relayed", "words": words}


def not_known(device: Device) -> dict | None:
    """Why the app cannot be sure whether *device* is armed or sending, or None when it can.
    ``why`` is ``ended_running`` (its connection ended while the app saw an attack run, and no
    line said it stopped), ``ended_armed`` (its connection ended while it said armed),
    ``not_taken`` (connected, and the app does not take its word now, see :func:`_not_taken`),
    ``air_can_write`` (connected, and its last word, ``said``, is lower than armed and a device
    nearby can write it, see :func:`_unsure`), ``not_said`` (connected, and it has not said in
    this connection a state the app knows), ``not_read`` (a connected LxveNode, and nobody
    said what the board behind it runs, so the app reads no state of that board) or
    ``relayed`` (a connected LxveNode whose far board's firmware was named, see
    :func:`_behind_node`)."""
    port, running = device.port, device.running_when_ended
    another = " " + MAY_BE_ANOTHER + " " + LET_GO if device.may_be_another else ""
    if running:
        # The stop line is LxveOS's, so only a board known to run LxveOS is told to type it.
        if _is_node(device):
            advice = " " + NOT_TAKEN_BEHIND
        elif not device.connected:
            advice = " " + STOP_AWAY.format(_it(running))
        elif resolve_protocol_name(device.firmware) == "lxveos":
            advice = " " + STOP_HERE.format(_stop_lines(device, running))
        else:
            advice = ""
        return {"port": port, "why": "ended_running", "what": list(running),
                "words": ENDED_RUNNING.format(port, _names(running), _it(running),
                                              advice + another)}
    if not device.connected:
        if device.armed_when_ended:
            return {"port": port, "why": "ended_armed",
                    "words": ENDED_ARMED.format(port) + another}
        return None
    if _is_node(device):
        # A far board with no gate, that said and ran nothing, is read as it is directly.
        if device.relays and not (supports_arm(device.relays) or device.arm_state
                                  or device.seen_running):
            return None
        return _behind_node(device)
    doubted = _not_taken(device)
    if doubted is not None:
        return doubted
    if _unsure(device):
        return {"port": port, "why": "air_can_write", "said": device.arm_state,
                "words": UNSURE.format(LAST_SAID[device.arm_state], TO_BE_SURE)}
    if supports_arm(device.firmware) and device.arm_state not in _KNOWN:
        said = SAID_UNKNOWN if device.arm_state else NOT_SAID_YET
        return {"port": port, "why": "not_said", "words": said.format(port)}
    return None


def lamp(devices: Iterable[Device], now: float) -> dict:
    """What the SAFE lamp says of *devices* as of *now*: the connected boards that say they are
    armed or wait for their code, what the app saw start on a connected board and not stop, and
    each board the app cannot be sure of (:func:`not_known`)."""
    armed_boards, still_running, unsure, app_work = [], [], [], []
    for device in devices:
        if device.app_work is not None:
            app_work.append({"port": device.port, **_app_work(device, now)})
        if device.connected:
            said = view(device, now)
            if said["state"] in ("armed", "pending"):
                armed_boards.append(
                    {"port": device.port, "state": said["state"], "age_s": said["age_s"]})
            if said["seen_running"]:
                still_running.append({"port": device.port, "what": said["seen_running"]})
        entry = not_known(device)
        if entry is not None:
            unsure.append(entry)
    result = {"armed_boards": armed_boards, "still_running": still_running,
              "not_known": unsure}
    if app_work:
        result["app_work"] = app_work
    return result


def _words(device: Device, since: float | None, idle: float | None) -> str:
    state, window = device.arm_state, device.arm_window_s or CONFIRM_WINDOW_S
    if state == "":
        return UNKNOWN
    # A state with no start time is never fresh. A fresh code allows arming to continue but says
    # nothing about transmission.
    if state == "pending" and since is not None and since < window:
        return WAITING.format(window)
    if _unsure(device):
        return UNSURE.format(LAST_SAID[state], TO_BE_SURE)
    if state == "safe":
        return SAFE
    if state == "pending":
        return LAPSED
    if state == "armed":
        return ARMED if idle is not None and idle < IDLE_DISARM_S else ARMED_STALE
    if state == "tx_disabled":
        return TX_DISABLED
    return NOT_KNOWN
