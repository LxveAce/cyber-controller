"""Start, watch and stop a survey of what this computer's inputs hear."""

import json
import re
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
from typing import Annotated

from flask import abort

from src.core import install, safety
from src.core.alerts import recon as engine
from src.core.alerts.categories import load_categories
from src.core.alerts.evidence_log import free_bytes
from src.core.alerts.quiet_hours import audio_muted
from src.core.alerts.recon import _DEFAULT_CATEGORIES, _RECON_CATEGORIES, LIVE, Plan
from src.core.drive.recorder import DriveRecorder
from src.core.hostradio import wifi_inventory
from src.core.uploads.queue import automatic
from src.protocols.dragon_detector import NAME as DETECTOR
from src.ui.web import gate_api

from ..kit.commands import (
    STOP,
    TX,
    WRITES,
    Board,
    Limit,
    Need,
    Panel,
    Refused,
    Reply,
    Shown,
    Subject,
)

recon = Panel("evidence", "recon", "Recon", above="history",
              note="This computer's radios start as one. If one refuses, none of them runs.")
CONTEXT = ("document",)
VIEW = ("View", "Analyze", "Evidence")
RUN = ("Run", "Analyze", "Evidence")
LOCAL = (Need("local", "Open Evidence locally to check or start a survey."),)
CLOSING = "The application is closing."
UNAVAILABLE = "Survey or drive service unavailable. Reopen Evidence."
FEED_TAKEN = "Another session owns the board feed."
NO_NODE = "No scanner node is ready. Open one in Scanner nodes."
INTERRUPTED = "Final save failed. Drive interrupted. Check recovery in Drive."
LATE = "Not in this survey. Stop it and start again to include it."
KEPT = ("Alerts are written, and when the survey began and ended. The device list is kept until "
        "the next survey or until the app closes.")
RADIOS = {"wifi": "Wi-Fi", "ble": "Bluetooth", "deep_scan": "Deep scan"}
SENDS = {"wifi": "Scan requests", "ble": "Scan requests", "deep_scan": "Nothing", "board": "Nothing",
         "detector": "Nothing", "node": "A plan and a start"}
NONE = {"board": ("Boards", "No board with a report feed is connected. Connect one in Inventory."),
        "detector": ("Detectors", "No detector is connected."), "node": ("Scanner nodes", NO_NODE)}
STATES = {"starting": "Starting", "running": "Running", "refused": "Refused", "lost": "Lost",
          "released": "Released", "unconfirmed": "Not confirmed"}
TRANSPORTS = {"wifi": "Wi-Fi", "ble": "Bluetooth", "dragon": "Detector"}


# A MAC address, also as Linux writes it into an adapter's name, and the serial number that a
# system writes into the name of a port.
_PRIVATE = (r"(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|[0-9a-f]{12}(?![0-9a-f])"
            r"|(?<=/by-id/)[^\s,;]*[^\s,;.]|(?<=usbmodem)[\w-]+|(?<=usbserial-)[\w-]+"
            r"|(?<=usbserial)\w+")


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Inputs:
    wifi: Annotated[bool, Shown(label="Wi-Fi, this computer")]
    bluetooth: Annotated[bool, Shown(label="Bluetooth, this computer")]
    deep_scan: Annotated[bool, Shown(label="Deep scan, monitor mode")]
    boards: list[Board]
    scanners: Annotated[bool, Shown(label="Scanner nodes")]
    minutes: Annotated[int, Limit(1, 1440), Shown(label="Stop after", unit="minutes")] | None
    full_log: Annotated[bool, Shown(label="Write addresses and names to the log")]
    save_drive: Annotated[bool, Shown(label="Save and stop the running drive first")]


@dataclass(frozen=True)
class Input:
    id: str
    input: str
    state: str
    reports: int
    a_minute: float | None
    heard: Annotated[int | None, Shown(label="Last heard", unit="s")]
    sends: str
    # A note can hold an adapter, a fault and two times. The kit cuts what goes over the width.
    note: Annotated[str, Shown(width=200)]


@dataclass(frozen=True)
class Transport:
    id: str
    transport: str
    distinct: Annotated[str, Shown(label="Distinct addresses")]
    listed: Annotated[int, Shown(label="In the list")]
    flagged: int


