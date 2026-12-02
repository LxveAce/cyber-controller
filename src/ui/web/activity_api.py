"""The activity log from inside the app: its last records, whether its chain is whole, deleting
its oldest file and clearing it.

Any signed-in session reads it. A file of it is deleted, and it is cleared, only at this
computer, and a gate that is set is asked again first, as for a change of the gate itself: the
log is the record of what was done with the app, and a device on the network must not be able
to wipe it.

Clearing leaves one record, which says that the log was cleared and how many records went.
Deleting the oldest file leaves one that names it and says how many records it held.
"""
from __future__ import annotations

import os
from pathlib import PurePath
from typing import Any

from flask import jsonify

from src.core.redaction import Known, from_home
from src.security import audit_trail
from src.security.audit_trail import AuditTrail
from src.ui.web.gate_api import asked_here, proved, refusals, sent

#: How many records the card is sent, newest first.
SHOWN = 200
#: What the card is told while the log is full.
FULL = ("The activity log is full. Nothing more is written to it until its oldest file is "
        "deleted or it is cleared.")
#: What the card is told while the count of what a full log did not write is kept in memory.
NOT_ON_DISK = ("The activity log cannot keep its count of unwritten records on disk. The system "
               "said: {}.")
#: What the card is told when the last record was not written because another program held a
#: file of the log.
HELD = ("The activity log could not write its last record: a file of the log was held by "
        "another program. Closing that program lets the log record again.")
#: What the card is told when the system refused the last record for another reason.
REFUSED = ("The activity log could not write its last record: a file of the log could not be "
           "written. The system said: {}.")
#: What the card is told when the system did not confirm that the last record is on the disk.
UNCONFIRMED = ("The activity log wrote its last record, and the system did not confirm that it "
               "is on the disk. The system said: {}.")
#: What a clear answers when a copy of the log that a mend left could not be removed.
COPY_LEFT = ("The activity log was cleared, and a copy of it that the app made to mend it could "
             "not be removed: {}. It holds records from before the clear. Clearing again removes "
             "it once the system lets it go.")


def _change_words(action: str, recorded: str) -> str | None:
    if recorded == "not_written":
        return f"The {action} was not recorded in the activity log."
    if recorded == "unconfirmed":
        return f"The system did not confirm that the {action} record is on disk."
    return None


def _last_refused(refusal: audit_trail.Refusal | None,
                  counted: audit_trail.NotWritten | None) -> list[str]:
    """The words for a last record the system refused, with how many records were not
    written: none when it refused none."""
    if refusal is None:
        return []
    said = HELD if refusal.held else REFUSED.format(refusal.said)
    if counted is None:
        return [said]
    if counted["records"] is None:
        return [said + " An unknown number of records were not written."]
    if counted["records"] == 1:
        return [said + " 1 record was not written."]
    return [said + f" {counted['records']} records were not written."]


def where(path: PurePath | None, known: Known) -> str | None:
    """Where a file is, as anyone signed in is shown it: below a home folder of *known* from
    ``~`` with no ``..``, and elsewhere by its name alone, so that no answer names the
    computer's user. None where that would still hold the user's name, and for a log kept in
    memory."""
    if path is None:
        return None
    whole = os.path.normpath(path)
    shown = from_home(whole, known.homes)
    if shown == whole or not shown.startswith("~" + os.sep):
        shown = path.name
    folded = shown.casefold()
    return None if any(name.casefold() in folded for name in known.user_names) else shown


def _from_home(value: Any, homes: tuple[str, ...]) -> Any:
    """*value*, the details of a record, with each home folder in every text it holds as ``~``."""
    if isinstance(value, str):
        return from_home(value, homes)
    if isinstance(value, list):
        return [_from_home(item, homes) for item in value]
    if isinstance(value, dict):
        return {name: _from_home(item, homes) for name, item in value.items()}
    return value


