"""Check an Orbic RC400L on the local network, read its rayhunter reports and install rayhunter."""

import html
import json
import re
from base64 import b64encode
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import new, sha256
from threading import Lock
from typing import Annotated
from urllib.parse import quote, quote_plus

from flask import g

from src.core import rayhunter_monitor, tool_process
from src.core.backends import adb_backend
from src.core.redaction import Known

from ..kit.commands import (
    ADMIN,
    WRITES,
    Key,
    Limit,
    Named,
    Offer,
    Panel,
    Refused,
    Secret,
    Shown,
    Subject,
)
from ..kit.web_context import Service
from .flippercare import _recent

ADDRESS = "192.168.1.1"
SUBNET = "192.168.1.x"
MENU = ("Tools", "Devices", "Accessories", "Orbic / rayhunter")
RUN = Service("cc_rayhunter_install", "rayhunter installer")
UNKNOWN = "Unknown"
CHANGED = "The network or the installer changed. Check status and review again."
CAPTURE = ("An answer does not prove that rayhunter is capturing. "
           "Capture needs a deactivated SIM and live traffic.")
HEURISTIC = ("Warnings are heuristic and can be false positives. They do not prove an IMSI catcher "
             "or identify an operator.")
SHOWN = 200
PAGES = 64
LOSSES = {
    "malformed-event": "Unreadable events are not counted.",
    "malformed-line": "Unreadable lines are not counted.",
    "malformed-metadata": "The analyzer list is unreadable.",
    "malformed-row": "Unreadable rows are not counted.",
    "missing-metadata": "The report header is missing.",
    "missing-report-version": "The report version is missing.",
    "oversized-line": "Lines over 256 KiB were skipped.",
    "truncated-bytes": "The report is over 8 MiB. The rest was not read.",
    "truncated-events": "The report has over 20,000 events. The rest was not counted.",
    "unknown-severity": "Events of an unknown severity are not counted.",
    "unsupported-report-version": "This report version is not supported. Counts may be wrong.",
}
panel = Panel("accessories", "orbiccare", "Orbic / rayhunter", above="wire-accessories")

