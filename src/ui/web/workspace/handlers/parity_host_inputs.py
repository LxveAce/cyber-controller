"""Local Wi-Fi inventory and aggregate timing for completed drive sessions."""

import re
from hashlib import sha256
from statistics import median
from time import time

from flask import abort, current_app, request, session

from src.core.drive import report
from src.core.field.radio_units import band_of
from src.core.hostradio import wifi_inventory
from src.core.hostradio.service import radio_control
from src.ui.web import gate_api


def _current(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "The page changed. Reopen Receivers.")
    registry = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != registry["revision"]:
        abort(409, "Commands changed. Reopen Receivers.")


def _adapter(row, owners):
    return dict(interface=row["interface"], usb=row.get("external"),
                driver=row.get("driver") or None, busy=row["interface"] in owners,
                bands=row.get("bands") or [], enabledKnown=bool(row.get("phy")),
                reason=row.get("reason") or "")


def _reference(front, record):
    # Bind a choice to what was saved. Neither the storage path nor observation keys leave the app.
    stamp = report._stamp(front, record, None)
    if stamp is None:
        raise FileNotFoundError("The drive has no saved observations.")
    _, home, _, _, revision = stamp
    return sha256(f"{record}:{home.value}:{revision}".encode()).hexdigest()


def _choices(front):
    if front is None:
        return None
    laps = []
    try:
        for row in front.sessions():
            if row.state != "stopped":
                continue
            try:
                ref = _reference(front, row.id)
            except FileNotFoundError:
                continue
            laps.append(dict(record=row.id, ref=ref, started=row.started_at, ended=row.stopped_at))
    except (ValueError, OSError):
        return None
    return laps


def _classify(call):
    for group in call.request.values():
        if not re.fullmatch(r"[0-9a-f]{64}(?:,[0-9a-f]{64}){0,15}", group):
            abort(400, "Select 1 to 16 saved laps in each group.")
    return {"READ"}, set()


def _sample(values):
    return dict(samples=len(values), medianSeconds=median(values) if values else None)


class _SavedLap(report._Lap):
    def __init__(self):
        super().__init__()
        self.unknown_band = 0

    def add(self, obs):
        if obs.kind == "wifi" and not band_of(obs.frequency_mhz):
            self.unknown_band += 1
        else:
            super().add(obs)


def _timing(laps, band, shared):
    delays = []
    gaps = []
    previous = {}
    previous_end = None
    for lap in laps:
        start, end = lap["started"], lap["ended"]
        first = {key: at for key, at in lap["times"][band].items()
                 if key in shared and end is not None and start <= at <= end}
        delays.extend(at - start for at in first.values())
        if previous_end is not None and previous_end <= start:
            gaps.extend(at - previous[key] for key, at in first.items() if key in previous)
        previous, previous_end = first, end
    return dict(delay=_sample(delays), unknown=len(shared) * len(laps) - len(delays),
                interval=_sample(gaps), missing=len(shared) * (len(laps) - 1) - len(gaps))


def _compare(front, data):
    a, b = data["a"].split(","), data["b"].split(",")
    requested = set(a + b)
    if len(requested) != len(a + b):
        abort(400, "Use each saved lap only once.")
    choices = _choices(front)
    if choices is None:
        abort(503, "Saved drives are unavailable.")
    selected = {row["ref"]: row for row in choices if row["ref"] in requested}
    if len(selected) != len(a + b):
        abort(409, "Saved laps changed. Read saved inputs again.")
    total = 0
    for row in selected.values():
        lap = _SavedLap()
        result = report._read(front, row["record"], None, None, lap)
        if result["state"] != "ok" or lap.truncated:
            abort(409, "Choose intact, completed laps within the drive report limit after recording stops.")
        total += sum(len(times) for times in lap.times.values())
        if total > report._LIMIT:
            abort(400, "Too many observations. Select fewer laps.")
        row["times"] = lap.times
        row["unknownBand"] = lap.unknown_band
    try:
        changed = any(ref != _reference(front, row["record"]) for ref, row in selected.items())
    except (ValueError, OSError):
        changed = True
    if changed:
        abort(409, "Saved laps changed. Read saved inputs again.")

    left, right = (sorted((selected[key] for key in group), key=lambda row: row["started"])
                   for group in (a, b))
    bands = []
    for band in report._BANDS:
        x, y = (set().union(*(lap["times"][band] for lap in group)) for group in (left, right))
        shared = x & y
        bands.append(dict(band=band, shared=len(shared), union=len(x | y),
                          a=dict(distinct=len(x), **_timing(left, band, shared)),
                          b=dict(distinct=len(y), **_timing(right, band, shared))))
    return dict(kind="lapGroups", a=len(a), b=len(b), bands=bands,
                unknownBandA=sum(row["unknownBand"] for row in left),
                unknownBandB=sum(row["unknownBand"] for row in right))


def bind(services):
    last_inventory = None
    checked_at = None
    missing = ""

    def inventory(call, refresh=False):
        nonlocal last_inventory, checked_at, missing
        wifi = services.field.service("hostradio")
        if wifi is None:
            if refresh:
                abort(503, "Host Wi-Fi is unavailable.")
            return None
        with radio_control:
            if refresh:
                if wifi.status()["running"]:
                    abort(409, "Wi-Fi is in use. Wait until recording stops.")
                wifi.adapters(refresh=True)
            rows = wifi.adapters()
            if refresh:
                checked_at = time()
                last_inventory = rows
                missing = "" if rows else wifi_inventory.missing_reason()
            elif rows != last_inventory:
                last_inventory, checked_at, missing = None, None, ""
            status = wifi.status()
            usb = sum(row.get("external") is True for row in rows)
            hint = ""
            if status["adapters_checked"] and not usb:
                hint = missing or "No USB adapter identified. Check USB power, the driver and firmware."
            return dict(checked=status["adapters_checked"], checkedAt=checked_at, readAt=time(),
                        total=len(rows), usb=usb, hint=hint, running=status["running"],
                        adapters=[_adapter(row, status["owners"]) for row in rows
                                  if not call.request["usbOnly"] or row.get("external") is True])

    def saved(call):
        _current(call)
        return dict(kind="hostInputs", inventory=inventory(call),
                    laps=_choices(services.field.service("survey")))

    def refresh(call):
        _current(call)
        gate_api.asked_here(services.field.local_only, services.field.behind_proxy, "Wi-Fi adapters are checked")
        if "file" in session["workspace"][call.document_id][2]:
            abort(403, "Open Receivers without a saved file to refresh hardware.")
        with services.field.starting() as ready:
            if not ready:
                abort(503, "The app is closing.")
            return dict(kind="hostInventory", inventory=inventory(call, refresh=True))

    def compare(call):
        _current(call)
        return _compare(services.field.service("survey"), call.request)

    compare.classify = _classify
    return {"receivers.inputs.saved": saved, "receivers.inputs.refresh": refresh,
            "receivers.inputs.compare": compare}
