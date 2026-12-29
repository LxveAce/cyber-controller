"""Record an existing board feed and expose aggregate progress in the workspace."""

import hashlib
import json

from flask import abort, session

from src.core.drive import report
from src.core.drive.service import StartKept, StartUncertain
from src.core.redaction import Known, redact
from src.core.uploads import queue
from src.ui.web import gate_api


def _draft(board):
    return {"sources": ["boards"], "boards": {"ports": [board]}}


def _position(state):
    fields = ("usable", "age_seconds", "sure", "reason", "hdop", "satellites")
    return {k: v for k, v in state["position"].items() if k in fields}


def bind(services):
    def drive():
        recorder = services.field.service("drive")
        if recorder is None:
            abort(503, "Drive recording is unavailable.")
        return recorder

    def automatic():
        return queue.automatic(services.field.load_settings())

    def takers():
        uploads = services.field.service("uploads")
        return uploads.ready() if uploads is not None else []

    def preflight(call):
        field = services.field
        recorder = drive()
        feed = field.service("boards")
        boards = feed.connected() if feed else []
        board = call.request["board"] or next(iter(boards), "")
        choice = field.device_manager.stop_selection(board) if board in boards else None
        reply = dict(kind="driveCheck", board=board, boards=boards, ok=False, check="")
        if "run" in session["workspace"][call.document_id][2]:
            return dict(reply, reason="Open Drive without a saved session to start recording.")
        if choice is None:
            return dict(reply, reason="Connect a board with an observation feed first.")
        if recorder.state()["active"]:
            return dict(reply, reason="A drive is already running.")
        check = recorder.preflight(_draft(board))
        if not check["ok"]:
            return dict(reply, reason=redact(check["reason"], Known()).text)
        prefs = check["preferences"]
        identity = [board, choice.generation, choice.firmware, prefs["drive"], prefs["gps"],
                    takers() if automatic() else None]
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return dict(reply, ok=True, check=digest, reason="", free=check["disk_free_bytes"],
                    policy=prefs["drive"].get("row_policy", "representative"))

    def subjects(call):
        result = preflight(call)
        if not result["ok"]:
            abort(409, result["reason"])
        if not call.request["board"] or call.request["check"] != result["check"]:
            abort(409, "Drive inputs changed. Check the board again.")
        return ("drive:boards:" + result["check"],)

    def review(call):
        if not automatic():
            return "The recording stays on this computer until you upload it."
        ready = takers()
        kept = "Stop and save, End drive locally and STOP ALL keep them here."
        if not ready:
            return (f"Upload on its own is on. {queue.NO_KEY} now, so nothing is sent until you "
                    f"save one. Then Stop, save and upload sends this drive's finished files. {kept}")
        return ("Upload on its own is on. Ending this drive with Stop, save and upload sends its "
                f"finished files to {queue.listed(ready)}. {kept}")

    def begin(call):
        field = services.field
        gate_api.asked_here(field.local_only, field.behind_proxy, "Drive devices are selected")
        if subjects(call) != call.subjects:
            abort(409, "The selected board changed.")
        board = call.request["board"]
        with field.starting() as ready:
            if not ready:
                abort(503, "The app is closing.")
            try:
                active = drive().start(_draft(board))
            except StartKept as error:
                abort(409, error.said)
            except StartUncertain as error:
                abort(503, error.said)
            except ValueError:
                abort(409, "Drive could not start. Check the board and storage again.")
        return dict(kind="driveStarted", record=active.id, state=active.state)

    def monitor(call):
        recorder = drive()
        state = recorder.state()
        record = (state["session"] or {}).get("id")
        position = _position(state)
        if not record:
            saved = [row for row in call.document.table.rows if row["state"] == "stopped"]
            ended = recorder._uploads
            said = ended.result.get("said", "") if (
                ended and ended.session_id in call.document.objects) else ""
            return dict(kind="driveStatus", record="", state="stopped", saved=saved,
                        position=position, said=said)
        if record not in call.document.objects:
            abort(403, "Open Drive without a saved session to follow this recording.")
        cursor = call.request["cursor"] if call.request["record"] == record else 0
        if cursor < 0:
            abort(400, "Use a nonnegative observation cursor.")
        page = recorder.live(cursor, 500)
        rows = [dict(source=row["source"]["id"], kind=row["kind"], heard=row["heard_at"],
                     placed=row.get("lat") is not None, seq=row["seq"])
                for row in page["rows"] if row["session_id"] == record]
        sources = state["boards"] or [
            dict(port=item["id"]) for item in state["session"]["sources"]
        ]
        return dict(kind="driveStatus", record=record, state=state["state"], position=position,
                    counts=state["counts"], sources=sources, rows=rows,
                    warnings=[redact(w["text"], Known()).text for w in state["warnings"]],
                    next_cursor=page["next_cursor"], dropped=page["dropped"], auto=automatic())

    def end(call, admission):
        record = call.request["record"]
        if record not in call.document.objects:
            abort(409, "Choose the running drive.")
        recorder = drive()
        try:
            saved = recorder.stop(record, keep=True, upload_admission=admission)
        except ValueError:
            abort(409, "No matching drive is running.")
        # The offer's answer stays with the drive that ended until the next one starts.
        offered = recorder._uploads
        answer = offered.result if offered and offered.session_id == saved.id else {}
        return dict(kind="driveEnded", record=saved.id, state=saved.state, said=""), answer

    def finish(call):
        return end(call, queue.NOT_SENT)[0]

    def upload(call):
        uploads = getattr(drive()._uploads, "queue", None)
        # STOP ALL tells the app first and the queue second. Read here the other way round, one
        # that comes between the two reads still changes the count the queue checks.
        count = uploads.admit() if uploads is not None else 0
        stopped = call.stopped()
        sends = call.access.role == "operator" and not stopped
        ended, answer = end(call, (uploads, count) if sends else queue.NOT_SENT)
        said = queue.STOPPED_FIRST if stopped else answer.get("said") or answer.get("error")
        return ended | {"said": said or queue.KEPT_HERE}

    def halt(call):
        drive().cancel_all()
        return dict(kind="driveHalted")

    def summary(call):
        record = call.request["record"]
        if record not in call.document.objects:
            abort(404, "Choose a saved drive from this page.")
        result = report.build_report(services.field.service("drive_store"), record)
        keys = ("state", "message", "overview", "journey", "rows", "damaged_rows", "truncated")
        return dict(kind="driveReport", record=record,
                    **{k: result[k] for k in keys if k in result})

    begin.subjects = subjects
    begin.review = review
    begin.classify = lambda call: ({"TX", "WRITES"}, set())
    finish.classify = upload.classify = lambda call: ({"STOP"}, set())
    for read in preflight, monitor, summary:
        read.classify = lambda call: ({"READ"}, set())
    return {"drive.preflight": preflight, "drive.begin": begin, "drive.monitor": monitor,
            "drive.finish": finish, "drive.finishUpload": upload, "drive.halt": halt, "drive.summary": summary}