_sampled = OrderedDict()
_sampling = Lock()


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Pick:
    key: Annotated[Key, re.compile(r"[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Password:
    admin_password: Annotated[Secret, Named("admin_password"), Limit(high=128),
                              Shown(label="Orbic admin password")]


@dataclass(frozen=True)
class Status:
    checked: Annotated[str, Shown(label="Checked")]
    address: Annotated[str, Shown(label="Default address")]
    network: Annotated[str, Shown(label="Network")]
    reach: Annotated[str, Shown(label="Address")]
    service: Annotated[str, Shown(label="rayhunter")]
    version: str
    last: Annotated[str | None, Shown(label="Last sample", empty="None on this page")]
    installer: str
    note: Annotated[str, Shown(label="")]
    again: Offer


@dataclass(frozen=True)
class Dashboard:
    note: Annotated[str, Shown(label="")]
    address: Annotated[str, Shown(label="", view="orbic-dashboard")]


@dataclass(frozen=True)
class Recording:
    id: str
    name: str
    status: str
    started: str
    ended: str
    size: Annotated[int | None, Shown(unit="B", empty=UNKNOWN)]
    report: Offer
    export: Offer


@dataclass(frozen=True)
class Live:
    read: Annotated[str, Shown(label="Read")]
    transport: str
    last: Annotated[str | None, Shown(label="Last sample", empty="None on this page")]
    recording: str
    analysis: str
    battery: str
    storage: str
    version: str
    note: Annotated[str, Shown(label="")]
    recordings: Annotated[list[Recording], Shown(label="Recordings", empty="No recordings to show.")]


@dataclass(frozen=True)
class Report:
    listed: Annotated[bool, Shown(hidden=True)]
    recording: str
    read: Annotated[str, Shown(label="Read")]
    coverage: str
    high: Annotated[int | None, Shown(empty=UNKNOWN)]
    medium: Annotated[int | None, Shown(empty=UNKNOWN)]
    low: Annotated[int | None, Shown(empty=UNKNOWN)]
    informational: Annotated[int | None, Shown(empty=UNKNOWN)]
    skipped: Annotated[int | None, Shown(label="Skipped rows", empty=UNKNOWN)]
    rows: Annotated[int | None, Shown(label="Rows read", empty=UNKNOWN)]
    gaps: Annotated[list[str], Shown(label="Gaps", empty="")]
    note: Annotated[str, Shown(label="")]
    export: Offer | None


@dataclass(frozen=True)
class Document:
    name: str
    size: int
    digest: str
    html: str


@dataclass(frozen=True)
class Export:
    listed: Annotated[bool, Shown(hidden=True)]
    outcome: Annotated[str, Shown(label="")]
    file: Annotated[Document | None, Shown(label="", view="orbic-export", empty="No file.")]


@dataclass(frozen=True)
class Operation:
    outcome: Annotated[str, Shown(label="")]
    exit: int | None
    wrote: Annotated[bool | None, Shown(hidden=True)]
    next_check: Annotated[str, Shown(label="")]
    log: Annotated[list[str], Shown(label="Recent installer output", empty="")]
    again: Offer


def _digest(value):
    return sha256(repr(value).encode()).hexdigest()


def _now():
    return _stamp(datetime.now(UTC))


def _stamp(when):
    return when.strftime("%Y-%m-%d %H:%M:%S UTC")


def _moment(value):
    try:
        when = datetime.fromisoformat(value)
        return when.astimezone(UTC) if when.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _when(value):
    when = _moment(value)
    return _stamp(when) if when else UNKNOWN


def _text(value, limit=40):
    """Words from the device or an adapter, on one line and of a bounded length."""
    if not isinstance(value, str):
        return UNKNOWN
    clean = " ".join("".join(char if char.isprintable() else " " for char in value).split())
    return clean[:limit] or UNKNOWN


def _number(value, high=2**53 - 1):
    return value if type(value) is int and 0 <= value <= high else None


def _sample(call, answered):
    """The time of the page's last answered read, so that a failed one can date what came before."""
    page = (call.user, call.document_id)
    with _sampling:
        if answered:
            _sampled[page] = _now()
            _sampled.move_to_end(page)
            while len(_sampled) > PAGES:
                _sampled.popitem(last=False)
        return _sampled.get(page)


@dataclass(frozen=True)
class Network:
    words: str
    conflict: bool | None


def _network():
    found = adb_backend.orbic_networks(ADDRESS)
    if found is None:
        return Network(f"Unknown. Other networks on {SUBNET} could not be checked, so this address "
                       "may reach a different device.", None)
    usb = _text(found["orbic_iface"], 80) if found["orbic_iface"] else ""
    others = sorted({_text(name, 80) for name in found["other_ifaces"]})
    if len(others) > (0 if usb else 1):
        return Network(f"Conflict. {' and '.join(others)} also on {SUBNET}, so this address may reach a "
                       "different device. Disconnect every other network on it.", True)
    if usb:
        return Network(f"No conflict found. {usb} is on {SUBNET}.", False)
    if others:
        return Network(f"No conflict found. {others[0]} is on {SUBNET}. Make sure it is the "
                       "Orbic's own network.", False)
    return Network(f"No adapter is on {SUBNET}. Connect to the Orbic over USB or Wi-Fi.", False)


def _status(call):
    live = adb_backend.orbic_status(ADDRESS)
    running, reached = live["running"], live["reachable"]
    return Status(
        _now(), ADDRESS, _network().words,
        "Answers" if reached else "No answer",
        "Running" if running else "Not confirmed. Another service may use this address."
        if reached else UNKNOWN,
        _text(live["version"]), _sample(call, running),
        "Ready on this computer" if adb_backend.find_installer() else "Downloads on first install",
        CAPTURE, refresh.offer(label="Check again"))


@panel.query("accessories.orbic.status", label="Check status", menu=MENU, context=("document",))
def status(call, request: Empty) -> Status:
    return _status(call)


@panel.query("accessories.orbic.refresh", label="Check again", menu=MENU, context=("document",))
def refresh(call, request: Empty) -> Status:
    return _status(call)


@panel.query("accessories.orbic.dashboard", label="open dashboard", menu=MENU, roles=("operator",),
             context=("document",))
def dashboard(call, request: Empty) -> Dashboard:
    if not adb_backend.orbic_status(ADDRESS)["running"]:
        raise Refused("unavailable", f"rayhunter did not answer at {ADDRESS}. Check status.")
    return Dashboard("The dashboard opens in a browser on this device. If the link does not open, "
                     "copy the address.", f"http://{ADDRESS}:8080")


def _key(call, entry):
    return _digest((call.user, call.document_id, ADDRESS, entry["name"], entry.get("start_time")))


def _recording(call, entry, live):
    key = _key(call, entry)
    return Recording(
        key, entry["name"], "Recording now" if live else "Finished", _when(entry.get("start_time")),
        "Still recording" if live else _when(entry.get("last_message_time")),
        _number(entry.get("qmdl_size_bytes")), report.offer(label="Report", key=key),
        export.offer(label="Export HTML", key=key))


def _analysis(reply):
    if not isinstance(reply, dict) or "running" not in reply:
        return UNKNOWN
    running, queued = reply["running"], reply.get("queued")
    waiting = f", {len(queued)} waiting" if isinstance(queued, list) and queued else ""
    return (f"Analyzing {_text(running)}" if running else "Idle") + waiting


def _battery(value):
    level = _number(value.get("level"), 100) if isinstance(value, dict) else None
    if level is None:
        return UNKNOWN
    return f"{level}%" + (", plugged in" if value.get("is_plugged_in") is True else "")


def _storage(value):
    facts = value if isinstance(value, dict) else {}
    free, total = _text(facts.get("available_size")), _text(facts.get("total_size"))
    return UNKNOWN if UNKNOWN in (free, total) else f"{free} free of {total}"


@panel.query("accessories.orbic.snapshot", label="Live view", menu=MENU, context=("document",))
def snapshot(call, request: Empty) -> Live:
    replies = stats, manifest, analysis = rayhunter_monitor.read_live(ADDRESS)
    found = rayhunter_monitor.build_snapshot(stats, manifest, analysis)
    missing = [name for name, reply in
               zip(("device status", "recording list", "analysis state"), replies) if reply is None]
    entries = rayhunter_monitor.recordings(manifest)
    transport, note = "Answers", CAPTURE
    if len(missing) == len(replies):
        transport = "No answer"
        note = f"Nothing answered at {ADDRESS}. Check the connection, then choose Live view."
    elif missing:
        transport = "Partial answer. Missing " + ", ".join(missing) + "."
    if len(entries) > SHOWN:
        note = f"The newest {SHOWN} of {len(entries)} recordings are listed. " + note
    recording = {"stopped": "Not recording", "recording": _text(found["recording_name"], 128)}
    return Live(
        _now(), transport, _sample(call, len(missing) < len(replies)),
        recording.get(found["recording"], UNKNOWN), _analysis(analysis), _battery(found["battery"]),
        _storage(found["disk"]), _text(found["version"]), note,
        [_recording(call, *row) for row in entries[:SHOWN]])


@dataclass(frozen=True)
class Picked:
    entry: dict
    live: bool
    gap: str
    manifest: dict


def _picked(call, request):
    """The recording this page was offered, found again on the device, or why it is not there."""
    manifest = rayhunter_monitor.fetch_json(ADDRESS, "/api/qmdl-manifest")
    if manifest is None:
        last = _sample(call, False)
        return f"Nothing answered at {ADDRESS}." + (f" The last sample was {last}." if last else "")
    _sample(call, True)
    rows = rayhunter_monitor.recordings(manifest)
    for index, (entry, live) in enumerate(rows):
        if _key(call, entry) == request.key:
            older = rows[index + 1][0] if index + 1 < len(rows) else {}
            return Picked(entry, live, _gap(older, entry), manifest)
    return "The device no longer lists this recording."


def _gap(older, entry):
    ended, started = _moment(older.get("last_message_time")), _moment(entry.get("start_time"))
    if ended and started and ended < started:
        return f"The list has no recording from {_stamp(ended)} to {_stamp(started)}."
    return ""


def _unsettled(name):
    """Why this report may be half written. A new analysis empties the file before it fills it, and
    the device serves what is there, so a short report would otherwise look complete."""
    state = rayhunter_monitor.fetch_json(ADDRESS, "/api/analysis")
    if not isinstance(state, dict) or not {"running", "queued"} <= state.keys():
        return "Unknown. The analysis state did not answer, so the report may be partial."
    queued = state["queued"] if isinstance(state["queued"], list) else []
    if name == state["running"] or name in queued:
        return "Not final. A new analysis of this recording is waiting or running."
    return ""


NO_REPORT = "No report arrived. Its analysis may be missing. Choose Live view before trying again."


@panel.query("accessories.orbic.report", label="Report", menu=MENU, context=("document",))
def report(call, request: Pick) -> Report:
    picked = _picked(call, request)
    parsed = None
    if isinstance(picked, Picked):
        name = picked.entry["name"]
        unsettled = _unsettled(name)
        parsed = rayhunter_monitor.fetch_report(ADDRESS, name, manifest=picked.manifest)
    if parsed is None:
        listed = isinstance(picked, Picked)
        reason = NO_REPORT if listed else picked + " Choose Live view."
        return Report(listed, name if listed else UNKNOWN, _now(), "Unknown. " + reason,
                      None, None, None, None, None, None, [], HEURISTIC, None)
    counts, levels = parsed["counts"], parsed["counts"]["by_level"]
    gaps = [] if parsed["complete"] else [LOSSES.get(loss, loss) for loss in parsed["coverage"].split(",")]
    if picked.live:
        gaps.append("The recording was still running, so the report is not final.")
    if picked.gap:
        gaps.append(picked.gap)
    coverage = unsettled or (
        "Complete" if parsed["complete"] else "Incomplete. Counts cover only what was read.")
    return Report(True, name, _now(), coverage, levels["High"], levels["Medium"], levels["Low"],
                  counts["informational"], counts["skipped"], parsed["total_rows"], gaps, HEURISTIC,
                  None if unsettled else export.offer(label="Export HTML", key=request.key))


@panel.query("accessories.orbic.export", label="Export HTML", menu=MENU, context=("document",))
def export(call, request: Pick) -> Export:
    picked = _picked(call, request)
    if not isinstance(picked, Picked):
        return Export(False, "Nothing was exported. " + picked + " Choose Live view.", None)
    name = picked.entry["name"]
    if unsettled := _unsettled(name):
        return Export(True, "Nothing was exported. " + unsettled, None)
    parsed = rayhunter_monitor.fetch_report(ADDRESS, name, manifest=picked.manifest)
    if parsed is None:
        return Export(True, "Nothing was exported. " + NO_REPORT, None)
    made = rayhunter_monitor.export_report(ADDRESS, name, parsed, picked.manifest)
    call.audit("rayhunter_export", detailed=False)
    coverage = "Complete coverage." if parsed["complete"] else "Incomplete coverage."
    if picked.live:
        coverage += " The recording was still running."
    return Export(True, f"{coverage} Event messages are left out of the file.",
                  Document(f"rayhunter-{name}.html", len(made["html"].encode()), made["digest"],
                           made["html"]))


@dataclass(frozen=True)
class Target:
    subject: Subject
    review: str


def _target(network):
    installer = adb_backend.find_installer()
    source = ("Uses the installer already on this computer." if installer else
              "Downloads the official rayhunter installer to this computer and checks its SHA-256.")
    review = "\n".join((
        f"Orbic RC400L at {ADDRESS}, the default address.", network.words, source,
        "Installs the rayhunter service on the hotspot, then restarts it. Its connections drop during "
        "the restart.",
        "The installer receives the admin password as a process argument. Other programs on this "
        "computer can read it while the installer runs."))
    target = ("RC400L", ADDRESS, network, installer, review)
    return Target(Subject("orbic", _digest(target)), review)


def _reviewed():
    # One request asks for the subject and the words, and each network check starts PowerShell.
    if "cc_orbic_network" not in g:
        g.cc_orbic_network = _network()
    return _target(g.cc_orbic_network)


def _subjects(call, request):
    return (_reviewed().subject,)


def _review(call, request):
    return _reviewed().review


def _forms(password):
    raw = password.encode(errors="replace")
    hashes = [new(name, raw, usedforsecurity=False).hexdigest() for name in ("md5", "sha1", "sha256")]
    forms = {password, quote(raw, safe=""), quote_plus(raw), json.dumps(password)[1:-1],
             repr(password)[1:-1], html.escape(password), b64encode(raw).decode().rstrip("="),
             raw.hex(), *hashes}
    return [form.casefold() for form in forms]


def _output(log, password):
    """The installer's last lines, without any that hold the password as typed or encoded."""
    forms = _forms(password)
    lines = [line for item in log if not isinstance(item, tool_process.CommandEcho)
             for line in item.splitlines() if not any(form in line.casefold() for form in forms)]
    return _recent(lines, replace(Known.here(), secrets=(password,)), None)


@panel.action("accessories.orbic.install", ADMIN, WRITES, label="Install rayhunter",
              menu_path=(*MENU, "Install rayhunter"), context=("document",),
              subjects=_subjects, review=_review)
def install(call, request: Password) -> Operation:
    log = []

    def check():
        if call.stopped():
            raise Refused("conflict", "STOP ALL was pressed. The installer did not start.")
        if _target(_network()).subject.encode() not in call.subjects:
            raise Refused("conflict", CHANGED + " The installer did not start.")

    done = call.services.get(RUN)(request.admin_password, log.append, ADDRESS, before_start=check)
    if done is None:
        raise Refused("conflict", "The app is closing. The installer did not start.")
    if done.wrote is False:
        outcome = "The installer did not start. The Orbic was not changed."
        after = "Check the output before trying again."
    elif done.code == 0 and done.wrote:
        outcome = "The installer finished. This does not prove that rayhunter is running."
        after = "The Orbic restarts now. Reconnect to it, then choose Check again."
    else:
        outcome = "Device state unknown. Reconnect and check before retrying."
        after = "The installer may have changed the Orbic before it ended."
    ended = done.wrote is not False and not isinstance(done.code, tool_process.Cut)
    return Operation(outcome, done.code if ended else None, done.wrote, after,
                     _output(log, request.admin_password), refresh.offer(label="Check again"))
