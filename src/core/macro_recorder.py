"""Record and replay sequences of serial commands."""

from __future__ import annotations

import json
import logging
import math
import re
import re._compiler as _re_compiler
import re._constants as _re_constants
import re._parser as _re_parser
import threading
import time
from collections import deque
from contextlib import AbstractContextManager, ExitStack
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from src.core.command_secrets import (
    REMOVED,
    Continuation,
    Echoes,
    Run,
    _cut,
    _fields,
    _starting,
    is_hub_command,
    lines_without_secrets,
)
from src.core.storage import paths

log = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{(\w+)\}\}")
_INPUT = re.compile(r"""(["']?)\{\{\w+\}\}\1\s*""")
_GENERATED_INPUT = re.compile(r"\{\{(SECRET_\d+)\}\}")
LEGACY_WARNING = (
    "This file still contains a secret. The app replaced it with a named input for playback. "
    "Save the macro to remove the value from the file."
)
_REMOVED_STEP = re.compile(r"(?<![A-Za-z0-9])" + re.escape(REMOVED) + r"(?![A-Za-z0-9])")
REMOVED_STEP_MESSAGE = "A recorded step is missing its secret. Record that step again before playback."
# A macro's own Stop and STOP ALL both stop it.
STOPPED_BEFORE_START = ("A stop came before this macro started, so nothing was sent. "
                        "Play it again to run it.")

# resource_path locates the same starter macros in a checkout and a PyInstaller build. The
# ledger keeps deleted starters from reappearing.
_SEEDED_LEDGER = ".seeded.json"


class Playback:
    """One playback's own stop. It is admitted at the stop count of its recorder, and starts only
    if no stop came since; once started, a stop sets its own ``stopped`` and no later playback
    clears it."""

    def __init__(self, admitted_at: int) -> None:
        self.admitted_at = admitted_at
        self.stopped = threading.Event()
        # Set while a run that ended early sends its stop steps: a stop step after a stop is
        # what the stop asked for, so a sender's check lets it go.
        self.sending_stops = False

    @property
    def stop_asked(self) -> bool:
        return self.stopped.is_set() and not self.sending_stops


def _builtin_macros_dir() -> Path:
    """Absolute path to the bundled ``cc_*.json`` starter macros (frozen-safe)."""
    from src.core.resources import resource_path
    return resource_path("src", "core", "default_macros")


class StepInputs:
    """Turn secret fields into replay inputs, including echoes before the original field.

    Use the command scanner's cut positions. Its printable [removed] marker can also be
    literal text in a legacy step, which must still prevent playback.
    """

    def __init__(self, commands: list[str], replies: tuple[str, ...] = ()) -> None:
        self._used = {
            name for line in (*commands, *replies) for name in _VARIABLE_PATTERN.findall(line)
        }
        self._names: dict[str, str] = {}
        self._echoes = Echoes()
        pending = Continuation()
        steps = [self._split(command, pending) for command in commands]
        checks = [self._split(pattern) for pattern in replies]
        self.commands = [self._command_prefix(cmd, end) + tail
                         for cmd, (end, tail) in zip(commands, steps)]
        self.replies = [self.hide_echoes(pattern[:end]) + tail
                        for pattern, (end, tail) in zip(replies, checks)]

    def _split(self, text: str, pending: Continuation | None = None) -> tuple[int, str]:
        """The cut position and replacement. Only commands can continue a secret."""
        cut = _cut(text)
        at = cut[0] if cut else None
        if pending is not None:
            probe = cut or _cut(text + " x")
            due = probe is not None and not text[probe[0]:].strip()
            if pending.advance(text, at, due):
                at = 0
        if at is None:
            return len(text), ""
        value = text[at:]
        if _REMOVED_STEP.search(value):
            return at, REMOVED
        if not value or _INPUT.fullmatch(value):
            return at, value
        self._echoes.remember(value, hub=is_hub_command(text))
        if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
            return at, value[0] + self._input(value[1:-1]) + value[-1]
        return at, self._input(value)

    def _command_prefix(self, command: str, end: int) -> str:
        """Keep the command words even if a password happens to match one of them."""
        fields = _fields(command)
        head = max((len(rule[0]) for rule in _starting(fields)), default=0)
        parts = []
        after = 0
        for start, value in fields[head:]:
            if start + len(value) > end:
                break
            parts.extend((command[after:start], self.hide_echoes(value)))
            after = start + len(value)
        return "".join(parts) + command[after:end]

    def _input(self, value: str) -> str:
        if value not in self._names:
            number = len(self._names) + 1
            while f"SECRET_{number}" in self._used:
                number += 1
            name = f"SECRET_{number}"
            self._used.add(name)
            self._names[value] = "{{" + name + "}}"
        return self._names[value]

    def hide_echoes(self, text: str) -> str:
        if _INPUT.fullmatch(text) or text == REMOVED:
            return text
        parts = []
        after = 0
        for start, end in sorted(self._echoes.spans(text), key=lambda span: (span[0], -span[1])):
            if end <= after:
                continue
            start = max(start, after)
            parts.extend((text[after:start], self._input(text[start:end])))
            after = end
        return "".join(parts) + text[after:]


def _substitute_variables(command: str, variables: dict[str, str]) -> str:
    """Expand ``{{VARIABLE}}`` once. Keep unknown placeholders verbatim and never rescan
    substituted values. Convert non-strings with ``str()`` because play() resolves commands
    before launching playback. A TypeError here could escape to the UI slot.
    """
    def replacer(match: re.Match) -> str:
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        return match.group(0)
    return _VARIABLE_PATTERN.sub(replacer, command)


def resolve_macro(macro: Macro, variables: dict[str, str] | None) -> Macro:
    """Expand steps once, treating secret values in reply checks as literal text.

    The consent invariant is that the exact strings that will be transmitted are the strings
    that get classified (:func:`is_offensive_macro`) and shown for confirmation. A
    harmless-looking placeholder can expand to a command that requires arming. Resolve once
    before classification so later changes to ``variables`` cannot change what is sent. Keep
    the name, description, device_protocol and created_at for display and protocol,
    ``[TEMPLATE`` and ``-attack`` checks.
    """
    resolved_vars = variables or {}
    steps = [
        MacroStep(
            command=_substitute_variables(step.command, resolved_vars),
            delay_ms=step.delay_ms,
            expected_response=_GENERATED_INPUT.sub(
                lambda m: re.escape(str(resolved_vars.get(m[1], m[0]))), step.expected_response),
        )
        for step in macro.steps
    ]
    return Macro(
        name=macro.name,
        description=macro.description,
        steps=steps,
        created_at=macro.created_at,
        device_protocol=macro.device_protocol,
    )


def missing_variables(macro: Macro, variables: dict[str, str] | None) -> list[str]:
    """Names of the ``{{PLACEHOLDER}}`` values *macro* needs and *variables* does not supply, in
    first-use order. A blank value counts as missing: ``select -a `` selects nothing useful."""
    supplied = variables or {}
    missing: list[str] = []
    for step in macro.steps:
        names = _VARIABLE_PATTERN.findall(step.command)
        names.extend(_GENERATED_INPUT.findall(step.expected_response))
        for name in names:
            value = supplied.get(name)
            if name not in missing and (value is None or not str(value).strip()):
                missing.append(name)
    return missing


def has_removed_step(macro: Macro) -> bool:
    """Whether a resolved macro has a step with a removed-secret placeholder."""
    return any(_REMOVED_STEP.search(step.command) is not None for step in macro.steps)


def macro_danger(macro: Macro, firmware: str, relayed: str = "") -> str:
    """Worst danger class among the macro's steps as *firmware*, and *relayed* behind an
    LxveNode, read them (:func:`src.core.safety.command_danger`). Pass those of the port the
    macro will run on: a recorded macro often has no protocol of its own, and the same word means
    different things on different boards. A macro that declares itself an attack (an
    ``-attack`` protocol or a ``[TEMPLATE`` name) is at least lab-only whatever its steps are."""
    from src.core import safety

    declared = macro.device_protocol.endswith("-attack") or macro.name.startswith("[TEMPLATE")
    return safety.worst_of(
        safety.LAB_ONLY if declared else safety.SAFE,
        *(safety.command_danger(step.command, firmware, relayed) for step in macro.steps),
    )


