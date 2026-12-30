"""Web sign-in is independent of the gate at startup."""

from dataclasses import dataclass
from typing import Annotated

from flask import current_app
from flask import request as http

from src.security import web_auth, web_lockout
from src.ui.web import gate_api
from src.ui.web.web_login import Outcome, WebLogin

from ..kit.commands import (
    ADMIN,
    ERASES,
    WRITES,
    Limit,
    Need,
    Offer,
    Panel,
    Refused,
    Secret,
    Shown,
    Subject,
    Text,
)

PANEL = Panel("access", "web-sign-in", "Web sign-in", note=(
    "This login is for the web server. The access gate controls startup. "
    "Restart any other servers to use a changed login."))
MENU = ("Tools", "Settings", "Access", "Web sign-in")
HERE = (Need("madeHere", "Use the computer running the app."),)
CONTEXT = ("document", "access")
ENDS = (" Other sessions end. Every open connection to this server closes and all staged files "
        "need choosing again. This browser session stays signed in.")
SAVE = ("Save this web login here for now and after restart?" + ENDS +
        "\nIf you rename the login, this session keeps its old name. The new name cannot see "
        "recordings saved under the old name. Recovered recordings with no name follow the new "
        "name immediately.")
RESET = ("Forget the saved web password? The running login still works until restart. "
         "Next start uses the environment login or a generated password." + ENDS)
CURRENT = Annotated[Secret, Shown(label="Current web password")]
SOURCES = {"env": "Environment password", "saved": "Saved here",
           "generated": "Made by the app at startup"}


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Login:
    username: Annotated[Text, Limit(0, 256), Shown(label="Login name (blank keeps it)")] | None
    current: CURRENT
    new: Annotated[Secret, Limit(low=web_auth.MIN_PASSWORD_LEN),
                   Shown(label="New web password (at least 8 characters)")]
    again: Annotated[Secret, Shown(label="Type the new password again")]


@dataclass(frozen=True)
class Reset:
    current: CURRENT


@dataclass(frozen=True)
class Result:
    words: Annotated[str, Shown(hidden=True)]


@dataclass(frozen=True)
class Status:
    username: Annotated[str, Shown(label="Next sign-in")]
    active: Annotated[str, Shown(label="In use")]
    saved: Annotated[bool, Shown(label="Saved now")]
    restart: Annotated[str, Shown(label="Next start")]
    server: str
    proxy: Annotated[bool, Shown(label="Trusted proxy")]
    tls: Annotated[bool, Shown(label="TLS")]
    port: str
    notes: Annotated[list[str], Shown(label="")]
    guide: Annotated[str, Shown(view="mobile-guide")]
    login: Offer | None
    reset: Offer | None


def _login() -> WebLogin:
    return current_app.extensions["cc_web_login"]


def _subjects(call, request):
    facts = _login().facts()
    if isinstance(request, Login):
        if request.new != request.again:
            raise Refused("invalid", "The two passwords are not the same.", field="again")
        typed = request.username or ""
        if not WebLogin.valid_name(typed) or (
                not typed.strip() and not WebLogin.valid_name(facts.username)):
            raise Refused("invalid", "Use a printable login name without a colon.", field="username")
        name = typed.strip()
        if name and name != facts.username and name in (request.current, request.new):
            raise Refused("invalid", "Keep the public login name separate from passwords.",
                          field="username")
    return (Subject("web-login", call.command["id"], (
        ("username", facts.username), ("source", facts.source), ("saved", str(facts.saved)))),)


def _answer(result: Outcome) -> Result:
    if result.state == "changed":
        return Result("Web login saved. See Next sign-in for the login name.")
    if result.state == "cleared":
        words = "Saved password removed." if result.removed else "There was no saved password."
        return Result(words + " The running login works until restart. Other sessions ended.")
    if result.state == "locked":
        raise Refused("denied", f"Web sign-in is locked. Try again in {result.remaining_secs}s.")
    code, words, field = {
        "missing": ("invalid", "Type the current web password.", "current"),
        "wrong": ("denied", "That is not the current web password.", "current"),
        "not_here": ("denied", HERE[0].reason, None),
        "not_counted": ("unavailable", web_lockout.NOT_COUNTED, None),
        "short": ("invalid", "Use at least 8 characters.", "new"),
        "stale": ("stale", "Sign in again.", None),
        "not_saved": ("unavailable", "Could not update the saved password.", None),
    }[result.state]
    raise Refused(code, words + " Nothing was changed.", field=field)


@PANEL.action("access.login", ADMIN, WRITES, label="Save web login", menu=MENU, context=CONTEXT,
              needs=HERE, fixed=True, classify=lambda call, request: ({ADMIN, WRITES}, set()),
              subjects=_subjects, review=lambda call, request: SAVE)
def login(call, request: Login) -> Result:
    return _answer(_login().change(request.current, new=request.new, username=request.username or ""))


@PANEL.action("access.reset", ADMIN, ERASES, label="Forget saved password", menu=MENU,
              context=CONTEXT, needs=HERE, fixed=True, subjects=_subjects,
              review=lambda call, request: RESET)
def reset(call, request: Reset) -> Result:
    return _answer(_login().change(request.current, reset=True))


def _viewer_note(call) -> str:
    field = call.services.field
    if field.behind_proxy:
        return ("While a proxy is trusted, no request counts as made at this computer, so the web "
                "login cannot be changed from any page. Start the server without the trusted proxy, "
                "then change it at this computer.")
    if not field.local_only:
        return ("While the server is open to the network, this page only shows. To change the web "
                "login, use the older Settings page at the computer running the app, under Remote Access.")
    if not call.access.capabilities.get("madeHere"):
        return gate_api.only_here("The web login is changed", False)
    return "The workspace only shows now, and changes nothing. The Access gate panel says why."


@PANEL.query("access.webStatus", label="Refresh", menu=MENU, context=CONTEXT, load="open")
def status(call, request: Empty) -> Status:
    facts = _login().facts()
    field = call.services.field
    operator = call.access.role == "operator"
    notes = [] if operator else [_viewer_note(call)]
    usable = facts.saved and web_auth.load_stored_credentials() is not None
    if facts.saved and not usable:
        notes.append("The saved password file cannot be used at startup.")
    if facts.source == "generated" and field.local_only and not field.behind_proxy:
        notes.append("This start's password was made by the app. At this computer the older "
                     "Settings page shows it under Remote Access.")
    elif facts.source == "generated":
        notes.append("This start's password was made by the app.")
    notes.extend([
        "A proxy can publish even a local server. Firewall rules affect who can reach it.",
        "Locked out? Stop the network server at its host and withdraw any proxy. Check that "
        "the listener has stopped. Open the app on this computer and wait for the stated "
        "lockout period. Restarting does not clear a lockout or recover a forgotten password.",
    ])
    return Status(facts.username, SOURCES[facts.source], facts.saved,
                  "Saved password" if usable else "Environment or generated",
                  "This computer only" if field.local_only else "Open to the network",
                  field.behind_proxy, http.is_secure, str(http.environ.get("SERVER_PORT") or "Unknown"),
                  notes, "docs/MOBILE-REMOTE.md", login.offer() if operator else None,
                  reset.offer() if operator else None)
