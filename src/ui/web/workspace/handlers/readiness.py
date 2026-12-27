"""Inventory evidence from registered links and passive caches."""

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from time import time
from typing import Annotated, Literal, get_args

from src.core.device_readiness import (
    _UNIDENTIFIED_FIRMWARE,
    DeviceStatusFacts,
    ReadinessState,
    explain_readiness,
)
from src.core.serial_handler import SerialConnection
from src.protocols import NON_SERIAL_CLI_FIRMWARE, resolve_protocol_name

from ..kit.commands import Key, Offer, Paged, Panel, Reply, Shown, Sift
from ..kit.listing import listed
from ..kit.providers import board_id
from ..kit.web_context import Service
from .parity_hardware_changes import _check, _stable
from .wire_ports import _scope
from .wire_spectrum_live import _receiver

log = logging.getLogger(__name__)
HOST_EVIDENCE_S = 600
MENU = ("View", "Devices", "Inventory", "Equipment health")
CONTEXT = ("grid", "document")
SCOPED = "One board selected. Open Inventory without a selection for all equipment."
NO_DRIVER = "No driver evidence"
NA = "Not applicable"
PANEL = Panel("inventory", "readiness", "Equipment health", dock="side",
              note="Cached records only. No device is contacted.")

ReportTime = Annotated[str, Shown(view="evidence-age")]
Observed = Annotated[str | None, Shown(label="Observed UTC", empty="Time unknown")]
Age = Annotated[int | None, Shown(label="Age at report", unit="s", empty="Unknown")]
State = Literal["Attention", "Unknown", "Incomplete", "Old", "Reported"]


@dataclass(frozen=True)
class ReportAsk:
    sift: Sift | None


@dataclass(frozen=True)
class Source:
    id: str
    source: str
    state: Literal["Unavailable", "Not checked", "Old", "Partial", "Empty at last check", "Reported"]
    observed: Observed
    age: Age
    note: str


@dataclass(frozen=True)
class Finding:
    id: str
    equipment: str
    state: State
    check: str
    look_in: Annotated[str | None, Shown(label="Look in", empty="Nothing to inspect")]
    link: str
    app_driver: Annotated[str, Shown(label="App driver")]
    host_driver: Annotated[str, Shown(label="Host driver")]
    observed: Observed
    age: Age


@dataclass(frozen=True)
class Report:
    as_of: ReportTime
    summary: str
    sources: list[Source]
    checks: Annotated[Paged[Finding], Shown(empty="No equipment to show.")]