def register(app, *, requires_auth, requires_csrf, trail: AuditTrail | None,
             local_only: bool, behind_proxy: bool) -> None:
    """Add the ``/api/activity-log`` routes to *app*. *trail* is None when the app keeps none."""

    def picture() -> dict:
        if trail is None:
            return {"kept": False}
        full, why = trail.full, trail.count_not_on_disk()
        said = ([FULL] if full else []) + ([NOT_ON_DISK.format(why)] if why is not None else [])
        said += _last_refused(trail.refusal, trail.not_written())
        unsure = trail.unconfirmed
        said += [UNCONFIRMED.format(unsure)] if unsure is not None else []
        known = Known.here()
        return {
            "files": trail.described_files(),
            "full": full,
            "not_written": trail.not_written(),
            "unread": trail.unread(),
            "message": " ".join(said) or None,
            "kept": True,
            "path": where(trail.path, known),
            "bytes": trail.size(),
            "limit_bytes": trail.limit_bytes,
            "older_records": trail.holds_older_records(),
            "shown": SHOWN,
            "records": [{"at": entry.timestamp, "action": entry.action,
                         "details": _from_home(entry.details, known.homes)}
                        for entry in reversed(trail.tail(SHOWN))],
        }

    @app.route("/api/activity-log")
    @requires_auth
    def activity_log():
        return jsonify(picture())

    @app.route("/api/activity-log/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    def activity_log_check():
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        whole, first_bad = trail.verify_integrity()
        return jsonify({"whole": whole, "first_bad": first_bad, "records": trail.length,
                        "unread": trail.unread(), "unchecked": trail.unchecked()})

    @app.route("/api/activity-log/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def activity_log_clear():
        asked_here(local_only, behind_proxy, "The activity log is cleared")
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        proved(sent("current"))
        try:
            outcome = trail.clear()
        except audit_trail.LogBusy:
            return jsonify({"error": "log_busy", "message":
                            "Another program holds the activity log. Nothing was removed."}), 409
        except audit_trail.NotCleared as held:
            return jsonify({"error": "not_cleared", "message":
                            f"The activity log could not be cleared. The system said: {held}. "
                            "Nothing was removed."}), 409
        except audit_trail.NotRecorded as unsaid:
            return jsonify({"error": "cleared_in_part", "message":
                            "The activity log was cleared only in part, and the log could not "
                            f"record that. The system said: {unsaid}. Some of its records may "
                            "be gone."}), 500
        except OSError as failed:
            return jsonify({"error": "cleared_in_part", "message":
                            "The activity log was cleared only in part. The system said: "
                            f"{failed.strerror}. Some of its records may be gone."}), 500
        answer = {"ok": True, "removed": outcome.removed, "recorded": outcome.recorded,
                  **picture()}
        left = trail.copies()
        answer["message"] = " ".join(filter(None, [
            COPY_LEFT.format(", ".join(left)) if left else None,
            _change_words("clear", outcome.recorded), answer["message"]])) or None
        return jsonify(answer)

    @app.route("/api/activity-log/files/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    @refusals
    def activity_log_file_delete(name: str):
        asked_here(local_only, behind_proxy, "An activity log file is deleted")
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        asked = sent("current", "first")
        # null names a file the list showed with no readable record.
        if asked.get("first", "") == "":
            return jsonify({"error": "invalid", "message":
                            "Say which file: send the first the list gave for it."}), 400
        proved(asked)
        try:
            outcome = trail.delete_oldest(name, asked["first"])
        except audit_trail.LogBusy:
            return jsonify({"error": "log_busy", "message":
                            "Another program holds the activity log. Nothing was removed."}), 409
        except audit_trail.NoSuchFile:
            return jsonify({"error": "no_such_file", "message":
                            f"There is no file of the activity log called {name}."}), 404
        except audit_trail.TheCurrentFile:
            return jsonify({"error": "current", "message":
                            f"{name} is the file the log is writing now. Clear the log to "
                            "remove it."}), 409
        except audit_trail.NotTheOldest as later:
            return jsonify({"error": "not_oldest", "message":
                            "Only the oldest file can be deleted, so that the log can still be "
                            f"checked. Delete {later.oldest} first."}), 409
        except audit_trail.NoLongerTheOldest:
            return jsonify({"error": "no_longer_oldest", "message":
                            "That file is no longer the oldest of the log. Look at the list "
                            "again."}), 409
        except OSError as refused:
            return jsonify({"error": "not_deleted", "message":
                            f"{name} was not deleted. The system said: {refused.strerror}."}), 409
        # A file with lines that are no record: the answer says how many lines it held too.
        lines = {"lines": outcome.lines} if outcome.lines is not None else {}
        answer = {"ok": True, "deleted": name, "removed": outcome.removed,
                  "recorded": outcome.recorded, **lines, **picture()}
        answer["message"] = " ".join(filter(None, [
            _change_words("delete", outcome.recorded), answer["message"]])) or None
        return jsonify(answer)
