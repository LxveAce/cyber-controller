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
from typing import Callable, Optional

log = logging.getLogger(__name__)

# Patterns the device might send when it needs auth.
# The CANONICAL strings are the deadmans-switch boot-gate's actual serial output (GateInput_serial.cpp /
# SPEC §5-6): the prompt is `suicide-gate: enter 'unlock <password>' ...`, a wrong try is
# `suicide-gate: wrong. attempts left: N`, and a backoff is `suicide-gate: locked for Ns.`. The older
# BOOTGATE/SM_AUTH/DMS patterns are kept as defensive aliases but do NOT match real firmware output.
# NOTE: `SM>{...}` status JSON (SM_STATUS/SM_INFO) is deliberately NOT treated as an auth prompt — it is
# safe to poll and must never trigger a password send.
AUTH_PATTERNS = [
    re.compile(r"suicide-gate\s*:\s*enter", re.IGNORECASE),          # real prompt
    re.compile(r"BOOTGATE[:\s]*enter\s*password", re.IGNORECASE),
    re.compile(r"SM_AUTH_REQ", re.IGNORECASE),
    re.compile(r"DMS[:\s]*password\s*required", re.IGNORECASE),
    re.compile(r"\[LOCKED\]\s*Enter\s*password", re.IGNORECASE),
]

AUTH_SUCCESS_PATTERNS = [
    # The real gate prints no distinct "unlocked" line — on a correct password it simply boots (GATE_PASS).
    # These remain as defensive aliases for other firmwares.
    re.compile(r"BOOTGATE[:\s]*unlocked", re.IGNORECASE),
    re.compile(r"SM_AUTH_OK", re.IGNORECASE),
    re.compile(r"DMS[:\s]*authenticated", re.IGNORECASE),
]

AUTH_FAIL_PATTERNS = [
    re.compile(r"suicide-gate\s*:\s*wrong", re.IGNORECASE),          # real wrong-attempt line
    re.compile(r"suicide-gate\s*:\s*locked", re.IGNORECASE),         # real backoff/lockout line
    re.compile(r"attempts?\s*left[:\s]*(\d+)", re.IGNORECASE),       # real "attempts left: N"
    re.compile(r"BOOTGATE[:\s]*denied", re.IGNORECASE),
    re.compile(r"SM_AUTH_FAIL", re.IGNORECASE),
    re.compile(r"DMS[:\s]*wrong\s*password", re.IGNORECASE),
    re.compile(r"attempts?\s*remaining[:\s]*(\d+)", re.IGNORECASE),
]

#: What a line can say about the gate.
PROMPT, REFUSED, UNLOCKED, ERASE_ASKED = "prompt", "refused", "unlocked", "erase-asked"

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

# With the erase question (:327-328), the lines the gate prints in answer to a line it was
# sent, and at no other time: a refusal with the attempts left (GateInput_serial.cpp:369-370,
# from BootGate.cpp:307), the lock of a board on a low supply (:374-376, from BootGate.cpp:289),
# and the answers to the SM_ commands (:153-170, :174-237, :257-278). A halted gate prints the
# lock too, as it boots (BootGate.cpp:453).
_ANSWERS = re.compile(r"\s*(?:suicide-gate\s*:\s*(?:wrong|locked)|SM>)", re.IGNORECASE)

# A line of an LxveNode base's own (lxvenode_main.c:105, :188). The base prints it whatever the
# board behind it does, so it says nothing of a gate there.
_NODE_FRAME = re.compile(r"\s*LX(?:VE)?NODE/", re.IGNORECASE)

#: What the watch keeps when ordinary output lifted a gate with no unlock waiting for its answer.
#: The gate prints nothing after its prompt until a line is typed (GateInput_serial.cpp:72-99,
#: BootGate.cpp:212-221).
LIFTED_UNTYPED = (
    "{port} printed ordinary output after the Dead Man's Switch prompt, with nothing typed. A "
    "gate prints nothing until it is typed into, so {port} is not waiting at it. A device nearby "
    "may have sent that prompt as a name.")
#: What it keeps when the app had written to the board since a person said it was not at its
#: gate.
LIFTED_AFTER_LINES = (
    "{port} printed ordinary output after the Dead Man's Switch prompt, and the app had sent it "
    "lines after you said it was not at its gate. So it is not waiting at its gate now. If it was "
    "at its gate when they were sent, each counted as a wrong password, and the gate may have "
    "erased the board and started it again.")

# The kinds of line only a board at its gate prints.
_GATE_SPEAKS = (PROMPT, REFUSED, ERASE_ASKED)

