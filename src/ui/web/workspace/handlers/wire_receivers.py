"""Compare a recorded sample stream with the desktop's last radio reports."""

from dataclasses import asdict
from itertools import pairwise
from time import monotonic
from typing import NamedTuple

from flask import abort

from src.core.hostradio.service import _identity
from src.core.toolkit.load_trace import Level, LossCount, align_load

from ..kit.registry import MAX_INTEGER
from .wire_input_state import _state


class Reading(NamedTuple):
    at: int
    receiver: int | None
    forwarding: int | None
    cpu_percent: float | None
    queue_depth: int | None
    storage_percent: float | None


def _reading(line):
    fields = line.split(",")
    if len(fields) != 6:
        raise ValueError
    values = []
    for field, kind in zip(fields, (int, int, int, float, int, float), strict=True):
        value = kind(field) if field.strip() else None
        if value is not None and not 0 <= value <= (100 if kind is float else MAX_INTEGER):
            raise ValueError
        values.append(value)
    if values[0] is None:
        raise ValueError
    return Reading(*values)


def _windows(text, width):
    rows = [_reading(line) for line in text.splitlines() if line.strip()]
    if len(rows) < 2 or width <= 0:
        raise ValueError
    count, partial = divmod(rows[-1].at - rows[0].at, width)
    if partial or not 1 <= count <= 128 or any(value is not None for value in rows[-1][3:]):
        raise ValueError

    records = []
    for row in rows:
        if row.receiver is not None:
            records.append(LossCount("receiver", row.at, row.receiver))
        if row.forwarding is not None:
            records.append(LossCount("forwarding", row.at, row.forwarding))
    for left, right in pairwise(rows):
        if right.at <= left.at:
            raise ValueError
        if right.at - left.at > width:
            continue
        for metric in ("cpu_percent", "queue_depth", "storage_percent"):
            value = getattr(left, metric)
            if value is not None:
                records.append(Level("receiver", metric, left.at, right.at, value))

    windows = align_load(records, start_ms=rows[0].at, window_ms=width,
                         window_count=count, max_counter_gap_ms=width)
    by_stream = {(window.source, window.start_ms): window for window in windows}
    result = []
    for start in range(rows[0].at, rows[-1].at, width):
        receiver = by_stream.get(("receiver", start))
        forwarding = by_stream.get(("forwarding", start))
        result.append(dict(start_ms=start, end_ms=start + width,
                           receiver=asdict(receiver) if receiver else None,
                           forwarding_loss=forwarding.reader_loss if forwarding else None,
                           forwarding_reset=forwarding.counter_reset if forwarding else None))
    return result


def _adapter(host, radio, name):
    wifi = radio["wifi"]
    scan = radio["deepscan"]
    adapter = next((a for a in radio["adapters"] if a["interface"] == name), None)
    listener = next((r for group in ("listeners", "released", "completed")
                     for r in scan.get(group, ()) if r["interface"] == name), None)
    record = next((r for r in wifi.get("deep_records", ()) if r["interface"] == name), None)
    state = dict(interface=name if adapter or listener or record else None,
                 available=adapter is not None, owner=wifi.get("owners", {}).get(name),
                 reason=adapter.get("reason") if adapter else None, power=None,
                 power_state=None, prior_mode=listener and listener.get("prior_mode"),
                 check=listener and listener.get("check"), restoration=record,
                 uncertain=radio["health"]["restoration_uncertain"] or bool(record and record["uncertain"]))

    if not adapter or not host:
        return state
    with host._lock:
        current = next((a for a in host._adapters or () if a["interface"] == name), None)
        worker = host._workers.get(name)
        past = host._deep_records.get(name)
        identity = _identity(adapter)
        if (not current or _identity(current) != identity
                or (worker and _identity(worker.adapter) != identity)
                or (past and past["identity"] != identity)):
            state.update(reason="Adapter identity changed.", uncertain=True)
            return state
        if worker:
            state["power_state"] = worker.power_state
        loads = [load for load in host._loads.values() if name in load.optional
                 and (not worker or not worker.hub or worker.hub == load.hub)]
        if len(loads) == 1:
            state["power"] = loads[0].status(monotonic())
    return state


def _classify(call):
    data = call.request
    if (len(data["readings"]) > 32768 or not data["readings"].isascii()
            or len(data["interface"]) > 128 or not data["interface"].isprintable()):
        abort(400, description="Check the interface name and use up to 32 KiB of numeric readings.")
    return {"READ"}, set()


def bind(services):
    def compare(call):
        data = call.request
        try:
            windows = _windows(data["readings"], data["windowMs"])
        except ValueError:
            abort(400, description="Use six columns in time order and end on a window boundary. "
                  "Leave the last three fields of the final row blank. Compare up to 128 windows.")
        radio = _state("hostradio_state", "/api/hostradio/state")
        sdr = _state("sdr_state", "/api/sdr/state")
        wifi = radio["wifi"]
        report = _adapter(services.field.service("hostradio"), radio, data["interface"])
        return {"receiverLoad": dict(selection=data["selection"], windows=windows,
                                     wifi=wifi["available"], reason=wifi.get("reason"),
                                     service=wifi.get("service"), sdr=sdr["available"],
                                     active=sdr["active"] if sdr["available"] else None,
                                     adapter=report)}

    compare.classify = _classify
    return {"receivers.load": compare}
