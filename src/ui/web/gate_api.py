"""The access gate from inside the app: a password, a key, the policy, a recovery code, and
removing the gate.

Every route here changes what protects the app. So every one is refused unless it is asked at
this computer: the app open to this computer alone, and the request made here, as
:func:`made_here` says, with what it cannot tell. Of the routes that read, set, change or remove
the gate, a signed-in device on the network whose request reaches the app under that device's own
address, or under a name that is not ``localhost`` or a loopback address, reads the gate's state
(``/api/gate-status`` and ``/api/gate/duress``) and nothing more: a request that would set, change
or remove the gate is refused before any proof is asked and before any count of failures changes.
The activity log, which a signed-in device can read, records each failed proof at the gate with
its count of failures.

A gate that is set is asked again before it is changed: the current admin password, the key in
its drive, or the recovery code. A wrong answer is a failed attempt for the gate's cooldown. It
does not count toward the duress wipe, because the session is already open. What can be judged
from the request alone is judged before the gate is asked, so a mistake in a field is no attempt.
What only the gate's settings or the vault can answer is judged after, so that nobody learns it
without the proof.

No secret is logged or put into an address. The activity log gets its record of a change where
the change is made (``src/security/gate_admin.py``), and of a wrong answer to the gate's question
where the gate is asked.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from ipaddress import ip_address
from typing import Any, Callable, NamedTuple
from urllib.parse import urlsplit

from flask import jsonify, request

from src.security import access_gate, duress_wipe, gate_admin, vault
from src.security import physical_key as pk
from src.security.file_lock import LockNotHeld
from src.security.macro_storage_owner import StorageUnavailable

log = logging.getLogger(__name__)

_FORWARDED = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded")
_NOT_A_NUMBER = (f"The number of wrong secrets is a whole number: 0 for off, or "
                 f"{duress_wipe.FLOOR} to {duress_wipe.LIMIT}.")


def duress() -> dict:
    """The duress wipe as the card shows it: the number it is set to, the numbers it takes, and
    what it destroys and leaves, in the wipe's own words."""
    return {"threshold": pk.wipe_threshold(), "floor": duress_wipe.FLOOR,
            "limit": duress_wipe.LIMIT,
            "destroys": [item.words for item in duress_wipe.WIPED],
            "keeps": [item.words for item in duress_wipe.KEPT]}


#: What the last check of the recovery code found, and what it was a check of.
_last_check: tuple[tuple, bool] | None = None


def _checked_of() -> tuple:
    """What a check of the recovery code is a check of: the vault on disk, and the code the
    gate accepts, named by a digest of its verifier. Read without the store's lock."""
    code = pk.load_config().get("recovery")
    return (vault.generation(), None if code is None else hashlib.sha256(
        json.dumps(code, sort_keys=True).encode("utf-8")).hexdigest())


def state() -> dict:
    """The gate as the card shows it: ``access_gate.gate_state()``, and under
    ``recovery_proven`` whether the recovery code the gate accepts was seen to open this vault
    (``gate_admin.way_out``). A code that is set, or confirmed, works at the gate and says
    nothing of that.

    A page reads this while it loads, so nothing is checked here: no lock is taken and nothing
    is waited for. It repeats what the last change found (:func:`checked_state`), while this
    session holds an open vault and the vault and the gate's code are the ones that were
    checked. Otherwise it says None."""
    last = _last_check
    known = (last is not None and access_gate.get_current_vault() is not None
             and last[0] == _checked_of())
    return {**access_gate.gate_state(), "recovery_proven": last[1] if known else None}


NOTHING_STARTED = "Nothing was started. What stops, disconnects or closes still works."
NOT_SHOWN = "Not shown until then. What stops, disconnects or closes still works."
UNREADABLE = ("The access gate's settings could not be read. Try again. If it stays so, close the app "
              "and start it again: the start says how to repair them.")


class Shut(NamedTuple):
    """Why the older pages start and show nothing now."""
    state: str
    words: str
    wait: int  #: seconds left, 0 when that is not known

    @property
    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.wait)} if self.wait else {}

    def says(self, shown: bool = False) -> str:
        """The words for a request that would have *shown* something, or started it."""
        if self.state == "unreadable":
            return self.words
        return f"{self.words} {NOT_SHOWN if shown else NOTHING_STARTED}"


