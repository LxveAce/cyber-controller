"""Show what the boards hear over Bluetooth now and run Bluetooth surveys through Recon."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from time import time
from typing import Annotated, Literal

from flask import abort, current_app

from src.core.ble_numbers import lookup_company
from src.core.observe.store import Kind, ReportId
from src.core.recon.radio import MODES
from src.core.redaction import Known, redact

from ..kit.commands import (
    ERASES,
    READ,
    Key,
    Limit,
    Named,
    Paged,
    Panel,
    Refused,
    Reply,
    Subject,
    legacy_callable,
)
from ..kit.dispatch import fixed_view
from ..kit.listing import _natural
from ..kit.web_context import OBSERVED
from .wire_wifi_survey import start_survey, survey_message, survey_port

#: The rows the page's grid asks for at a time.
WINDOW = 128
#: The most devices the store holds, so one read of this many is the whole table.
MOST = 4096
TRACE_SECONDS = 60
TRACE_SAMPLES = 12
AGAIN = 3

panel = Panel("ble", "live", "Live Bluetooth", drawn="page")

SortColumn = Literal["recent", "addr", "name", "rssi", "vendor", "first", "last", "heardBy"]
RecordId = Annotated[Key, re.compile(r"[1-9][0-9]{0,18}:[1-9][0-9]{0,18}")]


@dataclass(frozen=True)
class Read:
    offset: Annotated[int, Limit(low=0, high=MOST)]
    sort: SortColumn
    down: bool


@dataclass(frozen=True)
class Remove:
    record: RecordId


@dataclass(frozen=True)
class Clear:
    pass


@dataclass(frozen=True)
class Changed:
    removed: int


@dataclass(frozen=True)
class Counts:
    held: int
    cap: int
    dropped: int
    removed: int


@dataclass(frozen=True)
class BoardReading:
    port: str
    firmware: str
    session: int
    last: float
    count: int
    rssi: int | None


@dataclass(frozen=True)
class Sample:
    at: float
    rssi: int


@dataclass(frozen=True)
class Device:
    addr: str
    name: str
    label: str
    vendor: str
    name_incomplete: bool
    label_incomplete: bool
    first_seen: Annotated[float, Named("first_seen")]
    last_seen: Annotated[float, Named("last_seen")]
    rssi: int | None
    seen_by: list[BoardReading]
    boards_gone: int
    samples: list[Sample]


@dataclass(frozen=True)
class Report:
    observation_id: Annotated[str, Named("observation_id")]
    addressable: bool
    label: str
    label_truncated: Annotated[bool, Named("label_truncated")]
    rssi: int
    device_source: Annotated[str, Named("device_source")]
    observed_at: Annotated[str, Named("observed_at")]
    format: str
    connection_epoch: Annotated[int, Named("connection_epoch")]
    scan_epoch: Annotated[int | None, Named("scan_epoch")]
    reported_index: Annotated[int | None, Named("reported_index")]


@dataclass(frozen=True)
class Running:
    run_id: str
    board: str
    port: str


@dataclass(frozen=True)
class Latest:
    run_id: str
    state: str
    port: str
    message: str


@dataclass(frozen=True)
class Live:
    now: float
    devices: Paged[Device]
    reports: Paged[Report]
    device_counts: Counts | None
    report_counts: Counts | None
    available: bool
    boards: list[str]
    running: list[Running] | None
    latest: list[Latest]
    start_reason: str


def _bluetooth(scan):
    return scan.engine == "radio" and scan.command == MODES["bluetooth"].command


def _surveys(service):
    if service is None:
        return [], None, []
    try:
        scans = service.list()
    except OSError:
        return [], None, []
    running, latest = [], {}
    for scan in scans:
        if not _bluetooth(scan):
            continue
        port = survey_port(scan)
        if scan.state == "running":
            board = survey_message(scan.scanner, port)
            running.append(Running(scan.id, board, port))
        elif port not in latest:
            notes = [scan.message, scan.problem, *scan.warnings]
            latest[port] = Latest(scan.id, scan.state, port,
                                  survey_message(" ".join(filter(None, notes)), port))
    return [board.port for board in service.boards()], running, list(latest.values())


def _start_reason():
    response = fixed_view(current_app, "api_ble_history_storage", "/api/ble-history/storage")
    if response.status_code == 200 and response.get_json()["status"].get("durable") is True:
        return ""
    return ("Enable disk storage for BLE history in Settings / Preferences and restart the app "
            "before starting a survey.")


@lru_cache(maxsize=2 * MOST)
def _clean(text):
    """Text from the air with what could be a secret taken out. A sort asks for every held name
    again with each window."""
    return redact(text, Known()).text


def _vendor(row):
    return "" if row.company is None else _clean(lookup_company(row.company))


def _shown_name(row):
    """What the page's Name cell says, so that a sort follows what a person reads."""
    return _clean(row.name) if row.name else _clean(row.label) + " (label)" if row.label else ""


