"""The conversation at the access gate's unlock prompt, with no window in it.

Which fields the prompt of this gate shows, what one attempt comes to, and when the prompt
closes. A dialog is a face of it: Qt's where Qt draws the windows, the native one on Windows.
Both ask the same things and close for the same reasons, because neither holds a rule of its
own.

The gate's own rules are not here. What counts as an attempt, the lockout and the duress wipe
are in ``physical_key.check_access``, which every attempt goes through.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.security import gate_admin
from src.security import physical_key as pk

MAX_TRIES = 5

#: What the prompt adds when the vault still opens with a factor the policy does not ask for
#: alone. The questions come once the owner is in (access_gate.enforce).
_CHOICES = ("Once you are in you are asked about it: make or prove a recovery code, answer yes "
            "to go on without one, or leave it for now.")
#: The same under ``both``, where no yes stands in for a recovery code.
_BOTH_CHOICES = "Once you are in, make or prove a recovery code, or leave it for now."

_POLICY = {
    "both": "Enter the admin password AND insert the physical key.",
    "either": "Enter the admin password OR insert the physical key.",
    "password": "Enter the admin password.",
    "key": "Insert the physical key USB.",
}


@dataclass(frozen=True)
class Asks:
    """What the prompt of this gate shows."""

    #: The sentence under the heading: what the policy wants.
    policy: str
    password: bool
    key: bool
    #: A field for the recovery code. It is shown as typed: 28 characters copied from paper.
    recovery: bool


@dataclass(frozen=True)
class Answer:
    """What one attempt came to."""

    granted: bool
    #: The prompt closes: the gate opened, the attempt set the duress wipe off, or no attempt
    #: is left.
    over: bool
    #: What the status line says. Empty when the gate opened, and after a wipe: the start that
    #: follows a wipe says what happened.
    message: str
    #: The password or the recovery code that opened the gate, which opens the vault too.
    secret: str | None = None


class Unlock:
    """One conversation at the prompt: five attempts at most."""

    def __init__(self) -> None:
        config = pk.load_config()
        password, key = config.get("password") is not None, config.get("key") is not None
        policy = config.get("policy", pk.DEFAULT_POLICY)
        if password != key and policy in ("both", "either"):
            # The policy joins what the gate has. With only one thing set there is nothing to
            # join, and the prompt does not ask for a key or a password the gate never had.
            policy = "password" if password else "key"
        recovery = pk.has_recovery()
        sentence = _POLICY.get(policy, "Authenticate to continue.")
        if policy == "both" and recovery:
            # The pair opens the vault, and the code is the one other way in.
            sentence = sentence[:-1] + ", or type the recovery code."
        still = gate_admin.what_still_opens()
        if still:
            sentence = f"{sentence} {still} {_BOTH_CHOICES if policy == 'both' else _CHOICES}"
        self.asks = Asks(policy=sentence, password=password, key=key, recovery=recovery)
        self._tries = 0

    def key_line(self) -> tuple[str, bool]:
        """What the prompt says of the key right now, and whether it is in."""
        present = pk.key_present()
        return "Physical key: " + ("detected ✓" if present else "not detected"), present

    def attempt(self, password: str = "", code: str = "") -> Answer:
        """Try what is in the two fields. A field the prompt does not show is ``""``.

        A recovery code goes the way a password does: the gate tells which it was given. The
        code is tried when there is one, whatever is in the password field.
        """
        secret = code.strip() or password or None
        granted, reason = pk.check_access(password=secret)
        if granted:
            return Answer(True, True, "", secret)
        self._tries += 1
        if pk.wiped() is not None:
            return Answer(False, True, "")
        left = MAX_TRIES - self._tries
        if left <= 0:
            return Answer(False, True, "Too many failed attempts — exiting.")
        return Answer(False, False, f"Access denied: {reason}. {left} attempt(s) left.")
