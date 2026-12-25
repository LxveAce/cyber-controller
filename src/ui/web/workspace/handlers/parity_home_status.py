"""Inventory's local view of workspace status."""

from time import time

from flask import abort, current_app

from ..kit.status import snapshot


def _faults(events, limit):
    if events is None:
        return None
    groups = {}
    for row in events[:limit]:
        stage, error = row["stage"], row["error"]
        group = groups.setdefault((stage, error), dict(stage=stage, error=error, times=[]))
        group["times"].append(row["at"])
    return list(groups.values())


def _recording(drive):
    if drive is None:
        return None
    if not drive.active:
        return dict(active=False)
    return dict(active=True, id=drive.id, state=drive.state, started=drive.started,
                stored=drive.stored, positionAge=drive.position_age)


def bind(services):
    def read(call):
        limit = call.request["limit"]
        if limit not in (5, 20):
            abort(400, "Choose the last 5 or 20 launcher records.")
        observed = time()
        status = snapshot(current_app.extensions["cc_workspace_status"], home=True)
        jobs = status.jobs.value
        return dict(kind="homeStatus", observedAt=observed, limit=limit,
                    faults=_faults(status.faults.value, limit), freeBytes=status.free_bytes.value,
                    jobsComplete=status.jobs.complete,
                    jobs=None if jobs is None else [
                        dict(kind=job.kind, label=job.label, mustFinish=job.must_finish)
                        for job in jobs],
                    drive=_recording(status.drive.value), receivers=status.receivers.value,
                    uploads=status.uploads.value)

    return {"inventory.homeStatus": read}
