"""Dead Man's Switch authentication flow.

Detects when a connected device prompts for a DMS password and coordinates
the auth challenge across headed/headless modes.
"""

import hashlib
import hmac
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from src.core.serial_handler import _CappedLine

log = logging.getLogger(__name__)

# GateInput_serial.cpp (SPEC §5-6) uses the suicide-gate prefix. BOOTGATE, SM_AUTH and DMS are
# compatibility aliases. Polling SM_STATUS or SM_INFO also produces SM>{...} status JSON. It
# must never trigger a password send.
AUTH_PATTERNS = [
    re.compile(r"suicide-gate\s*:\s*enter", re.IGNORECASE),
    re.compile(r"BOOTGATE[:\s]*enter\s*password", re.IGNORECASE),
    re.compile(r"SM_AUTH_REQ", re.IGNORECASE),
    re.compile(r"DMS[:\s]*password\s*required", re.IGNORECASE),
    re.compile(r"\[LOCKED\]\s*Enter\s*password", re.IGNORECASE),
]

AUTH_SUCCESS_PATTERNS = [
    # The boot gate boots directly on success (GATE_PASS). Explicit unlock messages are aliases
    # for other firmware.
    re.compile(r"BOOTGATE[:\s]*unlocked", re.IGNORECASE),
    re.compile(r"SM_AUTH_OK", re.IGNORECASE),
    re.compile(r"DMS[:\s]*authenticated", re.IGNORECASE),
]

AUTH_FAIL_PATTERNS = [
    re.compile(r"suicide-gate\s*:\s*wrong", re.IGNORECASE),
    re.compile(r"suicide-gate\s*:\s*locked", re.IGNORECASE),
    re.compile(r"attempts?\s*left[:\s]*(\d{1,20})(?!\d)", re.IGNORECASE),
    re.compile(r"BOOTGATE[:\s]*denied", re.IGNORECASE),
    re.compile(r"SM_AUTH_FAIL", re.IGNORECASE),
    re.compile(r"DMS[:\s]*wrong\s*password", re.IGNORECASE),
    re.compile(r"attempts?\s*remaining[:\s]*(\d{1,20})(?!\d)", re.IGNORECASE),
]

#: What a line can say about the gate.
PROMPT, REFUSED, UNLOCKED, ERASE_ASKED = "prompt", "refused", "unlocked", "erase-asked"
NOT_SURE = "not-sure"

# The Dead Man's Switch gate begins every line it prints so, after blanks
# (GateInput_serial.cpp:131, :153-278, :327, :369, :374).
_GATE_OWN = re.compile(r"\s*(?:suicide-gate\s*:|SM>)", re.IGNORECASE)

# After `wipe`, or a line the gate reads as `wipe`, it asks for the password once more. The right
# password then erases the board, with or without `unlock` in front (GateInput_serial.cpp, 320
# to 352, firmware 1.0.0).
_ERASE_ASKED = re.compile(
    r"suicide-gate\s*:\s*\S?wipe\S?\s+requires\s+the\s+password", re.IGNORECASE)

# The failure patterns that capture a number read the attempt count out of a refusal. On their own
# ("attempts left: 3") they are not the gate speaking: other firmware prints such lines too.
_COUNTS = [pattern for pattern in AUTH_FAIL_PATTERNS if pattern.groups]
_REFUSALS = [pattern for pattern in AUTH_FAIL_PATTERNS if not pattern.groups]

# Lines the gate prints that decide nothing: its own unrecognised chatter and the status JSON.
# After an unlock its words anywhere in a line keep the gate; with no unlock waiting a line is
# the gate's own only when it begins so (_GATE_OWN), since a scan row can hold any name.
_GATE_CHATTER = re.compile(r"suicide-gate\s*:|^\s*SM>", re.IGNORECASE)

# A line of an LxveNode base's own (lxvenode_main.c:105, :188). The base prints it whatever the
# board behind it does, so it says nothing of a gate there.
_NODE_FRAME = re.compile(r"\s*LX(?:VE)?NODE/\d{1,20}\s+\w+\b")
_NODE_RX_FRAME = re.compile(r"\s*LX(?:VE)?NODE/\d{1,20}\s+rx\b")
_NODE_LIKE = re.compile(r"\s*LX(?:VE)?NODE/", re.IGNORECASE)

