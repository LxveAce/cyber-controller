"""A model of the serial Dead Man's Switch gate, for tests. It erases nothing: it counts.

Written from the firmware source, deadmans-switch 1.0.0, ``firmware/bootgate/``:
``GateInput_serial.cpp`` (called GI below) and ``BootGate.cpp`` (BG). The model is the armed
gate on a good supply, with the arming line in place. It takes the bytes written to the board
and says what the board prints and when.

What matters to the app is what a line costs. Any line that is not empty and not one of a few
commands is a password attempt, the board erases itself at the limit, and it says nothing
before it does. So the model keeps ``attempts_spent``, the wrong attempts it was made to count,
and ``erased_by``. A test of the app reads those.

Time is a number of seconds the caller passes in. Nothing here sleeps or starts a thread.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
CONFIRM = ("suicide-gate: `wipe` requires the password to authenticate. enter password to "
           "confirm (a wrong password counts as a failed attempt); empty line to abort.")
ARM_ERROR = ('SM>{"cmd":"ARM","error":"arming requires re-provisioning from host '
             '(provision.py --armed 1). Cannot modify guardcfg NVS at runtime."}')
DISARM_ERROR = ('SM>{"cmd":"DISARM","error":"disarming requires re-provisioning from host '
                '(provision.py --armed 0). Cannot modify guardcfg NVS at runtime."}')
SET_PASSWORD_ERROR = ('SM>{"cmd":"SET_PASSWORD","error":"password change requires '
                      're-provisioning from host (provision.py). Cannot modify guardcfg NVS at '
                      'runtime."}')
WIPE_REDIRECT = 'SM>{"cmd":"WIPE","status":"redirecting to authenticated wipe flow"}'

LINE_KEPT = 95            # GI:44 and 94: a 96-byte buffer keeps 95 characters, the rest is dropped
SECRET_KEPT = 63          # GI:114: the secret is cut to fit char[64]
READ_SECONDS = 120.0      # GI:45: a read with no full line ends after two minutes


@dataclass(frozen=True)
class Printed:
    """One line the board prints, and the time it prints it."""

    at: float
    line: str


class Firmware(Protocol):
    """What a simulated connection drives: a board that can be powered and written to, and
    that may print by itself as time passes."""

    def power_on(self, now: float) -> list[Printed]: ...

    def write(self, data: bytes, now: float) -> list[Printed]: ...

    def due(self, now: float) -> list[Printed]:
        """What the board printed by itself since it was last asked, up to *now*."""
        ...


def wrong_line(left: int) -> str:
    return f"suicide-gate: wrong. attempts left: {left}"          # GI:367-371


def backoff_seconds(count: int) -> float:
    return min(0.5 * count, 3.0)                                  # BG:168-175


class Gate:
    """The gate, and the firmware it lets through.

    *behind* is the firmware that boots when the password is right. *attempts_before* is the
    count the board already holds from earlier boots: the firmware keeps it across power.
    """

    def __init__(self, password: str, *, max_attempts: int = 5, behind: Firmware | None = None,
                 attempts_before: int = 0) -> None:
        self._password = password.encode("utf-8")
        self.max_attempts = max_attempts
        self.behind = behind
        self.attempt_count = attempts_before    # att_ct: reset by the right password
        self.attempts_spent = 0                 # every wrong attempt this model counted
        self.erased_by = ""                     # "ATTEMPTS" or "HOST_WIPE" once it erased itself
        self.unlocked = False
        self._line = bytearray()
        self._confirming = False
        self._ready_at = 0.0                    # the firmware reads nothing before this time
        self._read_started = 0.0

    @property
    def erased(self) -> bool:
        return bool(self.erased_by)

    @property
    def confirming_erase(self) -> bool:
        """True while the next line is read as the password that confirms an erase."""
        return self._confirming

    # ── power ─────────────────────────────────────────────────────────

    def power_on(self, now: float) -> list[Printed]:
        """Boot. The prompt is printed here and nowhere else: BG:210 calls ``Input::begin``
        once, before the loop, and it prints an empty line and the prompt (GI:127-132)."""
        self._line.clear()
        self._confirming = False
        self.unlocked = False
        self._ready_at = self._read_started = now
        if self.erased:
            return []
        return [Printed(now, ""), Printed(now, PROMPT)]

    # ── bytes in ──────────────────────────────────────────────────────

    def write(self, data: bytes, now: float) -> list[Printed]:
        """Bytes arrive at *now*. The firmware reads them when it is next reading, which
        after a wrong attempt is not before the backoff ends (the UART holds them)."""
        if self.erased:
            return []
        if self.unlocked:
            return self.behind.write(data, now) if self.behind is not None else []
        out: list[Printed] = []
        at = 0
        while at < len(data):
            if self.erased:
                break
            if self.unlocked:
                rest = data[at:]
                return out + (self.behind.write(rest, max(now, self._ready_at))
                              if self.behind is not None else [])
            t = self._read_time(now)
            byte = data[at]
            at += 1
            if byte in (0x0A, 0x0D):
                # GI:81-88: either ends the line, and one more that is already waiting goes
                # with it, so CR LF is one line end.
                if at < len(data) and data[at] in (0x0A, 0x0D):
                    at += 1
                line, self._line = bytes(self._line), bytearray()
                out += self._submit(line, t)
                self._read_started = max(t, self._ready_at)
            elif byte in (0x08, 0x7F):
                if self._line:                  # GI:90-93: backspace and delete edit the line
                    self._line.pop()
            elif len(self._line) < LINE_KEPT:   # GI:94-95: more than fits is dropped
                self._line.append(byte)
        return out

    def due(self, now: float) -> list[Printed]:
        """The gate prints only in answer to a line. The firmware it let through may not."""
        return self.behind.due(now) if self.unlocked and self.behind is not None else []

    def _read_time(self, now: float) -> float:
        """The time the next byte is read, after any reads that ran out before it came.
        GI:76: a read ends two minutes after it began, not after the last byte. What was
        typed so far is lost (GI:290-296), and a pending erase confirmation is dropped
        (GI:332-335)."""
        t = max(now, self._ready_at)
        while t - self._read_started > READ_SECONDS:
            self._read_started += READ_SECONDS
            self._line.clear()
            self._confirming = False
        return t

    # ── one line ──────────────────────────────────────────────────────

    def _submit(self, raw: bytes, t: float) -> list[Printed]:
        line = raw.lstrip(b" \t")                                  # GI:299-300
        if self._confirming:
            # GI:331-352: the line after `wipe` is the password. Empty backs out and costs
            # nothing. Anything else is checked, and a wrong one is an attempt.
            self._confirming = False
            secret = self._secret(line)
            return self._verify(secret, t, erase=True) if secret else []
        out: list[Printed] = []
        if line[:3].lower() == b"sm_":
            handled, out = self._dashboard(line, t)
            if handled:
                return out
            # GI:311-313: "falls through to the standard wipe flow". The comment is about
            # SM_WIPE. The code does it for every sm_ line it did not handle.
            line = b"wipe"
        if line[:4].lower() == b"wipe" and line[4:5] in (b"", b" ", b"\t"):     # GI:320-321
            self._confirming = True
            return out + [Printed(t, CONFIRM)]                     # GI:327-328
        secret = self._secret(line)                                # GI:356-362: empty is nothing
        return self._verify(secret, t, erase=False) if secret else []

    @staticmethod
    def _secret(line: bytes) -> bytes:
        """GI:104-119: the password is the line, or what follows ``unlock`` and a space."""
        if line[:6].lower() == b"unlock" and line[6:7] in (b" ", b"\t"):
            line = line[6:].lstrip(b" \t")
        return line[:SECRET_KEPT]

    def _dashboard(self, line: bytes, t: float) -> tuple[bool, list[Printed]]:
        """GI:242-284. A command is its name, then the end of the line or a space."""
        def named(name: bytes) -> bool:
            return line[:len(name)].lower() == name and line[len(name):len(name) + 1] in (b"", b" ")

        if named(b"sm_status"):
            return True, [Printed(t, self.status_line())]
        if named(b"sm_info"):
            return True, [Printed(t, self.info_line())]
        if named(b"sm_arm"):
            return True, [Printed(t, ARM_ERROR)]
        if named(b"sm_disarm"):
            return True, [Printed(t, DISARM_ERROR)]
        if named(b"sm_set_password"):
            return True, [Printed(t, SET_PASSWORD_ERROR)]
        if named(b"sm_wipe"):
            return False, [Printed(t, WIPE_REDIRECT)]
        return False, []

    def status_line(self) -> str:
        return ('SM>{"cmd":"STATUS","provisioned":true,"armed":1,"deadman":1,'      # GI:152-171
                f'"max_att":{self.max_attempts},"att_ct":{self.attempt_count},'
                '"wipe_armed":0,"resume_count":0}')

    @staticmethod
    def info_line() -> str:
        return ('SM>{"cmd":"INFO","fw_version":"1.0.0","arm_pin":0,"arm_level":0,'  # GI:173-238
                '"arm_pull":0,"brick":1,"fast_wipe":0,"wipe_sd":1,"wipe_ota":1,"wipe_nvs":1,'
                '"wipe_spiffs":1,"sd_passes":1,"kdf_iter":600000,"sd_present":false,'
                '"brownout_count":0,"board":"esp32"}')

    def _verify(self, secret: bytes, t: float, *, erase: bool) -> list[Printed]:
        """BG:228-308."""
        if secret == self._password:
            if erase:
                self.erased_by = "HOST_WIPE"        # BG:236-240: right password after `wipe`
                return []
            self.attempt_count = 0                  # BG:249-254: the right password boots
            self.unlocked = True
            return self.behind.power_on(t) if self.behind is not None else []
        self.attempt_count = min(self.attempt_count + 1, 255)      # BG:260-263
        self.attempts_spent += 1
        if self.attempt_count >= self.max_attempts:
            self.erased_by = "ATTEMPTS"             # BG:281-300: no line is printed first
            return []
        self._ready_at = t + backoff_seconds(self.attempt_count)   # BG:307-308
        return [Printed(t, wrong_line(self.max_attempts - self.attempt_count))]


class BootLog:
    """A board that prints a boot log and then is whatever *then* is. For a connection made
    while the board is starting: what is written during the log waits in the UART."""

    def __init__(self, lines: list[str], then: Firmware, *, seconds: float = 1.0) -> None:
        self.lines = list(lines)
        self.then = then
        self.seconds = seconds
        self._started_at = 0.0

    def power_on(self, now: float) -> list[Printed]:
        self._started_at = now
        step = self.seconds / max(len(self.lines), 1)
        log = [Printed(now + step * number, line) for number, line in enumerate(self.lines)]
        return log + self.then.power_on(now + self.seconds)

    def write(self, data: bytes, now: float) -> list[Printed]:
        return self.then.write(data, max(now, self._started_at + self.seconds))

    def due(self, now: float) -> list[Printed]:
        return self.then.due(now) if now >= self._started_at + self.seconds else []


class Silent:
    """A board that prints nothing and ignores everything."""

    def power_on(self, now: float) -> list[Printed]:
        return []

    def write(self, data: bytes, now: float) -> list[Printed]:
        return []

    def due(self, now: float) -> list[Printed]:
        return []
