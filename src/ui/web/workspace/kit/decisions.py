"""Single-use, short-lived workspace review challenges for this application instance."""

import hashlib
import secrets
import time
from collections import OrderedDict
from threading import Lock

from src.core import safety

CONSEQUENCES = {
    "TX": "Transmit a signal.",
    "WRITES": "Write or change stored data or device state.",
    "ERASES": "Erase data. This may be irreversible.",
    "SHARES": "Share data outside this workspace.",
    "ADMIN": "Change administrative settings or access.",
}


def consequences(command):
    lines = [CONSEQUENCES[name] for name in command["dangerClass"]]
    danger = safety.worst_of(*command["qualifiers"])
    if danger != safety.SAFE:
        lines.append(safety.lab_only_warning_text(command["label"], danger))
    return "\n".join(lines)


class Decisions:
    """Keep only pending challenge digests. Confirmation belongs to one request."""

    def __init__(self, now=time.monotonic):
        self._now = now
        self._pending = OrderedDict()
        self._lock = Lock()

    def issue(self, key):
        digest = hashlib.sha256(key.encode()).digest()
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = self._now()
            while self._pending:
                expires, _ = next(iter(self._pending.values()))
                if expires > now and len(self._pending) < 256:
                    break
                self._pending.popitem(last=False)
            for previous, (_, saved) in self._pending.items():
                if saved == digest:
                    self._pending.pop(previous, None)
                    break
            self._pending[token] = (now + 60, digest)
        return token

    def take(self, token):
        with self._lock:
            return self._pending.pop(token, None)

    def accepts(self, challenge, key):
        if challenge is None:
            return False
        expires, digest = challenge
        return self._now() < expires and secrets.compare_digest(
            digest, hashlib.sha256(key.encode()).digest()
        )
