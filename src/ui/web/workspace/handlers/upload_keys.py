"""Manage one upload key at a time without exposing saved or proposed values."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.config import settings
from src.core.storage import paths
from src.core.uploads import keys, queue
from src.core.uploads.keys import LABELS, SERVICES

from ..kit.commands import (
    ADMIN,
    ERASES,
    SHARES,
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
from .drivefiles import _name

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
AUTO = {
    "on": "A drive you end with Stop and save on the older Drive page sends its finished files, "
          "without asking again. Ending one in this workspace keeps them here.",
    "off": "Files are sent only when you queue them.",
}
NOT_WRITTEN = "Only until the app closes. The settings file cannot be written."
COPY = "A copy is still in the settings file, which could not be written."
DIFFERS = ("The settings file still holds a different {} key, not encrypted and not used. Move the "
           "key to remove it.")
SET_ASIDE = " A damaged settings file the app once set aside may still hold a key."
WHERE_ASIDE = ("A damaged settings file the app once set aside may still hold a key, not encrypted. It "
               "lies beside the settings file and its name begins with settings.unreadable. Delete "
               "it there once you have what you need from it.")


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
class Switch:
    choice: Annotated[Key, re.compile("on|off"), Shown(hidden=True)]


@dataclass(frozen=True)
class Choice:
    now: str
    means: str
    on: Offer | None
    off: Offer | None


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
    automatic: Annotated[Choice, Shown(label="Upload on its own")]
    notes: Annotated[list[str], Shown(label="", empty="")]


# Older editors also write these keys. Compare under the store's lock and only
# let the revision, never a value or a fingerprint, travel with a decision.
_seen: dict[str, tuple[object, int]] = {}


def _observe(service: str) -> tuple[keys.Held, int]:
    found = keys.seen(service)
    previous, revision = _seen.get(service, (found, 0))
    if previous != found:
        revision += 1
    _seen[service] = found, revision
    return found[0], revision


def _movable(found: keys.Held) -> bool:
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
    facts = [("act", act), ("state", found.state), ("place", place),
             ("revision", str(revision)), ("differs", str(found.differs))]
    if isinstance(request, Save):
        facts.append(("automatic", _switch()[0]))
    return Subject("upload-key", service, tuple(facts))


def _subjects(call, request):
    with settings._WRITE_LOCK:
        return (_subject(request),)


def _checked(call, request):
    subject = _subject(request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "This setting changed elsewhere. Nothing was changed here.")
    return subject


def _aside() -> str:
    found = any(paths.file("settings").parent.glob("settings.unreadable-*.json"))
    return SET_ASIDE if found else ""


def _review(call, request):
    with settings._WRITE_LOCK:
        facts = dict(_checked(call, request).facts)
    act = facts["act"]
    label = LABELS[request.service]
    aside = _aside()
    if act == "forget":
        return (f"Forget the saved {label} key on this computer. You will have to enter it "
                f"again. It stays valid at {label} until you revoke it there. Files waiting "
                f"to go there stay waiting.{aside}")
    if act == "move" and facts["differs"] == "True":
        where = ("locked storage" if facts["place"] == "locked" else "the app's encrypted storage")
        return (f"Remove the different {label} key from the settings file. The app keeps no copy of "
                f"it. The key in {where} stays in use. The removed key stays valid at {label} until "
                f"you revoke it there.{aside}")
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
    automatic = (" Upload on its own is on: drives you end with Stop and save on the older Drive "
                 f"page will go to {label}."
                 if facts["automatic"] == "on" else "")
    return (f"{first} {GOES[facts['place']]} It is not tested now. Files already waiting for a "
            f"valid {label} key can go out with it, at the next upload or at once if one is "
            f"running.{automatic}{aside}")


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
            return f"Saved. {COPY}{_aside()}"
        if keys.home() != "file" or settings.last_change_written():
            return f"Saved.{_aside()}"
        return NOT_WRITTEN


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


def _switch() -> tuple[str, bool]:
    """The switch as the queue takes it, and whether the file's own choice is unknown."""
    reading = settings.read_settings()
    outcome = settings.recovery_outcome()
    unknown = (not reading.rejected.isdisjoint(("uploads", "uploads.auto_upload"))
               or (outcome is not None and outcome["state"] == "run_only"
                   and "uploads.auto_upload" not in reading.saved))
    return "on" if queue.automatic(reading.values) else "off", unknown


