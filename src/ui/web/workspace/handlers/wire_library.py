"""Read saved drive and audio evidence and preview one survey without importing it."""

import csv
import re
from base64 import b64decode
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import DecimalException
from hashlib import sha256
from stat import S_ISREG

from flask import abort, request

from src.core import install, local_paths
from src.core.drive import session_files
from src.core.field.source import FileKind
from src.core.redaction import Known, redact
from src.core.sdr import recordings
from src.core.toolkit import survey_files
from src.core.toolkit.recording_pair import RecordingPair
from src.core.toolkit.squach_log import preview_squach_log
from src.ui.web import logs_api

PREVIEW_BYTES = 45 * 1024
DISPLAY_ROWS = 100


def classify(call):
    fields = call.request
    name, data, source = fields["name"], fields["data"], fields["source"]
    if name or data:
        if (source or len(name) > 255 or not local_paths.is_local_filename(name)
                or not name.lower().endswith((".csv", ".json"))
                or not 0 < len(data) <= PREVIEW_BYTES * 4 // 3
                or not re.fullmatch("[A-Za-z0-9+/]+={0,2}", data)):
            return set(), set()
    elif source and not re.fullmatch("[a-f0-9]{64}", source):
        return set(), set()
    return {"READ"}, set()


def _recordings():
    root = install.sdr_dir()
    folder = root / "recordings"
    if any(p.is_symlink() or p.is_junction() for p in (root, folder)):
        raise ValueError("Linked recording folder")
    rows = recordings.list()
    for row in rows:
        audio = folder / row["name"]
        notes = audio.with_suffix(".csv")
        try:
            for path in (audio, notes):
                if path.is_symlink() or path.is_junction():
                    raise ValueError("Linked recording")
                if path.exists():
                    info = path.lstat()
                    if not S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Expected a regular file")
            pair = RecordingPair.load(audio, notes,
                                      wav_start_utc=datetime.fromtimestamp(row["time_utc"], UTC))
            row.update(alignment=pair.alignment, annotations=len(pair.annotations),
                       companion=pair.csv_path.name if pair.csv_path else None)
        except (OSError, ValueError, OverflowError, DecimalException, csv.Error):
            row.update(alignment="unreadable", annotations=None)
    return rows


def _survey(data, name, clean):
    text = data.decode("utf-8-sig")
    if name.lower().endswith(".json"):
        parsed = survey_files.read_survey_json(text)
    else:
        if text.startswith("WigleWifi-1.6,") and ",board=" in text[:512].partition("\n")[0]:
            try:
                sd = preview_squach_log(text)
            except ValueError:
                pass
            else:
                return dict(format="SD", header_version=sd.schema, source=sd.file_board,
                            accepted=sd.valid_rows, rejectedCount=sd.rejected_rows, sd=asdict(sd))
        parsed = survey_files.read_survey_csv(text)

    return dict(format=parsed.format, header_version=clean(parsed.header_version),
                source=clean(parsed.source), accepted=len(parsed.rows),
                rejectedCount=len(parsed.rejected),
                acceptedOmitted=max(0, len(parsed.rows) - DISPLAY_ROWS),
                rejectedOmitted=max(0, len(parsed.rejected) - DISPLAY_ROWS),
                rows=[dict(row_number=r.row_number, source=clean(r.source), gps_status=r.gps_status)
                      for r in parsed.rows[:DISPLAY_ROWS]],
                rejected=[asdict(r) for r in parsed.rejected[:DISPLAY_ROWS]])