@dataclass(frozen=True)
class Counts:
    reports: int
    alerts: int
    lost: Annotated[int, Shown(label="Lost before reading")]
    unread: Annotated[int, Shown(label="Could not be read")]
    unaddressed: Annotated[int, Shown(label="Without an address")]
    retired: Annotated[int, Shown(label="Retired from the list")]


@dataclass(frozen=True)
class LogState:
    file: str | None
    kind: str | None
    written: int
    write_errors: int
    last_error: str | None
    low_space: Annotated[int, Shown(label="Skipped for low space")]
    free: Annotated[int | None, Shown(label="Free space", unit="MB", empty="Not known")]
    folder: Annotated[str | None, Shown(width=120, empty="Not shown to a viewer")]
    says: Annotated[str, Shown(label="What is kept")]


@dataclass(frozen=True)
class Rules:
    categories: Annotated[list[str], Shown(empty="None")]
    lowest_shown: Annotated[str, Shown(label="Lowest grade shown")]
    lowest_alert: Annotated[str, Shown(label="Lowest grade that alerts")]
    sound: Annotated[str, Shown(label="Alert sound")]
    position: str


@dataclass(frozen=True)
class Survey:
    says: Annotated[str, Shown(label="Status")]
    inputs: list[Input]
    transports: Annotated[list[Transport], Shown(empty="Nothing heard.")]
    counts: Counts
    log: LogState
    rules: Rules


@dataclass(frozen=True)
class Started:
    says: Annotated[str, Shown(label="Status")]
    refused: Annotated[list[str], Shown(empty="No input refused.")]


@dataclass(frozen=True)
class Stopped:
    says: Annotated[str, Shown(label="Status")]
    inputs: Annotated[list[str], Shown(empty="Input names are shown at this computer only.")]


@dataclass(frozen=True)
class Checked:
    says: Annotated[str, Shown(label="Status")]


@dataclass
class _Chosen:
    """What a start would do now. The review, its subjects and the plan all come from here."""
    plan: Plan
    drive: str
    subjects: list[Subject] = field(default_factory=list)
    says: list[str] = field(default_factory=list)