def _utc(stamp):
    return datetime.fromtimestamp(int(stamp), timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class _Time:
    observed: str | None = None
    age: int | None = None
    old: bool = False
    remaining: float = 60


def _timing(now, stamp, limit=HOST_EVIDENCE_S, *, elapsed=None):
    if type(stamp) not in (float, int) or not 0 < stamp <= now:
        return _Time()
    age = now - stamp if elapsed is None else elapsed
    if type(age) not in (float, int) or not 0 <= age < math.inf:
        return _Time()
    return _Time(_utc(stamp), int(age), age >= limit, limit - age if age < limit else 60)


@dataclass(frozen=True)
class _Sample:
    id: str
    equipment: str
    host_driver: str
    check: str
    state: State
    link: str = NA
    app_driver: str = NA
    checked_at: float | None = None
    checked: bool = False


@dataclass(frozen=True)
class _Snapshot:
    stamp: float | None
    rows: list[_Sample]
    dropped: int = 0


def _authorized(call, target):
    allowed = set(call.document.objects)
    return [row for row in call.services.boards()
            if row["id"] in allowed and (target is None or row["id"] == target)]


def _board(manager, row, device):
    port = row["port"]
    link = row["link"]
    try:
        if manager.port_arbiter.is_reserved(port):
            link += ", reserved"
    except Exception as error:
        log.warning("Board reservation unavailable (%s)", type(error).__name__)
        link += ", reservation unknown"
    connection = manager.get_connection(port)
    host = NO_DRIVER
    if connection is not None and not isinstance(connection, SerialConnection):
        host = NA
    elif connection is not None and connection.is_connected:
        host = "Port open, driver unnamed"

    facts = DeviceStatusFacts(connected=device.connected, health=device.health,
                              firmware=device.firmware, driver_type=device.driver_type)
    answer = explain_readiness(facts)
    if answer.state == ReadinessState.UNKNOWN:
        state = "Unknown"
    elif facts.driver_type == "unsupported" or (facts.connected and facts.health == "no-reply"):
        state = "Attention"
    elif not facts.connected or facts.health == "unknown":
        state = "Incomplete"
    else:
        state = "Reported"
    summary = answer.summary
    if facts.health == "alive":
        summary = "Cached reply, time unknown. " + summary
    firmware = (facts.firmware or "").strip().lower()
    name = firmware if firmware in NON_SERIAL_CLI_FIRMWARE else resolve_protocol_name(firmware)
    driver = facts.driver_type
    if driver not in ("text-cli", "stream", "controlmap", "unsupported"):
        driver = "Unknown"
    if (firmware in _UNIDENTIFIED_FIRMWARE or not name) and driver == "text-cli":
        driver += ", assumed"
    return _Sample("board-" + row["id"], f"{port} · {name or 'Firmware unknown'}",
                   host, summary, state, link, driver)


def _boards(call, target):
    manager = call.services.field.device_manager
    rows = []
    picked = _authorized(call, target)
    for row in picked:
        port = row["port"]
        device = manager.get_device(port)
        if device is None:
            continue
        sample = _board(manager, row, device)
        if board_id(port, manager.generation(port)) == row["id"]:
            rows.append(sample)
    return _Snapshot(None, rows, len(picked) - len(rows))


_DRIVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()+,#@/-]{0,63}")
_ADDRESS = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}")


def _adapters(call):
    service = call.services.field.loaded_service("hostradio")
    if service is None:
        return _Snapshot(None, [])
    stamp, adapters = service.cached_adapters()
    rows = []
    for index, adapter in enumerate(sorted(adapters, key=lambda a: a["interface"]), 1):
        key = sha256(adapter["interface"].encode()).hexdigest()
        driver = adapter.get("driver")
        if (not isinstance(driver, str) or not _DRIVER.fullmatch(driver)
                or "/" in driver or _ADDRESS.search(driver)):
            driver = NO_DRIVER
        review = bool(adapter.get("reason"))
        state = "Attention" if review else "Incomplete" if driver == NO_DRIVER else "Reported"
        rows.append(_Sample("adapter-" + key, f"Wi-Fi adapter {index}", driver,
                            "Adapter needs review" if review else "Listed at last check", state))
    return _Snapshot(stamp, rows)


_PASSED = "Test passed, driver unnamed"
_OUTCOMES = {
    "samples": ("Samples received.", _PASSED, "Reported"),
    "responded": ("Responded. Sampling was not tested.", _PASSED, "Reported"),
    "driver": ("The driver did not recognize the receiver.", "Mismatch reported", "Attention"),
    "open": ("The receiver did not open.", NO_DRIVER, "Attention"),
    "transfer": ("USB transfer failed.", NO_DRIVER, "Attention"),
    "silent": ("No samples reported.", NO_DRIVER, "Attention"),
    "tuner": ("Unsupported tuner.", NO_DRIVER, "Attention"),
    "missing": ("The check did not find it.", NO_DRIVER, "Attention"),
    "failed": ("The check failed.", NO_DRIVER, "Attention"),
    "cancelled": ("Check cancelled.", NO_DRIVER, "Incomplete"),
    "pending": ("The check may still be running.", NO_DRIVER, "Incomplete"),
    "unavailable": ("The check tool is unavailable.", NO_DRIVER, "Incomplete"),
}


