"""Manage one upload key at a time without exposing saved or proposed values."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.config import settings
from src.core.storage import paths
from src.core.uploads import keys
from src.core.uploads.keys import LABELS, SERVICES

from ..kit.commands import (
    ADMIN,
    ERASES,
    WRITES,
    Key,
    Offer,
    Panel,
    Refused,
    Secret,
    Shown,
    Subject,
    Uncertain,
)

panel = Panel("preferences", "upload-keys", "Upload keys")
MENU = ("Tools", "Settings", "Upload keys")
Service = Annotated[Key, re.compile("|".join(SERVICES)), Shown(hidden=True)]
MESSAGES = {
    "none": "No key.",
    "closed": "Locked. Unlock the app to see or change this key.",
    "unreadable": "The saved key could not be read.",
    "unknown": "Unknown. The settings file cannot be opened.",
}
IN_FILE = "Key saved, in the settings file, not encrypted."
SAVED = {
    "locked": "Key saved, in locked storage.",
    "open": "Key saved, in the app's encrypted storage. No password or key guards it now.",
}
GOES = {
    "locked": "It goes into locked storage.",
    "open": "It goes into the app's encrypted storage. No password or key guards it now.",
    "file": "It goes into the settings file, not encrypted.",
}
COPY = "A copy is still in the settings file, which could not be written."
SET_ASIDE = " A damaged settings file the app once set aside may still hold a key."


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Save:
    service: Service
    key: Annotated[Secret, Shown(label="New key, for the service whose button you press")]


@dataclass(frozen=True)
class Forget:
    service: Service


@dataclass(frozen=True)
class Move:
    service: Service


@dataclass(frozen=True)
class KeyStatus:
    now: Annotated[str, Shown(label="")]
    save: Offer | None = None
    forget: Offer | None = None
    move: Offer | None = None


@dataclass(frozen=True)
class UploadKeys:
    wigle: Annotated[KeyStatus, Shown(label=LABELS["wigle"])]
    wdgwars: Annotated[KeyStatus, Shown(label=LABELS["wdgwars"])]
    wardrift: Annotated[KeyStatus, Shown(label=LABELS["wardrift"])]


# Older editors also write these keys. Compare under the store's lock and only
# let the revision, never a value or a fingerprint, travel with a decision.
_seen: dict[str, tuple[object, int]] = {}


def _observe(service: str) -> tuple[keys.Kept, int]:
    found = keys.seen(service)
    previous, revision = _seen.get(service, (found, 0))
    if previous != found:
        revision += 1
    _seen[service] = found, revision
    return found[0], revision


def _movable(found: keys.Kept) -> bool:
    return found.also_in_file or (found.place == "file" and keys.home() not in ("file", None))


def _subject(request):
    service = request.service
    if isinstance(request, Save):
        refused = keys.problem(LABELS[service], request.key)
        if refused:
            raise Refused("invalid", refused + " Nothing was changed.", field="key")
    found, revision = _observe(service)
    place = keys.home()
    if place is None:
        raise Refused("unavailable", "Locked. Unlock the app to change this key. "
                      "Nothing was changed.")
    if found.state == "unknown":
        raise Refused("unavailable", "The settings file cannot be opened, so what it holds "
                      "is not known. Nothing was changed.")
    if isinstance(request, Save):
        act = "save" if found.state == "none" else "replace"
    else:
        act = "move" if isinstance(request, Move) else "forget"
        if found.state == "none" or (act == "move" and not _movable(found)):
            raise Refused("conflict", f"There is no {LABELS[service]} key"
                          f"{' to move' if act == 'move' else ''}. Nothing was changed.")
    facts = (("act", act), ("state", found.state), ("place", place),
             ("revision", str(revision)))
    return Subject("upload-key", service, facts)


def _subjects(call, request):
    with settings._WRITE_LOCK:
        return (_subject(request),)


def _checked(call, request):
    subject = _subject(request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "This setting changed elsewhere. Nothing was changed here.")
    return subject


def _review(call, request):
    with settings._WRITE_LOCK:
        facts = dict(_checked(call, request).facts)
    act = facts["act"]
    label = LABELS[request.service]
    aside = (SET_ASIDE if any(paths.file("settings").parent.glob("settings.unreadable-*.json"))
             else "")
    if act == "forget":
        return (f"Forget the saved {label} key on this computer. You will have to enter it "
                f"again. It stays valid at {label} until you revoke it there. Files waiting "
                f"to go there stay waiting.{aside}")
    if act == "move" and facts["place"] == "open":
        return (f"Move the saved {label} key into the app's encrypted storage. No password or "
                f"key guards it now. It stays valid at {label}.{aside}")
    if act == "move":
        return (f"Move the saved {label} key into locked storage. Uploads then need the app "
                "unlocked. A wipe after wrong passwords destroys the key with the vault, and so "
                "does losing every way to open the gate. It stays valid at "
                f"{label}.{aside}")
    first = (f"Save this {label} key on this computer." if act == "save" else
             f"Replace the saved {label} key. The app keeps no copy of the old one.")
    return (f"{first} {GOES[facts['place']]} It is not tested now. Files already waiting for a "
            f"valid {label} key can go out with it, at the next upload or at once if one is "
            "running.")


def _change(call, request: Save | Forget | Move) -> str:
    service = request.service
    with settings._WRITE_LOCK:
        _checked(call, request)
        try:
            if isinstance(request, Save):
                found = keys.save(service, request.key)
            else:
                found = (keys.move if isinstance(request, Move) else keys.forget)(service)
        except keys.KeysBusy as busy:
            raise Refused("conflict", str(busy)) from None
        except keys.KeysKept as refused:
            raise Refused("unavailable", str(refused)) from None
        except keys.KeysInDoubt:
            raise Uncertain() from None
        _observe(service)
        if found.also_in_file:
            return f"Saved. {COPY}"
        if found.place in ("locked", "open") or settings.last_change_written():
            return "Saved."
        return "Only until the app closes. The settings file cannot be written."


@panel.action("uploadKeys.save", WRITES, ADMIN, label="Save key", menu=MENU, fixed=True,
              context=("document",), subjects=_subjects, review=_review)
def save(call, request: Save) -> str:
    return _change(call, request)


@panel.action("uploadKeys.forget", ERASES, ADMIN, label="Forget key", menu=MENU,
              context=("document",), subjects=_subjects, review=_review)
def forget(call, request: Forget) -> str:
    return _change(call, request)


@panel.action("uploadKeys.move", WRITES, ADMIN, label="Move key", menu=MENU,
              context=("document",), subjects=_subjects, review=_review)
def move(call, request: Move) -> str:
    return _change(call, request)


def _status(service: str) -> KeyStatus:
    label = LABELS[service]
    found, _ = _observe(service)
    if found.state in ("closed", "unknown"):
        return KeyStatus(MESSAGES[found.state])
    if found.state != "set":
        now = MESSAGES[found.state]
    elif found.place != "file":
        now = SAVED[found.place]
    elif keys.home() == "file":
        now = f"{IN_FILE} Set a password or key in Access to lock it."
    elif keys.home() is None:
        return KeyStatus(f"{IN_FILE} Unlock the app to change it.")
    else:
        now = IN_FILE
    if found.also_in_file:
        now += f" {COPY}"
    empty = found.state == "none"
    return KeyStatus(
        now,
        save.offer(service=service, label=f"{'Save a' if empty else 'Replace the'} {label} key"),
        None if empty else forget.offer(service=service, label=f"Forget the {label} key"),
        move.offer(service=service, label=f"Move the {label} key")
        if _movable(found) else None)


# The panel draws commands in declaration order. Keep the shared field above its offers.
@panel.query("uploadKeys.read", label="Reload", menu=MENU, load="open",
             roles=("operator",), context=("document",))
def read(call, request: Empty) -> UploadKeys:
    with settings._WRITE_LOCK:
        return UploadKeys(**{service: _status(service) for service in SERVICES})
