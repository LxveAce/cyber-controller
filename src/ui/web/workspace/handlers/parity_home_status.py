"""Local Inventory summary. Only the records behind each count leave the handler."""

import os
from datetime import datetime
from hashlib import sha256
from time import time

from flask import abort, current_app

from src.core import diagnostics, log_files
from src.core.drive.service import _storage

from .wire_input_state import _receivers, _state


def _launcher_tail():
    path = os.path.join(log_files.folder(), log_files.NAME)
    if diagnostics._by_name(path) or diagnostics._not_plain(os.lstat(path)):
        return None
    writer = log_files.writing()
    if writer:
        writer.acquire()
    try:
        with open(path, "rb", buffering=0, opener=diagnostics._opened) as stream:
            if diagnostics._not_plain(os.fstat(stream.fileno())):
                return None
            end = stream.seek(0, os.SEEK_END)
            start = max(0, end - log_files._FAULT_BYTES)
            stream.seek(start)
            tail = stream.read(end - start)
    finally:
        if writer:
            writer.release()
    whole = tail.partition(b"\n")[2] if start else tail
    return whole.rpartition(b"\n")[0].decode("utf-8").split("\n")


def _fault(line):
    match = log_files._FAULT_LINE.fullmatch(line)
    if not match:
        return None
    stamp, level, logger, message = match.groups()
    stages = log_files._FAULT_MESSAGES.get((logger, level.rstrip()), {})
    for stage, prefixes in stages.items():
        for prefix in prefixes:
            if message.startswith(prefix):
                at = datetime.fromisoformat(stamp).timestamp()
                if at > 0:
                    return at, stage, prefix.rstrip(" (;:")
    return None


def _faults(limit):
    # launcher_faults() drops the error type. Keep only its trusted prefix to count repeats.
    try:
        lines = _launcher_tail()
        if lines is None:
            return None
        faults = [record for line in lines if (record := _fault(line))]
    except (OSError, ValueError, OverflowError):
        return None
    faults.sort(key=lambda record: record[0], reverse=True)
    groups = {}
    for at, stage, error in faults[:limit]:
        group = groups.setdefault((stage, error), dict(stage=stage, error=error, times=[]))
        group["times"].append(at)
    return list(groups.values())


def _recording(drive):
    if drive is None:
        return None
    if not drive.running():
        return dict(active=False)
    state = drive.state()
    if not state["active"]:
        return dict(active=False)
    session = state["session"]
    return dict(active=True, id=session["id"], state=state["state"],
                started=session["started_at"], stored=state["counts"]["stored"],
                positionAge=state["position"].get("age_seconds"))


def _leases(owner):
    if owner is None:
        return None
    state = _state("sdr_state", "/api/sdr/state")
    rows = _receivers(state, owner, ())
    return [dict(kind=row["kind"], leases=row["leases"], stopping=row["cancel_requested"],
                 operations=[op["kind"] for op in row["operations"]])
            for row in rows if row["leases"] or row["operations"]]


def _uploads(queue):
    if queue is None:
        return None
    state = queue.state()
    waiting = []
    for row in state["waiting_files"]:
        services = {name if name in ("wigle", "wdgwars", "wardrift") else "other": status
                    for name, status in row["services"].items()}
        waiting.append(dict(ref=sha256(row["key"].encode()).hexdigest()[:12],
                            ready=row["ready"], services=services))
    return dict(mode=state["mode"], running=state["running"], waiting=waiting)


def bind(services):
    def read(call):
        limit = call.request["limit"]
        if limit not in (5, 20):
            abort(400, "Choose the last 5 or 20 launcher records.")
        observed = time()
        field = services.field
        store = field.service("drive_store")
        free = None
        if store is not None:
            try:
                free, _ = _storage(store.root / "sessions", None)
            except OSError:
                pass
        jobs = current_app.extensions["cc_runtime_work"].snapshot()
        return dict(kind="homeStatus", observedAt=observed, limit=limit, faults=_faults(limit),
                    freeBytes=free,
                    jobs=[dict(kind=job.kind, mustFinish=job.must_finish) for job in jobs],
                    drive=_recording(field.service("drive")),
                    receivers=_leases(field.service("receiver_owner")),
                    uploads=_uploads(field.service("uploads")))

    return {"inventory.homeStatus": read}