#: How many wrong passwords a gate takes before it erases the board, as far as the app knows
#: without the gate's own status: its default, and the least it can be set to (deadmans-switch
#: 863bf3a, SPEC.md:143, :175-177).
MOST_WRONG = "2 by default, or as few as 1"

#: What a person is told before they say that a board whose gate is in doubt is not at it.
NOT_AT_GATE = (
    "{port} printed the Dead Man's Switch prompt while it was running {names}, which prints what "
    "other devices send. A device nearby may have sent that prompt as a name. If you say {port} "
    "is not at its gate, the app sends it what you and it send any board. If it is at its gate "
    "after all, every such line counts as a wrong password, and the gate erases the board after "
    "{most} wrong ones.")
#: Why the app does not take a person's word that a board is not at a gate it is sure of.
SURE_OF_IT = (
    "{port} printed the Dead Man's Switch prompt while nothing it runs was known to print what "
    "other devices send, so the app takes it to be at its gate. Unlock it to use it.")
#: What the app knows of a gate that answered a line it wrote after a person said the board was
#: not at its gate (see :func:`gate_real`).
GATE_REAL = (
    "{port} answered a line the app sent after you said it was not at its gate, as only its gate "
    "does. So it is at its gate, and the app sends it nothing more.")
#: Why it does not take it while the gate asks to confirm an erase.
ERASE_STANDS = (
    "{port} is asking for its password to confirm an erase, and a line sent to it there could "
    "erase the board. The app does not take it as not at its gate. Restart the board to get its "
    "unlock prompt back.")
#: Why there is nothing to take.
NOT_SHOWN = "{port} is not waiting at a Dead Man's Switch prompt."


class GateNotShowing(Exception):
    """An unlock found the gate already lifted. Nothing was written."""


class NotWaived(Exception):
    """A person's word that a board is not at its gate was not taken. The message says why, or
    is what they are told before they say it, for a word that did not answer the gate as it
    stands. Nothing changed."""


class EraseAsked(Exception):
    """An unlock found the gate asking to confirm an erase. Nothing was written."""


def gate_real(port: str, left: Optional[int]) -> str:
    """What the app knows of the gate of *port* once it proved real, with the attempts *left*
    that the gate said, if it said them."""
    if left is None:
        return GATE_REAL.format(port=port)
    erase = "wrong password erases" if left == 1 else "wrong passwords erase"
    return f"{GATE_REAL.format(port=port)} It said that {left} more {erase} the board."


def unlock_line(password: str, said: str) -> str:
    """The line that answers a gate with *password*. *said* is the gate's last line.

    The Dead Man's Switch gate takes the password bare or after ``unlock``. Bare, it reads a
    password that begins with ``sm_`` or with ``wipe`` as a command, and both ask to erase the
    board (GateInput_serial.cpp, 305 to 321). After ``unlock`` the line is only ever a password.
    No firmware is known to print the other prompts, so they get the bare password as before."""
    return f"unlock {password}" if _GATE_OWN.match(said) else password