def shut() -> Shut | None:
    """Why this copy starts and shows nothing on the older pages now, or None: a gate that is set
    counts down after wrong answers. This never raises. A state that cannot be read is shut."""
    unreadable = Shut("unreadable", UNREADABLE, 0)
    try:
        # Judged from one read. A second that failed would give the defaults, which hold no wrong
        # answers, for a gate the first saw to be set.
        gate = pk.load_config()
        if "__corrupt__" in gate:
            return unreadable
        wait = pk._lockout_remaining(gate) if gate["password"] or gate["key"] else 0
        if not wait:
            return None
        # Writes down a clock that went back. Until then every look starts the wait again.
        pk.lockout_status()
    except Exception:
        log.exception("The access gate's state could not be read")
        return unreadable
    return Shut("locked", f"The access gate is locked for {access_gate.as_time(wait)} "
                          "after wrong answers.", wait)


def refusal(shown: bool = False):
    """The answer in place of what a request asks for while the gate is :func:`shut`, or None.
    *shown* says the request reads."""
    closed = shut()
    if closed is None:
        return None
    answer = jsonify({"error": closed.says(shown), "refused": True, "gate": closed.state,
                      "retry_after": closed.wait})
    answer.status_code = 423
    answer.headers.update(closed.headers)
    return answer


def allows_operator(vault: Callable) -> bool:
    """A valid web session may still have a locked local access gate."""
    gate = state()
    return (not gate["locked"] and shut() is None and gate["vault"] != "corrupt"
            and (gate["state"] == "unconfigured"
                 or (gate["state"] == "configured" and vault() is not None)))


def checked_state() -> dict:
    """:func:`state` for the answer to a change, after the recovery code is checked against the
    open vault. The check takes the store's lock and can wait for it. What it finds is None
    when it cannot be made now: this session holds no open vault, or the lock could not be
    had."""
    global _last_check
    opened, of = access_gate.get_current_vault(), _checked_of()
    try:
        proven = None if opened is None else gate_admin.way_out(opened)
    except StorageUnavailable:
        proven = None
    _last_check = None if proven is None else (of, proven)
    return state()


class _Refused(Exception):
    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(message)
        self.status, self.body = status, {"error": error, "message": message}


def _sentence(error: ValueError) -> str:
    said = str(error)
    return said[:1].upper() + said[1:] + "."


def refusals(view):
    """Answer a refusal raised in *view* with its status and its words."""
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except _Refused as refused:
            return jsonify(refused.body), refused.status
    wrapped.__name__ = view.__name__
    return wrapped


def _loopback_address(text: str) -> bool:
    try:
        return ip_address(text).is_loopback
    except ValueError:
        return False


def from_loopback() -> bool:
    """Whether the request came from this computer's own loopback address. A proxy on this
    computer does too: :func:`made_here` says whether the request was made here."""
    return _loopback_address(request.remote_addr or "")


def _names_this_computer(host: str) -> bool:
    """Whether a request's Host names this computer's loopback: ``localhost`` or a loopback
    address, with any port. Nothing is looked up."""
    try:
        name = urlsplit("//" + host).hostname or ""
    except ValueError:
        return False
    return name == "localhost" or _loopback_address(name)


def _host_carried() -> str:
    """The Host the request itself carries, as Werkzeug reads it, or "" when it carries none.
    With no Host header, Werkzeug's ``request.host`` is the address the server listens on,
    which names this computer on a loopback bind."""
    return request.host if request.headers.get("Host") else ""


def made_here(behind_proxy: bool) -> bool:
    """Whether the request was made at this computer: from its loopback address, with a Host
    header of its own that is ``localhost`` or a loopback address, and with no forwarded header.
    So a Host that names anything else, a Host that is missing or empty, and any forwarded
    header, empty or not, are refused. *behind_proxy* says a proxy is trusted to speak for
    other addresses. Behind one, every request arrives from this computer, so none is taken as
    made at it, and every route that asks this refuses every request.

    Two cases cannot be told from a request made here: a relay on this computer that writes a
    loopback name as the Host and adds no forwarded header, and a browser on another computer
    that reaches its own ``localhost`` through a forwarded port, such as an SSH tunnel. A
    program that is not a browser can write any Host."""
    return (from_loopback() and not behind_proxy and _names_this_computer(_host_carried())
            and not _forwarded())