def is_offensive_macro(macro: Macro) -> bool:
    """True if a macro transmits or can disrupt, read with the macro's own protocol. This is the
    engine's play-time arm gate and the list badge. A caller that knows the port the macro will
    run on asks :func:`macro_danger` with that port's firmware instead."""
    return bool(macro_danger(macro, macro.device_protocol))


#: Limit delays to an hour so a hand-edited value cannot stall playback indefinitely.
MAX_DELAY_MS = 3_600_000

#: The most steps one macro holds. A recording takes no more than this and counts what it left out.
MAX_STEPS = 128

#: Per-step timeout (seconds) handed to a wired ``read_response`` when verifying a step's
#: ``expected_response`` regex.
_RESPONSE_TIMEOUT_S = 2.0

#: How a run ends when a step's check was met. The check reads lines of the board's port, and a
#: board that prints names from the air can print a name that reads like the line it waits for.
CHECK_MET_NOT_SURE = (
    "Playback complete. A step's check was met by a line read from the board's port. A board "
    "that prints what other devices send can print a name from a device nearby that reads like "
    "that line, so the app cannot be sure the board itself answered.")

#: How a run ends when the write of a step failed after it may have begun. The step is shown as
#: its progress message shows it, and the steps not sent by number only, so no password shows.
STEP_NOT_KNOWN = (
    "Step {step} of {total} may have reached the board: {shown}. Sending it failed, so the app "
    "cannot tell whether the board got it. {rest}Check the board before you play the macro again.")

#: How a run ends when a step's reply did not match its pattern. Every signed-in tab gets these
#: words, and a pattern can hold a password, so the person finds it in the step where they wrote it.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
#: A step whose filled-in line holds a line break or another control character. A board reads a
#: line break as the end of a line, so the rest would go as a second line no step shows.
CONTROL_IN_STEP = ("Step {step} of {total} was not sent: {cause} puts a line break or another "
                   "control character into it, so the board would get a line the step does not "
                   "show.")


def _control_causes(macro: Macro, steps: list[PlayStep],
                    variables: dict[str, str] | None) -> dict[int, str]:
    """By step number, what put a control character into a step's line: the value of a named
    variable, or the step itself. A stop step, written as the board's own stop, is not
    listed."""
    causes = {}
    for step in steps:
        if step.stop or not _CONTROL.search(step.command):
            continue
        names = [name for name in _VARIABLE_PATTERN.findall(macro.steps[step.number - 1].command)
                 if _CONTROL.search(str((variables or {}).get(name, "")))]
        causes[step.number] = f"the value of {names[0]}" if names else "its own text"
    return causes


REPLY_NOT_MET = ("Step {step} of {total}: the reply did not match what this step expects. "
                 "The macro stopped here.")

#: How a run ends when the reply to a step could not be read. The error's text can repeat the
#: step, so only its kind goes to the log.
REPLY_NOT_READ = "Step {step} of {total}: the reply could not be read. The macro stopped here."

#: How a run ends when Ctrl+C, the app's exit or another exception that is no error cut it
#: between sends. A step whose send returned is counted as sent, not as done by the board.
RUN_INTERRUPTED = ("The macro was interrupted. Steps sent: {sent} of {total}. {rest}Check the "
                   "board before you play the macro again.")


#: The playback speeds a run takes, as a multiple of the recorded timing.
MIN_SPEED, MAX_SPEED = 0.25, 10.0
SPEED_REFUSED = (f"Choose a playback speed from {MIN_SPEED:g} to {MAX_SPEED:g} times. "
                 "Nothing was sent.")
#: How a run ends that could not take its port from another action.
PORT_NOT_HELD = "The macro did not start: {why}"


class RunState(Enum):
    """Where one port's run is. A port with no run is idle."""
    PLAYING = "playing"
    #: Asked to stop, or ended early and sending its stop steps.
    STOPPING = "stopping"
    ENDED = "ended"


@dataclass(frozen=True)
class RunOutcome:
    """How a run ended: whether it ran to its end, what it said, and by one-based number the
    steps whose send returned and those never tried."""
    ok: bool
    message: str
    sent: tuple[int, ...]
    not_sent: tuple[int, ...]


#: How many ended runs a recorder keeps, over every port.
RUNS_KEPT = 20


@dataclass
class MacroRun:
    """One macro's run on one port."""
    port: str
    playback: Playback
    name: str
    #: ``time.time()`` when the run was made.
    started: float
    #: How many steps the macro has.
    total: int
    state: RunState = RunState.PLAYING
    outcome: RunOutcome | None = None


@dataclass(frozen=True)
class PlayStep:
    """One step as a run sends it, made from the macro before its first line goes."""
    number: int
    command: str
    #: Seconds to wait before sending, at the run's speed.
    delay: float
    expect: ReplyPattern | None
    #: Seconds to wait for the reply that *expect* checks.
    reply_timeout: float
    #: The board's firmware sends this line for STOP ALL, so a run that ends early sends it.
    stop: bool


def _speed_refusal(speed: object) -> str:
    """Why *speed* is no playback speed, or ``""``."""
    if type(speed) not in (int, float) or not math.isfinite(speed):
        return SPEED_REFUSED
    return "" if MIN_SPEED <= speed <= MAX_SPEED else SPEED_REFUSED


#: The longest reply pattern a step may hold, and the end of a reply a pattern is searched in.
MAX_PATTERN = 256
REPLY_SEARCHED = 1024
MAX_COUNT = 1000
#: The most states and edges a reply pattern's machine may hold. A reply is run through every
#: state at once, one character at a time, following each edge at most once a character, so a
#: check costs at most the characters times these.
MAX_MACHINE = 900

_C = _re_constants
_ONE_CHARACTER = (_C.LITERAL, _C.NOT_LITERAL, _C.ANY, _C.IN)
_REPEATS = (_C.MAX_REPEAT, _C.MIN_REPEAT)

PATTERN_NOT_VALID = ("This is not a valid pattern. Check its brackets and backslashes: to match a "
                     "bracket or a dot as text, put a backslash before it, as in \\(OK\\) or "
                     "v1\\.2.")
PATTERN_LONG = (f"A reply pattern can be at most {MAX_PATTERN} characters. Keep the part that "
                "tells the reply apart, such as Scan started instead of the whole line.")
PATTERN_COUNT = (f"A repeat count in a reply pattern can be at most {MAX_COUNT}. Write an "
                 "open-ended repeat instead, such as \\d+ for \\d{1,5000}.")
PATTERN_STATES = ("This pattern is too large to check quickly. Write it shorter or with smaller "
                  "counts, such as \\d+ instead of \\d{1,200}, or [a-z]+ instead of a long list "
                  "of choices.")
PATTERN_PARTS = ("A reply pattern may hold only characters, classes such as [a-z] or \\d, the "
                 "dot, repeats, groups, choices with |, and the anchors ^, $ and \\b. For "
                 "example: ^rssi: -?\\d+$.")
PATTERN_LOOK = ("A reply pattern cannot look ahead or behind with (?=, (?!, (?<= or (?<!. Write "
                "the text you expect in its place, such as ready instead of (?=ready).")
PATTERN_BACK = ("A reply pattern cannot match a group again by its number, as \\1 does. Write "
                "the text out again, such as (ab)ab instead of (ab)\\1.")
PATTERN_IF = ("A reply pattern cannot choose by whether a group matched, as (?(1)...) does. "
              "Write the choices with |, such as (OK|ready).")
PATTERN_ATOMIC = ("A reply pattern cannot use (?>...) or a possessive repeat such as a*+. Leave "
                  "out the > or the last +, such as a* instead of a*+.")
