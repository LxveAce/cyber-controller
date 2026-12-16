"""The activity log from inside the app: its last records, chain, redacted export, deletion
of its oldest file and clearing it.

Any signed-in session reads it. A file of it is deleted, and it is cleared, only at this
computer, and a gate that is set is asked again first, as for a change of the gate itself: the
log is the record of what was done with the app, and a device on the network must not be able
to wipe it.

Clearing leaves one record, which says that the log was cleared and how many records went.
Deleting the oldest file leaves one that names it and says how many records it held.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path, PurePath
from typing import Any

from flask import appcontext_pushed, g, has_request_context, jsonify, request

from src.core.command_secrets import REMOVED, without_secrets
from src.core.redaction import Known, from_home, names_a_secret
from src.core.session_activity import SessionActivityStore, session_activity_response
from src.security import audit_trail
from src.security.audit_trail import AuditTrail
from src.ui.web import activity_words
from src.ui.web.gate_api import asked_here, proved, refusals, sent

#: The card shows the newest records first.
SHOWN = 200
FULL = ("The activity log is full. Nothing more is written to it until its oldest file is "
        "deleted or it is cleared.")
NOT_ON_DISK = ("The activity log cannot keep its count of unwritten records on disk. The system "
               "said: {}.")
HELD = ("The activity log could not write its last record: a file of the log was held by "
        "another program. Closing that program lets the log record again.")
#: Append the system's explanation only when it reported the lock.
HELD_SAID = " The system said: {}."
REFUSED = ("The activity log could not write its last record: a file of the log could not be "
           "written. The system said: {}.")
OURS = "The activity log could not write its last record. {}."
REASON_LOST = ("{} The activity log did not keep the reason over a restart of the app. The next "
               "record is tried as usual.")
UNCONFIRMED = ("The activity log wrote its last record, and the system did not confirm that it "
               "is on the disk. The system said: {}.")
COPY_LEFT = ("The activity log was cleared, and a copy of it that the app made to mend it could "
             "not be removed: {}. It holds records from before the clear. Clearing again removes "
             "it once the system lets it go.")

# Old files can hold arbitrary text even in the action field. New actions export as
# "other" until their names have been reviewed.
EXPORT_ACTIONS = frozenset("""
access_gate_attempt_failed access_gate_duress_wipe_set access_gate_key_made access_gate_locked
access_gate_password_set access_gate_policy_set access_gate_recovered
access_gate_recovery_code_confirmed access_gate_recovery_code_dropped
access_gate_recovery_code_made access_gate_recovery_code_removed access_gate_refused
access_gate_removed access_gate_reset_after_wipe access_gate_unlocked access_gate_wiped
activity_log_file_deleted app_start arm_step arm_warning_removed backup backup_delete
ble_history_cleared ble_report_removed ble_reports_cleared board_read broadcast_intent
capture_delete crack_defender_exclusion crack_enable_bundled crack_enable_bundled_async
crack_file_run crack_install_tool crack_install_tool_async crack_job_cancel crack_run cyd_detect
desktop_auth_fail desktop_auth_ok device_connect device_connect_failed device_disconnect
device_firmware_chosen
device_firmware_cleared device_identify diagnostics_given erase firmware_file_add
firmware_file_delete first_run_acknowledged flash flash_file gate_unlock host_shell_input
host_shell_open hostradio_tshark_path kept_download_delete log_chain_restarted log_cleared
log_cleared_in_part log_continued log_file_delete log_not_written lora_send macro_deleted
macro_record_start macro_run macro_saved mesh_message_sent mesh_messages_cleared node_attach
node_deprovision node_detach node_provision node_rotate qflipper_control qflipper_install
qm_import qm_link_fetch qm_node_control qm_node_link_close qm_node_link_open rayhunter_export
rayhunter_install recon_board_line recon_cancel recon_delete recon_import recon_nmap_path
recon_start
restore
rule_add rule_remove rule_toggle ruview_config ruview_recording_start ruview_recording_stop
sdr_correction sdr_delete sdr_program_path sdr_start sdr_sweep serial_broadcast serial_command
stop_all_not_sent stop_all_owed stop_all_owed_sent stop_all_owed_withdrawn stop_all_owed_not_sent
stop_all_work
app_work_put_aside
serial_command_ws target_action target_removed targets_clear update_go_back_handed_over
update_handed_over
update_install_started wardrive_upload web_auth_fail web_auth_locked web_auth_ok
web_auth_ratelimited web_csrf_fail web_password_refused web_password_reset web_password_set
web_settings_reset
web_settings_saved wordlist_byo wordlist_delete wordlist_download work_cancel ws_reject_csrf
ws_reject_stale_gen ws_reject_unauth
""".split())


def _export_record(entry: audit_trail.AuditEntry) -> dict:
    action = entry.action
    if not isinstance(action, str) or action not in EXPORT_ACTIONS:
        action = "other"
    try:
        at = datetime.fromisoformat(entry.timestamp).isoformat()
    except (TypeError, ValueError):
        at = None
    record: dict[str, Any] = {"at": at, "action": action}
    if isinstance(entry.details, dict):
        for name in ("records", "records_removed", "repeats"):
            value = entry.details.get(name)
            if type(value) is int and 0 <= value <= 2**53 - 1:
                record[name] = value
    return record


def _chain(trail: AuditTrail) -> dict:
    whole, first_bad = trail.verify_integrity()
    return {"whole": whole, "first_bad": first_bad, "records": trail.length,
            "unread": trail.unread(), "unchecked": trail.unchecked()}


def _files(trail: AuditTrail) -> list[Path]:
    files = trail.files()
    if trail.path is not None and trail.path not in files:
        raise OSError("The current activity log file is unavailable.")
    return files


def _revision(trail: AuditTrail) -> tuple:
    if trail.path is None:
        return tuple(trail.entries)
    files = []
    for path in _files(trail):
        info = path.stat()
        files.append((path, info.st_ino, info.st_size, info.st_mtime_ns))
    return tuple(files)


def _unavailable():
    return jsonify({"error": "unavailable", "message":
                    "The activity log could not be read. Refresh to try again."}), 503


def _change_words(action: str, recorded: str) -> str | None:
    if recorded == "not_written":
        return f"The {action} was not recorded in the activity log."
    if recorded == "unconfirmed":
        return f"The system did not confirm that the {action} record is on disk."
    return None


def _not_written(counted: audit_trail.NotWritten) -> str:
    if counted["records"] is None:
        return "An unknown number of records were not written."
    if counted["records"] == 1:
        return "1 record was not written."
    return f"{counted['records']} records were not written."


def _last_refused(refusal: audit_trail.Refusal | None,
                  counted: audit_trail.NotWritten | None) -> list[str]:
    """The last refusal by the system or app and the unwritten count if known. Empty if neither
    refused a record.
    """
    if refusal is None:
        return []
    if refusal.held:
        said = HELD + ("" if refusal.ours else HELD_SAID.format(refusal.said))
    else:
        said = (OURS if refusal.ours else REFUSED).format(refusal.said)
    return [said] if counted is None else [f"{said} {_not_written(counted)}"]


def where(path: PurePath | None, known: Known) -> str | None:
    """Show paths under known homes relative to ~ without .., otherwise only the filename. Return
    None for in-memory logs or if the result would still reveal the computer user's name.
    """
    if path is None:
        return None
    whole = os.path.normpath(path)
    shown = from_home(whole, known.homes)
    if shown == whole or not shown.startswith("~" + os.sep):
        shown = path.name
    folded = shown.casefold()
    return None if any(name.casefold() in folded for name in known.user_names) else shown


def _shown_details(value: Any, homes: tuple[str, ...], action: str = "") -> Any:
    """Hide home folders and secrets that older writers may have left in a record."""
    if isinstance(value, str):
        return from_home(value, homes)
    if isinstance(value, list):
        return [_shown_details(item, homes) for item in value]
    if isinstance(value, dict):
        shown = {}
        for name, item in value.items():
            identifier = name == "key" and action in ("capture_delete", "target_removed")
            if name in ("command", "not_known") and isinstance(item, str):
                item, _ = without_secrets(item)
            elif not identifier and not isinstance(item, bool) and names_a_secret(str(name)):
                item = REMOVED
            shown[name] = _shown_details(item, homes)
        return shown
    return value


class _SessionObserver:
    """Socket.IO pushes a Flask context but skips before_request."""

    def __init__(self, store: SessionActivityStore) -> None:
        self.store = store

    def context_pushed(self, app, **kwargs) -> None:
        field = app.extensions.get("cc_field")
        if field is None or "_cc_session_listener" in g:
            return
        manager = field.device_manager

        def returned(_port, _command):
            # The manager also calls listeners belonging to concurrent requests.
            if not has_request_context() or g.get("_cc_session_listener") is not returned:
                return
            if request.endpoint == "api_command":
                self.store.note_return("http_command")
            elif request.endpoint == "api_broadcast":
                self.store.note_return("http_broadcast")
            elif getattr(request, "event", {}).get("message") == "send_command":
                self.store.note_return("socket_command")

        manager.on_command_sent(returned)
        g._cc_session_listener = returned
        g._cc_session_manager = manager

    def context_ended(self, _error) -> None:
        returned = g.pop("_cc_session_listener", None)
        if returned is not None:
            g.pop("_cc_session_manager").remove_command_sent_callback(returned)


def register(app, *, requires_auth, requires_csrf, trail: AuditTrail | None,
             local_only: bool, behind_proxy: bool) -> None:
    """Keep a separate in-memory summary even when the app has no audit trail."""
    words = (activity_words.load(Path(app.static_folder) / "activity_words")
             if app.static_folder else activity_words.CARD_WORDS)
    if trail is not None:
        app.extensions["cc_activity_record"] = trail.record
    store = SessionActivityStore()
    observer = _SessionObserver(store)
    appcontext_pushed.connect(observer.context_pushed, sender=app)
    app.teardown_appcontext(observer.context_ended)

    @app.route("/api/session-activity")
    @requires_auth
    def session_activity():
        payload, status = session_activity_response(store)
        return jsonify(payload), status, {"Cache-Control": "no-store"}

    def picture() -> dict:
        if trail is None:
            return {"kept": False}
        full, why = trail.full, trail.count_not_on_disk()
        said = ([FULL] if full else []) + ([NOT_ON_DISK.format(why)] if why is not None else [])
        refusal, counted = trail.refusal, trail.not_written()
        if refusal is None and counted is not None and not full:
            # Only the app's own stop can be inferred from the files after a restart.
            refusal = trail.stopped()
            if refusal is None:
                said.append(REASON_LOST.format(_not_written(counted)))
        said += _last_refused(refusal, counted)
        unsure = trail.unconfirmed
        said += [UNCONFIRMED.format(unsure)] if unsure is not None else []
        known = Known.here()
        entries = trail.tail(SHOWN)
        return {
            "files": trail.described_files(),
            "full": full,
            "not_written": counted,
            "unread": trail.unread(),
            "message": " ".join(said) or None,
            "kept": True,
            "storage": "memory" if trail.path is None else "disk",
            "path": where(trail.path, known),
            "bytes": trail.size(),
            "limit_bytes": trail.limit_bytes,
            "older_records": trail.holds_older_records(),
            "shown": SHOWN,
            "words": {entry.action: words[entry.action] for entry in entries
                      if isinstance(entry.action, str) and entry.action in words},
            "records": [{"at": entry.timestamp, "action": entry.action,
                         "details": _shown_details(entry.details, known.homes, entry.action)}
                        for entry in reversed(entries)],
        }

    @app.route("/api/activity-log")
    @requires_auth
    def activity_log():
        try:
            answer = picture()
            if trail is not None and len(answer["files"]) != len(_files(trail)):
                return _unavailable()
            return jsonify(answer)
        except OSError:
            return _unavailable()

    @app.route("/api/activity-log/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    def activity_log_check():
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        try:
            _files(trail)
            return jsonify(_chain(trail))
        except OSError:
            return _unavailable()

    @app.route("/api/activity-log/export", methods=["POST"])
    @requires_auth
    @requires_csrf
    def activity_log_export():
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404

        try:
            # The trail locks each read separately. Don't pair records from one
            # revision with a check of another.
            before = _revision(trail)
            records = [_export_record(entry) for entry in trail.entries]
            chain = _chain(trail)
            full, missed = trail.full, trail.not_written()
            if before != _revision(trail):
                return jsonify({"error": "changed", "message":
                                "The activity log changed. Review the export again."}), 409
        except OSError:
            return _unavailable()
        not_written = None if missed is None else {"records": missed["records"]}
        response = jsonify({"records": records, "chain": chain, "full": full,
                            "omitted": chain["records"] - len(records),
                            "not_written": not_written})
        response.cache_control.no_store = True
        return response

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
        # Count the lines even if none could be read as a record.
        lines = {"lines": outcome.lines} if outcome.lines is not None else {}
        answer = {"ok": True, "deleted": name, "removed": outcome.removed,
                  "recorded": outcome.recorded, **lines, **picture()}
        answer["message"] = " ".join(filter(None, [
            _change_words("delete", outcome.recorded), answer["message"]])) or None
        return jsonify(answer)