def _forwarded() -> bool:
    return any(name in request.headers for name in _FORWARDED)


def only_here(what: str, behind_proxy: bool, local_only: bool | None = None) -> str:
    """The words that refuse *what* to a request not made at this computer. *local_only* is
    how the app is open, for a route that also asks that, and None for one that does not.

    They name the address that works only when the request came from this computer with no
    proxy set and no forwarded header, and the app is open as the route asks: then only its
    Host kept it from being taken, and the same request at 127.0.0.1 is. Anything else would be
    refused there too. A request from the network learns from them nothing that ``SECURITY.md``
    does not say."""
    alone = "" if local_only is None else " while the app is open to this computer alone"
    words = f"{what} only at this computer: in the app's own window, or in a browser on it{alone}."
    if local_only is not False and from_loopback() and not behind_proxy and not _forwarded():
        words += " On this computer, use 127.0.0.1 or localhost with the same port."
    return words


def asked_here(local_only: bool, behind_proxy: bool,
               what: str = "The access gate is changed") -> None:
    """Refuse unless the request was made at this computer. It comes before everything else in
    a route: a device on the network must not reach the gate's failure count.

    *local_only* says the app is open to this computer alone. :func:`made_here` says what
    *behind_proxy* means.
    """
    if not (local_only and made_here(behind_proxy)):
        raise _Refused(403, "not_here", only_here(what, behind_proxy, local_only))


def sent(*fields: str) -> dict:
    """The request's body, which may hold these fields and no others, each as text."""
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict) or set(data) - {*fields, "_csrf"}:
        raise _Refused(400, "invalid", "Send only: " + ", ".join(fields) + ".")
    for name in fields:
        if name in data and data[name] is not None and type(data[name]) is not str:
            raise _Refused(400, "invalid", f"{name} is text.")
    return data


def proved(data: dict) -> str | None:
    """The answer to the gate's question, once the gate has taken it."""
    if pk.config_is_corrupt():
        raise _Refused(409, "corrupt", UNREADABLE)
    current = data.get("current") or None
    granted, why = access_gate.prove(current)
    if not granted:
        raise _Refused(403, "not_proved", why)
    return current