def _receivers(call):
    stamp, inventory = call.services.get(Service("cc_receiver_checks", "receiver report"))()
    groups = {}
    for raw, serial, report in inventory:
        groups.setdefault(_receiver(raw), []).append((raw, serial, report))
    rows = []
    for label, group in groups.items():
        key = "receiver-" + sha256(label.encode()).hexdigest()
        raw, serial, report = group[0]
        kind = raw.partition(":")[0]
        if len(group) > 1:
            rows.append(_Sample(key, "Ambiguous receiver", NO_DRIVER, "Identity unverified.", "Incomplete"))
        elif kind not in ("rtlsdr", "hackrf") or not _stable({"id": raw, "serial": serial}):
            rows.append(_Sample(key, label, NO_DRIVER, "Identity unverified.", "Incomplete"))
        elif not report:
            rows.append(_Sample(key, label, NO_DRIVER, "No device check in this cache.", "Incomplete"))
        else:
            outcome = _check({"at": None, **report}, kind)
            words, driver, state = _OUTCOMES[outcome["state"]]
            loss = outcome["loss"]
            if type(loss) is int and loss > 0:
                words += f" Lost at least {loss} bytes."
            rows.append(_Sample(key, label, driver, words, state,
                                checked_at=outcome["at"], checked=True))
    return _Snapshot(stamp, rows)


def _source(key, title, snapshot, timing):
    note = {
        "boards": "Link and driver at report time. Handshake time unknown.",
        "adapters": "Last adapter list.",
        "receivers": "Last Receivers list and device checks. Session checks are not included.",
    }[key]
    if snapshot is None:
        state = "Unavailable"
    elif snapshot.dropped:
        state = "Partial"
        note += f" Dropped {snapshot.dropped} changed or missing."
    elif snapshot.stamp is None and not snapshot.rows and key != "boards":
        state = "Not checked"
    elif timing.age is None:
        state = "Unavailable"
        note += " List time unknown."
    elif timing.old:
        state = "Old"
    elif not snapshot.rows:
        state = "Empty at last check"
        if key == "adapters":
            note = "No adapters at last check"
    else:
        state = "Reported"
    return Source(key, title, state, timing.observed, timing.age, note)


@PANEL.query("inventory.readiness", label="Check equipment", menu=MENU, context=CONTEXT, load="press")
def report(call, request: ReportAsk) -> Reply[Report]:
    target = _scope(call)
    readers = [("boards", "Boards", lambda: _boards(call, target))]
    if target is None:
        readers.extend([("adapters", "Wi-Fi adapters", lambda: _adapters(call)),
                        ("receivers", "Radio receivers", lambda: _receivers(call))])
    snapshots = []
    for key, title, read in readers:
        try:
            snapshot = read()
        except Exception as error:
            log.warning("%s unavailable (%s)", title, type(error).__name__)
            snapshot = None
        snapshots.append((key, title, snapshot))

    now = time()
    sources, findings = [], []
    deadlines = {}
    remaining = 60
    for key, title, snapshot in snapshots:
        boards = key == "boards"
        if snapshot is None:
            sources.append(_source(key, title, None, _Time()))
            continue
        timing = _timing(now, now if boards else snapshot.stamp)
        sources.append(_source(key, title, snapshot, timing))
        remaining = min(remaining, timing.remaining)
        for row in sorted(snapshot.rows, key=lambda item: item.id):
            sample = timing if key == "adapters" else _timing(now, row.checked_at)
            state = row.state
            if timing.age is None or (row.checked and sample.age is None):
                state = "Unknown"
            elif timing.old or sample.old:
                state = "Old"
            deadlines[row.id] = sample.remaining
            where = "Serial ports" if boards else "Receivers"
            findings.append(Finding(
                id=row.id, equipment=row.equipment, state=state, check=row.check,
                look_in=None if state == "Reported" else where, link=row.link,
                app_driver=row.app_driver, host_driver=row.host_driver,
                observed=sample.observed, age=sample.age))
    counts = Counter(row.state for row in findings)
    summary = " · ".join(f"{name} {counts[name]}" for name in get_args(State) if counts[name])
    summary = summary or "No equipment to show. Check the sources."
    if target is not None:
        summary = f"{SCOPED} {summary}"
    checks = listed(findings, request.sift)
    for row in checks.rows:
        remaining = min(remaining, deadlines[row.id])
    return Reply(Report(_utc(now), summary, sources, checks), expires=remaining)


HatKey = Annotated[Key, re.compile(r"[0-9a-f]{64}"), Shown(hidden=True)]
NO_REPORT = "No HAT report yet. This view reads reports already received."
_FIELDS = {"battery": "Battery", "usb_mode": "USB mode", "power": "USB supply", "clock": "Clock"}