PATTERN_ANCHOR = {
    _C.AT_BEGINNING_STRING: ("A reply pattern marks the start of the reply with ^, not \\A, "
                             "such as ^OK."),
    _C.AT_END_STRING: "A reply pattern marks the end of the reply with $, not \\Z, such as OK$.",
    _C.AT_NON_BOUNDARY: ("A reply pattern cannot use \\B. Write the characters on each side "
                         "instead, such as a[a-z] for a\\B."),
}
_REFUSED_BY_KIND = {
    _C.ASSERT: PATTERN_LOOK, _C.ASSERT_NOT: PATTERN_LOOK, _C.GROUPREF: PATTERN_BACK,
    _C.GROUPREF_EXISTS: PATTERN_IF, _C.ATOMIC_GROUP: PATTERN_ATOMIC,
    _C.POSSESSIVE_REPEAT: PATTERN_ATOMIC,
}


class _Refused(Exception):
    pass


def _size(items) -> int:
    """How many states and edges the machine for *items* holds, at the most, refusing what is
    not allowed by name. Each copy of a repeated body counts, even one with no state, as building
    it is work too, and each choice counts, even an empty one. It stops counting once the bound
    is passed, so a pattern of nested counts is never built."""
    total = 0
    for op, av in items:
        if op in _ONE_CHARACTER:
            total += 2
        elif op is _C.AT:
            if av in PATTERN_ANCHOR:
                raise _Refused(PATTERN_ANCHOR[av])
            if av not in (_C.AT_BEGINNING, _C.AT_END, _C.AT_BOUNDARY):
                raise _Refused(PATTERN_PARTS)
            total += 2
        elif op in _REPEATS:
            low, high, body = av
            if low > MAX_COUNT or (high != _C.MAXREPEAT and high > MAX_COUNT):
                raise _Refused(PATTERN_COUNT)
            # A body with no state of its own is still built once per count, so it costs one.
            each = max(_size(body), 1)
            # A choice to go round again or on is one state and two edges.
            extra = each + 3 if high == _C.MAXREPEAT else (high - low) * (each + 3)
            total += low * each + extra
        elif op is _C.SUBPATTERN:
            total += _size(av[3])
        elif op is _C.BRANCH:
            total += 1 + len(av[1]) + sum(_size(branch) for branch in av[1])
        else:
            raise _Refused(_REFUSED_BY_KIND.get(op, PATTERN_PARTS))
        if total > MAX_MACHINE:
            raise _Refused(PATTERN_STATES)
    return total


_CHAR, _SPLIT, _BEGIN, _END, _BOUNDARY, _MATCH = range(6)


class ReplyPattern:
    """A reply pattern run as a machine of states, every state at once, one character of the
    reply at a time and never back. Python's own search can try one start again and again and
    holds the interpreter lock until it ends, so a slow one froze STOP ALL; this one costs at
    most the characters times the states and lets other threads run as it goes. It answers only
    whether the reply holds a match, the same as ``re.search`` would."""

    def __init__(self, parsed) -> None:
        self._kinds: list[int] = []
        self._tests: list[Callable[[str], bool] | None] = []
        self._outs: list[list[int]] = []
        self._tests_by_key: dict[tuple, Callable[[str], bool]] = {}
        self._words: dict[bool, Callable[[str], bool]] = {}
        match = self._state(_MATCH)
        self._start = self._build(list(parsed), parsed.state.flags, match)

    def _state(self, kind: int, test=None, outs=None) -> int:
        self._kinds.append(kind)
        self._tests.append(test)
        self._outs.append(list(dict.fromkeys(outs)) if outs is not None else [])
        return len(self._kinds) - 1

    def _test(self, op, av, flags: int) -> Callable[[str], bool]:
        """Whether one character matches the item *op*: Python's own engine decides it, so
        case, classes and categories mean just what they mean to ``re``."""
        key = (op, repr(av), flags)
        if key not in self._tests_by_key:
            state = _re_parser.State()
            state.flags = flags
            compiled = _re_compiler.compile(_re_parser.SubPattern(state, [(op, av)]), flags)
            seen: dict[str, bool] = {}

            def test(character: str, compiled=compiled, seen=seen) -> bool:
                found = seen.get(character)
                if found is None:
                    found = seen[character] = compiled.match(character) is not None
                return found
            self._tests_by_key[key] = test
        return self._tests_by_key[key]

    def _word(self, flags: int) -> Callable[[str], bool]:
        ascii_only = bool(flags & re.ASCII)
        if ascii_only not in self._words:
            self._words[ascii_only] = self._test(
                _C.IN, [(_C.CATEGORY, _C.CATEGORY_WORD)], flags & re.ASCII or re.UNICODE)
        return self._words[ascii_only]

    def _build(self, items, flags: int, following: int) -> int:
        """The first state of the machine for *items*, which goes on to *following*."""
        for op, av in reversed(items):
            following = self._build_one(op, av, flags, following)
        return following

    def _build_one(self, op, av, flags: int, following: int) -> int:
        if op in _ONE_CHARACTER:
            return self._state(_CHAR, self._test(op, av, flags), [following])
        if op is _C.AT:
            if av == _C.AT_BOUNDARY:
                return self._state(_BOUNDARY, self._word(flags), [following])
            kind = _BEGIN if av == _C.AT_BEGINNING else _END
            return self._state(kind, bool(flags & re.MULTILINE), [following])
        if op is _C.SUBPATTERN:
            _group, add, remove, inner = av
            return self._build(list(inner), (flags | add) & ~remove, following)
        if op is _C.BRANCH:
            starts = [self._build(list(branch), flags, following) for branch in av[1]]
            return self._state(_SPLIT, None, starts)
        low, high, body = av
        body = list(body)
        if high == _C.MAXREPEAT:
            loop = self._state(_SPLIT, None, [])
            # A body that matches nothing leads straight back here, which adds no way on.
            again = self._build(body, flags, loop)
            self._outs[loop][:] = [again, following] if again != loop else [following]
            following = loop
        else:
            end = following
            for _ in range(high - low):
                following = self._state(_SPLIT, None, [self._build(body, flags, following), end])
        for _ in range(low):
            following = self._build(body, flags, following)
        return following

    @property
    def size(self) -> int:
        """The states and edges of the machine, which bound the work of each character."""
        return len(self._kinds) + sum(len(outs) for outs in self._outs)

    def search(self, text: str, stopped: Callable[[], bool] | None = None) -> bool | None:
        """Whether *text* holds a match anywhere, or ``None`` once *stopped* says the run was
        stopped: it is asked before each character, so a stop waits on no more than one."""
        kinds, tests, outs = self._kinds, self._tests, self._outs
        size = len(text)
        seen = [-1] * len(kinds)
        moved: list[int] = []
        for at in range(size + 1):
            if stopped is not None and stopped():
                return None
            waiting = []
            stack = moved
            stack.append(self._start)
            while stack:
                state = stack.pop()
                if seen[state] == at:
                    continue
                seen[state] = at
                kind = kinds[state]
                if kind == _CHAR:
                    waiting.append(state)
                    continue
                if kind == _MATCH:
                    return True
                if kind == _SPLIT:
                    stack.extend(outs[state])
                    continue
                if kind == _BEGIN:
                    holds = at == 0 or (tests[state] and text[at - 1] == "\n")
                elif kind == _END:
                    holds = at == size or (text[at] == "\n"
                                           and (tests[state] or at == size - 1))
                else:
                    word = tests[state]
                    holds = size > 0 and (at > 0 and word(text[at - 1])) != (
                        at < size and word(text[at]))
                if holds:
                    stack.extend(outs[state])
            if at == size:
                return False
            character = text[at]
            moved = [outs[state][0] for state in waiting if tests[state](character)]
        return False