def register(app, *, requires_auth, requires_csrf, local_only: bool,
             behind_proxy: bool) -> None:
    """Add the ``/api/gate`` routes to *app*. :func:`asked_here` says what the two flags mean."""

    def here() -> None:
        asked_here(local_only, behind_proxy)

    def vault_for(current: str | None):
        return access_gate.open_vault_for_change((lambda: current) if current else None)

    def vault_opened(password: str | None = None) -> bool:
        # The gate has taken the change by now, so what fails here is no failure of it. The
        # error's own words can hold a path with the account's name.
        try:
            return access_gate.adopt_vault(password)
        except Exception as failed:
            log.warning("The gate was changed. The vault could not be opened now (%s).",
                        type(failed).__name__)
            return False

    def done(**also: Any):
        return jsonify({"ok": True, "state": checked_state(), **also})

    def change(make: Callable[[], Any]) -> Any:
        try:
            return make()
        except gate_admin.NeedsOpenVault as closed:
            raise _Refused(409, "needs_open_vault", str(closed)) from None
        except gate_admin.NeedsAnswer as price:
            raise _Refused(409, "needs_answer", str(price)) from None
        except gate_admin.Refused as refused:
            raise _Refused(409, "refused", str(refused)) from None
        except gate_admin.Unfinished as unfinished:
            raise _Refused(409, "unfinished", str(unfinished)) from None
        except LockNotHeld as held:
            raise _Refused(409, "in_use", str(held)) from None

    def judged(make: Callable[[], Any], words: Callable[[ValueError], str] = str) -> None:
        try:
            make()
        except ValueError as unusable:
            raise _Refused(400, "invalid", words(unusable)) from None

    def yes(data: dict, field: str) -> bool:
        """The user's answer to a price the app told them. Only the word yes is one."""
        return data.get(field) == "yes"

    @app.route("/api/gate/drives")
    @requires_auth
    @refusals
    def gate_drives():
        here()
        found = pk.key_drives()
        return jsonify({"drives": [str(drive.top) for drive in found],
                        "fixed": [str(drive.top) for drive in found if not drive.removable],
                        "fixed_mark": pk.FIXED_MARK, "fixed_note": pk.FIXED_NOTE})

    @app.route("/api/gate/password", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_password():
        here()
        data = sent("new", "current", "alone")
        new = data.get("new")
        if not new:
            raise _Refused(400, "invalid", "Type the new admin password.")
        change(lambda: gate_admin.usable_password(new))
        current = proved(data)
        change(lambda: gate_admin.change_password(new, vault_for(current),
                                                  alone=yes(data, "alone")))
        return done(vault_open=vault_opened(new))

    @app.route("/api/gate/key", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_key():
        here()
        data = sent("drive", "current")
        drive = data.get("drive")
        if drive not in [str(found.top) for found in pk.key_drives()]:
            raise _Refused(400, "invalid", "Pick one of the drives that are listed now.")
        current = proved(data)
        try:
            key_id = change(lambda: gate_admin.enroll_key(drive, vault_for(current),
                                                          password=current))
        except OSError as failed:
            why = f" ({failed.strerror})" if failed.strerror else ""
            raise _Refused(500, "not_written",
                           f"The key could not be written{why}. Nothing was changed.") from None
        opened = vault_opened()
        state = checked_state()
        answer = {"ok": True, "state": state, "key_id": key_id, "vault_open": opened}
        if state["key_id"] != key_id:
            # The key counts as made once its file is in place. The gate takes it one write later,
            # and until then the file may open nothing.
            answer |= {"ok": False, "message": (
                f"The key {key_id} is on the drive, but the last step at the gate was refused. "
                "Until the gate takes it, it may open nothing. Make a new key again.")}
        return jsonify(answer)

    @app.route("/api/gate/policy", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_policy():
        here()
        data = sent("policy", "current", "without_code")
        judged(lambda: pk.check_policy_name(data.get("policy")))
        current = proved(data)
        judged(lambda: change(lambda: gate_admin.set_policy(
            data.get("policy"), vault_for(current), password=current,
            without_code=yes(data, "without_code"))))
        return done()

    @app.route("/api/gate/duress")
    @requires_auth
    def gate_duress():
        return jsonify(duress())

    @app.route("/api/gate/duress", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_duress_set():
        # The number is typed twice to turn the wipe on: one request sent by mistake must not
        # arm something that destroys the vault.
        here()
        data = sent("threshold", "again", "current")
        typed = data.get("threshold")
        if type(typed) is not str or not re.fullmatch("[0-9]{1,3}", typed):
            raise _Refused(400, "invalid", _NOT_A_NUMBER)
        threshold = int(typed)
        if threshold and data.get("again") != typed:
            raise _Refused(400, "invalid", "Type the number a second time to turn the wipe on. "
                           "The two were not the same.")
        judged(lambda: pk.check_wipe_threshold(threshold), _sentence)
        proved(data)
        judged(lambda: change(lambda: gate_admin.set_duress_wipe(threshold)), _sentence)
        return done(duress=duress())

    @app.route("/api/gate/recovery-code", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_recovery_code():
        here()
        current = proved(sent("current"))
        code = change(lambda: gate_admin.make_recovery_code(vault_for(current)))
        return done(code=code)

    @app.route("/api/gate/recovery-code/confirm", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_recovery_code_confirm():
        # The code itself is what is asked for here: only the page that was shown it has it.
        here()
        code = sent("code").get("code")
        change(lambda: gate_admin.confirm_recovery_code(code, access_gate.get_current_vault()))
        return done()

    @app.route("/api/gate/recovery-code/drop", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_recovery_code_drop():
        here()
        current = proved(sent("current"))
        change(lambda: gate_admin.drop_unconfirmed_recovery_code(vault_for(current)))
        return done()

    @app.route("/api/gate/recovery-code/remove", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_recovery_code_remove():
        here()
        data = sent("current", "without_code", "gate_only")
        current = proved(data)
        gate_only = yes(data, "gate_only")
        authority = vault_for(current)
        change(lambda: gate_admin.remove_recovery_code(
            authority, without_code=yes(data, "without_code"), gate_only=gate_only))
        return done(gate_only=gate_only and authority is None and vault.exists())

    @app.route("/api/gate/remove", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def gate_remove():
        here()
        current = proved(sent("current"))
        kept = change(lambda: gate_admin.remove_gate(vault_for(current)))
        return done(vault_kept=kept)
