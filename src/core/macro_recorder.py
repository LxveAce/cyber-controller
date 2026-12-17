"""Record and replay sequences of serial commands."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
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

log = logging.getLogger(__name__)

_DEFAULT_MACROS_DIR = Path.home() / ".cyber-controller" / "macros"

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

    @property
    def stop_asked(self) -> bool:
        return self.stopped.is_set()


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
REPLY_NOT_MET = ("Step {step} of {total}: the reply did not match what this step expects. "
                 "The macro stopped here.")

#: How a run ends when the reply to a step could not be read. The error's text can repeat the
#: step, so only its kind goes to the log.
REPLY_NOT_READ = "Step {step} of {total}: the reply could not be read. The macro stopped here."

#: How a run ends when Ctrl+C, the app's exit or another exception that is no error cut it
#: between sends. A step whose send returned is counted as sent, not as done by the board.
RUN_INTERRUPTED = ("The macro was interrupted. Steps sent: {sent} of {total}. {rest}Check the "
                   "board before you play the macro again.")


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
        self.macros_dir = macros_dir or _DEFAULT_MACROS_DIR
        self.macros_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._recording = False
        self._playing = False
        # Each stop counts up. A playback asked for before a stop does not start after it.
        self._stops = 0
        self._playback = Playback(0)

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
        return self._playing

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
    ) -> bool:
        """Replay a macro's commands. Returns True when playback started, False when it was
        declined (a placeholder has no value, the macro is not armed, or another is playing).
        A declined playback sends nothing and reports why through *complete_callback*.

        Args:
            macro: The Macro to replay.
            send_command: Callable that sends a command string to the device.
            speed_multiplier: Time scaling factor (2.0 = double speed).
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
        """
        from src.core.lifecycle import dispatch_owned

        transferred = False
        run_stop = playback if playback is not None else self.admit()

        def prepare_and_play() -> bool:
            nonlocal transferred
            # An unfilled placeholder would go to the device as literal text, and the steps after it
            # would still run against whatever the device already had selected.
            missing = missing_variables(macro, variables)
            if missing:
                if complete_callback:
                    complete_callback(
                        False,
                        f"This macro needs a value for {', '.join(missing)} before it can run.",
                    )
                return False

            # A placeholder can expand to a command that needs arming. Resolve once into a
            # private snapshot so later edits cannot change what the gate approved.
            resolved = resolve_macro(macro, variables)
            masked = {
                i for i, step in enumerate(macro.steps)
                if _GENERATED_INPUT.search(step.command)
                or _GENERATED_INPUT.search(step.expected_response)
            }

            if has_removed_step(resolved):
                if complete_callback:
                    complete_callback(False, REMOVED_STEP_MESSAGE)
                return False

            # Every caller must explicitly arm a transmitting or offensive macro. Check here
            # because some callers have no confirmation dialog.
            if is_offensive_macro(resolved) and not armed:
                log.warning("Refusing to play offensive macro %r: not armed", resolved.name)
                if complete_callback:
                    complete_callback(
                        False,
                        "Macro not armed — a transmitting/offensive macro needs arm "
                        "confirmation before playback.",
                    )
                return False

            with self._lock:
                if self._playing:
                    if complete_callback:
                        complete_callback(False, "Playback already in progress")
                    return False
                if run_stop.admitted_at != self._stops or run_stop.stop_asked:
                    log.info("Macro %r not played: a stop came before it started",
                             resolved.name)
                    if complete_callback:
                        complete_callback(False, STOPPED_BEFORE_START)
                    return False
                self._playing = True
                self._playback = run_stop

            if async_:
                transferred = True
                entered = False

                def run():
                    nonlocal entered
                    entered = True
                    self._playback_loop(resolved, masked, send_command, speed_multiplier,
                                        progress_callback, complete_callback, read_response,
                                        run_stop.stopped)

                def finalize():
                    if not entered:
                        with self._lock:
                            self._playing = False
                    if on_exit is not None:
                        on_exit()

                dispatch_owned(
                    lambda target: threading.Thread(target=target, name="macro-playback", daemon=True).start(),
                    run, finalize,
                )
            else:
                self._playback_loop(
                    resolved, masked, send_command, speed_multiplier,
                    progress_callback, complete_callback, read_response, run_stop.stopped,
                )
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
        macro prepared then keeps the run from starting."""
        with self._lock:
            return Playback(self._stops)

    def stop_playback(self) -> None:
        """Request playback to stop after the current step, and keep every playback asked for
        before now from starting."""
        with self._lock:
            self._stops += 1
            self._playback.stopped.set()

    @property
    def stop_asked(self) -> bool:
        """Whether the playback now running, or the last one, was asked to stop. A sender asks
        its own :class:`Playback` under the port's write lock right before a step's line
        (``send_text``'s *unless*)."""
        return self._playback.stop_asked

    def _playback_loop(
        self,
        macro: Macro,
        masked: set[int],
        send_command: Callable[[str], None],
        speed: float,
        progress: PlaybackProgress | None,
        complete: PlaybackComplete | None,
        read_response: Callable[[float], str] | None = None,
        stopped: threading.Event | None = None,
    ) -> None:
        """Internal playback loop. *macro* is the already variable-resolved snapshot from
        :func:`resolve_macro`, so each ``step.command`` is transmitted verbatim (no re-substitution).
        *stopped* is this playback's own stop."""
        stopped = stopped if stopped is not None else self._playback.stopped
        total = len(macro.steps)
        log.info("Macro playback: %s (%d steps, speed=%.1fx)", macro.name, total, speed)
        unverified = 0  # steps that declared expected_response but had no response channel to check
        met = 0  # steps whose check a line read from the board's port met
        sent = 0  # steps whose send returned
        said = False

        def end(ok: bool, message: str) -> None:
            # Marked before the call: a callback that fails, or is cut, has still been handed the
            # run's end, and gets no second one.
            nonlocal said
            said = True
            if complete:
                try:
                    complete(ok, message)
                except Exception as exc:
                    log.error("Macro playback could not show its end: %s", type(exc).__name__)

        has_secrets = bool(masked)
        try:
            # A progress message reaches every signed-in tab, so a step is shown as the activity
            # log records the lines of a run, without a password. The board gets it whole.
            shown, removed = lines_without_secrets([step.command for step in macro.steps])
            has_secrets = has_secrets or removed
            for index in masked:
                shown[index] = REMOVED
            for i, step in enumerate(macro.steps):
                if stopped.is_set():
                    log.info("Macro playback stopped at step %d/%d", i + 1, total)
                    end(False, f"Stopped at step {i + 1}/{total}")
                    return

                if i > 0 and step.delay_ms > 0:
                    delay = step.delay_ms / 1000.0
                    if speed > 0:
                        delay /= speed
                    if stopped.wait(timeout=delay):
                        end(False, f"Stopped during delay at step {i + 1}/{total}")
                        return

                # Send the exact string the gate classified. Never expand variables again
                # here.
                cmd = step.command

                if progress:
                    progress(i, total, f"Sending: {shown[i]}")
                # Showing the step takes time, and STOP ALL may come meanwhile.
                if stopped.is_set():
                    log.info("Macro playback stopped at step %d/%d", i + 1, total)
                    end(False, f"Stopped at step {i + 1}/{total}")
                    return
                try:
                    send_command(cmd)
                except BaseException as exc:
                    log.error("Macro playback send error at step %d: %s", i + 1,
                              type(exc).__name__)
                    from src.core.action_resolver import _not_written
                    from src.core.device_manager import SendRefused

                    # A sender that refused the line because playback was stopped while it
                    # waited for the port: nothing was sent, and the run was stopped.
                    if isinstance(exc, SendRefused) and stopped.is_set():
                        end(False, f"Stopped at step {i + 1}/{total}")
                    # A refusal's words are the app's own and name a port. Any other error's
                    # text may repeat the step, password and all.
                    elif isinstance(exc, SendRefused) and not has_secrets:
                        end(False, f"Send error at step {i + 1}: {exc}")
                    elif isinstance(exc, SendRefused) or _not_written(exc):
                        end(False, f"Send error at step {i + 1}: nothing was sent.")
                    else:
                        end(False, STEP_NOT_KNOWN.format(step=i + 1, total=total, shown=shown[i],
                                                         rest=_not_sent(i + 1, total)))
                    # Ctrl+C or the app's exit cut the send: the step is told, and the cut goes on.
                    if not isinstance(exc, Exception):
                        raise
                    return
                sent += 1

                # A mismatch fails playback. Without a reader we can only report the check as
                # unverified.
                pattern = (step.expected_response or "").strip()
                if pattern:
                    if read_response is not None:
                        try:
                            resp = read_response(_RESPONSE_TIMEOUT_S / (speed or 1.0)) or ""
                        except Exception as exc:
                            log.error("Macro playback read error at step %d: %s", i + 1,
                                      type(exc).__name__)
                            end(False, REPLY_NOT_READ.format(step=i + 1, total=total))
                            return
                        if not re.search(pattern, resp):
                            log.info("Macro step %d response did not match", i + 1)
                            end(False, REPLY_NOT_MET.format(step=i + 1, total=total))
                            return
                        met += 1
                    else:
                        unverified += 1

            log.info("Macro playback complete: %s", macro.name)
            if progress:
                progress(total, total, "Playback complete")
            if unverified:
                end(True, f"Playback complete — {unverified} step(s) NOT "
                          "response-verified (no response channel wired)")
            elif met:
                end(True, CHECK_MET_NOT_SURE)
            else:
                end(True, "Playback complete")

        except Exception as exc:
            # The completion callback re-enables Play even when a malformed step stops the
            # worker.
            log.error("Macro playback failed: %s", type(exc).__name__, exc_info=not has_secrets)
            end(False, f"Playback error: {type(exc).__name__ if has_secrets else exc}")
        except BaseException as exc:
            log.error("Macro playback interrupted: %s", type(exc).__name__)
            if not said:
                end(False, RUN_INTERRUPTED.format(sent=sent, total=total,
                                                  rest=_not_sent(sent, total)))
            raise
        finally:
            with self._lock:
                self._playing = False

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
        """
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
        """
        # Never retry a failed container authentication as plain JSON.
        from src.security import secure_store
        if secure_store.is_container_path(path):
            data = secure_store.load_file(path)
            if data is None:
                raise FileNotFoundError(f"Secure container is locked or entry missing: {path}")
        else:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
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
                    if not isinstance(data, dict):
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
                if not data or not isinstance(data, dict):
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
