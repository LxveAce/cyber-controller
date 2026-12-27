"""Single-use credentials shared only by a local shell (the desktop window, or the browser this
app opens) and its server."""

from __future__ import annotations

import os
import secrets
import threading
from enum import Enum
from time import monotonic

#: Bind hosts only this computer can reach. A sign-in token is issued for these and no others.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class BootstrapResult(Enum):
    ABSENT = "absent"
    INVALID = "invalid"
    CONSUMED = "consumed"


class DesktopBootstrap:
    """Keep at most one pending token, with atomic rotation and consumption.

    The shell that starts the server owns this object and issues the token with ``rotate``.
    HTTP handlers can only consume the current token; there is no issuance route.
    A string seed preserves existing desktop callers that supply their own token.

    ``credential`` is the (user, password) web login a desktop shell made for its own server,
    or None when the server resolves its login itself.
    """

    def __init__(self, token: str | None = None, *,
                 credential: tuple[str, str] | None = None, lifetime: int | None = None) -> None:
        self._lock = threading.Lock()
        self._token = token.encode("utf-8") if token else None
        self.credential = credential
        self._lifetime = lifetime
        self._expires = monotonic() + lifetime if token and lifetime is not None else None

    @classmethod
    def for_shell(cls) -> DesktopBootstrap:
        """A holder for a desktop shell, with a fresh web login for the shell's own server.

        Nobody types this login: the shell's window signs in with the token. It exists so the
        loopback port still asks anything else on this computer for a password. It travels in
        this object and not in the environment, where every child process could read it.
        """
        user = os.environ.get("CC_WEB_USER", "cc-desktop")
        return cls(credential=(user, secrets.token_urlsafe(24)))

    def rotate(self) -> str:
        """Issue a fresh token and invalidate any preceding unused token."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._token = token.encode("ascii")
            if self._lifetime is not None:
                self._expires = monotonic() + self._lifetime
        return token

    def invalidate(self) -> None:
        """Retire any unused credential when its local runtime closes."""
        with self._lock:
            self._token = None

    def consume(self, candidate: str) -> BootstrapResult:
        """Compare and consume under one lock, so concurrent requests cannot win twice."""
        with self._lock:
            if self._expires is not None and monotonic() >= self._expires:
                self._token = None
            if self._token is None:
                return BootstrapResult.ABSENT
            if not candidate or not secrets.compare_digest(candidate.encode("utf-8"), self._token):
                return BootstrapResult.INVALID
            self._token = None
            return BootstrapResult.CONSUMED