def compile_reply_pattern(pattern: str) -> ReplyPattern:
    """The machine that checks a reply against *pattern*.

    Raises:
        ValueError: *pattern* is refused, with :func:`pattern_refusal`'s words.
    """
    refusal = pattern_refusal(pattern, length=False)
    if refusal:
        raise ValueError(refusal)
    return ReplyPattern(_re_parser.parse(pattern))


def pattern_refusal(pattern: str, *, length: bool = True) -> str:
    """Why *pattern* may not be a step's expected reply, or ``""``, in words that say what to
    write instead. Only what is allowed by name passes: characters, classes, the dot, repeats,
    groups, choices, and the anchors ^, $ and \\b, and its machine may hold at most
    :data:`MAX_MACHINE` states and edges. A pattern longer than :data:`MAX_PATTERN` (when *length*) is
    refused. The words never quote the pattern, which can hold a password."""
    if length and len(pattern) > MAX_PATTERN:
        return PATTERN_LONG
    try:
        parsed = _re_parser.parse(pattern)
        re.compile(pattern)
        _size(parsed)
    except _Refused as refused:
        return str(refused)
    except (re.error, OverflowError, RecursionError, ValueError):
        return PATTERN_NOT_VALID
    return ""


_ATTACK_SUFFIX = re.compile(r"[-_ ]attack$", re.IGNORECASE)

#: Said at the end of a run that ended early after a line went, on a board whose stop line the
#: app does not know: nothing the macro holds was sent as a stop.
NO_STOP_KNOWN = ("The app does not know this board's stop line, so no stop step was sent. The "
                 "board may still be running what it was sent.")


#: Said after the stop steps of a run whose board's firmware is not known, which were picked
#: from the protocol the macro was recorded on: they may not be the board's stop.
STOP_FROM_LABEL = ("The stop sent was chosen from the macro's label because the board's "
                   "firmware is not known, so the board may still be running.")
#: The same, when no stop step picked so went: each was tried and its send failed.
STOP_TRIED_FROM_LABEL = ("The stop tried was chosen from the macro's label because the board's "
                         "firmware is not known. The app cannot tell whether it reached the "
                         "board, so the board may still be running.")


class StopSource(Enum):
    """Where a run's stop lines came from."""
    FIRMWARE = "firmware"  # the connected board's firmware
    LABEL = "label"  # the protocol the macro was recorded on
    NONE = "none"  # nowhere: no stop line is known


def run_stop_lines(firmware: str, label: str) -> tuple[frozenset[str], StopSource]:
    """The lines a run on a board running *firmware* sends as its stop, and where they came
    from. With no *firmware*, those of *label*, the protocol the macro was recorded on, with
    any attack suffix taken off and its spelling resolved. Empty when neither names a board
    whose stop line is known."""
    from src.core.broadcast import stop_lines
    from src.protocols import resolve_protocol_name

    if firmware:
        lines = stop_lines(firmware)
        return lines, StopSource.FIRMWARE if lines else StopSource.NONE
    name = _ATTACK_SUFFIX.sub("", (label or "").strip())
    lines = stop_lines(name) or stop_lines(resolve_protocol_name(name) or "")
    return lines, StopSource.LABEL if lines else StopSource.NONE


def play_steps(macro: Macro, speed: float, stops: frozenset[str],
               written: Macro | None = None) -> list[PlayStep]:
    """The steps of *macro*, its values already filled in, as a run at *speed* sends them on a
    board whose stop lines are *stops*. A step is a stop step only when it is written as a stop
    line in *written*, the macro before its values were filled in: a value can carry any bytes,
    the board's stop among them, and is checked as a value.

    Raises:
        MacroInvalid: A step's expected reply is not a valid pattern, or its delay is not a
            whole number of milliseconds in range.
    """
    from src.core.macro_catalog import MacroInvalid

    steps = []
    for number, step in enumerate(macro.steps, 1):
        pattern = (step.expected_response or "").strip()
        # Filled-in values are escaped, so they add length but never a repeat or a group.
        refusal = pattern_refusal(pattern, length=False) if pattern else ""
        if refusal:
            # The pattern can hold a password, so the words name the step and not the pattern.
            raise MacroInvalid(
                f"steps[{number - 1}].expected_response",
                f"Step {number} of {len(macro.steps)}: the reply it expects, once its values "
                f"are filled in, is refused. {refusal} Nothing was sent.")
        expect = ReplyPattern(_re_parser.parse(pattern)) if pattern else None
        if type(step.delay_ms) is not int or not 0 <= step.delay_ms <= MAX_DELAY_MS:
            raise MacroInvalid(
                f"steps[{number - 1}].delay_ms",
                f"Step {number} of {len(macro.steps)}: the delay is not a whole number of "
                f"milliseconds from 0 to {MAX_DELAY_MS}. Nothing was sent.")
        delay = step.delay_ms / 1000.0 / speed if number > 1 else 0.0
        literal = not _VARIABLE_PATTERN.search((written or macro).steps[number - 1].command)
        steps.append(PlayStep(number, step.command, delay, expect, _RESPONSE_TIMEOUT_S / speed,
                              literal and step.command.strip() in stops))
    return steps


def _numbers(numbers: list[int]) -> str:
    return (str(numbers[0]) if len(numbers) == 1
            else ", ".join(map(str, numbers[:-1])) + f" and {numbers[-1]}")


def _steps_were(kind: str, numbers: list[int], what: str) -> str:
    if not numbers:
        return ""
    plural = len(numbers) > 1
    return (f"{kind.capitalize()}{'s' if plural else ''} {_numbers(numbers)} "
            f"{'were' if plural else 'was'} {what}.")


def _not_sent(last: int, total: int) -> str:
    """The sentence that names the steps after step *last* of *total* as not sent, by number."""
    after = total - last
    if after > 1:
        return f"Steps {last + 1} to {total} were not sent. "
    if after:
        return f"Step {total} was not sent. "
    return ""


def file_stem(name: str) -> str:
    """The file name a macro's name gives, without the extension. An empty or all-separator name
    would give a hidden dotfile that no listing shows, so it falls back to a usable stem."""
    stem = re.sub(r"[^\w\-]", "_", name.lower().strip())
    return stem if stem.strip("_-") else "macro"


class ReplyReader:
    """What a board printed since the last step was sent, for a step that checks its reply.

    Register :meth:`feed` as the connection's line callback and call :meth:`clear` before each
    step is written. :meth:`read` is the ``read_response`` of :meth:`MacroRecorder.play`.
    """

    #: A board that printed something and then stayed silent this long has finished answering.
    QUIET_SECONDS = 0.25
    #: Text kept for one step. A reply check needs the start of the answer, not a scan's output.
    MAX_CHARS = 8192

    def __init__(self) -> None:
        self._arrived = threading.Condition()
        self._lines: list[str] = []
        self._size = 0
        self._last = 0.0

    def feed(self, line: str) -> None:
        with self._arrived:
            if self._size < self.MAX_CHARS:
                self._lines.append(line)
                self._size += len(line) + 1
            self._last = time.monotonic()
            self._arrived.notify_all()

    def clear(self) -> None:
        with self._arrived:
            self._lines, self._size = [], 0

    def read(self, timeout: float) -> str:
        """The lines since :meth:`clear`. Returns once the board has printed something and then
        stayed quiet for a moment, or when *timeout* seconds have passed."""
        deadline = time.monotonic() + timeout
        with self._arrived:
            while True:
                now = time.monotonic()
                quiet_for = now - self._last
                if now >= deadline or (self._lines and quiet_for >= self.QUIET_SECONDS):
                    return "\n".join(self._lines)[: self.MAX_CHARS]
                wait = deadline - now
                if self._lines:
                    wait = min(wait, self.QUIET_SECONDS - quiet_for)
                self._arrived.wait(max(wait, 0.001))