def _catalogue(front, ids, clean):
    sessions, files, choices = [], [], {}
    for key in ids:
        try:
            revision = front.revision(key)
            session = front.session(key)
        except (OSError, ValueError, RecursionError):
            sessions.append(dict(id=key, state="unreadable"))
            continue
        sessions.append(dict(id=key, name=clean(session.name), origin=session.origin,
                             state=session.state, counts=session.counts,
                             started_at=session.started_at, stopped_at=session.stopped_at,
                             warnings=[clean(w.text) for w in session.warnings]))
        try:
            look = session_files.look(front.folders.folder(key) / "originals", session.files)
        except (OSError, ValueError):
            look = None
        for group, items in (("originals", session.files), ("parts", session.parts)):
            for item in items:
                name = item.name if group == "originals" else item.filename
                row = dict(session=key, group=group, name=clean(name), kind=item.kind,
                           bytes=item.bytes, sha256=item.sha256)
                files.append(row)
                if group == "originals":
                    if look is None or name in look.changed:
                        row["error"] = "The saved original changed. Check the source."
                    elif name in look.missing:
                        row["error"] = "The saved original is missing. Its rows are still available."
                    row.update(origin=item.origin, imported_at=item.imported_at,
                               schema=clean(item.schema), rows_ok=item.rows_ok,
                               rows_bad=item.rows_bad, notes=[clean(n) for n in item.notes])
                else:
                    row.update(state=item.state, created_at=item.created_at, rows=item.rows)
                if (session.state not in ("stopped", "incomplete") or not item.sha256
                        or row.get("state") == "active"):
                    continue
                if item.kind in (FileKind.WIGLE, FileKind.CC_JSON) or (
                    item.kind == FileKind.UNKNOWN and name.lower().endswith((".csv", ".json"))
                ):
                    ref = sha256(f"{key}/{revision}/{group}/{name}/{item.sha256}".encode()).hexdigest()
                    row["ref"] = ref
                    choices[ref] = (key, revision, name, row)
    return sessions, files, choices


def _preview(front, fields, choices, clean):
    if fields["data"]:
        try:
            data = b64decode(fields["data"], validate=True)
        except ValueError:
            abort(400)
        name = fields["name"]
        detail = dict(name=clean(name), origin="selection", bytes=len(data),
                      sha256=sha256(data).hexdigest())
    else:
        ref = fields["source"] or next(iter(choices), None)
        if not ref:
            return None
        if ref not in choices:
            abort(404, "That survey is no longer in this document. Reopen Library.")
        key, revision, name, row = choices[ref]
        detail = row.copy()
        if "error" in detail:
            return detail
        if row["bytes"] > survey_files.MAX_TEXT:
            return dict(detail, error="Survey exceeds the 16 MiB reader limit.")
        try:
            if not local_paths.is_local_filename(name):
                raise ValueError("Invalid name")
            if front.revision(key) != revision:
                abort(409, "The library changed. Reopen it to refresh the index.")
            data = front.read_file(key, row["group"], name)
        except session_files.SessionFileChanged:
            return dict(detail, error="The saved file changed. Check the source.")
        except FileNotFoundError:
            return dict(detail, error="The saved file is missing. Check the source.")
        except (OSError, ValueError):
            return dict(detail, error="Could not read the saved survey.")
        if len(data) != row["bytes"] or sha256(data).hexdigest() != row["sha256"].lower():
            return dict(detail, error="Saved bytes differ from the original. Check the source.")
    try:
        detail.update(_survey(data, name, clean))
    except (ValueError, OverflowError, RecursionError, OSError):
        detail["error"] = "Cannot read this survey. Check the UTF-8 CSV or JSON format and limits."
    return detail


def bind(services):
    def index(call):
        # A saved selection belongs to the grid revision that supplied it.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "The library changed. Reopen it to refresh the index.")
        front = services.field.service("survey")
        if front is None:
            abort(503)
        withheld = Counter()

        def clean(value):
            masked = redact(value, Known())
            withheld.update(masked.removed)
            return masked.text

        sessions, files, choices = _catalogue(front, call.document.objects, clean)
        survey = _preview(front, call.request, choices, clean)
        issues = [f"{file['name']}. {file['error']}" for file in files if file.get("error")]
        try:
            logs = logs_api._picture()
        except OSError:
            logs = None
            issues.append("Application log list unavailable.")
        try:
            audio = _recordings()
        except (OSError, ValueError):
            audio = []
            issues.append("Recording list unavailable.")
        partial = bool(issues or withheld
                       or survey and (survey.get("error") or survey["rejectedCount"]
                                      or survey.get("acceptedOmitted"))
                       or logs and (logs["not_written"] or logs["full"] or logs["elsewhere"])
                       or any(r["alignment"] != "aligned" for r in audio)
                       or any(s["state"] != "stopped" or s.get("counts", {}).get("dropped")
                              for s in sessions)
                       or any(f.get("rows_bad") or f.get("state") == "incomplete" for f in files))
        return dict(kind="library", selection=call.request["selection"], survey=survey,
                    logs=logs, recordings=audio, sessions=sessions, files=files,
                    partial=partial, issues=issues, withheld=dict(withheld))

    index.classify = classify
    return {"library.index": index}