#: What the watch keeps when ordinary output lifted a gate with no unlock waiting for its answer.
#: The gate prints nothing after its prompt until a line is typed (GateInput_serial.cpp:72-99,
#: BootGate.cpp:212-221).
LIFTED_UNTYPED = (
    "{port} printed ordinary output after the Dead Man's Switch prompt, with nothing typed. A "
    "gate prints nothing until it is typed into, so {port} is not waiting at it. A device nearby "
    "may have sent that prompt as a name.")

# The kinds of line only a board at its gate prints.
_GATE_SPEAKS = (PROMPT, REFUSED, ERASE_ASKED)

#: How many wrong passwords a gate takes before it erases the board, as far as the app knows
#: without the gate's own status: its default, and the least it can be set to (deadmans-switch
#: 863bf3a, SPEC.md:143, :175-177).
MOST_WRONG = "2 by default, or as few as 1"

#: What the port's other readers get in place of a password sent on this connection.
REMOVED = "[removed]"


class GateNotShowing(Exception):
    """An unlock found the gate already lifted. Nothing was written."""


class EraseAsked(Exception):
    """An unlock found the gate asking to confirm an erase. Nothing was written."""


@dataclass(frozen=True)
class RelayGateMemory:
    erase_asked: bool
    prompt: str
    notice: str
    attempts_left: int | None


def unlock_line(password: str, said: str) -> str:
    """The line that answers a gate with *password*. *said* is the gate's last line.

    The Dead Man's Switch gate takes the password bare or after ``unlock``. Bare, it reads a
    password that begins with ``sm_`` or with ``wipe`` as a command, and both ask to erase the
    board (GateInput_serial.cpp, 305 to 321). After ``unlock`` the line is only ever a password.
    No firmware is known to print the other prompts, so they get the bare password as before."""
    return f"unlock {password}" if _GATE_OWN.match(said) else password


class _Echo:
    """Recognise the unlock command and redact its password without keeping either as text."""

    def __init__(self, password: str, command: str) -> None:
        self._key = os.urandom(16)
        trimmed = password.strip()
        forms = {password, trimmed} - {""}
        self._prints = tuple((len(form), self._of(form)) for form in
                             sorted(forms, key=len, reverse=True))
        self._short = len(trimmed) <= 3
        commands = {command, command.strip()}
        self._commands = {(len(item), self._of(item)) for item in commands}
        self._marked_commands = {
            (len(item) + 1, self._of("#" + item)) for item in commands}

    def _of(self, text: str) -> bytes:
        return hashlib.blake2b(
            text.encode("utf-8", "surrogatepass"), key=self._key, digest_size=16).digest()

    def _starts(self, line: str):
        """Every place in *line* where a password form starts, longest first."""
        for start in range(len(line)):
            for size, fingerprint in self._prints:
                if start + size <= len(line) and hmac.compare_digest(
                        self._of(line[start:start + size]), fingerprint):
                    yield start, size

    def in_line(self, line: str) -> bool:
        return next(self._starts(line), None) is not None

    def is_echo(self, line: str) -> bool:
        text = line.strip()
        if (len(text), self._of(text)) in self._commands:
            return True
        return any(
            len(text) >= size and hmac.compare_digest(
                self._of(text[-size:]), fingerprint)
            for size, fingerprint in self._marked_commands
        )

    def blocks_lift(self, line: str) -> bool:
        return not self._short and self.in_line(line)

    def removed(self, line: str) -> str:
        """Replace a long password wherever it stands, or a short one in its command echo."""
        if self._short and not self.is_echo(line):
            return line
        parts, end = [], 0
        for start, size in self._starts(line):
            if start >= end:
                parts += (line[end:start], REMOVED)
                end = start + size
        return "".join(parts) + line[end:] if parts else line


def gate_line(line: str) -> Optional[str]:
    """Classify a serial line: :data:`PROMPT`, :data:`UNLOCKED`, :data:`REFUSED`,
    :data:`ERASE_ASKED`, or ``None`` when the line is not the gate asking for or answering a
    password.

    The gate speaks at the start of a line. A scan result that merely carries the same words
    further in (a nearby network can be named anything) is not the gate."""
    text = line.strip()
    for kind, patterns in (
        (ERASE_ASKED, [_ERASE_ASKED]), (PROMPT, AUTH_PATTERNS),
        (UNLOCKED, AUTH_SUCCESS_PATTERNS), (REFUSED, _REFUSALS),
    ):
        if any(pattern.match(text) for pattern in patterns):
            return kind
    return None


def attempts_left(line: str) -> Optional[int]:
    """The remaining-attempt count a refusal line reports, or ``None`` when it reports none."""
    for pattern in _COUNTS:
        match = pattern.search(line)
        if match:
            return int(match.group(1))
    return None