def _clock(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%H:%M:%S")


def _engines(call):
    service = call.services.field.service
    survey, drive = service("recon"), service("drive")
    if survey is None or drive is None:
        raise Refused("unavailable", UNAVAILABLE)
    return survey, drive


def _loaded(field, name):
    """A service that may be there already, and why it is not when it failed to build."""
    try:
        return field.loaded_service(name), ""
    except RuntimeError:
        return None, field.service_error(name) or "This input is not available."


def _policy(field, settings):
    prefs = settings.get("alerts", {})
    categories = prefs.get("recon_categories")
    chosen = (set(categories) & _RECON_CATEGORIES if isinstance(categories, list)
              else _DEFAULT_CATEGORIES)
    watch = field.service("alert_watch")
    quiet = audio_muted(watch)
    volume = prefs.get("volume", "medium")
    return dict(categories=[c["label"] for c in load_categories() if c["key"] in chosen],
                display=prefs.get("recon_display_min", "low"),
                notice=prefs.get("recon_alert_min", "medium"),
                tones=bool(prefs.get("tones", True) and prefs.get("survey_audio", False)
                           and volume != "off" and not quiet),
                volume=volume, muted=len(prefs.get("mute", [])))


def _ready_nodes(field):
    nodes, _ = _loaded(field, "node_registry")
    links, _ = _loaded(field, "qm_links")
    if nodes is None or links is None:
        return []
    return sorted(node.id for node in nodes.snapshot()
                  if node.link_state == "ready" and links.reach(node.id))


def _asks_gpsd(field, settings):
    position = field.service("position")
    if position is None:
        return False
    mode = position.inspect().mode
    # The first question of a survey starts the reader that the settings name.
    source = settings.get("gps", {}).get("source", "auto") if mode == "idle" else mode
    return source in ("auto", "gpsd")


def _without(port, serials):
    """The name of *port* without the serial numbers of the boards that were on it."""
    held = sorted(map(re.escape, serials), key=len, reverse=True)
    return re.sub("|".join((*held, _PRIVATE)), "(hidden)", port, flags=re.IGNORECASE)


def _names_only(call, inputs=()):
    """What a text of this panel says to this person. A locked gate leaves a viewer, who may see
    an input's name but no address or serial number that it holds."""
    if call.access.role == "operator":
        return str
    field = call.services.field
    registry, _ = _loaded(field, "node_registry")
    nodes = {row["key"] for row in inputs if row["kind"] == "node"}
    if registry is not None:
        nodes.update(node.id for node in registry.snapshot())
    survey = field.service("recon")
    ports = survey.serials() if survey is not None else {}
    for device in field.device_manager.list_connected():
        if device.serial_number:
            ports.setdefault(device.port, set()).add(device.serial_number)
    # A short serial number could stand in any time or count, so it is taken out of the port that
    # holds it, and the whole port is looked for.
    said = {port.lower(): _without(port, serials) for port, serials in ports.items()}
    whole = [re.escape(port) + r"(?!\w)" for port in sorted(said, key=len, reverse=True)]
    said |= {node.lower(): str(number) for number, node in enumerate(sorted(nodes), 1)}
    long = {serial for serials in ports.values() for serial in serials if len(serial) > 5}
    known = sorted(map(re.escape, (*nodes, *long)), key=len, reverse=True)
    private = re.compile("|".join((*whole, *known, _PRIVATE)), re.IGNORECASE)
    return lambda text: private.sub(lambda found: said.get(found[0].lower(), "(hidden)"), text)


# The start.


def _check_drive(state, save):
    record = state["session"]["id"] if state["active"] else ""
    if not record:
        return ""
    if not save:
        raise Refused("conflict", f"Drive {record} is recording. Stop it in Drive, or tick "
                                  "Save and stop the running drive first.")
    if state["state"] == "stopping" or any(ref["family"] != "board"
                                           for ref in state["session"]["sources"]):
        raise Refused("conflict", "Finish this drive in Drive. Only passive board drives can switch here.")
    return record


def _check_feed(feed, record):
    status = feed.status()
    if status.get("busy") or status.get("settling"):
        raise Refused("conflict", status["reason"])
    if status["running"] and status["session_id"] != (record or None):
        raise Refused("conflict", FEED_TAKEN)


def _chosen(call, request):
    survey, drive = _engines(call)
    field = call.services.field
    if not (request.wifi or request.bluetooth or request.deep_scan or request.boards or request.scanners):
        raise Refused("invalid", "Choose at least one input.")
    if survey.running():
        raise Refused("conflict", engine.BUSY)
    feed = field.service("boards")
    connected = set(feed.connected()) if feed else set()
    supported = engine.detector_ports(field)
    ports, detectors = [], []
    for board in sorted(set(request.boards), key=lambda board: board.port):
        if board.port in supported:
            detectors.append(board)
        elif board.port in connected and board.firmware not in engine.OTHER_FEEDS:
            ports.append(board)
        else:
            raise Refused("invalid", f"{board.port} has no report feed. Choose another board.",
                          field="boards")
    nodes = _ready_nodes(field) if request.scanners else []
    if request.scanners and not nodes:
        raise Refused("missing", NO_NODE, field="scanners")
    settings = field.load_settings()
    record = _check_drive(drive.state(), request.save_drive)
    if ports:
        _check_feed(feed, record)

    saved = drive.preferences()
    options = dict(saved.get("hostradio", {}), wifi=request.wifi, ble=request.bluetooth,
                   deep_scan=request.deep_scan)
    scan = saved.get("scanners", {})
    radios = request.wifi or request.bluetooth or request.deep_scan
    plan = Plan(hostradio=options if radios else None, boards=tuple(board.port for board in ports),
                detectors=tuple(board.port for board in detectors), nodes=tuple(nodes),
                scan=scan if nodes else None, minutes=request.minutes, full_log=request.full_log)
    chosen = _Chosen(plan, record)
    if record:
        uploads = automatic(settings)
        chosen.subjects.append(Subject("drive", record, (("uploads", "on" if uploads else "off"),)))
        chosen.says.append(f"Save and stop drive {record} first.")
        if uploads:
            chosen.says.append("Its files stay on this computer and are not uploaded on their own.")
    if request.wifi:
        chosen.says.append("Wi-Fi, this computer: sends scan requests.")
    if request.bluetooth:
        chosen.says.append("Bluetooth, this computer: active scan, sends scan requests.")
    if request.deep_scan:
        chosen.says.append("Deep scan: puts spare external Wi-Fi adapters in monitor mode "
                           "until the survey ends.")
    for board in (*ports, *detectors):
        selection = field.device_manager.stop_selection(board.port)
        if selection is None:
            raise Refused("missing", "Choose a connected board.", field="boards")
        chosen.subjects.append(Subject("board", board.port, (
            ("firmware", selection.firmware or ""), ("generation", str(selection.generation)))))
        chosen.says.append(f"{board.port}, {board.firmware or 'firmware not known'}: listens only.")
    for node in nodes:
        chosen.subjects.append(Subject("node", node))
        chosen.says.append(f"Scanner node {node}: sends it a plan for {scan.get('country') or 'US'} "
                           "and a start.")
    if not radios and not nodes:
        chosen.says.append("Nothing is sent: the chosen inputs only listen.")
    chosen.says.append("Anything connected later is not included.")
    asks = _asks_gpsd(field, settings)
    if asks:
        chosen.says.append("Asks gpsd for the position.")
    chosen.says.append("Writes alerts with addresses and names to alerts/recon." if request.full_log
                       else "Writes redacted alerts to alerts/recon.")
    chosen.says.append(f"Stops after {request.minutes} minutes." if request.minutes
                       else "Runs until stopped, here or with STOP ALL.")
    content = json.dumps([settings.get("alerts"), settings.get("gps"), asks, saved], sort_keys=True,
                         default=str)
    chosen.subjects.append(Subject("settings", sha256(content.encode()).hexdigest()))
    return chosen


def _classify(call, request):
    sends = request.wifi or request.bluetooth or request.deep_scan or request.scanners
    listens = bool(request.boards) and not sends
    return ({WRITES} if listens else {TX, WRITES}), set()


def _subjects(call, request):
    return _chosen(call, request).subjects


def _review(call, request):
    return "\n".join(_chosen(call, request).says)


def _save_drive(field, drive, record, stopped):
    # Drive releases inputs even on a write failure. Flush while they are
    # still attached, and refuse the switch if the recorder kept a retry batch.
    recorder = DriveRecorder.active(field.service("drive_store"), record)
    if recorder is None:
        abort(409, "Drive changed. Check the survey again.")
    recorder.checkpoint()
    if recorder._batch is not None:
        return "Drive save failed. Recording continues. Check local storage."
    # The local stop path saves without offering files to an upload queue.
    drive.cancel_all()
    if recorder.session.state != "stopped":
        try:
            drive.resume(record, stopped=stopped)
        except (OSError, RuntimeError, ValueError):
            return INTERRUPTED
        # STOP ALL passes over a drive that does not run yet while an earlier stop is at work.
        if stopped():
            drive.cancel_all()
            return INTERRUPTED
        return "Final save failed. Drive resumed. Check local storage."
    return ""


@recon.action("surveySession.start", TX, WRITES, label="Start survey", menu=RUN, context=CONTEXT,
              needs=LOCAL, classify=_classify, subjects=_subjects, review=_review)
def start(call, request: Inputs) -> Started:
    survey, drive = _engines(call)
    field = call.services.field
    gate_api.asked_here(field.local_only, field.behind_proxy, "Survey inputs are selected")
    with field.starting() as ready, drive._lock:
        if not ready:
            raise Refused("unavailable", CLOSING)
        chosen = _chosen(call, request)
        if tuple(dict.fromkeys(subject.encode() for subject in chosen.subjects)) != call.subjects:
            raise Refused("stale", "The selection changed.")
        if call.stopped():
            raise Refused("conflict", safety.STOPPED_FIRST.format("survey"))
        if chosen.drive:
            failure = _save_drive(field, drive, chosen.drive, call.stopped)
            if failure:
                raise Refused("conflict", failure)
            if call.stopped():
                raise Refused("conflict", safety.STOPPED_FIRST.format("survey"))
        said = survey.admit(chosen.plan, call.stopped)
        if not said["ok"]:
            raise Refused("unavailable" if said["reason"] == CLOSING else "conflict", said["reason"])
    if not survey.settled(said["id"])["ok"]:
        refused = survey.state()["refused"]
        if refused and refused["id"] == said["id"]:
            raise Refused("unavailable", f"No input started at {_clock(refused['at'])} UTC. "
                          + _reasons(refused["inputs"]))
        raise Refused("unavailable", "Recon stopped by itself. The app's log has the cause.")
    state = survey.state()
    refused = [f"{row['input']}: {row['reason']}" for row in state["inputs"] if row["state"] == "refused"]
    return Started(_status(state), refused)


@recon.action("surveySession.stop", STOP, label="Stop survey", menu=RUN, context=CONTEXT,
              roles=("operator", "viewer"))
def stop(call, request: Empty) -> Stopped:
    survey = call.services.field.service("recon")
    if survey is None:
        raise Refused("unavailable", UNAVAILABLE)
    said = survey.stop()
    if not said["id"]:
        raise Refused("missing", "No survey is running.")
    if said["state"] in LIVE:
        says = "Stopping."
    elif any(row["state"] == "unconfirmed" for row in said["inputs"]):
        says = "Stopped. Not every input has confirmed."
    else:
        says = "Survey stopped."
    lines = [] if not call.access.capabilities.get("local") else [
        f"{row['input']}: " + ". ".join(filter(None, (STATES[row["state"]], row["reason"])))
        for row in said["inputs"]]
    shown = _names_only(call, survey.state()["inputs"])
    return Stopped(says, [shown(line if line.endswith(".") else line + ".") for line in lines])


@recon.query("surveySession.radios", label="Check radios", menu=VIEW, context=CONTEXT, needs=LOCAL)
def radios(call, request: Empty) -> Checked:
    field = call.services.field
    gate_api.asked_here(field.local_only, field.behind_proxy, "Wi-Fi adapters are checked")
    with field.starting() as ready:
        if not ready:
            raise Refused("unavailable", CLOSING)
        host = field.service("hostradio")
        if host is None:
            raise Refused("unavailable", field.service_error("hostradio") or UNAVAILABLE)
        host.adapters(refresh=True)
    at, rows = host.cached_adapters()
    found = _adapters(rows) or wifi_inventory.missing_reason()
    return Checked(_names_only(call)(f"Checked at {_clock(at)} UTC. {found}"))


# The page.


def _reasons(rows):
    return " ".join(f"{row['input']}: {row['reason']}" for row in rows)


def _adapters(rows):
    return " ".join(engine.adapter_name(row) + (f": {row['reason'].rstrip('.')}." if row.get("reason")
                                                else ": ready.") for row in rows)


def _names(rows):
    return ", ".join(row["input"] for row in rows)


def _status(state):
    rows = state["inputs"]
    if state["state"] == "starting":
        waiting = [row for row in rows if row["state"] == "starting"]
        return "Starting." + (f" Waiting for {_names(waiting)}." if waiting else "")
    if state["state"] == "running":
        gone = int(time.time() - state["started"])
        says = (f"Running since {_clock(state['started'])} UTC, "
                f"{gone // 3600:02d}:{gone // 60 % 60:02d}:{gone % 60:02d}")
        says += f", stops at {_clock(state['ends'])}." if state["ends"] else "."
        lost = [row for row in rows if row["state"] == "lost" and row["kind"] not in RADIOS]
        if lost and all(row["state"] in ("lost", "refused") for row in rows):
            says += f" Waiting for {_names(lost)} to come back."
        return says
    if state["state"] == "stopping":
        waiting = [row for row in rows if row["state"] not in ("released", "refused")]
        return "Stopping." + (f" Waiting for {_names(waiting)}." if waiting else "")
    if not state["id"]:
        return "No survey since the app started. Earlier ones are under Recon history."
    at = _clock(state["ended"])
    if state["why"] == "itself":
        held = any(row["state"] == "unconfirmed" for row in rows)
        return f"Recon stopped by itself at {at} UTC. " + (
            "Not every input has confirmed its release." if held else "The inputs were released.")
    return f"No survey runs. The last one, {state['id']}, ended at {at} UTC: {engine.ENDINGS[state['why']]}."


def _says(state):
    says = _status(state)
    if refused := state["refused"]:
        says = (f"The start at {_clock(refused['at'])} UTC was refused. "
                f"{_reasons(refused['inputs'])} {says}")
    return f"{says} Read at {_clock(time.time())} UTC."


class _Readiness:
    """What each input is now, for a survey that has not begun. Starts nothing."""

    def __init__(self, field, state):
        self.field = field
        self.live = state["state"] in LIVE
        self.record = state["id"] if self.live else ""

    def wifi(self):
        host, error = _loaded(self.field, "hostradio")
        if error:
            return "Not ready", error
        at, rows = host.cached_adapters() if host else (None, [])
        used = host is not None and host.running() and not self.live
        if at is None:
            return ("In use" if used else "Not checked"), "Press Check radios."
        note = f"Checked at {_clock(at)} UTC. {_adapters(rows) or 'No Wi-Fi adapter found.'}"
        if used:
            return "In use", note
        return ("Ready" if any(not row.get("reason") for row in rows) else "Not ready"), note

    def ble(self):
        scanner = self.field.service("host_ble")
        if scanner is None:
            return "Not ready", self.field.service_error("host_ble") or "This input is not available."
        status = scanner.status()
        if status["running"] and not self.live:
            return "In use", status["reason"]
        return ("Ready", "") if status["available"] else ("Not ready", status["reason"])

    def deep_scan(self):
        scan, error = _loaded(self.field, "deepscan")
        if error:
            return "Not ready", error
        used = scan is not None and scan.running() and not self.live
        return ("In use" if used else "Not checked"), "Only a start checks it."

    def boards(self):
        feed = self.field.service("boards")
        if feed is None:
            return
        status = feed.status()
        taken = status["running"] and status["session_id"] != self.record
        connected = feed.connected()
        for device in self.field.device_manager.list_connected():
            if device.port not in connected or device.firmware in engine.OTHER_FEEDS:
                continue
            state, note = "Ready", ""
            if self.field.device_manager.gate(device.port):
                state, note = "Not ready", "Check the device prompt in Inventory."
            elif taken:
                state, note = "In use", FEED_TAKEN
            elif status.get("busy") or status.get("settling"):
                state, note = "Not ready", status["reason"]
            yield device.port, device.port, state, _join(device.firmware, note)

    def detectors(self):
        supported = engine.detector_ports(self.field)
        for device in self.field.device_manager.list_connected():
            if device.firmware != DETECTOR:
                continue
            state, note = "Ready", ""
            if self.field.device_manager.gate(device.port):
                state, note = "Not ready", "Check the device prompt in Inventory."
            elif device.port not in supported:
                state, note = "Not ready", "Its reports are not read. Connect it again."
            yield device.port, device.port, state, note

    def nodes(self):
        registry, _ = _loaded(self.field, "node_registry")
        if registry is None:
            return
        ready = _ready_nodes(self.field)
        run, _ = _loaded(self.field, "scanners")
        used = run is not None and run.running() and not self.live
        for node in registry.snapshot():
            state, note = "Ready", ""
            if node.id not in ready:
                state, note = "Not ready", f"Its link is {node.link_state}. Open it in Scanner nodes."
            elif used:
                state, note = "In use", "Another scan uses the scanner nodes."
            yield node.id, "scanner node " + node.id, state, _join(node.name, note)


def _join(*words):
    return " ".join(word if word.endswith(".") else word + "." for word in words if word)


def _notes(row, live, now):
    """What stands beside a chosen input, with when it went and came back."""
    words = [row["about"]]
    if row["state"] == "unconfirmed":
        words.append(f"{row['input']} did not confirm the stop. Press Stop survey to ask again.")
    words.append(row["reason"])
    if row["lost_at"]:
        words.append(f"Lost at {_clock(row['lost_at'])} UTC")
    if row["back_at"]:
        words.append(f"Back at {_clock(row['back_at'])} UTC")
    if not live and row["state"] in ("released", "refused"):
        words.append(f"Now: {now[0]}")
        words.append(now[1])
    return _join(*words)


def _limits(kind):
    if kind == "ble":
        return "A device is reported again only when its reading changes."
    if kind == "deep_scan" and sys.platform == "win32":
        return ("On Windows it stays on one channel, and a check cannot tell if an adapter was left "
                "in monitor mode.")
    return ""


def _input_rows(field, state):
    ready = _Readiness(field, state)
    live = ready.live
    chosen = {row["id"]: row for row in state["inputs"]}
    found = [(kind, kind, name, *getattr(ready, kind)()) for kind, name in RADIOS.items()]
    now = time.time()

    def shown(id, kind, name, ready_now, note):
        if ready_now == "None":
            return Input(id, name, "None", 0, None, None, "", note)
        row = chosen.get(id)
        if row is None:
            if live and ready_now == "Ready":
                note = _join(note, LATE)
            return Input(id, name, ready_now, 0, None, None, SENDS[kind], _join(note, _limits(kind)))
        listens = kind == "detector" and row["state"] == "running"
        heard = max(0, int(now - row["heard"])) if row["heard"] else None
        return Input(id, name, "Listening" if listens else STATES[row["state"]], row["reports"],
                     row["a_minute"], heard, SENDS[kind],
                     _join(_notes(row, live, (ready_now, note)), _limits(kind)))

    for kind, rows in (("board", ready.boards()), ("detector", ready.detectors()), ("node", ready.nodes())):
        some = [(f"{kind}:{key}", kind, name, now, note) for key, name, now, note in rows]
        there = {row[0] for row in some}
        some += [(row["id"], kind, row["input"], "Not ready", "Not connected.")
                 for row in state["inputs"] if row["kind"] == kind and row["id"] not in there]
        if not some:
            name, words = NONE[kind]
            some = [(f"none:{kind}", kind, name, "None", words)]
        found += some
    return [shown(*line) for line in found]


def _transports(state):
    for key, held in sorted(state["transports"].items()):
        total = state["distinct"].get(key)
        distinct = ("Not counted" if key == "dragon" or total is None else
                    f"{total} or more" if total >= engine.DISTINCT_LIMIT else str(total))
        yield Transport(key, TRANSPORTS.get(key, key), distinct, held["listed"], held["flagged"])


def log_state(call, state):
    """The survey's log and the room for it, as this panel and Recon history show it. The folder
    names the person whose computer this is, so a locked gate, which leaves a viewer, hides it."""
    folder = install.alerts_dir() / "recon"
    try:
        free = free_bytes(folder) // (1024 * 1024)
    except OSError:
        free = None
    kind = None if not state["log"] else "Full" if state["id"].endswith("_full") else "Redacted"
    return LogState(state["log"] or None, kind, state["logged"], state["log_errors"],
                    state["log_error"] or None, state["low_space"], free,
                    str(folder) if call.access.role == "operator" else None, KEPT)


def _rules(field, state, position):
    settings = field.load_settings()
    if state["state"] in LIVE:
        # A change in Notifications reaches the next survey, not the one that runs.
        settings = dict(settings, alerts={**settings.get("alerts", {}), **state["rules"]})
    policy = _policy(field, settings)
    return Rules(policy["categories"], policy["display"].capitalize(), policy["notice"].capitalize(),
                 f"On, volume {policy['volume']}" if policy["tones"] else "Off",
                 "Usable" if position.get("usable") else "Not usable")


@recon.query("surveySession.state", label="Refresh survey", load="open", menu=VIEW, context=CONTEXT,
             needs=LOCAL)
def read(call, request: Empty) -> Reply[Survey]:
    survey, drive = _engines(call)
    field = call.services.field
    state = survey.state()
    counts = Counts(state["observations"], state["alerts"], state["lost"], state["unread"],
                    state["unaddressed"], state["retired"])
    shown, rows = _names_only(call, state["inputs"]), _input_rows(field, state)
    if call.access.role != "operator":
        rows = [replace(row, id=str(number), input=shown(row.input), note=shown(row.note))
                for number, row in enumerate(rows)]
    return Reply(Survey(shown(_says(state)), rows, list(_transports(state)), counts,
                        log_state(call, state), _rules(field, state, drive.state()["position"])),
                 again=2, expires=10)