@dataclass(frozen=True)
class HatAsk:
    hat: HatKey | None


@dataclass(frozen=True)
class BoardRow:
    id: str
    board: str
    current: Annotated[int, Shown(label="Current, of 4")]
    oldest: Annotated[int | None, Shown(unit="s", empty="Unknown")]
    inspect: Offer


@dataclass(frozen=True)
class Metric:
    id: str
    field: str
    value: Annotated[str | None, Shown(empty="Unknown")]
    observed: Observed
    age: Age
    state: Literal["Not reported", "Time unknown", "Old", "Unavailable", "Reported"]


@dataclass(frozen=True)
class Hats:
    as_of: ReportTime
    says: Annotated[str, Shown(label="")]
    boards: Annotated[Paged[BoardRow], Shown(empty="No boards listed.")]
    selected: Annotated[str | None, Shown(empty="No board selected")]
    clear: Offer | None
    fields: Annotated[list[Metric], Shown(empty="")]


def _value(key, value):
    if key == "battery":
        return f"{value}%"
    if key == "power":
        return "Present" if value else "Absent"
    if key == "clock":
        return "Reported " + value
    return value


def _metrics(readings, now, limit):
    fields = []
    remaining = 60
    for key, label in _FIELDS.items():
        reading = readings.get(key)
        when = _Time()
        if reading is None:
            state = "Not reported"
        else:
            when = _timing(now, reading["observed_at"], limit, elapsed=reading["age_s"])
            remaining = min(remaining, when.remaining)
            if when.age is None:
                state = "Time unknown"
            elif when.old:
                state = "Old"
            elif reading["value"] is None:
                state = "Unavailable"
            else:
                state = "Reported"
        value = _value(key, reading["value"]) if state == "Reported" else None
        fields.append(Metric(key, label, value, when.observed, when.age, state))
    return fields, remaining


def _linked(manager, port, identity):
    device = manager.get_device(port)
    connection = manager.get_connection(port)
    return (device is not None and device.connected
            and (connection is None or connection.is_connected)
            and board_id(port, manager.generation(port)) == identity)


@PANEL.query("inventory.hats", label="Read HAT reports", menu=MENU, context=CONTEXT, load="press")
def hats(call, request: HatAsk) -> Reply[Hats]:
    target = _scope(call)
    monitor = call.services.get(Service("cc_accessory_health", "accessory report"))
    manager = call.services.field.device_manager
    samples = []
    for row in sorted(_authorized(call, target), key=lambda item: item["port"]):
        port, identity = row["port"], row["id"]
        if _linked(manager, port, identity):
            readings = monitor.readings(port)
            if readings:
                samples.append((port, identity, readings))

    now = time()
    rows, details = [], {}
    for port, identity, readings in samples:
        metrics, remaining = _metrics(readings, now, monitor.expires_s)
        if not _linked(manager, port, identity):
            continue
        count = sum(field.state == "Reported" for field in metrics)
        oldest = max((field.age for field in metrics if field.age is not None), default=None)
        inspect = hats.select(hat=identity, label="Inspect", current=request.hat == identity)
        rows.append(BoardRow(identity, f"HAT reports on {port} · model unverified", count, oldest, inspect))
        details[identity] = metrics, remaining

    boards = listed(rows, None)
    clear = hats.select(hat=None, label="All boards") if request.hat is not None else None
    selected, fields = None, []
    expires = 6 if clear else 60
    for board in boards.rows:
        metrics, remaining = details[board.id]
        expires = min(expires, remaining)
        if board.id == request.hat:
            selected, fields = board.board, metrics
    if selected:
        says = "Mixed report times." if len({f.observed for f in fields if f.observed}) > 1 else ""
    elif clear:
        says = "That board is no longer listed. Choose another."
    else:
        says = "Choose Inspect to follow one board every 5 seconds." if rows else NO_REPORT
    if target is not None:
        says = f"{SCOPED} {says}".strip()
    value = Hats(_utc(now), says, boards, selected, clear, fields)
    return Reply(value, again=5 if selected else None, expires=expires)
