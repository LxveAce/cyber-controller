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
PROMPT, REFUSED, UNLOCKED = "prompt", "refused", "unlocked"

# The failure patterns that capture a number read the attempt count out of a refusal. On their own
# ("attempts left: 3") they are not the gate speaking: other firmware prints such lines too.
_COUNTS = [pattern for pattern in AUTH_FAIL_PATTERNS if pattern.groups]
_REFUSALS = [pattern for pattern in AUTH_FAIL_PATTERNS if not pattern.groups]

# Lines the gate prints that decide nothing: its own unrecognised chatter and the status JSON.
_GATE_CHATTER = re.compile(r"suicide-gate\s*:|^\s*SM>", re.IGNORECASE)


class GateNotShowing(Exception):
    """An unlock found the gate already lifted. Nothing was written."""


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
    """Classify a serial line: :data:`PROMPT`, :data:`UNLOCKED`, :data:`REFUSED`, or ``None`` when
    the line is not the gate asking for or answering a password.

    The gate speaks at the start of a line. A scan result that merely carries the same words
    further in (a nearby network can be named anything) is not the gate."""
    text = line.strip()
    for kind, patterns in (
        (PROMPT, AUTH_PATTERNS), (UNLOCKED, AUTH_SUCCESS_PATTERNS), (REFUSED, _REFUSALS),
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


class GateWatch:
    """Follows one connection's lines and knows whether the board is waiting at its gate prompt.

    A wrong line typed at the prompt can count as a failed attempt, and the firmware wipes the
    board after too many. So a port is gated from the first prompt or refusal it prints, and
    stays gated until the firmware says it unlocked or, after an unlock was sent, moves on to
    ordinary output. The real gate prints nothing on success. It just boots.
    """

    def __init__(self, barrier=None) -> None:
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
        self.attempts_left: Optional[int] = None
        self.lifted_at = 0.0  # time.monotonic() of the last lift, for the caller's settle window
        self._unlock_sent = False
        self._echo: Optional[_Echo] = None
        self._answer: Optional[str] = None

    def feed(self, line: str) -> None:
        """Take one line from the device. Called on the serial reader thread.

        The port is gated before this returns, and any write admitted before the line was read
        has finished. It cannot do more than that: a line still unread in the serial driver is
        not known here, so a write can still cross a prompt that is on its way in."""
        kind = gate_line(line)
        with self._changed:
            self._take(kind, line)
        if kind in (PROMPT, REFUSED) and self._barrier is not None:
            with self._barrier:
                pass

    def _take(self, kind: Optional[str], line: str) -> None:
        """Move the gate for one classified line. Call with the condition held."""
        if kind in (PROMPT, REFUSED) and not self.gated:
            self.gatings += 1
        if kind == PROMPT:
            self.gated, self.prompt = True, line.strip()
            if not self._unlock_sent:
                self._changed.notify_all()
                return
            answer = REFUSED
        elif kind == REFUSED:
            self.gated, self.notice = True, line.strip()
            left = attempts_left(line)
            if left is not None:
                self.attempts_left = left
            answer = REFUSED
        elif kind == UNLOCKED or (self._unlock_sent and self._moved_on(line)):
            self.gated, self.prompt, self.notice, self.attempts_left = False, "", "", None
            self.lifted_at = time.monotonic()
            answer = UNLOCKED
        else:
            return
        # The board has answered the unlock that was sent, so its echo no longer matters.
        self._unlock_sent, self._echo = False, None
        self._answer = answer
        self._changed.notify_all()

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
        """Answer the prompt with *password* in exactly one write and report what the device said:
        :data:`UNLOCKED`, :data:`REFUSED`, or ``None`` when it said nothing within *timeout*.

        A late answer still moves the gate, and a late echo of the password does not: a board,
        or a cable, that repeats what was typed has not booted. The watch keeps no copy of the
        password for that, only a keyed fingerprint, until the board answers or the connection
        closes (:meth:`forget`).

        A board that restarts after a wrong password prints boot text too, then the prompt again.
        So an unlock is reported only if the prompt stays away for *settle* seconds.

        Raises:
            GateNotShowing: The gate lifted before this unlock got its turn, so nothing was
                written. Unlocks take turns, and one that waited behind an unlock that worked
                would otherwise type the password into the firmware that just booted."""
        auth = DeadManAuth()
        auth.set_auth_handler(lambda: password)
        with self._one_unlock:
            with self._changed:
                if not self.gated:
                    raise GateNotShowing
                self._answer, self._echo, self._unlock_sent = None, _Echo(password), True
            sent = False
            try:
                auth._handle_auth(send)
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
            self._handle_auth(send_fn)
        elif kind == UNLOCKED:
            log.info("Dead Man's Switch auth succeeded")
            if self._on_auth_result:
                self._on_auth_result(True, line.strip())
        elif kind == REFUSED:
            log.warning("Dead Man's Switch auth failed: %s", line.strip())
            if self._on_auth_result:
                self._on_auth_result(False, line.strip())
        return kind is not None

    def _handle_auth(self, send_fn: Callable[[str], None]):
        """Ask the auth handler for the password and write it once through *send_fn*."""
        if not self._on_auth_required:
            log.warning("Auth required but no handler set")
            return
        password = self._on_auth_required()
        if password is None:
            log.info("Auth cancelled by user")
            return
        send_fn(password)
        # A Python str is immutable and cannot be wiped in place; rebinding it to a new string
        # does NOT scrub the original bytes from memory (the old claim here was a no-op). Drop the
        # reference promptly so GC can reclaim it. True in-memory zeroization would require carrying
        # the password as a bytearray end-to-end (as suicide_setup.build does for provisioning).
        del password