def _coerce_delay_ms(value: Any) -> int:
    """Normalize a step's delay to a sane non-negative int in [0, MAX_DELAY_MS].

    Macro JSON is hand-editable / untrusted: a delay_ms of ``"100"`` (string), ``None``, a negative, or an
    absurd value would otherwise crash the playback loop's ``delay_ms > 0`` compare (TypeError) or hang it.
    """
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(ms, MAX_DELAY_MS))


@dataclass
class MacroStep:
    """Wait delay_ms after the previous step before sending the serial command. An optional
    expected_response regex checks the device reply.
    """

    command: str
    delay_ms: int = 0
    expected_response: str = ""


@dataclass
class Macro:
    """A named sequence of ordered MacroSteps with a description and recording protocol.
    ``created_at`` is an ISO-8601 timestamp in UTC.
    """

    name: str
    description: str = ""
    steps: list[MacroStep] = field(default_factory=list)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    device_protocol: str = ""

    def with_inputs(self) -> Macro:
        inputs = StepInputs([step.command for step in self.steps],
                            tuple(step.expected_response for step in self.steps))
        return replace(self, steps=[
            replace(step, command=cmd, expected_response=reply)
            for step, cmd, reply in zip(self.steps, inputs.commands, inputs.replies)
        ])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.with_inputs())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Macro:
        """Coerce each delay_ms to a bounded non-negative integer. Hand-edited JSON can contain
        invalid or huge delays that would crash or hang playback.
        """
        steps = []
        for s in data.get("steps", []):
            step = MacroStep(**s)
            step.delay_ms = _coerce_delay_ms(step.delay_ms)
            steps.append(step)
        return cls(
            name=data.get("name", "Untitled"),
            description=data.get("description", ""),
            steps=steps,
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            device_protocol=data.get("device_protocol", ""),
        )

    @property
    def total_duration_ms(self) -> int:
        """Total estimated playback time in milliseconds."""
        return sum(s.delay_ms for s in self.steps)

    @property
    def step_count(self) -> int:
        return len(self.steps)


def _checked(data: object, source: str) -> None:
    """Check *data*, a macro as stored, against every rule a saved macro keeps.

    Raises:
        MacroInvalid: Its words name *source* and the step or field that is wrong.
    """
    from src.core.macro_catalog import MacroInvalid, validate

    try:
        validate(data, stored=True)
    except MacroInvalid as wrong:
        raise MacroInvalid(wrong.field, f"{source}, {wrong.field}: {wrong.message}") from None


def _playable(data: object, source: str) -> bool:
    """Whether *data* is a macro that can be listed for playback. One that is not is logged
    with what is wrong with it."""
    from src.core.macro_catalog import MacroInvalid

    try:
        _checked(data, source)
    except MacroInvalid as wrong:
        log.warning("Macro not listed: %s", wrong)
        return False
    return True


PlaybackProgress = Callable[[int, int, str], None]  # (step_index, total_steps, message)
PlaybackComplete = Callable[[bool, str], None]  # (success, message)