class _Echo:
    """Recognises a password in a later line without keeping the password.

    A board, or a cable, that repeats what was typed has not booted, so the watch has to tell
    that echo from boot text for as long as the unlock is unanswered. That can be long after the
    call that sent it returned. What is kept is the password's length and a fingerprint under a
    key made for this one unlock."""

    def __init__(self, password: str) -> None:
        self._key = os.urandom(16)
        self._length = len(password)
        self._print = self._of(password)

    def _of(self, text: str) -> bytes:
        return hashlib.blake2b(
            text.encode("utf-8", "surrogatepass"), key=self._key, digest_size=16).digest()

    def in_line(self, line: str) -> bool:
        size = self._length
        return any(hmac.compare_digest(self._of(line[start:start + size]), self._print)
                   for start in range(len(line) - size + 1))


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
    return bool(line.strip()) and not _GATE_OWN.match(line) and not _NODE_FRAME.match(line)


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
    means nothing is known. A person can say that a board whose gate is in doubt is not at it
    (:meth:`offer`, :meth:`waive`), which lifts that gating. Then any line of the gate's own
    shuts the port again. One that only the gate prints, and only in answer to a line, read
    after the app wrote there (:meth:`note_write`), proves the gate :attr:`real`: the app is
    sure of it. Any other is a new gate, in doubt or sure as the air rule says.

    A gate that asks to confirm an erase takes no unlock: the password would erase the board.
    The firmware drops the question after two minutes, or on an empty line, and prints nothing
    when it does. So the question stands here until the board prints its prompt again, refuses
    a password, or prints on, which is the only proof that it is over.
    """

    def __init__(self, port: str = "", *, barrier=None,
                 air: Optional[Callable[[str], tuple[str, ...]]] = None) -> None:
        self.port = port
        self._air = air
        self._air_failed = False
        # This connection's own: a token made with it answers no gate of another connection.
        self._key = os.urandom(16)
        self._changed = threading.Condition()
        self._one_unlock = threading.Lock()
        # The lock every write to this board's port is made under. The watch passes through it
        # each time the gate shows, so no write that began earlier is still on its way out when
        # feed() returns.
        self._barrier = barrier
        self.gated = False
        # Times the gate has shown. Proof of a firmware from before the last one is void.
        self.gatings = 0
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
        #: Whether the gate answered a line the app wrote after a person said the board was not
        #: at its gate. It is at its gate then, and the app is sure of it for this gating.
        self.real = False
        # A person said the board is not at its gate, and no line of the gate's came since.
        self._waived = False
        # The app wrote to the port since a person said so. Kept until the next lift.
        self._wrote = False
        self._unlock_sent = False
        self._echo: Optional[_Echo] = None
        self._answer: Optional[str] = None
        self._said = ""  # the gate's last line: it decides the form of the unlock

    def feed(self, line: str) -> None:
        """Take one line from the device. Called on the serial reader thread.

        The port is gated before this returns, and any write admitted before the line was read
        has finished. It cannot do more than that: a line still unread in the serial driver is
        not known here, so a write can still cross a prompt that is on its way in."""
        kind = gate_line(line)
        shuts = self._shuts(kind, line)
        # Asked before the watch's lock is taken: what the air rule holds now, never a wait.
        doubt = self._air_names() if shuts else ()
        with self._changed:
            self._take(kind, line, doubt)
        if shuts and self._barrier is not None:
            with self._barrier:
                pass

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
                log.exception("the air rule failed for %s: its gate is taken as one the app is "
                              "sure of", self.port)
            return ()

    def _shuts(self, kind: Optional[str], line: str) -> bool:
        """Whether *line*, of *kind*, shuts the port: a line only a gate prints, or, after a
        person said the board is not at its gate, any line of the gate's own."""
        return kind in _GATE_SPEAKS or (self._waived and _GATE_OWN.match(line) is not None)

    @property
    def sure(self) -> bool:
        """Whether the gate showed while nothing was known to print what other devices send."""
        return not self.doubt

    def _take(self, kind: Optional[str], line: str, doubt: tuple[str, ...]) -> None:
        """Move the gate for one classified line. *doubt* is what the air rule named for a line
        of the gate. Call with the condition held."""
        if self._shuts(kind, line):
            proven = self._waived and self._wrote and (
                kind == ERASE_ASKED or _ANSWERS.match(line) is not None)
            if not self.gated:
                self.gatings += 1
            self.real = self.real or proven
            self.gated, self._said = True, line.strip()
            self.doubt, self._waived = () if self.real else doubt, False
            # A prompt is a new boot, and a refusal is the answer to the question. Either way
            # the question is over and is no longer what the board says.
            if self.erase_asked and kind != ERASE_ASKED:
                self.notice = ""
            self.erase_asked = kind == ERASE_ASKED
            if kind is None:
                self.notice = line.strip()
            self._changed.notify_all()
        if kind == PROMPT:
            self.prompt = line.strip()
            if not self._unlock_sent:
                self._changed.notify_all()
                return
            answer = REFUSED
        elif kind == REFUSED:
            self.notice = line.strip()
            left = attempts_left(line)
            if left is not None:
                self.attempts_left = left
            answer = REFUSED
        elif kind == ERASE_ASKED:
            self.notice = line.strip()
            if not self._unlock_sent:
                self._changed.notify_all()
                return
            answer = ERASE_ASKED
        elif self.gated and (kind == UNLOCKED or (self._unlock_sent and self._moved_on(line))):
            self._lift("", untyped=not self._unlock_sent)
            answer = UNLOCKED
        elif self.gated and not self._unlock_sent and _printed_on(line):
            said = LIFTED_AFTER_LINES if self._wrote else LIFTED_UNTYPED
            self._lift(said.format(port=self.port), untyped=True)
            return
        else:
            return
        # The board has answered the unlock that was sent, so its echo no longer matters.
        self._unlock_sent, self._echo = False, None
        self._answer = answer
        self._changed.notify_all()

    def _lift(self, notice: str, *, untyped: bool) -> None:
        self.gated, self.prompt, self.notice, self.attempts_left = False, "", notice, None
        self.lifted_untyped = untyped
        self.erase_asked, self._said, self.doubt = False, "", ()
        self.real, self._wrote = False, False
        self.lifted_at = time.monotonic()

    def offer(self) -> Optional[tuple[str, str]]:
        """What a person is told before they say that the board is not at its gate, and the
        token of those words for this port, this connection and this gating. ``None`` for no
        gate, a sure one, or one asking to confirm an erase: none of those is offered."""
        with self._changed:
            return self._offered()

    def _offered(self) -> Optional[tuple[str, str]]:
        # A watch with no gate up has no doubt: every lift drops it.
        if self.sure or self.erase_asked:
            return None
        words = NOT_AT_GATE.format(port=self.port, names=" and ".join(self.doubt),
                                   most=MOST_WRONG)
        # The words name the port, and the key is this connection's.
        made = hmac.new(self._key, f"{self.gatings}\n{words}".encode("utf-8"), hashlib.sha256)
        return words, made.hexdigest()

    def waive(self, token: str) -> None:
        """Lift the gate because a person said the board is not at it, with *token*, the one
        :meth:`offer` gives for the gate as it stands. It holds for this gating only.

        Raises:
            NotWaived: No gate, a sure one, the erase question, or another token. Nothing
                changed."""
        with self._changed:
            offered = self._offered()
            if offered is None:
                raise NotWaived(
                    NOT_SHOWN.format(port=self.port) if not self.gated else
                    ERASE_STANDS.format(port=self.port) if self.erase_asked else
                    gate_real(self.port, self.attempts_left) if self.real else
                    SURE_OF_IT.format(port=self.port))
            words, made = offered
            if not hmac.compare_digest(token.encode("utf-8", "surrogatepass"), made.encode()):
                raise NotWaived(words)
            self._lift("", untyped=False)
            self._waived = True

    def note_write(self) -> None:
        """The app is about to write to the port. After a person said the board is not at its
        gate, the gate's answer to such a line proves it real."""
        with self._changed:
            self._wrote = self._wrote or self._waived

    def forget(self) -> None:
        """Forget an unlock the board never answered. For a closed connection."""
        with self._changed:
            self._unlock_sent, self._echo = False, None

    def _moved_on(self, line: str) -> bool:
        """Ordinary output after an unlock: the firmware booted. Not the gate's own chatter and
        not an echo of the line just sent."""
        if not line.strip() or _GATE_CHATTER.search(line):
            return False
        return self._echo is None or not self._echo.in_line(line)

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
        password for that, only a keyed fingerprint, until the board answers or the connection
        closes (:meth:`forget`).

        A board that restarts after a wrong password prints boot text too, then the prompt again.
        So an unlock is reported only if the prompt stays away for *settle* seconds.

        Raises:
            GateNotShowing: The gate lifted before this unlock got its turn, so nothing was
                written. Unlocks take turns, and one that waited behind an unlock that worked
                would otherwise type the password into the firmware that just booted.
            EraseAsked: The gate is asking to confirm an erase, so nothing was written."""
        with self._one_unlock:
            with self._changed:
                if not self.gated:
                    raise GateNotShowing
                if self.erase_asked:
                    raise EraseAsked
                self._answer, self._echo, self._unlock_sent = None, _Echo(password), True
                line = unlock_line(password, self._said)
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
                    self.forget()


class DeadManAuth:
    """Monitors serial lines for DMS auth challenges and coordinates password entry."""

    def __init__(self):
        self._on_auth_required: Optional[Callable[[], Optional[str]]] = None
        self._on_auth_result: Optional[Callable[[bool, str], None]] = None

    def set_auth_handler(self, handler: Callable[[], Optional[str]]):
        """Set callback that will be called when auth is needed.

        The handler should return the password string, or None to abort.
        In GUI mode: shows a password dialog and returns the result.
        In CLI mode: uses getpass and returns the result.
        """
        self._on_auth_required = handler

    def set_result_handler(self, handler: Callable[[bool, str], None]):
        """Set callback for auth result notifications (success/fail + message)."""
        self._on_auth_result = handler

    def check_line(self, line: str, send_fn: Callable[[str], None]) -> bool:
        """Check a serial line for auth prompts. Returns True if handled.

        Args:
            line: The serial line received from the device
            send_fn: Function to send a response back to the device
        """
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
        # A Python str is immutable and cannot be wiped in place; rebinding it to a new string
        # does NOT scrub the original bytes from memory (the old claim here was a no-op). Drop the
        # reference promptly so GC can reclaim it. True in-memory zeroization would require carrying
        # the password as a bytearray end-to-end (as suicide_setup.build does for provisioning).
        del password
