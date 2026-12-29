"""The access gate of the app itself: its password, its USB key, and taking the gate away.

Every change goes through the route the older pages use, so the proof it asks, the count of
wrong answers, the order of its writes and its activity record are the same whoever asks. What
this module adds is the review, and that a second factor never shuts its owner out: a gate asks
for all it has unless it was told otherwise, so it is told to take either one first.

No word here comes from a secret that was sent. The one thing said of a new password is that it
is short.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from flask import current_app
from werkzeug.exceptions import HTTPException

from src.security import access_gate, vault
from src.security import physical_key as pk
from src.ui.web import gate_api

from ..kit.commands import (
    ADMIN,
    ERASES,
    WRITES,
    Key,
    Limit,
    Offer,
    Panel,
    Refused,
    Reply,
    Secret,
    Shown,
    Subject,
    Uncertain,
)
from ..kit.dispatch import fixed_view
from ..kit.failure_text import where

log = logging.getLogger(__name__)

GATE = Panel("access", "gate", "Access gate", note=(
    "The gate is asked when the app starts, never while it runs. The vault holds the node keys "
    "and the key that opens encrypted macros. The recovery code, what a start asks for, the wipe "
    "and the web password are on the older Settings page."))
USB = Panel("access", "usb-key", "USB key")
CONTEXT = ("document",)
GATE_MENU = ("Tools", "Settings", "Access", "Access gate")
USB_MENU = ("Tools", "Settings", "Access", "USB key")
UNREADABLE = ("The gate's settings cannot be read. The app will not start again until you run it "
              "with --recover-gate.")
CHANGED = "The selection changed. Nothing was changed."
NEEDS_KEY = "This change needs the key in its drive."
NEEDS_PASSWORD = "This change needs the password typed."
ELSEWHERE = "The older Settings page can still change or remove the gate, under Access Gate."
FOREIGN = ("That file belongs to another gate and is not written over. Move it away or use another "
           "stick.")
OWN, OTHER = "Holds this gate's key", "Holds another key file"
#: The codes of the older routes whose words are passed on as they are.
REFUSALS = {"not_here": "denied", "invalid": "invalid", "refused": "conflict",
            "corrupt": "unavailable", "needs_open_vault": "conflict"}
#: Names what the gate accepts now without giving it away: the subject of a review is logged.
_MARK = secrets.token_bytes(32)

Current = Annotated[Secret, Limit(0, 1024), Shown(label="Current password or recovery code")]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Password:
    act: Annotated[Key, re.compile("set|alone"), Shown(hidden=True)]
    new: Annotated[Secret, Limit(1, 1024), Shown(label="New password")]
    again: Annotated[Secret, Limit(1, 1024), Shown(label="The same again")]
    current: Current


@dataclass(frozen=True)
class Removal:
    current: Current


@dataclass(frozen=True)
class NewKey:
    drive: Annotated[Key, re.compile(r"[^\x00-\x1f\x7f]{1,255}"), Shown(hidden=True)]
    current: Current


@dataclass(frozen=True)
class Gate:
    gate: Annotated[str, Shown(label="Access gate")]
    vault: Annotated[str | None, Shown(label="Vault", empty="Not known.")]
    proof: Annotated[list[str], Shown(label="Before a change", empty="")]
    notes: Annotated[list[str], Shown(label="Notes", empty="")]
    password: Offer | None
    alone: Offer | None
    remove: Offer | None


@dataclass(frozen=True)
class Drive:
    id: str
    drive: str
    holds: Annotated[Literal["Removable", "Reports as built in", "Holds this gate's key",
                             "Holds another key file"], Shown(label="What it is")]
    make: Offer | None


@dataclass(frozen=True)
class Drives:
    says: Annotated[str, Shown(label="Key")]
    drives: Annotated[list[Drive], Shown(label="Drives", empty=(
        "No drive that can hold a key is in. Put one in and press Look again."))]
    notes: Annotated[list[str], Shown(label="Notes", empty="")]


@dataclass(frozen=True)
class Said:
    words: Annotated[str, Shown(hidden=True)]


# What the gate is, in words. Each takes gate_api.state() and nothing else, so a review can say
# what a change leads to by asking about the state after it.

def _start(state: dict) -> str:
    key = f"the key {state['key_id']}" if state["key_id"] else "the new key"
    if state["has_password"] and state["has_key"]:
        asked = {"both": f"the password and {key} together", "either": f"the password or {key}",
                 "password": "the password", "key": key}[state["policy"]]
    else:
        asked = "the password" if state["has_password"] else key
    return f"A start asks for {asked}."


def _shut_out(state: dict) -> bool:
    """No gate, and a vault that nothing opens: the next start is refused."""
    return (state["state"] == "unconfigured" and state["vault"] != "absent"
            and not state["vault_kept_open"])


def _gate_words(state: dict) -> str:
    if state["state"] == "corrupt":
        return UNREADABLE
    if state["state"] == "wiped":
        return access_gate.after_a_wipe()
    if _shut_out(state):
        return ("Off, but the next start will be refused. Close the app and start it with "
                "--recover-gate.")
    if state["state"] == "unconfigured":
        return "Off. The app starts without asking."
    return "On. " + _start(state)


def _vault_words(state: dict) -> str | None:
    if state["state"] not in ("configured", "unconfigured") or state["vault"] == "corrupt":
        return None
    if state["state"] == "unconfigured":
        if state["vault"] == "absent":
            return "None yet. The first password or key makes it."
        return ("Kept, and the app opens it by itself. Only this account's file permissions "
                "protect it." if state["vault_kept_open"] else "Closed.")
    if state["vault"] == "absent":
        return "None so far. A start tries to make it."
    slots = set(state["vault_factors"])
    alone = [name for name in ("password", "key") if name in slots]
    ways = (["either"] if len(alone) == 2 else [f"the {name}" for name in alone]
            or ["both together"] * (vault.JOINT in slots))
    if "recovery" in slots:
        ways.append("with the recovery code" if ways else "the recovery code")
    only = "only " if ways[:1] == ["both together"] else ""
    words = [f"Opens {only}with {', or '.join(ways)}."]
    if only and "recovery" not in slots:
        words.append("There is no recovery code: lose the password or the key and everything in it "
                     "is gone for good.")
    if state["vault_both"] in ("waiting", "failed"):
        words.append("Still opens with either one alone, and so does every copy of its files made "
                     "until that is changed.")
    elif state["vault_opens_alone"]:
        words.append(f"It still opens with the {state['vault_opens_alone'][0]} alone too.")
    return " ".join(words)


def _proof(state: dict) -> list[str]:
    """What the gate takes as an answer before a change: what a start asks for, or the code."""
    both = state["has_password"] and state["has_key"]
    policy = state["policy"] if both else "password" if state["has_password"] else "key"
    code = state["has_recovery"]
    typed = "Type the current password" + (" or the recovery code." if code else ".")
    drive = "ut the key in its drive and leave the field empty."
    lines = {"password": [typed],
             "either": [typed, "Or p" + drive],
             "key": ["P" + drive, *(["Or type the recovery code."] if code else [])],
             "both": ["Type the current password with the key in its drive.",
                      *(["Or type the recovery code."] if code else [])]}[policy]
    lines.append("A wrong answer counts: after five in a row no answer is taken for 30 seconds, "
                 "then longer, at a start too.")
    if _joint(state):
        lines.append("A new password also needs the key in its drive. A new key also needs the "
                     "password typed, not the code.")
    return lines


def _joint(state: dict) -> bool:
    """The vault opens only with the password and the key together, so each new one is paired
    with the other."""
    return vault.JOINT in state["vault_factors"]


def _cooldown(state: dict) -> str:
    left = max(1, state["remaining_secs"])
    return f"No answer is taken for {left} more second{'' if left == 1 else 's'}."


def _only_shows(call, state: dict) -> list[str]:
    """Why this page only shows the gate to whoever reads it, and the way on. Empty for one who
    can change it. The workspace takes no command while the gate counts down or its vault is
    closed, so these words are the one place that says how to get out of that."""
    field = call.services.field
    if not (field.local_only and gate_api.made_here(field.behind_proxy)):
        return [gate_api.only_here("The access gate is changed", field.behind_proxy,
                                   field.local_only)]
    if call.access.role == "operator":
        return []
    if state["locked"]:
        return [f"{_cooldown(state)} Until then the workspace only shows, and starts nothing. "
                "STOP ALL still works. The rest comes back by itself."]
    if state["vault"] == "corrupt":
        return ["The vault cannot be read, so the workspace only shows, and starts nothing. STOP "
                "ALL still works. The app keeps no repair copy. If you have a matching backup of "
                "the vault's header and data, close the app and put them back."]
    if state["state"] != "configured":
        return []
    if state["vault"] == "absent":
        return ["There is no vault, so the workspace only shows, and starts nothing. STOP ALL "
                f"still works. Close the app and start it again: a start makes the vault. {ELSEWHERE}"]
    return ["The vault is not open in this run, so the workspace only shows, and starts nothing. "
            "STOP ALL still works. Close the app and start it again with what the vault opens "
            f"with. {ELSEWHERE}"]


def _notes(call, state: dict) -> list[str]:
    notes = _only_shows(call, state)
    if state["unlocked_with_recovery"] and state["state"] == "configured":
        notes.append("This start was opened with the recovery code. If you have not set a new "
                     "password or made a new key since, do it now.")
    if state["change_pending"]:
        notes.append("A change was cut short. The next start finishes or undoes it.")
    if (call.access.role == "operator" and state["vault"] == "ok" and not _shut_out(state)
            and access_gate.get_current_vault() is None):
        notes.append("The vault is not open in this run. A change tries to open it with what you "
                     "give. If that fails, nothing is changed.")
    return notes


# What can be changed now, and the change itself.

def _changeable(state: dict) -> bool:
    return state["state"] in ("configured", "unconfigured") and not _shut_out(state)


def _alone(state: dict) -> bool:
    """After a start with the recovery code the key may be lost, and a gate that asks for it
    would keep asking."""
    return (state["unlocked_with_recovery"] and state["has_password"] and state["has_key"]
            and state["policy"] != "password")


def _nothing_typed(state: dict) -> dict:
    """With no gate there is no proof to ask, so an offer settles the field and it is not drawn."""
    return {} if state["state"] == "configured" else {"current": ""}


def _stands() -> str:
    """What the gate accepts now, as a mark that differs after every change of it. The state in
    words is the same before and after a new password."""
    cfg = pk.load_config()
    counts = {"failed_attempts", "wipe_failures", "last_failure_ts"}
    held = json.dumps({name: cfg[name] for name in cfg.keys() - counts}, sort_keys=True)
    return hmac.new(_MARK, held.encode(), hashlib.sha256).hexdigest()


def _subject(act: str, state: dict, **more: str) -> Subject:
    facts = {name: str(value) for name, value in state.items()
             if name not in ("locked", "remaining_secs")}
    return Subject("app-gate", act, tuple({**facts, "stands": _stands(), **more}.items()))


def _now(call) -> dict:
    """The state for a change, which is judged before the review and again before it is made."""
    state = gate_api.state()
    if not _changeable(state):
        raise Refused("conflict", f"{_gate_words(state)} Nothing was changed.")
    return state


def _reviewed(call, request, subjects) -> dict:
    if any(subject.encode() not in call.subjects for subject in subjects(call, request)):
        raise Refused("stale", CHANGED)
    return gate_api.state()


def _send(endpoint: str, path: str, *, stick: bool = False, **body: str) -> dict:
    """One change by the app's own route, and what became of it: the route's reply, or a refusal
    that says nothing was changed only when that is so."""
    stood = _stands()
    try:
        response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode())
        status, data = response.status_code, response.get_json(silent=True) or {}
    except HTTPException:
        raise
    except Exception as failed:
        log.error("The gate's route failed.\n%s", where(failed))
        status, data = 500, {}
    error, words = data.get("error"), data.get("message")
    if status == 200:
        return data
    if error == "unfinished":
        return {"unfinished": words}
    if error == "not_proved":
        state = gate_api.state()
        if state["locked"]:
            words = f"{_cooldown(state)} Nothing was changed."
        elif body["current"]:
            words = "That did not pass the gate. Nothing was changed."
        raise Refused("denied", words, field="current")
    if error == "needs_answer":
        raise Refused("conflict", "The gate changed since you looked. Nothing was changed.")
    if error in REFUSALS:
        raise Refused(REFUSALS[error], words)
    if _stands() != stood:
        raise Uncertain()
    if error == "in_use":
        raise Refused("unavailable", f"{words} Nothing was changed.")
    look = " Look at the stick: it may be out, full or read-only." if stick else ""
    raise Refused("unavailable", f"It could not be written. Nothing was changed.{look}")


def _either_first(state: dict, adds: str, current: str) -> dict:
    """Before a second factor: the gate takes either one. While it has one factor that changes
    nothing, so no harm is done when the factor is then not made."""
    other = "has_key" if adds == "has_password" else "has_password"
    if state[adds] or not state[other] or state["policy"] == "either":
        return {}
    return _send("gate_policy", "/api/gate/policy", policy="either", current=current)


def _said(data: dict, words: str) -> Said:
    if "unfinished" in data:
        return Said(data["unfinished"])
    if data.get("vault_open") is False:
        words += " The vault could not be opened now. It opens at the next start."
    return Said(words)


def _after(state: dict, adds: str, **change) -> str:
    second = not state[adds] and (state["has_password"] or state["has_key"])
    then = {**state, adds: True, **({"policy": "either"} if second else {}), **change}
    return "After this: " + _start(then)


def _first(state: dict, factor: str, other: str) -> list[str]:
    if state["state"] == "configured":
        return []
    makes = ("It makes the vault." if state["vault"] == "absent"
             else "The app no longer opens the vault by itself.")
    return [f"{makes} Lose the {factor} without a recovery code or a {other}, and everything in "
            "the vault is gone for good."]


def _password_subjects(call, request):
    if request.new != request.again:
        raise Refused("invalid", "The two passwords are not the same.", field="again")
    state = _now(call)
    if request.act == "alone":
        if not _alone(state):
            raise Refused("conflict", CHANGED)
    elif _joint(state) and state["policy"] == "both" and pk.present_key_secret() is None:
        raise Refused("invalid", NEEDS_KEY)
    return (_subject(request.act, state),)


def _password_review(call, request):
    state, alone = gate_api.state(), request.act == "alone"
    lines = [_after(state, "has_password", **({"policy": "password"} if alone else {})),
             *_first(state, "password", "key")]
    if state["has_password"]:
        lines.append("The old password stops working. A copy of the app's files made before still "
                     "opens with it.")
    if alone:
        lines.append("The key no longer opens the app or the vault. The recovery code still does.")
    if len(request.new) < 8:
        lines.append("It is short. Whoever has a copy of the app's files can try short passwords "
                     "without waiting.")
    return "\n".join(lines)


@GATE.action("gate.password", WRITES, ADMIN, label="Set a password", menu=GATE_MENU,
             context=CONTEXT, fixed=True, subjects=_password_subjects, review=_password_review)
def set_password(call, request: Password) -> Said:
    state = _reviewed(call, request, _password_subjects)
    data = _either_first(state, "has_password", request.current)
    if "unfinished" not in data:
        alone = {"alone": "yes"} if request.act == "alone" else {}
        data = _send("gate_password", "/api/gate/password", new=request.new,
                     current=request.current, **alone)
    return _said(data, "The password is set.")


def _removal_subjects(call, request):
    state = _now(call)
    if state["state"] != "configured":
        raise Refused("conflict", "There is no gate. Nothing was changed.")
    return (_subject("remove", state),)


def _removal_review(call, request):
    return ("Removes the password, the key, the recovery code and the wipe. A start asks for "
            "nothing. The vault is kept and the app opens it by itself, so whoever can read this "
            "account's files can read what it holds.")


@GATE.action("gate.remove", ERASES, ADMIN, label="Remove the gate", menu=GATE_MENU,
             context=CONTEXT, fixed=True, subjects=_removal_subjects, review=_removal_review)
def remove(call, request: Removal) -> Said:
    _reviewed(call, request, _removal_subjects)
    return _said(_send("gate_remove", "/api/gate/remove", current=request.current),
                 "The gate is removed.")


def _place(top: Path) -> str:
    return pk.place_name(top).rstrip("\\/") or str(top)


def _found() -> Iterator[tuple[str, str, str]]:
    """Each drive that can hold a key: its path, its name and what it is."""
    for drive in pk.key_drives():
        if pk.foreign_key_on(drive.top):
            holds = OTHER
        elif (drive.top / pk.KEY_FILENAME).exists():
            holds = OWN
        else:
            holds = "Removable" if drive.removable else "Reports as built in"
        yield str(drive.top), _place(drive.top), holds


def _built_in(path: str) -> bool:
    return any(str(drive.top) == path and not drive.removable for drive in pk.key_drives())


def _key_subjects(call, request):
    state = _now(call)
    drive = next((found for found in _found() if found[0] == request.drive), None)
    if drive is None:
        raise Refused("missing", "That drive is not in any more. Nothing was changed. Press Look "
                      "again.")
    if drive[2] == OTHER:
        raise Refused("conflict", FOREIGN)
    if _joint(state) and not request.current:
        raise Refused("invalid", NEEDS_PASSWORD, field="current")
    return (_subject("key", state, drive=drive[1], holds=drive[2]),)


def _key_review(call, request):
    state, place = gate_api.state(), _place(Path(request.drive))
    lines = [_after(state, "has_key", key_id=None), *_first(state, "key", "password"),
             f"Writes a key file to {place}. Whoever has the file or a copy of it has the key. A "
             "copy on a second stick is a spare."]
    if state["has_key"]:
        lines.append(f"The key {state['key_id']} and every copy of it stop working.")
    if _built_in(request.drive):
        lines.append(pk.FIXED_NOTE)
    return "\n".join(lines)


@USB.action("gate.key", WRITES, ADMIN, label="Make a key", menu=USB_MENU, context=CONTEXT,
            fixed=True, subjects=_key_subjects, review=_key_review)
def make_key(call, request: NewKey) -> Said:
    state = _reviewed(call, request, _key_subjects)
    data = _either_first(state, "has_key", request.current)
    if "unfinished" not in data:
        data = _send("gate_key", "/api/gate/key", stick=True, drive=request.drive,
                     current=request.current)
    if "unfinished" in data:
        return _said(data, "")
    there = f"The key {data['key_id']} is on {_place(Path(request.drive))}"
    state = gate_api.state()
    if state["key_id"] != data["key_id"]:
        # The route counts a key as made once its file is in place. The gate takes it one write
        # later, and until then the file may open nothing.
        way_on = (_gate_words(state) if _shut_out(state) else "Until it is taken, a start asks for "
                  "what it asked before. Make a new key again.")
        return Said(f"{there}, but the last step at the gate was refused. {way_on}")
    return _said(data, f"{there}. Take it out and keep it apart from this computer.")


# Declared after the actions, so that their fields stand above what is read.
@GATE.query("gate.read", label="Reload", menu=GATE_MENU, context=CONTEXT, load="open")
def read(call, request: Empty) -> Reply[Gate]:
    state = gate_api.state()
    acts = call.access.role == "operator" and _changeable(state)
    on = state["state"] == "configured"
    typed = _nothing_typed(state)
    return Reply(Gate(
        _gate_words(state), _vault_words(state), _proof(state) if acts and on else [],
        _notes(call, state),
        set_password.offer(act="set", **typed, label="Change the password" if state["has_password"]
                           else "Set a password") if acts else None,
        set_password.offer(act="alone", label="Make it the only thing asked")
        if acts and _alone(state) else None,
        remove.offer() if acts and on else None), again=5)


@USB.query("gate.drives", label="Look again", menu=USB_MENU, context=CONTEXT, load="open")
def drives(call, request: Empty) -> Reply[Drives]:
    state = gate_api.state()
    field = call.services.field
    if not (field.local_only and gate_api.made_here(field.behind_proxy)):
        # The drives of this computer are not listed for another one.
        raise Refused("denied", _only_shows(call, state)[0])
    acts = call.access.role == "operator" and _changeable(state)
    label = "Make a new key" if state["has_key"] else "Make a key"
    rows = [Drive(path, place, holds, make_key.offer(
        drive=path, **_nothing_typed(state), label=label,
        blocked=FOREIGN if holds == OTHER else "") if acts else None)
        for path, place, holds in _found()]
    says = "No key is made."
    if state["has_key"]:
        found = pk.present_key_drive()
        says = (f"The key {state['key_id']} is in {_place(found.top)}." if found
                else f"The key {state['key_id']} is not in.")
    notes = _only_shows(call, state)
    if not acts and not notes:
        notes = [_gate_words(state)]
    if any(_built_in(row.id) for row in rows):
        notes.append(pk.FIXED_NOTE)
    # What the other panel changes decides which field and which offer stand here. It is slower
    # than the gate's own read because it reads every drive.
    return Reply(Drives(says, rows, notes), again=10)