class MacroRecorder:
    """Record and replay sequences of serial commands.

    Recording captures all commands sent through the recorder with
    inter-command timing. Playback replays commands with configurable
    speed and variable substitution.

    Macros are stored as JSON in ``~/.cyber-controller/macros/``.
    """

    def __init__(self, macros_dir: Path | None = None) -> None:
        self.macros_dir = macros_dir or paths.dir("macros")
        self.macros_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._recording = False
        # The run playing on each port, and the last that ended, newest first.
        self._runs: dict[str, MacroRun] = {}
        self._ended: deque[MacroRun] = deque(maxlen=RUNS_KEPT)
        # Each stop counts up. A playback asked for before a stop does not start after it.
        self._stops = 0

        self._record_steps: list[MacroStep] = []
        # The log's record of a step is masked by the passwords of the steps recorded before it.
        self._record_run = Run()
        self._record_port: str = ""
        self._record_protocol: str = ""
        self._last_timestamp: float = 0.0
        #: Commands the current or last recording left out because it already held MAX_STEPS.
        self.recording_dropped = 0

    def seed_default_macros(self, source_dir: Path | None = None) -> list[Path]:
        """Return the files newly seeded from bundled ``cc_*.json`` templates. Skip names
        present in macros_dir or .seeded.json so user files stay intact and deleted starters
        stay deleted. Public templates always go to macros_dir as plaintext, never into the
        secure container. Seeding sends nothing.
        """
        src_dir = source_dir or _builtin_macros_dir()
        if not src_dir.is_dir():
            log.debug("No bundled default_macros dir at %s — nothing to seed", src_dir)
            return []

        self.macros_dir.mkdir(parents=True, exist_ok=True)
        ledger_path = self.macros_dir / _SEEDED_LEDGER
        seeded = self._load_seeded_ledger(ledger_path)

        written: list[Path] = []
        for src_file in sorted(src_dir.glob("cc_*.json")):
            name = src_file.name
            target = self.macros_dir / name
            if target.exists() or name in seeded:
                continue  # Respect deleted starters as well as existing files.
            try:
                target.write_text(src_file.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                log.warning("Failed to seed builtin macro %s", name, exc_info=True)
                continue
            seeded.add(name)
            written.append(target)
            log.info("Seeded builtin macro: %s", name)

        if written:
            self._save_seeded_ledger(ledger_path, seeded)
        return written

    def seeded_names(self) -> set[str]:
        """File names of the bundled starters this folder was seeded with."""
        return self._load_seeded_ledger(Path(self.macros_dir) / _SEEDED_LEDGER)

    @staticmethod
    def _load_seeded_ledger(ledger_path: Path) -> set[str]:
        """Return the builtin filenames already seeded once (empty set if absent/unreadable)."""
        try:
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, OSError):
            return set()  # Invalid ledgers count as unseeded.
        names = data.get("seeded", []) if isinstance(data, dict) else data
        return {str(n) for n in names} if isinstance(names, list) else set()

    @staticmethod
    def _save_seeded_ledger(ledger_path: Path, seeded: set[str]) -> None:
        """Persist the seeded-builtins ledger (best effort; a write error must not block start)."""
        try:
            ledger_path.write_text(
                json.dumps({"seeded": sorted(seeded)}, indent=2), encoding="utf-8"
            )
        except OSError:
            log.warning("Failed to write seeded-macros ledger %s", ledger_path, exc_info=True)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def is_playing(self) -> bool:
        """Whether a macro plays on any port."""
        with self._lock:
            return bool(self._runs)

    def start_recording(self, device_port: str, protocol: str = "") -> None:
        """Begin capturing commands.

        Args:
            device_port: The serial port being recorded.
            protocol: Protocol identifier for the macro metadata.

        Raises:
            RuntimeError: If already recording.
        """
        with self._lock:
            if self._recording:
                raise RuntimeError("Already recording a macro")
            self._recording = True
            self._record_steps = []
            self._record_port = device_port
            self._record_protocol = protocol
            self._last_timestamp = time.monotonic()
            self.recording_dropped = 0
        log.info("Macro recording started on %s", device_port)

    def recording_status(self) -> dict[str, Any] | None:
        """The port and step count of the recording in progress, or None when there is none."""
        with self._lock:
            if not self._recording:
                return None
            return {"port": self._record_port, "steps": len(self._record_steps),
                    "dropped": self.recording_dropped}

    def record_command(self, command: str, port: str | None = None) -> bool:
        """Return True if the sent command became a step. Ignore other ports when a port is
        given. Count drops after MAX_STEPS. Delays measure time since the previous command,
        so the first step skips the wait before recording began.
        """
        with self._lock:
            if not self._recording or (port is not None and port != self._record_port):
                return False
            if len(self._record_steps) >= MAX_STEPS:
                self.recording_dropped += 1
                return False
            now = time.monotonic()
            delay_ms = (min(int((now - self._last_timestamp) * 1000), MAX_DELAY_MS)
                        if self._record_steps else 0)
            self._last_timestamp = now
            shown, _removed = self._record_run.without_secrets(command)
            step = MacroStep(command=command, delay_ms=delay_ms)
            self._record_steps.append(step)
        log.debug("Macro recorded: %s (delay=%dms)", shown, delay_ms)
        return True

    def stop_recording(self, name: str = "Untitled", description: str = "") -> Macro:
        """Stop recording and return the captured macro.

        Args:
            name: Name for the macro.
            description: Description of what the macro does.

        Returns:
            The recorded Macro object.

        Raises:
            RuntimeError: If not currently recording.
        """
        with self._lock:
            if not self._recording:
                raise RuntimeError("Not currently recording")
            self._recording = False
            macro = Macro(
                name=name,
                description=description,
                steps=list(self._record_steps),
                device_protocol=self._record_protocol,
            )
            self._record_steps = []
            self._record_run = Run()
        macro = macro.with_inputs()
        log.info(
            "Macro recording stopped: %s (%d steps)",
            name, len(macro.steps),
        )
        return macro

    def play(
        self,
        macro: Macro,
        send_command: Callable[[str], None],
        speed_multiplier: float = 1.0,
        variables: dict[str, str] | None = None,
        progress_callback: PlaybackProgress | None = None,
        complete_callback: PlaybackComplete | None = None,
        *,
        armed: bool = False,
        read_response: Callable[[float], str] | None = None,
        async_: bool = True,
        on_exit: Callable[[], None] | None = None,
        playback: Playback | None = None,
        port: str,
        hold: Callable[[Callable[[], None]], AbstractContextManager[object]],
        firmware: str,
    ) -> bool:
        """Replay a macro's commands. Returns True when playback started, False when it was
        declined (a placeholder has no value, a step's expected reply is no pattern, the speed is
        out of range, the macro is not armed, or another macro plays on *port*). A declined
        playback sends nothing and reports why through *complete_callback*.

        A run that ends before its last step, whatever ended it, still sends each step after
        that one which *firmware*'s STOP ALL sends, once any step may have reached the board,
        and its end names those steps.

        Args:
            macro: The Macro to replay.
            send_command: Callable that sends a command string to the device.
            speed_multiplier: Time scaling factor (2.0 = double speed), from
                   :data:`MIN_SPEED` to :data:`MAX_SPEED`.
            variables: Dict of variable substitutions (e.g. TARGET_MAC -> value).
            progress_callback: Optional (step_index, total, message) callback.
            complete_callback: Optional (success, message) callback.
            armed: Must be True to replay a transmitting/offensive macro (see
                   :func:`is_offensive_macro`). The caller sets this only after its own arm
                   confirmation. Recon macros play regardless.
            read_response: Optional ``(timeout) -> str`` reader. When wired, a step's
                   ``expected_response`` regex is checked against the device reply and a mismatch
                   FAILS the playback; without it, such checks are reported as not verified (never
                   silently claimed as matched).
            async_: If True (default), run playback in a background thread.
            on_exit: Optional cleanup called after playback exits or is declined, independently of
                   outcome reporting. A dispatched worker retains it even if thread startup raises.
            playback: This run's own stop, from :meth:`admit` when the caller's request came in.
                   Without it the run is admitted now. Either way a stop that comes before the
                   run starts declines it with :data:`STOPPED_BEFORE_START`.
            port: The port the run plays on. One macro plays per port; boards on other ports
                   play their own at the same time.
            hold: Gives the port's hold for the run (``DeviceManager.hold``), entered on the
                   run's thread before its first line and left after its last, so no other
                   writer's line lands between two steps. It is handed what stops the run,
                   for the hold's ``on_stop``: STOP ALL for the port then stops the run.
            firmware: The firmware of the board on *port*, whose STOP ALL lines are the run's
                   stop steps. ``""`` when it is not known: the macro's recorded protocol is
                   used then (see :func:`run_stop_lines`).
        """
        from src.core.lifecycle import dispatch_owned
        from src.core.macro_catalog import MacroInvalid

        transferred = False
        run_stop = playback if playback is not None else self.admit()

        def decline(message: str) -> bool:
            if complete_callback:
                complete_callback(False, message)
            return False

        def prepare_and_play() -> bool:
            nonlocal transferred
            refusal = _speed_refusal(speed_multiplier)
            if refusal:
                return decline(refusal)
            # An unfilled placeholder would go to the device as literal text, and the steps after it
            # would still run against whatever the device already had selected.
            missing = missing_variables(macro, variables)
            if missing:
                return decline(
                    f"This macro needs a value for {', '.join(missing)} before it can run.")

            # A placeholder can expand to a command that needs arming. Resolve once into a
            # private snapshot so later edits cannot change what the gate approved.
            resolved = resolve_macro(macro, variables)
            masked = {
                i for i, step in enumerate(macro.steps)
                if _GENERATED_INPUT.search(step.command)
                or _GENERATED_INPUT.search(step.expected_response)
            }

            if has_removed_step(resolved):
                return decline(REMOVED_STEP_MESSAGE)
            try:
                stops, stop_source = run_stop_lines(firmware, resolved.device_protocol)
                steps = play_steps(resolved, float(speed_multiplier), stops, macro)
            except MacroInvalid as wrong:
                return decline(wrong.message)
            controls = _control_causes(macro, steps, variables)

            # Every caller must explicitly arm a transmitting or offensive macro. Check here
            # because some callers have no confirmation dialog.
            if is_offensive_macro(resolved) and not armed:
                log.warning("Refusing to play offensive macro %r: not armed", resolved.name)
                return decline("Macro not armed — a transmitting/offensive macro needs arm "
                               "confirmation before playback.")

            run = MacroRun(port, run_stop, resolved.name, time.time(), len(steps))
            with self._lock:
                if port in self._runs:
                    return decline("Playback already in progress")
                if run_stop.admitted_at != self._stops or run_stop.stop_asked:
                    log.info("Macro %r not played: a stop came before it started",
                             resolved.name)
                    return decline(STOPPED_BEFORE_START)
                self._runs[port] = run

            def loop() -> None:
                self._playback_loop(resolved.name, run, steps, stop_source, masked, send_command,
                                    progress_callback, complete_callback, read_response, hold,
                                    controls)

            if async_:
                transferred = True
                entered = False

                def run_on_thread():
                    nonlocal entered
                    entered = True
                    loop()

                def finalize():
                    if not entered:
                        self._release(run)
                    if on_exit is not None:
                        on_exit()

                dispatch_owned(
                    lambda target: threading.Thread(target=target, name="macro-playback", daemon=True).start(),
                    run_on_thread, finalize,
                )
            else:
                loop()
            return True

        try:
            started = prepare_and_play()
        except BaseException as original:
            if not transferred and on_exit is not None:
                try:
                    on_exit()
                except BaseException as cleanup_error:
                    raise original from cleanup_error
            raise
        else:
            if not transferred and on_exit is not None:
                on_exit()
            return started

    def admit(self) -> Playback:
        """A stop of its own for a playback asked for now. Take it when the request comes in
        and pass it to :meth:`play`: a stop that comes while the request is checked and the
        macro prepared then keeps the run from starting. It waits for no lock, or a stop could
        pass a request that waits here. The count is compared under the lock in :meth:`play`."""
        return Playback(self._stops)

    def stop_playback(self) -> None:
        """Ask every run to stop after its current step, and keep every playback asked for
        before now from starting. A run that stops still sends its stop steps."""
        with self._lock:
            self._stops += 1
            for run in self._runs.values():
                self._ask_to_stop(run)

    def _ask_to_stop(self, run: MacroRun) -> None:
        run.playback.stopped.set()
        if run.state is RunState.PLAYING:
            run.state = RunState.STOPPING

    def _stop_one(self, run: MacroRun) -> None:
        """Ask *run* alone to stop: STOP ALL came for the port it holds."""
        with self._lock:
            self._ask_to_stop(run)

    @property
    def stop_asked(self) -> bool:
        """Whether a run playing now was asked to stop."""
        with self._lock:
            return any(run.playback.stopped.is_set() for run in self._runs.values())

    def runs(self) -> list[MacroRun]:
        """The runs playing now, then the last :data:`RUNS_KEPT` that ended, newest first."""
        with self._lock:
            return [*self._runs.values(), *self._ended]

    def _release(self, run: MacroRun) -> None:
        with self._lock:
            if self._runs.get(run.port) is run:
                del self._runs[run.port]
            self._ended.appendleft(run)
            run.state = RunState.ENDED

    def _send_stops(self, run: MacroRun, rest: list[PlayStep],
                    send_command: Callable[[str], None], sent: list[int]) -> tuple[str, bool]:
        """Send the stop steps among *rest*, the steps a run that ended early did not send, and
        say which went and which did not, with whether any went. ``""`` when *rest* holds no
        stop step."""
        stops = [step for step in rest if step.stop]
        if not stops:
            return "", False
        with self._lock:
            run.state = RunState.STOPPING
        went: list[int] = []
        failed: list[int] = []
        run.playback.sending_stops = True
        try:
            for step in stops:
                try:
                    send_command(step.command)
                except Exception as exc:
                    log.error("Macro stop step %d was not sent: %s", step.number,
                              type(exc).__name__)
                    failed.append(step.number)
                else:
                    went.append(step.number)
                    sent.append(step.number)
        finally:
            run.playback.sending_stops = False
        others = [step.number for step in rest if step.number not in went + failed]
        return " ".join(words for words in (
            _steps_were("stop step", went, "sent"),
            _steps_were("stop step", failed, "tried but could not be sent"),
            _steps_were("step", others, "not sent")) if words), bool(went)

    def _playback_loop(
        self,
        name: str,
        run: MacroRun,
        steps: list[PlayStep],
        stop_source: StopSource,
        masked: set[int],
        send_command: Callable[[str], None],
        progress: PlaybackProgress | None,
        complete: PlaybackComplete | None,
        read_response: Callable[[float], str] | None,
        hold: Callable[[Callable[[], None]], AbstractContextManager[object]] | None,
        controls: dict[int, str],
    ) -> None:
        """Send *steps*, made from the already variable-resolved snapshot, each verbatim."""
        stopped = run.playback.stopped
        total = len(steps)
        log.info("Macro playback: %s (%d steps)", name, total)
        unverified = 0  # steps that declared expected_response but had no response channel to check
        met = 0  # steps whose check a line read from the board's port met
        sent: list[int] = []  # steps whose send returned
        said = False

        def end(ok: bool, message: str) -> None:
            # Marked before the call: a callback that fails, or is cut, has still been handed the
            # run's end, and gets no second one.
            nonlocal said
            said = True
            run.outcome = RunOutcome(ok, message, tuple(sent), tuple(
                step.number for step in steps if step.number not in sent))
            if complete:
                try:
                    complete(ok, message)
                except Exception as exc:
                    log.error("Macro playback could not show its end: %s", type(exc).__name__)

        def ended_early(last: int, message: str | Callable[[str], str], *,
                        may_have_gone: bool = False) -> None:
            # *last* is the number of the last step tried. Its stop steps follow once anything
            # may have reached the board.
            went = bool(sent) or may_have_gone
            wound, stop_went = (self._send_stops(run, steps[last:], send_command, sent)
                                if went else ("", False))
            stops = wound
            if went and stop_source is StopSource.NONE and last < total:
                stops = f"{wound} {NO_STOP_KNOWN}".strip()
            elif wound and stop_source is StopSource.LABEL:
                # A stop step that was tried and failed is not called sent.
                picked = STOP_FROM_LABEL if stop_went else STOP_TRIED_FROM_LABEL
                stops = f"{wound} {picked}"
            if callable(message):
                message = message("" if wound else _not_sent(last, total))
                end(False, f"{message.rstrip()} {stops}" if stops else message)
            else:
                end(False, f"{message} {stops}" if stops else message)

        def show(index: int, message: str) -> None:
            # What a page shows of a run must not end it: a failing display would leave the
            # board without its stop.
            if progress:
                try:
                    progress(index, total, message)
                except Exception as exc:
                    log.error("Macro playback could not show its progress: %s",
                              type(exc).__name__)

        has_secrets = bool(masked)
        tried = 0  # the number of the last step whose send was begun
        try:
            # A progress message reaches every signed-in tab, so a step is shown as the activity
            # log records the lines of a run, without a password. The board gets it whole.
            shown, removed = lines_without_secrets([step.command for step in steps])
            has_secrets = has_secrets or removed
            for index in masked:
                shown[index] = REMOVED
            with ExitStack() as held:
                if hold is not None:
                    from src.core.device_manager import SendRefused
                    try:
                        held.enter_context(hold(lambda: self._stop_one(run)))
                    except SendRefused as refused:
                        end(False, PORT_NOT_HELD.format(why=refused))
                        return
                try:
                    for step in steps:
                        i = step.number - 1
                        if stopped.is_set():
                            log.info("Macro playback stopped at step %d/%d", i + 1, total)
                            ended_early(i, f"Stopped at step {i + 1}/{total}")
                            return

                        if step.delay > 0 and stopped.wait(timeout=step.delay):
                            ended_early(i, f"Stopped during delay at step {i + 1}/{total}")
                            return

                        show(i, f"Sending: {shown[i]}")
                        # Showing the step takes time, and STOP ALL may come meanwhile.
                        if stopped.is_set():
                            log.info("Macro playback stopped at step %d/%d", i + 1, total)
                            ended_early(i, f"Stopped at step {i + 1}/{total}")
                            return
                        if step.number in controls:
                            log.warning("Macro step %d not sent: its line holds a control "
                                        "character", step.number)
                            ended_early(i, CONTROL_IN_STEP.format(
                                step=step.number, total=total, cause=controls[step.number]))
                            return
                        tried = step.number
                        try:
                            send_command(step.command)
                        except BaseException as exc:
                            log.error("Macro playback send error at step %d: %s", i + 1,
                                      type(exc).__name__)
                            from src.core.action_resolver import _not_written
                            from src.core.device_manager import SendRefused

                            if not isinstance(exc, Exception):
                                # Ctrl+C or the app's exit cut the send. The line may have gone,
                                # so the stop steps still go before the cut goes on.
                                if isinstance(exc, SendRefused) or _not_written(exc):
                                    ended_early(i, f"Send error at step {i + 1}: nothing was sent.")
                                else:
                                    ended_early(i + 1, lambda rest, i=i: STEP_NOT_KNOWN.format(
                                        step=i + 1, total=total, shown=shown[i], rest=rest),
                                        may_have_gone=True)
                                raise
                            # A sender that refused the line because playback was stopped while it
                            # waited for the port: nothing was sent, and the run was stopped.
                            if isinstance(exc, SendRefused) and stopped.is_set():
                                ended_early(i, f"Stopped at step {i + 1}/{total}")
                            # A refusal's words are the app's own and name a port. Any other error's
                            # text may repeat the step, password and all.
                            elif isinstance(exc, SendRefused) and not has_secrets:
                                ended_early(i, f"Send error at step {i + 1}: {exc}")
                            elif isinstance(exc, SendRefused) or _not_written(exc):
                                ended_early(i, f"Send error at step {i + 1}: nothing was sent.")
                            else:
                                ended_early(i + 1, lambda rest, i=i: STEP_NOT_KNOWN.format(
                                    step=i + 1, total=total, shown=shown[i], rest=rest),
                                    may_have_gone=True)
                            return
                        sent.append(step.number)

                        # A mismatch fails playback. Without a reader we can only report the check
                        # as unverified.
                        if step.expect is not None:
                            if read_response is not None:
                                try:
                                    resp = read_response(step.reply_timeout) or ""
                                except Exception as exc:
                                    log.error("Macro playback read error at step %d: %s", i + 1,
                                              type(exc).__name__)
                                    ended_early(i + 1, REPLY_NOT_READ.format(step=i + 1, total=total))
                                    return
                                found = step.expect.search(resp[-REPLY_SEARCHED:],
                                                           stopped.is_set)
                                # A stop that came while the check answered wins over its
                                # answer, a match as much as none.
                                if found is None or stopped.is_set():
                                    log.info("Macro playback stopped at step %d/%d", i + 1, total)
                                    ended_early(i + 1, f"Stopped at step {i + 1}/{total}")
                                    return
                                if not found:
                                    log.info("Macro step %d response did not match", i + 1)
                                    ended_early(i + 1, REPLY_NOT_MET.format(step=i + 1, total=total))
                                    return
                                met += 1
                            else:
                                unverified += 1
                except Exception as exc:
                    # A failure of the app's own between two sends ends the run here, and the
                    # stop steps still go while the port is held.
                    log.error("Macro playback failed: %s", type(exc).__name__,
                              exc_info=not has_secrets)
                    ended_early(tried, "Playback error: "
                                       f"{type(exc).__name__ if has_secrets else exc}")
                    return
                except BaseException as exc:
                    # Ctrl+C or the app's exit cut the run between two sends: its stop steps
                    # still go while the port is held, and the cut goes on.
                    if not said:
                        log.error("Macro playback interrupted: %s", type(exc).__name__)
                        count = len(sent)
                        ended_early(tried, lambda rest: RUN_INTERRUPTED.format(
                            sent=count, total=total, rest=rest))
                    raise

            log.info("Macro playback complete: %s", name)
            show(total, "Playback complete")
            if unverified:
                end(True, f"Playback complete — {unverified} step(s) NOT "
                          "response-verified (no response channel wired)")
            elif met:
                end(True, CHECK_MET_NOT_SURE)
            else:
                end(True, "Playback complete")

        except Exception as exc:
            # The completion callback re-enables Play even when a step's callback fails.
            log.error("Macro playback failed: %s", type(exc).__name__, exc_info=not has_secrets)
            if not said:
                end(False, f"Playback error: {type(exc).__name__ if has_secrets else exc}")
        except BaseException as exc:
            log.error("Macro playback interrupted: %s", type(exc).__name__)
            if not said:
                end(False, RUN_INTERRUPTED.format(sent=len(sent), total=total,
                                                  rest=_not_sent(len(sent), total)))
            raise
        finally:
            self._release(run)

    @staticmethod
    def _substitute_variables(command: str, variables: dict[str, str]) -> str:
        """Replace ``{{VARIABLE}}`` placeholders in a command string.

        Thin back-compat delegator to the module-level :func:`_substitute_variables`, which
        playback now applies once up front via :func:`resolve_macro` (before the arm gate)."""
        return _substitute_variables(command, variables)

    def _resolve_default_macro_path(self, safe_name: str, macro_name: str) -> Path:
        """Default-save path for *safe_name*, rolling over so a DIFFERENT macro that sanitizes to
        the same filename isn't silently clobbered. Re-saving the SAME macro (its stored name
        matches) overwrites in place; a distinct macro gets the next free ``name-N`` sibling."""
        n = 0
        while True:
            cand = (self.macros_dir / f"{safe_name}.json" if n == 0
                    else self.macros_dir / f"{safe_name}-{n}.json")
            if not cand.exists():
                return cand
            try:
                existing = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(existing, dict) and existing.get("name") == macro_name:
                    return cand
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                pass  # unreadable/foreign file -> don't clobber it; try the next sibling
            n += 1

    def save_macro(self, macro: Macro, path: str | Path | None = None) -> Path:
        """Save a macro to a JSON file.

        Args:
            macro: The Macro to save.
            path: Explicit file path. If None, saves to the macros directory
                  using the macro name as filename.

        Returns:
            Path to the saved file.

        Raises:
            MacroInvalid: The macro breaks a rule a saved macro keeps; nothing is written.
        """
        # A file the app writes is one it can load and list again.
        _checked({**macro.to_dict()}, macro.name or "This macro")
        if path is None:
            safe_name = file_stem(macro.name)
            # With the container enabled, a locked gate or failed save must never leave a
            # plaintext recording. Only explicit exports and saves with the container off use
            # plain JSON.
            from src.security import secure_store
            if secure_store.enabled():
                if not secure_store.available():
                    raise RuntimeError(
                        "Secure container is enabled but locked — unlock the access gate to save "
                        "this macro (refusing to write it as plaintext)."
                    )
                p = secure_store.save("macros", safe_name, macro.to_dict())
                log.info("Macro saved to secure container: %s -> %s", macro.name, p)
                return p
            path = self._resolve_default_macro_path(safe_name, macro.name)
        else:
            path = Path(path)

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(macro.to_dict(), indent=2),
            encoding="utf-8",
        )
        log.info("Macro saved: %s -> %s", macro.name, path)
        return path

    def load_macro(self, path: str | Path) -> Macro:
        """Load a macro from a JSON file.

        Args:
            path: Path to the macro JSON file.

        Returns:
            The loaded Macro object.

        Raises:
            FileNotFoundError: If the file does not exist.
            json.JSONDecodeError: If the file is not valid JSON.
            MacroInvalid: The file is no valid macro; its words name the file and the step.
        """
        # Never retry a failed container authentication as plain JSON.
        from src.security import secure_store
        if secure_store.is_container_path(path):
            data = secure_store.load_file(path)
            if data is None:
                raise FileNotFoundError(f"Secure container is locked or entry missing: {path}")
        else:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        _checked(data, Path(path).name)
        original = Macro.from_dict(data)
        macro = original.with_inputs()
        if original != macro:
            log.warning(LEGACY_WARNING)
        log.info("Macro loaded: %s (%d steps)", macro.name, len(macro.steps))
        return macro

    def list_saved_macros(self) -> list[dict[str, Any]]:
        """List all macros saved in the macros directory.

        Returns:
            List of dicts with keys: name, path, step_count, protocol, created_at.
        """
        macros = []
        if self.macros_dir.is_dir():
            for f in sorted(self.macros_dir.glob("*.json")):
                if f.name.startswith("."):
                    continue  # skip metadata dotfiles (e.g. the .seeded.json seed ledger)
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if not _playable(data, f.name):
                        continue
                    steps = data.get("steps")
                    macros.append({
                        "name": data.get("name", f.stem),
                        "path": str(f),
                        "step_count": len(steps) if isinstance(steps, list) else 0,
                        "protocol": data.get("device_protocol", ""),
                        "created_at": data.get("created_at", ""),
                        "secured": False,
                    })
                except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                    # A single file with invalid UTF-8 must not hide the other macros.
                    continue
        # Macros saved while the secure container was active (only listable while unlocked).
        try:
            from src.security import secure_store
            for name in secure_store.list_names("macros"):
                try:
                    data = secure_store.load("macros", name)
                except Exception:
                    continue
                if not data or not _playable(data, name):
                    continue
                steps = data.get("steps")
                macros.append({
                    "name": data.get("name", name),
                    "path": str(secure_store.entry_path("macros", name)),
                    "step_count": len(steps) if isinstance(steps, list) else 0,
                    "protocol": data.get("device_protocol", ""),
                    "created_at": data.get("created_at", ""),
                    "secured": True,
                })
        except Exception:
            log.debug("Secure-container macro listing skipped", exc_info=True)
        return macros

    def delete_macro(self, path: str | Path) -> bool:
        """Delete a saved macro file.

        Returns:
            True if the file was deleted, False if it didn't exist.
        """
        path = Path(path)
        if not path.exists():
            return False
        # Overwrite container entries before unlinking as a best effort to limit recovery.
        try:
            from src.security import secure_store
            if secure_store.is_container_path(path):
                from src.security.physical_key import _secure_delete
                _secure_delete(path)
                log.info("Secured macro deleted: %s", path)
                return True
        except Exception:
            log.exception("Secure macro delete failed; falling back to unlink")
        path.unlink()
        log.info("Macro deleted: %s", path)
        return True