def _age(now, at):
    return max(0, int(now - at))


#: What each column sorts by. None and an empty text are missing, and stand last either way.
_SORTS = {
    "addr": lambda row, now: row.address.lower(),
    "name": lambda row, now: _shown_name(row) and _natural(_shown_name(row)),
    "rssi": lambda row, now: row.rssi,
    "vendor": lambda row, now: _vendor(row) and _natural(_vendor(row)),
    "first": lambda row, now: _age(now, row.first),
    "last": lambda row, now: _age(now, row.last),
    "heardBy": lambda row, now: len(row.seen_by),
}


def _window(store, request, now):
    """The asked rows of the device table and the table's own counts, taken together."""
    if request.sort == "recent" and request.down:
        table = store.table(Kind.BLE, request.offset, WINDOW)
        return table.rows, table
    table = store.table(Kind.BLE, 0, MOST)
    if request.sort == "recent":
        rows = table.rows[::-1]
    else:
        keyed = [(_SORTS[request.sort](row, now), row)
                 for row in sorted(table.rows, key=lambda row: row.address)]
        given = [pair for pair in keyed if pair[0] is not None and pair[0] != ""]
        given.sort(key=lambda pair: pair[0], reverse=request.down)
        rows = [row for _, row in given]
        rows += [row for key, row in keyed if key is None or key == ""]
    return rows[request.offset:request.offset + WINDOW], table


def _device(store, row, now):
    samples = []
    if now - row.last <= TRACE_SECONDS:
        series = store.signal(Kind.BLE, row.address)
        samples = [Sample(at, rssi) for at, rssi in zip(series.at, series.rssi, strict=True)
                   if now - at <= TRACE_SECONDS][-TRACE_SAMPLES:]
    return Device(
        addr=row.address.lower(), name=_clean(row.name or ""), label=_clean(row.label or ""),
        vendor=_vendor(row), name_incomplete=row.name_incomplete,
        label_incomplete=row.label_incomplete, first_seen=row.first, last_seen=row.last,
        rssi=row.rssi, boards_gone=row.boards_gone, samples=samples,
        seen_by=[BoardReading(seen.port, seen.firmware, seen.session, seen.last, seen.count,
                              seen.rssi) for seen in row.seen_by])


def _report(row):
    return Report(
        observation_id=f"{row.id.session}:{row.id.seq}", addressable=False,
        label=_clean(row.label), label_truncated=row.label_truncated, rssi=row.rssi,
        device_source=row.port,
        observed_at=datetime.fromtimestamp(row.at, timezone.utc).isoformat(),
        format=row.form.value, connection_epoch=row.id.session, scan_epoch=row.run,
        reported_index=row.number)


def _counts(table):
    return Counts(table.held, table.cap, table.dropped, table.removed)


@panel.query("ble.liveReports", label="Refresh reports", menu=("Tools", "BLE"),
             context=("document",), output="reports",
             classify=lambda call, request: ({READ}, set()))
