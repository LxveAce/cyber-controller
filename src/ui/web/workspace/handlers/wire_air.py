"""Measure one saved aircraft JSON Lines session without opening a receiver."""

import json
from base64 import b64decode
from dataclasses import asdict

from flask import abort, current_app, request, session

from src.core.field.aircraft import Aircraft
from src.core.field.codec import epoch
from src.core.toolkit import air_continuity

GAP_S = 120
STALE_S = 60


def _classify(call):
    # Live reads can survive a revision change. A selected file belongs to one document.
    event = request.get_json()
    selected = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if selected != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Select the aircraft file again.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if snapshot["revision"] != event["registryRevision"]:
        abort(409, description="The command list changed. Reopen Aircraft.")
    return {"READ"}, set()


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Duplicate field")
    return row


def _read(call):
    try:
        data = b64decode(call.request["content"], validate=True)
        lines = data.decode("utf-8-sig").split("\n")
    except ValueError:
        abort(400, description="Choose a UTF-8 aircraft JSON Lines file.")
    if lines == [""] or len(data) > 48000:
        abort(400, description="Choose a nonempty aircraft file of at most 48,000 bytes.")

    observations = []
    records = []
    for line_number, line in enumerate(lines, 1):
        if not line and line_number == len(lines):
            break
        try:
            row = json.loads(line, object_pairs_hook=_unique)
            plane = Aircraft.from_json(row)
            if plane.first_seen > plane.last_seen or (plane.position_valid and
                    None in (plane.lat, plane.lon, plane.pos_time)):
                raise ValueError("Incomplete aircraft record")
            receiver = epoch(row["receiver_s"]) if "receiver_s" in row else None
        except (ValueError, TypeError, RecursionError, OverflowError):
            abort(400, description=f"Invalid aircraft record on line {line_number}.")
        if records and (receiver is None) != (records[0]["receiver_s"] is None):
            abort(400, description="Use one time basis. Save receiver_s on every row or omit it.")

        # Drive snapshots only retain last_seen. Measure report spacing in that case.
        stamp = plane.last_seen if receiver is None else receiver
        observation = air_continuity.from_aircraft(
            plane, source=plane.source, session="file", receiver_s=stamp)
        observations.append(observation)
        position = plane.pos_time if plane.position_valid else None
        records.append({
            "line": line_number, "source": plane.source, "receiver_s": receiver,
            "last_seen": plane.last_seen, "pos_time": position,
            "position_quality": observation.position_quality,
            "stale": None if position is None or position > stamp else stamp - position > STALE_S,
        })

    windows = air_continuity.measure_continuity(
        observations, max_gap_s=GAP_S, max_report_lag_s=STALE_S)
    return {"continuity": {
        "time_basis": "last_seen" if records[0]["receiver_s"] is None else "receiver_s",
        "max_gap_s": GAP_S, "max_report_lag_s": STALE_S, "stale_after_s": STALE_S,
        "windows": [asdict(window) for window in windows], "records": records,
        "withheld": ["identifiers", "coordinates"], "lost_before_save": None,
    }}


def bind(services):
    _read.classify = _classify
    return {"aircraft.continuity": _read}
