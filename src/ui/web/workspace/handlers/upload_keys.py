"""Manage one upload key at a time without exposing saved or proposed values."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.config import settings
from src.core import wardrive_upload
from src.ui.web.uploads_api import KEY_FIELDS, SERVICES

from ..kit.commands import (
    ADMIN,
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
    key: Annotated[Secret, Shown(label="New key")]


@dataclass(frozen=True)
class Row:
    id: str
    service: str
    now: str
    save: Offer | None


@dataclass(frozen=True)
class UploadKeys:
    services: list[Row]


# Older editors also write these settings. Compare under the store's lock and only
# let the revision, never a value or a fingerprint, travel with a decision.
_seen: dict[str, tuple[object, int]] = {}


def _observe(service, value):
    previous, revision = _seen.get(service, (value, 0))
    if type(previous) is not type(value) or previous != value:
        revision += 1
    _seen[service] = value, revision
    if not isinstance(value, str):
        return "unreadable", revision
    return ("set" if value.strip() else "none"), revision


def _uploads():
    uploads = settings.load_settings()["uploads"]
    if (settings.recovery_outcome() or {}).get("state") == "run_only":
        return None
    return uploads


@panel.query("uploadKeys.read", label="Reload", menu=MENU, load="open",
             roles=("operator",), context=("document",))
def read(call, request: Empty) -> UploadKeys:
    rows = []
    with settings._WRITE_LOCK:
        uploads = _uploads()
        for service in SERVICES:
            label = LABELS[service]
            if uploads is None:
                rows.append(Row(service, label, MESSAGES["unknown"], None))
                continue
            state, _ = _observe(service, uploads.get(KEY_FIELDS[service], ""))
            verb = "Save a" if state == "none" else "Replace the"
            offer = save.offer(service=service, label=f"{verb} {label} key")
            rows.append(Row(service, label, MESSAGES[state], offer))
    return UploadKeys(rows)


def _subject(request):
    service = request.service
    value = request.key.strip()
    if len(value) < 4 or wardrive_upload._key_problem(LABELS[service], value):
        raise Refused("invalid", "A key is one line without spaces, 4 to 200 characters. "
                      "Nothing was changed.", field="key")
    uploads = _uploads()
    if uploads is None:
        raise Refused("unavailable", "The settings file cannot be opened, so what it holds "
                      "is not known. Nothing was changed.")
    state, revision = _observe(service, uploads.get(KEY_FIELDS[service], ""))
    act = "save" if state == "none" else "replace"
    return Subject("upload-key", service, (("act", act), ("state", state),
                                           ("revision", str(revision))))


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
    first = (f"Save this {label} key on this computer." if act == "save" else
             f"Replace the saved {label} key. The app keeps no copy of the old one.")
    return (f"{first} It is not tested now. Files already waiting for a valid {label} key "
            "can go out with it, at the next upload or at once if one is running.")


@panel.action("uploadKeys.save", WRITES, ADMIN, label="Save key", menu=MENU, fixed=True,
              context=("document",), subjects=_subjects, review=_review)
def save(call, request: Save) -> str:
    service = request.service
    field = KEY_FIELDS[service]
    value = request.key.strip()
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
