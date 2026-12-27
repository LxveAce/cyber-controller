"""Manage one upload key at a time without exposing saved or proposed values."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.config import settings
from src.core import wardrive_upload
from src.core.storage import paths
from src.ui.web.uploads_api import KEY_FIELDS, SERVICES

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

panel = Panel("preferences", "upload-keys", "Upload keys", note=(
    "The keys lie in this computer's settings file, not encrypted. "
    "Whoever can read this account's files can read them."))
MENU = ("Tools", "Settings", "Upload keys")
LABELS = {"wigle": "WiGLE", "wdgwars": "WDG Wars", "wardrift": "Wardrift"}
Service = Annotated[Key, re.compile("|".join(SERVICES)), Shown(hidden=True)]
MESSAGES = {
    "none": "No key.",
    "set": "Key saved.",
    "unreadable": "The saved key could not be read.",
    "unknown": "Unknown. The settings file cannot be opened.",
}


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
class KeyStatus:
    now: Annotated[str, Shown(label="")]
    save: Offer | None
    forget: Offer | None = None


@dataclass(frozen=True)
class UploadKeys:
    wigle: Annotated[KeyStatus, Shown(label=LABELS["wigle"])]
    wdgwars: Annotated[KeyStatus, Shown(label=LABELS["wdgwars"])]
    wardrift: Annotated[KeyStatus, Shown(label=LABELS["wardrift"])]


# Older editors also write these settings. Compare under the store's lock and only
# let the revision, never a value or a fingerprint, travel with a decision.
Observed = str | tuple[str, bytes]
_seen: dict[str, tuple[Observed, int]] = {}


def _observe(service: str, value: Observed) -> tuple[str, int]:
    previous, revision = _seen.get(service, (value, 0))
    if previous != value:
        revision += 1
    _seen[service] = value, revision
    if not isinstance(value, str):
        return "unreadable", revision
    return ("set" if value.strip() else "none"), revision


def _uploads() -> dict[str, Observed] | None:
    reading = settings.read_settings()
    if (settings.recovery_outcome() or {}).get("state") == "run_only":
        return None
    keys: dict[str, Observed] = {}
    for service, field in KEY_FIELDS.items():
        # A rejected section and a rejected field can have identical contents.
        name = "uploads" if "uploads" in reading.rejected else f"uploads.{field}"
        if name in reading.rejected:
            keys[service] = (name, reading.digests[name])
        else:
            keys[service] = reading.values["uploads"][field]
    return keys


def _subject(request):
    service = request.service
    if isinstance(request, Save):
        value = request.key.strip()
        if len(value) < 4 or wardrive_upload._key_problem(LABELS[service], value):
            raise Refused("invalid", "A key is one line without spaces, 4 to 200 characters. "
                          "Nothing was changed.", field="key")
    uploads = _uploads()
    if uploads is None:
        raise Refused("unavailable", "The settings file cannot be opened, so what it holds "
                      "is not known. Nothing was changed.")
    state, revision = _observe(service, uploads[service])
    if isinstance(request, Forget):
        if state == "none":
            raise Refused("conflict", f"There is no {LABELS[service]} key. Nothing was changed.")
        act = "forget"
    else:
        act = "save" if state == "none" else "replace"
    facts = (("act", act), ("state", state), ("revision", str(revision)))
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
        act = dict(_checked(call, request).facts)["act"]
    label = LABELS[request.service]
    if act == "forget":
        warning = (f"Forget the saved {label} key on this computer. You will have to enter it "
                   f"again. It stays valid at {label} until you revoke it there. Files waiting "
                   "to go there stay waiting.")
        if any(paths.file("settings").parent.glob("settings.unreadable-*.json")):
            warning += " A damaged settings file the app once set aside may still hold a key."
        return warning
    first = (f"Save this {label} key on this computer." if act == "save" else
             f"Replace the saved {label} key. The app keeps no copy of the old one.")
    return (f"{first} It is not tested now. Files already waiting for a valid {label} key "
            "can go out with it, at the next upload or at once if one is running.")


def _change(call, request: Save | Forget) -> str:
    service = request.service
    field = KEY_FIELDS[service]
    value = request.key.strip() if isinstance(request, Save) else ""
    with settings._WRITE_LOCK:
        before = _checked(call, request)
        try:
            settings.patch_settings({"uploads": {field: value}})
        except Exception:
            # A replacement may have succeeded even though its caller saw an error.
            try:
                unchanged = _subject(request) == before
            except Exception:
                raise Uncertain() from None
            if unchanged:
                raise Refused("unavailable", "The settings file could not be written. "
                              "The earlier choice holds.") from None
            raise Uncertain() from None
        _observe(service, value)
        if not settings.last_change_written():
            return "Only until the app closes. The settings file cannot be written."
        return "Saved."


@panel.action("uploadKeys.save", WRITES, ADMIN, label="Save key", menu=MENU, fixed=True,
              context=("document",), subjects=_subjects, review=_review)
def save(call, request: Save) -> str:
    return _change(call, request)


@panel.action("uploadKeys.forget", ERASES, ADMIN, label="Forget key", menu=MENU,
              context=("document",), subjects=_subjects, review=_review)
def forget(call, request: Forget) -> str:
    return _change(call, request)


# The panel draws commands in declaration order. Keep the shared field above its offers.
@panel.query("uploadKeys.read", label="Reload", menu=MENU, load="open",
             roles=("operator",), context=("document",))
def read(call, request: Empty) -> UploadKeys:
    rows = {}
    with settings._WRITE_LOCK:
        uploads = _uploads()
        for service in SERVICES:
            label = LABELS[service]
            if uploads is None:
                rows[service] = KeyStatus(MESSAGES["unknown"], None)
                continue
            state, _ = _observe(service, uploads[service])
            verb = "Save a" if state == "none" else "Replace the"
            offer = save.offer(service=service, label=f"{verb} {label} key")
            clear = (forget.offer(service=service, label=f"Forget the {label} key")
                     if state != "none" else None)
            rows[service] = KeyStatus(MESSAGES[state], offer, clear)
    return UploadKeys(**rows)