def read(call, request: Read) -> Reply[Live]:
    now = time()
    boards, running, latest = _surveys(current_app.extensions.get("cc_recon"))
    try:
        store = call.services.get(OBSERVED)
    except Refused:
        store = None
    devices, reports, counts = Paged([], 0), Paged([], 0), (None, None)
    if store is not None:
        rows, held = _window(store, request, now)
        after = request.offset + WINDOW
        more = read.offer(offset=after, sort=request.sort, down=request.down)
        devices = Paged([_device(store, row, now) for row in rows], held.held,
                        more if after < held.held else None)
        table = store.table(Kind.BLE_REPORT, 0, MOST)
        reports = Paged([_report(row) for row in table.rows], table.held)
        counts = _counts(held), _counts(table)
    return Reply(Live(
        now=now, devices=devices, reports=reports, device_counts=counts[0],
        report_counts=counts[1], available=store is not None, boards=boards, running=running,
        latest=latest, start_reason=_start_reason()), again=AGAIN)


def _gone():
    return Refused("conflict", "That scan report is gone. Choose another one.", field="record")


def _held_report(call, record):
    """The live report *record* names and its key in the store."""
    key = ReportId(*map(int, record.split(":")))
    row = call.services.get(OBSERVED).row(Kind.BLE_REPORT, key)
    if row is None:
        raise _gone()
    return key, row


def _removes(call, request):
    _held_report(call, request.record)
    return [Subject("ble-report", request.record)]


def _review_remove(call, request):
    _, row = _held_report(call, request.record)
    return (f"Remove scan report {request.record}, heard on {row.port}, "
            f"labelled {_clean(row.label)}.")


@panel.action("ble.removeReport", ERASES, label="Remove report", menu=("Edit", "BLE"),
              context=("document",), subjects=_removes, review=_review_remove)
def remove(call, request: Remove) -> Reply[Changed]:
    key, _ = _held_report(call, request.record)
    if not call.services.get(OBSERVED).forget(Kind.BLE_REPORT, key):
        raise _gone()
    call.audit("ble_report_removed", observation_id=str(request.record))
    return Reply(Changed(1))


def _clears(call, request):
    # An app with no live table is refused before a person is asked about it.
    call.services.get(OBSERVED)
    return [Subject("ble-reports", "live")]


@panel.action("ble.clearLiveReports", ERASES, label="Clear live reports", menu=("Edit", "BLE"),
              context=("document",), subjects=_clears,
              review=lambda call, request: (
                  "Clear all live scan reports present when you confirm, including new arrivals? "
                  "This resets the report counts. Saved history and surveys stay unchanged."))
def clear(call, request: Clear) -> Reply[Changed]:
    count = call.services.get(OBSERVED).forget(Kind.BLE_REPORT)
    call.audit("ble_reports_cleared", count=str(count))
    return Reply(Changed(count))


def bind(services):
    def start(call):
        reason = _start_reason()
        if reason:
            abort(409, description=reason)
        run_id = start_survey(services, call, "bluetooth")
        return dict(kind="bleStart", runId=run_id, port=call.request["port"])

    def stop(call):
        service = current_app.extensions.get("cc_recon")
        if service is None:
            abort(503, description="The survey service is unavailable.")
        run_id = call.request["runId"]
        if not service.exists(run_id):
            abort(409, description="Choose a running BLE survey.")
        try:
            scan, _ = service.get(run_id)
        except (OSError, ValueError):
            abort(409, description="The BLE survey could not be read.")
        if not _bluetooth(scan) or scan.state != "running" or not service.cancel(run_id):
            abort(409, description="That BLE survey is not running.")
        services.field.audit("recon_cancel", scan=run_id)
        return {"runId": run_id, "state": "stopping"}

    stop.classify = lambda call: ({"STOP"}, set())
    declared = {command.id: legacy_callable(command, services) for command in panel.commands}
    return {**declared, "ble.startSurvey": start, "ble.stopSurvey": stop}