def _takers(call) -> list[str]:
    uploads = call.services.field.service("uploads")
    return uploads.ready() if uploads is not None else []


def _recording(call) -> tuple[str, str]:
    drive = call.services.field.service("drive")
    # drive.state() digests every waiting file, and only the name is needed.
    active = drive._active if drive is not None else None
    if active is None:
        return "", ""
    session = active.recorder.session
    return session.id, _name(session)


def _auto_subject(call, request):
    takers, (record, _) = _takers(call), _recording(call)
    with settings._WRITE_LOCK:
        now, unknown = _switch()
        held = " ".join(str(_observe(service)[1]) for service in SERVICES)
    if now == request.choice and not unknown:
        raise Refused("conflict", "This is already set. Nothing was changed.")
    return Subject("upload-auto", "switch", (
        ("wanted", request.choice), ("now", "unknown" if unknown else now),
        ("services", ", ".join(takers)), ("keys", held), ("drive", record)))


def _auto_subjects(call, request):
    return (_auto_subject(call, request),)


def _auto_review(call, request):
    if request.choice == "off":
        return ("Stop uploading on its own. Files already queued still go out; STOP ALL holds "
                "them.")
    takers, (_, name) = _takers(call), _recording(call)
    lines = ["Upload on its own."]
    if takers:
        lines[0] += (" When you end a drive with Stop and save on the older Drive page, its "
                     f"finished files go to {queue.listed(takers)}, without asking again. A key "
                     "saved later adds its service.")
    else:
        lines[0] += (f" {queue.NO_KEY} now, so nothing is sent until you save one. A key saved "
                     "later adds its service, and drives you end with Stop and save on the older "
                     "Drive page go there without asking again.")
    lines += queue.SHARING_NOTES
    lines.append("Imported recordings are never sent on their own. STOP ALL and ending a "
                 "drive in this workspace keep the files here.")
    if name:
        lines.append(f"Drive {name} is recording and will upload when you end it that way.")
    return "\n".join(lines)


@panel.action("uploadKeys.auto", WRITES, SHARES, ADMIN, label="Upload on its own", menu=MENU,
              context=("document",), subjects=_auto_subjects, review=_auto_review)
def auto(call, request: Switch) -> str:
    if _auto_subject(call, request).encode() not in call.subjects:
        raise Refused("stale", "The keys, the switch or the drive changed. Nothing was changed "
                      "here.")
    with settings._WRITE_LOCK:
        before = _switch()
        try:
            settings.patch_settings({"uploads": {"auto_upload": request.choice == "on"}})
            written = settings.last_change_written()
        except Exception:
            try:
                unchanged = _switch() == before
            except Exception:
                raise Uncertain() from None
            if unchanged:
                raise Refused("unavailable", "The settings file could not be written. "
                              "The earlier choice holds.") from None
            raise Uncertain() from None
    return "Saved." if written else NOT_WRITTEN


def _automatic(takers: list[str]) -> Choice:
    state, unknown = _switch()
    if unknown:
        now = f"Unknown. Treated as {state} until you choose."
    elif state == "off":
        now = "Off."
    else:
        now = f"On, for {queue.listed(takers)}." if takers else f"On. {queue.NO_KEY}."

    def offer(wanted):
        if state == wanted and not unknown:
            return None
        return auto.offer(choice=wanted, label=(
            "Upload on its own" if wanted == "on" else "Upload only by hand"))

    return Choice(now, AUTO[state], offer("on"), offer("off"))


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
        now += f" {DIFFERS.format(label) if found.differs else COPY}"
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
    # The services are built under a lock of their own that asks for the settings, so they are
    # asked for before the settings lock is taken.
    takers = _takers(call)
    with settings._WRITE_LOCK:
        return UploadKeys(**{service: _status(service) for service in SERVICES},
                          automatic=_automatic(takers),
                          notes=[WHERE_ASIDE] if _aside() else [])
