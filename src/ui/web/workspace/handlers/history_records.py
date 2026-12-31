"""Read retained history and review log operations through the installed views."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from flask import current_app

from src.core.kept_files import is_device_name
from src.ui.web.activity_api import EXPORT_ACTIONS

from ..kit import staging
from ..kit.commands import (
    ADMIN,
    ERASES,
    SHARES,
    Key,
    Limit,
    Named,
    Need,
    Panel,
    Refused,
    Secret,
    Subject,
    Uncertain,
)
from ..kit.dispatch import fixed_view
from ..kit.web_context import STAGED, Call

history = Panel("history", "records", "History", drawn="page")
MENU = ("Tools", "Reports", "History")
DOCUMENT = ("document",)
LOCAL = (Need("localOnly", "Turn off remote access first."),
         Need("madeHere", "Use the computer running the app."))
ACTIVITY = "/api/activity-log"
PORT = re.compile(
    r"(?=.{1,128}\Z)(?:[\w .:-]+|/dev/(?:tty|cu\.)[\w.-]+"
    r"|/dev/rfcomm[0-9]+|/dev/serial/by-(?:id|path)/(?!\.{1,2}\Z)[^/\s\x00-\x1f\x7f-\x9f]+)"
)
Digest = Annotated[Key, re.compile("[a-f0-9]{64}"), Limit(high=64)]
Name = Annotated[Key, re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*"), Limit(high=255)]
Proof = Annotated[Secret, Limit(low=0)]


@dataclass(frozen=True)
class Empty:
    pass


def _answer(response, *, change=False):
    data = response.get_json(silent=True)
    if response.status_code == 200 and isinstance(data, dict):
        return data
    if change and not 400 <= response.status_code < 500:
        raise Uncertain()
    reason = (data.get("message") or data.get("error")) if isinstance(data, dict) else None
    code = {400: "invalid", 403: "denied", 404: "missing", 409: "conflict", 429: "rate"}
    raise Refused(code.get(response.status_code, "unavailable"),
                  reason or "The log is unavailable. Refresh to try again.")


@dataclass(frozen=True)
class Event:
    sequence: int
    at: float
    topic: str
    source: str = ""
    type: str = ""
    key: str = ""
    name: str = ""
    rssi: int | None = None
    count: int | None = None
    rule: str = ""
    port: str = ""
    reason: str = ""
    words: str = ""


@dataclass(frozen=True)
class Action:
    sequence: int
    at: float
    action: str
    port: str
    target: str
    status: str


@dataclass(frozen=True)
class Retention:
    limit: int
    dropped: int
    gap: bool


@dataclass(frozen=True)
class Actions:
    records: list[Action]
    latest: int
    limit: int
    dropped: int


@dataclass(frozen=True)
class Events:
    kept: bool
    latest: int
    records: list[Event]
    targets: Retention | None
    rules: Retention | None
    actions: Actions | None


@history.query("history.refresh", label="Refresh", menu=MENU, context=DOCUMENT)
def refresh(call: Call, request: Empty) -> Events:
    data = _answer(fixed_view(current_app, "api_event_log", "/api/event-log", query="actions=1"))
    if not data["kept"]:
        return Events(False, 0, [], None, None, None)
    actions = data["actions"]
    return Events(True, data["latest"], [Event(**row) for row in data["records"]],
                  Retention(**data["targets"]), Retention(**data["rules"]),
                  Actions([Action(**row) for row in actions["records"]], actions["latest"],
                          actions["limit"], actions["dropped"]))


@dataclass(frozen=True)
class Record:
    at: str | None
    action: str
    words: str
    port: str
    repeats: int | None


@dataclass(frozen=True)
class ActivityFile:
    name: str
    bytes: int
    start: str | None
    end: str | None
    first: str | None
    current: bool
    eligible: bool


@dataclass(frozen=True)
class Missed:
    records: int | None


@dataclass(frozen=True)
class Activity:
    kept: bool
    records: list[Record]
    files: list[ActivityFile]
    storage: str = ""
    bytes: int = 0
    limit_bytes: int = 0
    older_records: bool = False
    unread: int = 0
    full: bool = False
    not_written: Missed | None = None
    message: str | None = None


def _count(n):
    return type(n) is int and 0 <= n < 2**53


def _time(value):
    try:
        return datetime.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _record(row, words):
    details = row["details"] if isinstance(row["details"], dict) else {}
    action = row["action"]
    if not isinstance(action, str) or not re.fullmatch(r"[\w.-]{1,128}", action):
        action = "Unknown action"
    port = details.get("port")
    repeats = details.get("repeats")
    return Record(_time(row["at"]), action, words.get(action, ""),
                  port if isinstance(port, str) and PORT.fullmatch(port) else "",
                  repeats if _count(repeats) else None)


def _activity():
    return _answer(fixed_view(current_app, "activity_log", ACTIVITY))


@history.query("history.activity.refresh", label="Refresh activity", menu=MENU, context=DOCUMENT)
def activity(call: Call, request: Empty) -> Activity:
    data = _activity()
    if not data["kept"]:
        return Activity(False, [], [])
    files = data["files"]
    missed = data["not_written"]
    return Activity(
        True, [_record(row, data["words"]) for row in data["records"]],
        [ActivityFile(row["name"], row["bytes"], _time(row["from"]), _time(row["to"]), row["first"],
                      i == len(files) - 1, i == 0 and len(files) > 1)
         for i, row in enumerate(files)],
        data["storage"], data["bytes"], data["limit_bytes"], data["older_records"],
        data["unread"], data["full"], Missed(missed["records"]) if missed else None,
        data["message"])


@dataclass(frozen=True)
class Chain:
    whole: bool
    first_bad: Annotated[int, Named("first_bad")]
    records: int
    unread: int
    unchecked: int


@history.query("history.check", label="Check the chain", menu=MENU, context=DOCUMENT)
def check(call: Call, request: Empty) -> Chain:
    return Chain(**_answer(fixed_view(current_app, "activity_log_check", ACTIVITY + "/check",
                                      body=b"{}")))


@dataclass(frozen=True)
class Return:
    sequence: int
    source: str
    outcome: str


@dataclass(frozen=True)
class Totals:
    recorded: int
    evicted: int
    dropped: int
    saturated: bool


@dataclass(frozen=True)
class Session:
    schema: str
    scope: str
    observations: str
    state: str
    records: list[Return]
    totals: Totals


@history.query("history.session", label="Read session activity", menu=MENU, context=DOCUMENT)
def session(call: Call, request: Empty) -> Session:
    data = _answer(fixed_view(current_app, "session_activity", "/api/session-activity"))
    return Session(data["schema"], data["scope"], data["observations"], data["state"],
                   [Return(**row) for row in data["records"]], Totals(**data["totals"]))


@dataclass(frozen=True)
class Preview:
    text: str
    digest: str
    kind: str = "activityExport"


def _redacted(data):
    if data.keys() != {"records", "chain", "omitted", "full", "not_written"}:
        return False
    chain, rows, missed = data["chain"], data["records"], data["not_written"]
    if (not isinstance(chain, dict) or not isinstance(rows, list)
            or chain.keys() != {"whole", "first_bad", "records", "unread", "unchecked"}
            or not all(_count(chain[key]) for key in ("records", "unread", "unchecked"))
            or not _count(data["omitted"]) or chain["records"] != len(rows) + data["omitted"]
            or not chain["unchecked"] <= chain["unread"] <= data["omitted"]
            or type(data["full"]) is not bool or type(chain["whole"]) is not bool
            or type(chain["first_bad"]) is not int):
        return False
    if chain["whole"]:
        if chain["first_bad"] != -1 or data["omitted"] != chain["unread"]:
            return False
    elif not 0 <= chain["first_bad"] < chain["records"]:
        return False
    if missed is not None and (not isinstance(missed, dict) or missed.keys() != {"records"}
                               or missed["records"] is not None and not _count(missed["records"])):
        return False
    for row in rows:
        if (not isinstance(row, dict) or not {"at", "action"} <= row.keys()
                or not isinstance(row["action"], str)
                or row["action"] != "other" and row["action"] not in EXPORT_ACTIONS
                or row["at"] is not None and _time(row["at"]) != row["at"]):
            return False
        for key in row.keys() - {"at", "action"}:
            if key not in {"records", "records_removed", "repeats"} or not _count(row[key]):
                return False
    return True


def _selection(call):
    # The store revokes this selection on document close and sign-out. A change of boards
    # revises the document, so keep the revision with the digest, not in the slot's key.
    owner = staging.Owner(staging.session_id(), call.user, call.document_id,
                          "history.review", "digest", 0)
    return call.services.get(STAGED), owner


@history.query("history.review", label="Review export", menu=MENU, context=DOCUMENT)
def review(call: Call, request: Empty) -> Preview:
    store, owner = _selection(call)
    ticket = object()
    with store.lock:
        store.pending[owner] = ticket
    try:
        response = fixed_view(current_app, "activity_log_export", ACTIVITY + "/export", body=b"{}")
        if not _redacted(_answer(response)):
            raise Refused("unavailable", "Invalid export. Review the activity log again.")
        raw = response.get_data()
        digest = hashlib.sha256(raw).hexdigest()
        with store.lock:
            if store.pending.get(owner) is not ticket:
                raise Refused("stale", "Review the export again.")
            store.pending[owner] = (call.revision, digest)
        return Preview(raw.decode("utf-8"), digest)
    finally:
        with store.lock:
            if store.pending.get(owner) is ticket:
                store.pending.pop(owner)


@dataclass(frozen=True)
class ApplicationFile:
    name: str
    size: int
    written: int
    current: bool


@dataclass(frozen=True)
class Fault:
    at: float
    stage: str


@dataclass(frozen=True)
class ApplicationLogs:
    files: list[ApplicationFile]
    limit_bytes: int
    full: bool
    not_written: int
    elsewhere: bool
    launcher_faults: list[Fault]
    message: str | None


def _logs():
    return _answer(fixed_view(current_app, "api_logs", "/api/logs"))


@history.query("history.logs.refresh", label="Refresh logs", menu=MENU, context=DOCUMENT)
def logs(call: Call, request: Empty) -> ApplicationLogs:
    data = _logs()
    return ApplicationLogs([ApplicationFile(**row) for row in data["files"]], data["limit_bytes"],
                           data["full"], data["not_written"], data["elsewhere"],
                           [Fault(**row) for row in data.get("launcher_faults", [])],
                           data.get("message"))


@dataclass(frozen=True)
class Download:
    digest: Digest


@dataclass(frozen=True)
class Attachment:
    digest: str


def _export(call, request):
    store, owner = _selection(call)
    with store.lock:
        if store.pending.get(owner) != (call.revision, request.digest):
            raise Refused("stale", "The export changed. Review it again.")
    return (Subject("activity-export", str(request.digest)),)


@history.action("history.download", SHARES, label="Download JSON", menu=MENU, context=DOCUMENT,
                subjects=_export, review=lambda *_: "Save the reviewed redacted activity log. "
                "The chain check covers the original records.")
def download(call: Call, request: Download) -> Attachment:
    return Attachment(_export(call, request)[0].key)


@dataclass(frozen=True)
class Clear:
    current: Proof


@dataclass(frozen=True)
class Delete:
    file: Name
    first: Digest | None
    current: Proof


@dataclass(frozen=True)
class Remove:
    file: Name


@dataclass(frozen=True)
class Change:
    removed: int | None
    recorded: str | None
    lines: int | None
    message: str | None
    partial: bool = False


def _change(endpoint, path, body, **args):
    response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode(), **args)
    if response.status_code >= 500:
        data = response.get_json(silent=True)
        if isinstance(data, dict) and data.get("error") == "cleared_in_part":
            return Change(None, None, None, data["message"], partial=True)
        raise Uncertain()
    data = _answer(response, change=True)
    if not data.get("ok"):
        raise Uncertain()
    return Change(data["removed"], data["recorded"], data.get("lines"), data.get("message"))


@history.action("history.clear", ERASES, ADMIN, label="Permanently clear activity log",
                menu=MENU, context=DOCUMENT, needs=LOCAL, fixed=True,
                subjects=lambda *_: (Subject("activity-log", "all"),),
                review=lambda *_: "This permanently removes the entire activity log, including "
                "hidden records and any that arrive before confirmation. The app tries to "
                "record the clear and the number removed.")
def clear(call: Call, request: Clear) -> Change:
    return _change("activity_log_clear", ACTIVITY + "/clear", {"current": request.current})


def _selected(call, request):
    activity_file = isinstance(request, Delete)
    if is_device_name(request.file):
        raise Refused("invalid", "Choose a listed file.")
    if activity_file:
        files = _activity().get("files", [])
        row = files[0] if len(files) > 1 else None
        if row and (row["name"] != request.file or row["first"] != request.first):
            row = None
        kind = "activity-file"
    else:
        row = next((item for item in _logs()["files"]
                    if item["name"] == request.file and item["current"] is False), None)
        kind = "application-log"
    if not row:
        raise Refused("stale", "This file is no longer eligible. Refresh and review it again.")
    identity = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
    return (Subject(kind, row["name"], (("identity", identity),)),)


def _confirmed(call, request):
    # Recording the confirmation can itself roll the activity log over.
    subject, = _selected(call, request)
    if (subject.encode(),) != call.subjects:
        raise Refused("stale", "The file changed. Refresh and review it again.")
    return subject.key


@history.action("history.delete", ERASES, ADMIN, label="Delete oldest activity file",
                menu=MENU, context=DOCUMENT, needs=LOCAL, fixed=True, subjects=_selected,
                review=lambda *_: "Permanently delete the oldest file and its records. "
                "The current activity file stays.")
def delete(call: Call, request: Delete) -> Change:
    name = _confirmed(call, request)
    return _change("activity_log_file_delete", ACTIVITY + "/files/" + name,
                   {"first": request.first, "current": request.current}, name=name)


@dataclass(frozen=True)
class Removal:
    deleted: str


@history.action("history.remove", ERASES, label="Remove application log", menu=MENU,
                context=DOCUMENT, subjects=_selected,
                review=lambda *_: "Permanently remove this application log. "
                "The app records the deletion in the activity log.")
def remove(call: Call, request: Remove) -> Removal:
    name = _confirmed(call, request)
    response = fixed_view(current_app, "api_log_delete", "/api/logs/" + name, body=b"{}", name=name)
    if "files" not in _answer(response, change=True):
        raise Uncertain()
    return Removal(name)
