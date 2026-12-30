"""One password change at a time, from checking the sign-in to retiring old connections."""

from dataclasses import dataclass
from threading import Lock
from typing import Literal

from flask import session

from src.security import web_auth, web_lockout
from src.security.file_lock import LockNotHeld
from src.ui.web import gate_api

State = Literal["changed", "cleared", "not_here", "stale", "invalid_name", "not_counted",
                "locked", "missing", "wrong", "short", "not_saved"]


@dataclass(frozen=True)
class Outcome:
    state: State
    username: str = ""
    removed: bool = False
    remaining_secs: int = 0


@dataclass(frozen=True)
class Facts:
    username: str
    source: Literal["saved", "env", "generated"]
    saved: bool


class SaveError(Exception):
    """Storage failure for the older HTTP endpoint."""


class WebLogin:
    def __init__(self, creds, *, behind_proxy, client_ip, live, revoke, audit, counted):
        self._creds = creds
        self._behind_proxy = behind_proxy
        self._client_ip = client_ip
        self._live = live
        self._revoke = revoke
        self._audit = audit
        self._audit_counted = counted
        self._lock = Lock()

    def facts(self) -> Facts:
        with self._lock:
            return Facts(self._creds.username, self._creds.source, web_auth.has_stored_password())

    @staticmethod
    def valid_name(name: str) -> bool:
        return ":" not in name and name.isprintable()

    def change(self, current: object, *, new: str = "", username: str = "",
               reset: bool = False, legacy: bool = False) -> Outcome:
        with self._lock:
            if not gate_api.made_here(self._behind_proxy):
                return Outcome("not_here")
            if not self._live():
                return Outcome("stale")
            creds = self._creds
            name = username.strip() or creds.username
            if not reset and not self.valid_name(name):
                return Outcome("invalid_name")
            ip = self._client_ip()
            typed = isinstance(current, str) and bool(current)
            try:
                count = web_lockout.take_attempt(ip) if typed else web_lockout.status(ip)
            except LockNotHeld:
                return Outcome("not_counted")
            if count["locked"]:
                self._audit_counted("web_password_refused", why="locked",
                                    remaining=count["remaining_secs"])
                return Outcome("locked", remaining_secs=count["remaining_secs"])
            if not typed:
                return Outcome("missing")
            user = session.get("user")
            if not creds.verify(creds.username, current):
                self._audit_counted("web_password_refused", user=user, why="wrong")
                return Outcome("wrong")
            web_lockout.record_success(ip)
            if not reset and len(new) < web_auth.MIN_PASSWORD_LEN:
                return Outcome("short")
            try:
                if reset:
                    removed, generation = web_auth.clear_and_rotate(creds)
                    result = Outcome("cleared", removed=removed)
                else:
                    generation = web_auth.apply_web_password(creds, new, name)
                    result = Outcome("changed", username=name)
            except Exception as exc:
                # Only the older HTTP endpoint formats the storage error for its caller.
                if legacy:
                    raise SaveError(str(exc)) from exc
                return Outcome("not_saved")
            session["cred_gen"] = generation
            self._revoke()
            if reset:
                self._audit("web_password_reset", user=user)
            else:
                self._audit("web_password_set", user=user, new_user=name)
            return result
