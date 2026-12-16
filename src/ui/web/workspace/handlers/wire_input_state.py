"""Read cached radio state and receiver leases without probing hardware."""

from collections import defaultdict

from flask import abort, current_app

from ..kit.dispatch import fixed_view


def _state(endpoint, path):
    response = fixed_view(current_app, endpoint, path)
    if response.status_code >= 400:
        abort(response.status_code)
    if response.status_code != 200 or not response.is_json:
        abort(503)
    return response.get_json()


def _receivers(state, owner, jobs):
    operations = defaultdict(list)
    for op in state.pop("operations"):
        operations[op["receiver_id"]].append({"id": op["id"], "kind": op["kind"]})
    records = defaultdict(list)
    for job in jobs:
        records[job.receiver_id].append(dict(
            id=job.id, decoder=job.decoder, state=job.state, started_at=job.started_at,
            ended_at=job.ended_at, records=job.records, dropped=job.dropped,
        ))

    # owner_of cannot distinguish one reader from several sharing the same job.
    claims = {}
    accepting = None
    if owner is not None:
        with owner._lock:
            accepting = not owner._closed
            for key, readers in owner._claims.items():
                if key.startswith(("rtlsdr:", "hackrf:", "other:")):
                    claim = next(iter(readers))
                    claims[key] = (claim.job_id, len(readers), claim.cancel.is_set())

    # Both inventory keys and operation targets can contain hardware serials.
    cached = state.pop("owners")
    rows = []
    for key in sorted(cached.keys() | operations.keys() | records.keys() | claims.keys()):
        holder, count, cancelled = claims.get(key, (None, 0, False))
        rows.append(dict(
            kind=key.partition(":")[0], in_inventory=key in cached,
            owner=holder, leases=count if owner is not None else None,
            available=accepting and not (count or operations[key]),
            cancel_requested=cancelled if owner is not None else None,
            operations=operations[key], jobs=records[key],
        ))
    return rows


def bind(services):
    def refresh(call):
        host = _state("hostradio_state", "/api/hostradio/state")
        state = _state("sdr_state", "/api/sdr/state")
        decoder = services.field.service("sdr")
        owner = services.field.service("receiver_owner")
        state["receivers"] = _receivers(state, owner, decoder.jobs() if decoder else ())
        return {"hostradio": host, "sdr": state}

    return {"receivers.refresh": refresh}