def _printed_on(line: str) -> bool:
    """Whether *line* is ordinary output: not blank, and begun neither as the gate's own nor as
    an LxveNode base's."""
    return bool(line.strip()) and not _GATE_OWN.match(line) and not _NODE_LIKE.match(line)


class GateWatch:
    """Follows one connection's lines and knows whether the board is waiting at its gate prompt.

    A wrong line typed at the prompt can count as a failed attempt, and the firmware wipes the
    board after too many. So a port is gated from the first prompt or refusal it prints, and
    stays gated until the firmware says it unlocked or moves on to ordinary output. The real
    gate prints nothing on success. It just boots. Nor does it print anything after its prompt,
    a refusal or the erase question until a line is typed, so ordinary output with no unlock
    waiting for its answer lifts the gate too, and the watch keeps :data:`LIFTED_UNTYPED` as
    its notice: a device nearby may have written the prompt as a name.

    Each time the gate shows, the watch asks *air*, the air rule for its port, what the board is
    known to run that prints what other devices send, and keeps the answer as :attr:`doubt`. A
    gate read while it names something may be such a name, and is not :attr:`sure`. No *air*
    means nothing is known.

    A gate that asks to confirm an erase takes no unlock: the password would erase the board.
    The firmware drops the question after two minutes, or on an empty line, and prints nothing
    when it does. On a direct port, the question stands here until the board prints its prompt
    again, refuses a password, or prints on. On a node's port it stands for the connection:
    another device can print those lines.

    A node's port can print a nearby device's line. While the record names a node, or names
    nothing and a node frame named the port, its gate stays up until a person's disconnect.
    A record that names another firmware returns the watch to the plain rule, unless the port
    printed a line on this connection while the record named a node, or printed a node's own
    line while it named nothing: then the relay rule holds until the connection ends. Printed
    node answers are shown, never taken as proof that the far board left its gate.
    """

    def __init__(self, port: str = "", *, barrier=None,
                 air: Optional[Callable[[str], tuple[str, ...]]] = None,
                 relay: bool = False,
                 relay_now: Optional[Callable[[], bool | None]] = None) -> None:
        self.port = port
        self._air = air
        self.relay = relay
        self._line_relay = relay
        self._record_node = relay
        self._relay_now = relay_now
        self._air_failed = False
        self._changed = threading.Condition()
        self._one_unlock = threading.Lock()
        # The lock every write to this board's port is made under. The watch passes through it
        # each time the gate shows, so no write that began earlier is still on its way out when
        # feed() returns.
        self._barrier = barrier
        self.gated = False
        # Times the gate has shown. Proof of a firmware from before the last one is void.
        self.gatings = 0
        # Lines of the gate itself. A board that prints its prompt again has restarted, and what
        # a person read of it before says nothing of it now.
        self.spoken = 0
        self.prompt = ""
        self.notice = ""
        #: True while the board asks for its password to confirm an erase.
        self.erase_asked = False
        self.attempts_left: Optional[int] = None
        #: What the air rule named when the gate last showed: what the board runs that prints
        #: what other devices send. Empty for a gate the app is sure of.
        self.doubt: tuple[str, ...] = ()
        self.lifted_at = 0.0  # time.monotonic() of the last lift, for the caller's settle window
        #: Whether the last lift came with no unlock waiting for its answer. If the board was at
        #: its gate after all, every line written there counts toward a wipe.
        self.lifted_untyped = False
        self._unlock_sent = False
        self._echo: Optional[_Echo] = None
        self._echoes: list[_Echo] = []
        self._answer: Optional[str] = None
        self._said = ""  # the gate's last line: it decides the form of the unlock
        self._rx_tail = ""
        self._remember_relay_gate = True
        # The port showed itself a node on this connection: a line was read while the record
        # named a node, or a node's own line while it named nothing. Kept until the connection
        # ends, which ends this watch.
        self._showed_node = False
        self._mask_failed = False
        self._await_link_prompt = False

    def mask_failed(self) -> None:
        """Keep the gate closed when its first line reader could not establish a safe view."""
        with self._changed:
            self._mask_failed = self.gated = True
            self.prompt = ""
            self.notice = "A serial line was withheld because its mask failed."
            self._answer = NOT_SURE
            self._unlock_sent = False
            self._said = ""
            self._await_link_prompt = False
            self._changed.notify_all()

    @property
    def mask_uncertain(self) -> bool:
        with self._changed:
            return self._mask_failed

    @property
    def awaiting_link_prompt(self) -> bool:
        with self._changed:
            return self._await_link_prompt

    @property
    def unlocking(self) -> bool:
        """Whether a password is on its way to this board or its answer is still awaited."""
        return self._one_unlock.locked()

    @property
    def standing(self) -> tuple:
        """What a person weighs before an unlock, read at one moment."""
        with self._changed:
            return (self.gatings, self.spoken, self.attempts_left, self.erase_asked, self.relay,
                    self.doubt, self._mask_failed, self._await_link_prompt)

    @property
    def password_sent(self) -> bool:
        """Whether a password went out on this connection. It is masked in what the board
        prints since."""
        with self._changed:
            return bool(self._echoes)

    def redact_text(self, line: str) -> str:
        """Mask retained password echoes without treating decoded text as a gate line."""
        with self._changed:
            if self._mask_failed:
                raise RuntimeError("The gate mask is uncertain")
            for echo in self._echoes:
                line = echo.removed(line)
            return line

    def feed(self, line: str) -> str:
        """Take one line from the device, as it came, and give the line the port's other
        readers get. Called on the serial reader thread, before those readers.

        A board that is not at its gate can print the password back. Marauder prints every
        command it reads after a ``#`` (CommandLine.cpp:263-270, v1.20.0). Passwords sent
        on this connection stay redacted until the connection closes.

        The port is gated before this returns, and any write admitted before the line was read
        has finished. It cannot do more than that: a line still unread in the serial driver is
        not known here, so a write can still cross a prompt that is on its way in."""
        try:
            return self._feed(line)
        except Exception:
            self.mask_failed()
            raise

    def _feed(self, line: str) -> str:
        record = self._relay_now() if self._relay_now is not None else None
        if record is not None:
            with self._changed:
                if record:
                    self._showed_node = True
                self.use_record(record)
        elif _NODE_FRAME.match(line) is not None:
            with self._changed:
                self._showed_node = self._line_relay = self.relay = True
        rx_frame = _NODE_RX_FRAME.match(line) is not None
        if self.relay or rx_frame:
            from src.protocols.lxvenode import LxveNodeProtocol
            records = LxveNodeProtocol().frames(line, payloads=True)
        else:
            records = [line]
        joined = []
        for record in records:
            if rx_frame:
                part = record
                if (self._rx_tail and gate_line(part) is None
                        and not _GATE_OWN.match(part)
                        and gate_line(self._rx_tail + part) is not None):
                    record = self._rx_tail + part
                self._rx_tail = ""
                if (not part.endswith(("\r", "\n")) and len(part) <= 256
                        and gate_line(record) is None):
                    self._rx_tail = part
            joined.append(record)
        classified = [(record, gate_line(record)) for record in joined]
        # Ask the air rule before the watch's lock is taken, never while it waits.
        doubts = [self._air_names() if kind in _GATE_SPEAKS else ()
                  for _, kind in classified]
        with self._changed:
            if self._echoes and isinstance(line, _CappedLine):
                passed_on = REMOVED
            else:
                passed_on = line
                for echo in self._echoes:
                    passed_on = echo.removed(passed_on)
            for (record, kind), doubt in zip(classified, doubts):
                shown = record
                for echo in self._echoes:
                    shown = echo.removed(shown)
                self._take(kind, record, shown, doubt)
        if any(kind in _GATE_SPEAKS for _, kind in classified) and self._barrier is not None:
            with self._barrier:
                pass
        return passed_on

    def _air_names(self) -> tuple[str, ...]:
        """What the air rule names for the port now. Nothing is known with no air rule, and
        when it fails, which is said once in the log: the gate shuts whatever it gives."""
        if self._air is None:
            return ()
        try:
            return self._air(self.port)
        except Exception:  # noqa: BLE001 - another unit's code; a gate is never left open
            if not self._air_failed:
                self._air_failed = True
                log.error("the air rule failed for %s: its gate is taken as one the app is sure of",
                          self.port)
            return ()

    @property
    def sure(self) -> bool:
        """Whether no device was known to print others' lines on this port."""
        return not self.doubt and not self.relay

    @property
    def showed_node(self) -> bool:
        """Whether the port showed itself a node on this connection: it printed a line while the
        record named a node, or a node's own line while it named nothing."""
        return self._showed_node

    def _take(self, kind: Optional[str], line: str, passed_on: str,
              doubt: tuple[str, ...]) -> None:
        """Move the gate for one classified line. *doubt* is what the air rule named for a line
        of the gate. Call with the condition held."""
        if self._mask_failed:
            return
        if any(echo.is_echo(line) for echo in self._echoes):
            return
        if kind in _GATE_SPEAKS:
            if not self.gated:
                self.gatings += 1
            self.spoken += 1
            self.gated, self._said = True, line.strip()
            # A refusal in answer to the unlock a person sent is the gate's own: it is real.
            self.doubt = () if kind == REFUSED and self._unlock_sent else doubt
            # A prompt is a new boot, and a refusal is the answer to the question. Either way
            # the question is over and is no longer what the board says.
            if self.erase_asked and kind != ERASE_ASKED and not self.relay:
                self.notice = ""
            self.erase_asked = kind == ERASE_ASKED or (self.relay and self.erase_asked)
        if kind == PROMPT:
            self.prompt = passed_on.strip()
            if self._await_link_prompt:
                self.notice = ""
            self._await_link_prompt = False
            if not self._unlock_sent:
                self._changed.notify_all()
                return
            answer = NOT_SURE if self.relay else REFUSED
        elif kind == REFUSED:
            if not self.erase_asked or not self.relay:
                self.notice = passed_on.strip()
            left = attempts_left(line)
            if left is not None:
                self.attempts_left = left
            answer = NOT_SURE if self.relay else REFUSED
        elif kind == ERASE_ASKED:
            self.notice = passed_on.strip()
            if not self._unlock_sent:
                self._changed.notify_all()
                return
            answer = NOT_SURE if self.relay else ERASE_ASKED
        elif self.gated and self.relay:
            if not self._unlock_sent or not (kind == UNLOCKED or self._moved_on(line)):
                return
            self.notice = line.strip()
            answer = NOT_SURE
        elif self.gated and (kind == UNLOCKED or (self._unlock_sent and self._moved_on(line))):
            self._lift("", untyped=not self._unlock_sent)
            answer = UNLOCKED
        elif self.gated and not self._unlock_sent and _printed_on(line):
            self._lift(LIFTED_UNTYPED.format(port=self.port), untyped=True)
            return
        else:
            return
        self._unlock_sent = False
        self._answer = answer
        self._changed.notify_all()

    def _lift(self, notice: str, *, untyped: bool) -> None:
        self.gated, self.prompt, self.notice, self.attempts_left = False, "", notice, None
        self._await_link_prompt = False
        self.lifted_untyped = untyped
        self.erase_asked, self._said, self.doubt = False, "", ()
        self.lifted_at = time.monotonic()

    def link_changed(self) -> None:
        """The serial link dropped or came back. What the air rule named belongs to the link
        before: a board that restarted may be at its real gate now. A gate up stays, with
        nothing known."""
        with self._changed:
            self.doubt = ()
            self._mask_failed = False
            self._await_link_prompt = self.gated
            self.prompt = self._said = ""
            self._unlock_sent = False
            if self.gated:
                self.notice = ("The link changed. Waiting for a new gate prompt or ordinary "
                               "output. Disconnect and connect again if the board stays silent.")

    def use_record(self, node: bool | None) -> None:
        """A named firmware decides the port rule. With no name, a line may have named a node.
        A port that showed itself a node on this connection keeps the relay rule whatever the
        record names then: a nearby device can write the answer that renamed it."""
        with self._changed:
            self._record_node = node is True
            if node or (node is False and not self._showed_node):
                self._line_relay = node
                if not node:
                    self._rx_tail = ""
            self.relay = self._line_relay

    def forget_relay_gate_on_close(self) -> None:
        """Do not give back this link's guard after a person released a shared connection."""
        with self._changed:
            self._remember_relay_gate = False

    def remember_relay_gate(self) -> RelayGateMemory | None:
        with self._changed:
            if not self._remember_relay_gate or not self.relay or not self.gated:
                return None
            return RelayGateMemory(self.erase_asked, self.prompt, self.notice,
                                   self.attempts_left)

    def restore_relay_gate(self, memory: RelayGateMemory) -> None:
        with self._changed:
            self._line_relay = True
            self.relay = self.gated = True
            self.gatings = 1
            self.erase_asked = memory.erase_asked
            self.prompt, self.notice = memory.prompt, memory.notice
            self.attempts_left = memory.attempts_left
            self._await_link_prompt = True

    def forget(self) -> None:
        """Forget the passwords when this connection closes."""
        with self._changed:
            self._unlock_sent, self._echo = False, None
            self._echoes.clear()

    def _moved_on(self, line: str) -> bool:
        """Ordinary output after an unlock: the firmware booted. Not the gate's own chatter and
        not an echo of the line just sent."""
        if not line.strip() or _GATE_CHATTER.search(line):
            return False
        return self._echo is None or not self._echo.blocks_lift(line)

    def wait_for_prompt(self, timeout: float) -> bool:
        """Wait up to *timeout* seconds for the gate to show. True as soon as the port is gated."""
        with self._changed:
            return self._changed.wait_for(lambda: self.gated, timeout)

    def unlock(self, password: str, send: Callable[[str], None], timeout: float,
               settle: float = 0.0) -> Optional[str]:
        """Answer the prompt with *password* in exactly one write (see :func:`unlock_line`) and
        report what the device said: :data:`UNLOCKED`, :data:`REFUSED`, :data:`ERASE_ASKED` when
        it took the line for a request to erase, or ``None`` when it said nothing within
        *timeout*.

        A late answer still moves the gate, and a late echo of the password does not: a board,
        or a cable, that repeats what was typed has not booted. The watch keeps no copy of the
        password for that, only keyed fingerprints, until the connection closes
        (:meth:`forget`).

        A board that restarts after a wrong password prints boot text too, then the prompt again.
        So an unlock is reported only if the prompt stays away for *settle* seconds.

        Raises:
            GateNotShowing: The gate lifted before this unlock got its turn, so nothing was
                written. Unlocks take turns, and one that waited behind an unlock that worked
                would otherwise type the password into the firmware that just booted.
            EraseAsked: The gate is asking to confirm an erase, so nothing was written."""
        with self._one_unlock:
            with self._changed:
                if self.erase_asked:
                    raise EraseAsked
                if self._mask_failed or self._await_link_prompt or not self.gated or not self.prompt:
                    raise GateNotShowing
                line = (f"unlock {password}" if self._record_node
                        else unlock_line(password, self._said))
                echo = _Echo(password, line)
                self._answer, self._echo, self._unlock_sent = None, echo, True
                self._echoes.append(echo)
            sent = False
            try:
                send(line)
                sent = True
                with self._changed:
                    self._changed.wait_for(lambda: self._answer is not None, timeout)
                    if self._answer == UNLOCKED and self._changed.wait_for(
                            lambda: self.gated, settle):
                        return REFUSED
                    return self._answer
            finally:
                if not sent:
                    with self._changed:
                        self._unlock_sent = False


