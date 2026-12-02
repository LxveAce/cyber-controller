"""Macro recorder — record and replay sequences of serial commands."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.core.command_secrets import without_secrets

log = logging.getLogger(__name__)

_DEFAULT_MACROS_DIR = Path.home() / ".cyber-controller" / "macros"

# Variable placeholders supported in macros
_VARIABLE_PATTERN = re.compile(r"\{\{(\w+)\}\}")

# Bundled starter macros: shipped as ``cc_*.json`` under ``src/core/default_macros`` and seeded into
# the user's macros dir on first run (see ``seed_default_macros``). Resolved via ``resource_path``
# so it works in a dev checkout and a PyInstaller build alike (bundled with a matching dest). The
# ledger records which builtins were seeded so one the user deletes is NOT re-created.
_SEEDED_LEDGER = ".seeded.json"


def _builtin_macros_dir() -> Path:
    """Absolute path to the bundled ``cc_*.json`` starter macros (frozen-safe)."""
    from src.core.resources import resource_path
    return resource_path("src", "core", "default_macros")


def _substitute_variables(command: str, variables: dict[str, str]) -> str:
    """Replace ``{{VARIABLE}}`` placeholders in *command* using *variables*.

    Single pass (a substituted value is never re-scanned, so a value that itself contains
    ``{{X}}`` can't trigger recursive expansion). A present-but-non-string value is coerced with
    ``str()`` so a malformed substitution (e.g. an int/None slipped in by a caller) still resolves
    and classifies rather than raising ``TypeError`` — this runs synchronously inside ``play()``
    before the playback thread starts, so an unhandled error here would escape to the UI slot, not
    just wedge the daemon thread. An unknown placeholder is left verbatim (not silently dropped)."""
    def replacer(match: re.Match) -> str:
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        return match.group(0)
    return _VARIABLE_PATTERN.sub(replacer, command)


def resolve_macro(macro: Macro, variables: dict[str, str] | None) -> Macro:
    """Return a DETACHED copy of *macro* with each step's ``{{VARIABLE}}`` placeholders resolved.

    The consent invariant is that the exact strings that will be transmitted are the strings that
    get classified (:func:`is_offensive_macro`) and shown for confirmation. Classifying the raw
    template instead let a benign-looking ``{{ACTION}}`` expand to ``attack -d -t all`` at send time
    AFTER the arm gate had already passed. Resolving once, up front, into an immutable snapshot
    closes that gap: name / description / device_protocol / created_at are preserved (so the
    protocol-aware classifier and the ``[TEMPLATE`` / ``-attack`` heuristics still fire and the
    display name is intact), only the step commands are expanded. The returned macro is independent
    of the caller's ``variables`` dict, so a later mutation of that dict cannot change what was
    classified/confirmed vs. what is sent (no substitution race, no double substitution)."""
    resolved_vars = variables or {}
    steps = [
        MacroStep(
            command=_substitute_variables(step.command, resolved_vars),
            delay_ms=step.delay_ms,
            expected_response=step.expected_response,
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
        for name in _VARIABLE_PATTERN.findall(step.command):
            if name not in missing and not str(supplied.get(name, "")).strip():
                missing.append(name)
    return missing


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
        *(safety.command_danger(step.command.strip(), firmware, relayed) for step in macro.steps),
    )


def is_offensive_macro(macro: Macro) -> bool:
    """True if a macro transmits or can disrupt, read with the macro's own protocol. This is the
    engine's play-time arm gate and the list badge. A caller that knows the port the macro will
    run on asks :func:`macro_danger` with that port's firmware instead."""
    return bool(macro_danger(macro, macro.device_protocol))


#: Clamp ceiling for a step delay (1 hour). A hand-edited macro could carry an absurd delay_ms that would
#: otherwise wedge playback in an effectively unbounded interruptible-sleep.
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
    """A single step in a macro sequence.

    Attributes:
        command: The serial command to send.
        delay_ms: Milliseconds to wait before sending (relative to previous step).
        expected_response: Optional regex pattern to match in the device response.
    """

    command: str
    delay_ms: int = 0
    expected_response: str = ""


@dataclass
class Macro:
    """A recorded sequence of serial commands.

    Attributes:
        name: Human-readable macro name.
        description: What this macro does.
        steps: Ordered list of MacroStep objects.
        created_at: ISO-8601 creation timestamp (UTC).
        device_protocol: Protocol the macro was recorded for (e.g. 'marauder').
    """

    name: str
    description: str = ""
    steps: list[MacroStep] = field(default_factory=list)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    device_protocol: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain dict for JSON storage."""
        return {
            "name": self.name,
            "description": self.description,
            "steps": [asdict(s) for s in self.steps],
            "created_at": self.created_at,
            "device_protocol": self.device_protocol,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Macro:
        """Deserialize from a dict. Macro JSON is hand-editable, so each step's delay_ms is coerced to a
        sane non-negative int here — a string/None/huge/negative delay would otherwise crash or hang playback."""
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


# Playback callback types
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
        self._stop_playback = threading.Event()

        # Recording state
        self._record_steps: list[MacroStep] = []
        self._record_port: str = ""
        self._record_protocol: str = ""
        self._last_timestamp: float = 0.0
        #: Commands the current or last recording left out because it already held MAX_STEPS.
        self.recording_dropped = 0

    # ── First-run seeding of bundled starter macros ──────────────────

    def seed_default_macros(self, source_dir: Path | None = None) -> list[Path]:
        """Seed bundled starter macros into the macros dir on first run (never clobbering).

        For each bundled ``cc_*.json`` builtin: write it into ``macros_dir`` ONLY if a file of that
        name does not already exist AND it is not recorded in the ``.seeded.json`` ledger. So a user
        macro is never overwritten, and a builtin the user deletes stays deleted (its filename stays
        in the ledger, so it is not resurrected on the next launch). Builtins are public, non-
        sensitive templates and are always written as plaintext to ``macros_dir`` — never into the
        secure container. Nothing transmits: seeding only writes files.

        Returns the list of files newly written this call (empty if all builtins are already present
        or previously seeded-then-deleted).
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
                continue  # user has one there OR user deleted a builtin we already seeded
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
            return set()  # invalid UTF-8 / bad JSON -> treat as unseeded (safe re-seed), never crash start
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

    # ── Recording ────────────────────────────────────────────────────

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
        """Record a single command during an active recording session. Returns True when the
        command became a step.

        The delay is the time since the previous command. The first step has none: the time a
        person took to send the first command is not part of the macro. A recording that
        already holds ``MAX_STEPS`` takes no more and counts the command as dropped.

        Args:
            command: The command string that was sent.
            port: Where it was sent. When given, a command sent to a port other than the one
                being recorded is left out.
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
            step = MacroStep(command=command, delay_ms=delay_ms)
            self._record_steps.append(step)
        log.debug("Macro recorded: %s (delay=%dms)", without_secrets(command)[0], delay_ms)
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
        log.info(
            "Macro recording stopped: %s (%d steps)",
            name, len(macro.steps),
        )
        return macro

    # ── Playback ─────────────────────────────────────────────────────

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
        """
        from src.core.lifecycle import dispatch_owned

        transferred = False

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

            # Resolve variables into a DETACHED snapshot BEFORE the arm gate so classification and
            # transmission act on the exact expanded strings. Classifying the raw template let a benign-
            # looking ``{{ACTION}}`` pass the gate then expand to ``attack -d -t all`` at send time; the
            # snapshot closes that. Substitution happens exactly once here (not again per step), and the
            # snapshot is independent of the caller's dict, so no later mutation can change what is sent
            # vs. what was gated.
            resolved = resolve_macro(macro, variables)

            # Play-time arm gate, ENFORCED IN THE ENGINE (not just one UI): a transmitting/offensive
            # macro must be explicitly armed by the caller — else refuse. Previously only the Qt tab
            # gated this, so `--ui tk` (or any other caller) replayed attack templates with NO
            # confirmation. This is a confirm gate, never a hard block: the caller's arm IS the
            # always-available "Yes, proceed".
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
                self._playing = True
                self._stop_playback.clear()

            # The playback loop transmits the already-resolved snapshot; variables were applied once
            # above, so no per-step re-substitution happens (no double expansion).
            if async_:
                transferred = True
                entered = False

                def run():
                    nonlocal entered
                    entered = True
                    self._playback_loop(resolved, send_command, speed_multiplier,
                                        progress_callback, complete_callback, read_response)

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
                    resolved, send_command, speed_multiplier,
                    progress_callback, complete_callback, read_response,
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

    def stop_playback(self) -> None:
        """Request playback to stop after the current step."""
        self._stop_playback.set()

    def _playback_loop(
        self,
        macro: Macro,
        send_command: Callable[[str], None],
        speed: float,
        progress: PlaybackProgress | None,
        complete: PlaybackComplete | None,
        read_response: Callable[[float], str] | None = None,
    ) -> None:
        """Internal playback loop. *macro* is the already variable-resolved snapshot from
        :func:`resolve_macro`, so each ``step.command`` is transmitted verbatim (no re-substitution)."""
        total = len(macro.steps)
        log.info("Macro playback: %s (%d steps, speed=%.1fx)", macro.name, total, speed)
        unverified = 0  # steps that declared expected_response but had no response channel to check
        met = 0  # steps whose check a line read from the board's port met

        try:
            for i, step in enumerate(macro.steps):
                if self._stop_playback.is_set():
                    log.info("Macro playback stopped at step %d/%d", i + 1, total)
                    if complete:
                        complete(False, f"Stopped at step {i + 1}/{total}")
                    return

                # Apply delay (skip for the first step)
                if i > 0 and step.delay_ms > 0:
                    delay = step.delay_ms / 1000.0
                    if speed > 0:
                        delay /= speed
                    # Use stop event for interruptible sleep
                    if self._stop_playback.wait(timeout=delay):
                        if complete:
                            complete(False, f"Stopped during delay at step {i + 1}/{total}")
                        return

                # Commands were variable-resolved once in resolve_macro() before the arm gate; send
                # the exact classified string (never re-substitute here).
                cmd = step.command

                # Send command
                if progress:
                    progress(i, total, f"Sending: {cmd}")
                try:
                    send_command(cmd)
                except Exception as exc:
                    log.error("Macro playback send error at step %d: %s", i + 1, exc)
                    if complete:
                        complete(False, f"Send error at step {i + 1}: {exc}")
                    return

                # Response verification: a step may declare `expected_response` (a regex the
                # device's reply must match). If a read_response channel is wired, actually check
                # it and FAIL the playback on a mismatch — never map an unverified/failed step to
                # success. Without a channel the check cannot be performed, so count it and report
                # it honestly at the end rather than silently claiming a match (verify-never-fake).
                pattern = (step.expected_response or "").strip()
                if pattern:
                    if read_response is not None:
                        try:
                            resp = read_response(_RESPONSE_TIMEOUT_S / (speed or 1.0)) or ""
                        except Exception as exc:  # a reader failure is a real, honest failure
                            log.error("Macro playback read error at step %d: %s", i + 1, exc)
                            if complete:
                                complete(False, f"Response read error at step {i + 1}: {exc}")
                            return
                        if not re.search(pattern, resp):
                            log.info("Macro step %d response did not match %r", i + 1, pattern)
                            if complete:
                                complete(
                                    False,
                                    f"step {i + 1}/{total}: response did not match {pattern!r}",
                                )
                            return
                        met += 1
                    else:
                        unverified += 1

            log.info("Macro playback complete: %s", macro.name)
            if progress:
                progress(total, total, "Playback complete")
            if complete:
                if unverified:
                    complete(True, f"Playback complete — {unverified} step(s) NOT "
                                   "response-verified (no response channel wired)")
                elif met:
                    complete(True, CHECK_MET_NOT_SURE)
                else:
                    complete(True, "Playback complete")

        except Exception as exc:
            # Any unexpected playback error (e.g. a malformed step surviving from a hand-edited macro) MUST
            # still notify the caller — otherwise this daemon thread dies silently and the UI's Play button
            # stays disabled forever ("Playing…" wedged). Route it through the completion callback.
            log.exception("Macro playback failed: %s", macro.name)
            if complete:
                complete(False, f"Playback error: {exc}")
        finally:
            with self._lock:
                self._playing = False

    @staticmethod
    def _substitute_variables(command: str, variables: dict[str, str]) -> str:
        """Replace ``{{VARIABLE}}`` placeholders in a command string.

        Thin back-compat delegator to the module-level :func:`_substitute_variables`, which
        playback now applies once up front via :func:`resolve_macro` (before the arm gate)."""
        return _substitute_variables(command, variables)

    # ── Persistence ──────────────────────────────────────────────────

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
                    return cand  # same macro -> overwrite/update in place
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
            # Internal save. When the secure container is ENABLED the recorded session MUST be
            # encrypted at rest — we never silently fall back to a plaintext file (that would leak a
            # session the user chose to protect, SEC-B1). If the gate is locked or the encrypted save
            # errors, surface it. When the container is OFF, a plaintext JSON save is the intended
            # behaviour. Explicit-path saves (exports the user chose to write elsewhere) stay plaintext.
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
        # Secure-container entries (a .enc file under the container dir) decrypt via the gate key;
        # a tamper/auth failure propagates (fail-closed) rather than being silently retried as JSON.
        from src.security import secure_store
        if secure_store.is_container_path(path):
            data = secure_store.load_file(path)
            if data is None:
                raise FileNotFoundError(f"Secure container is locked or entry missing: {path}")
            macro = Macro.from_dict(data)
            log.info("Macro loaded from secure container: %s (%d steps)", macro.name, len(macro.steps))
            return macro

        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        macro = Macro.from_dict(data)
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
                        continue  # valid JSON but not a macro object (e.g. a bare array) — skip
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
                    # UnicodeDecodeError (invalid UTF-8 in one file) must be caught too, or a single bad
                    # file in the macros dir crashes the entire listing and hides every other macro.
                    continue
        # Macros saved while the secure container was active (only listable while unlocked).
        try:
            from src.security import secure_store
            for name in secure_store.list_names("macros"):
                try:
                    data = secure_store.load("macros", name)
                except Exception:
                    continue  # tampered/unreadable entry — skip from the listing
                if not data or not isinstance(data, dict):
                    continue  # empty/unreadable or not a macro object — skip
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
        # Container entries get a best-effort secure delete (overwrite then unlink) so a deleted
        # recorded session leaves no recoverable plaintext-adjacent trace.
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
