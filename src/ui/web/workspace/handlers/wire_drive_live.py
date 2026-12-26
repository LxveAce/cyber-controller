"""Record an existing board feed and expose aggregate progress in the workspace."""

import hashlib
import json

from flask import abort, session

from src.core.drive import report
from src.core.drive.service import StartKept, StartUncertain
from src.core.redaction import Known, redact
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
        return services.field.load_settings().get("uploads", {}).get("auto_upload") is True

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
        if automatic():
            return dict(reply, reason="Turn off automatic uploads to record locally.")
        check = recorder.preflight(_draft(board))
        if not check["ok"]:
            return dict(reply, reason=redact(check["reason"], Known()).text)
        prefs = check["preferences"]
        identity = [board, choice.generation, choice.firmware, prefs["drive"], prefs["gps"]]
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
            return dict(kind="driveStatus", record="", state="stopped", saved=saved,
                        position=position)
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

    def finish(call):
        record = call.request["record"]
        if record not in call.document.objects:
            abort(409, "Choose the running drive.")
        if automatic():
            abort(409, "Automatic uploads are on. Use End drive locally to keep the files here.")
        try:
            saved = drive().stop(record, keep=True)
        except ValueError:
            abort(409, "No matching drive is running.")
        return dict(kind="driveEnded", record=saved.id, state=saved.state)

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
    begin.classify = lambda call: ({"TX", "WRITES"}, set())
    finish.classify = lambda call: ({"STOP"}, set())
    for read in preflight, monitor, summary:
        read.classify = lambda call: ({"READ"}, set())
    return {"drive.preflight": preflight, "drive.begin": begin, "drive.monitor": monitor,
            "drive.finish": finish, "drive.halt": halt, "drive.summary": summary}