class DeadManAuth:
    """Monitors serial lines for DMS auth challenges and coordinates password entry."""

    def __init__(self):
        self._on_auth_required: Optional[Callable[[], Optional[str]]] = None
        self._on_auth_result: Optional[Callable[[bool, str], None]] = None

    def set_auth_handler(self, handler: Callable[[], Optional[str]]):
        """The handler returns a password or None to abort. Use a password dialog in the
        GUI and getpass in the CLI.
        """
        self._on_auth_required = handler

    def set_result_handler(self, handler: Callable[[bool, str], None]):
        """Set callback for auth result notifications (success/fail + message)."""
        self._on_auth_result = handler

    def check_line(self, line: str, send_fn: Callable[[str], None]) -> bool:
        """Return True for a recognized gate line. Answer prompts via *send_fn*."""
        kind = gate_line(line)
        if kind == PROMPT:
            log.info("Dead Man's Switch auth prompt detected")
            self._handle_auth(send_fn, line)
        elif kind == UNLOCKED:
            log.info("Dead Man's Switch auth succeeded")
            if self._on_auth_result:
                self._on_auth_result(True, line.strip())
        elif kind in (REFUSED, ERASE_ASKED):
            log.warning("Dead Man's Switch auth failed: %s", line.strip())
            if self._on_auth_result:
                self._on_auth_result(False, line.strip())
        return kind is not None

    def _handle_auth(self, send_fn: Callable[[str], None], said: str):
        """Ask the auth handler for the password and answer *said*, the prompt, once through
        *send_fn* (see :func:`unlock_line`)."""
        if not self._on_auth_required:
            log.warning("Auth required but no handler set")
            return
        password = self._on_auth_required()
        if password is None:
            log.info("Auth cancelled by user")
            return
        send_fn(unlock_line(password, said))
        # Dropping the reference lets GC reclaim the password. It cannot erase an immutable
        # string. Scrubbing would require a bytearray throughout, as in suicide_setup.build.
        del password
