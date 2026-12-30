"""A survey of what this computer's radios, boards, scanner nodes and detectors hear."""

import json
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import blake2s
from math import asin, cos, radians, sin, sqrt
from secrets import token_bytes

from src.core import install, safety, stop_gate
from src.core.field.alert import INPUT_KEYED, Alert
from src.core.field.files import BoundedTable, LiveRing
from src.core.field.geo import freshness
from src.core.hostradio.service import radio_control
from src.core.qmnode.run import STOPPED_STARTING
from src.protocols.dragon_detector import NAME as DETECTOR
from src.protocols.dragon_detector import DragonDetectorProtocol
from src.protocols.quartermaster_node import NAME as NODE

from .classify import GRADES, Verdict, classify_ble, classify_frame, classify_wifi
from .evidence_log import EvidenceLog, redacted

log = logging.getLogger(__name__)

_RECON_CATEGORIES = frozenset({
    "flock", "axon", "glasses", "skimmer", "raven", "airtag", "drone", "alpr",
    "camera", "samsung_tag", "google_tag", "tile", "ring", "ibeacon", "hacker",
    "listener", "adult", "karr",
})
_DEFAULT_CATEGORIES = _RECON_CATEGORIES - {"ibeacon", "listener", "adult"}
#: Firmware whose reports come over a link of its own, not over the board feed.
OTHER_FEEDS = frozenset({DETECTOR, NODE})
DISTINCT_LIMIT = 10_000
WAIT_SECONDS = 10.0
LOOK_SECONDS = 5.0
RATE_SECONDS = 60
LIVE = ("starting", "running", "stopping")
BUSY = "A survey is running or stopping."
# How a survey ended, as the end mark of its log keeps it, and the words for it.
ENDINGS = {
    "person": "stopped by a person", "stop_all": "stopped by STOP ALL",
    "limit": "the time limit was reached", "closed": "the app was closed",
    "no_input": "no input was left", "itself": "it stopped by itself",
}


def replay_policy(rows, drive_categories, recon_categories, display_min, notice_min):
    """Project saved classifications under two independent category selections."""
    drive = set(drive_categories)
    recon = set(recon_categories)
    display_grade = GRADES[display_min]
    notice_grade = GRADES[notice_min]
    return {
        "drive": [row for row in rows if row["category"] in drive],
        "recon_display": [row for row in rows if row["category"] in recon
                          and GRADES[row["confidence"]] >= display_grade],
        "recon_notice": [row for row in rows if row["category"] in recon
                         and GRADES[row["confidence"]] >= max(display_grade, notice_grade)],
    }


def _retire_first(row):
    return (bool(row["flagged"]), row["last_seen"])


def _meters(first, other):
    lat1, lon1 = map(radians, (first["lat"], first["lon"]))
    lat2, lon2 = map(radians, (other["lat"], other["lon"]))
    delta_lat, delta_lon = lat2 - lat1, lon2 - lon1
    arc = sin(delta_lat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
    return 12742000 * asin(sqrt(arc))


@dataclass(frozen=True)
class Plan:
    """The inputs of one survey, each by itself, with the options its source takes."""
    hostradio: Mapping | None = None
    boards: tuple[str, ...] = ()
    detectors: tuple[str, ...] = ()
    nodes: tuple[str, ...] = ()
    scan: Mapping | None = None
    minutes: int | None = None
    full_log: bool = False


@dataclass(eq=False)
class _Input:
    kind: str
    key: str
    name: str
    state: str = "starting"
    reason: str = ""
    about: str = ""
    reports: int = 0
    heard: float | None = None
    since: float | None = None
    lost_at: float | None = None
    back_at: float | None = None
    recent: deque = field(default_factory=deque)

    @property
    def id(self):
        return f"{self.kind}:{self.key}" if self.key else self.kind

    def count(self):
        self.reports += 1
        self.heard = time.time()
        second = int(time.monotonic())
        if self.recent and self.recent[-1][0] == second:
            self.recent[-1][1] += 1
        else:
            self.recent.append([second, 1])
        self._forget(second)

    def _forget(self, second):
        while self.recent and self.recent[0][0] <= second - RATE_SECONDS:
            self.recent.popleft()

    def rate(self):
        if self.since is None:
            return None
        now = time.monotonic()
        self._forget(int(now))
        # A few seconds are too short to say what a minute will hold.
        span = min(RATE_SECONDS, now - self.since)
        return round(sum(n for _, n in self.recent) * 60 / span, 1) if span >= LOOK_SECONDS else None

    def to_json(self, live):
        return {"id": self.id, "kind": self.kind, "key": self.key, "input": self.name,
                "state": self.state, "reason": self.reason, "about": self.about,
                "reports": self.reports, "a_minute": self.rate() if live else None,
                "heard": self.heard, "lost_at": self.lost_at, "back_at": self.back_at}


@dataclass(frozen=True)
class _Look:
    """What a source says of one input now."""
    state: str
    reason: str = ""
    about: str = ""


# What this computer's radios publish as, the option that asks for each and its name.
_RADIOS = {"wifi": ("host_wifi", "Wi-Fi"), "ble": ("host_ble", "Bluetooth"),
           "deep_scan": ("deepscan", "Deep scan")}


class _Source:
    """One start and one stop, and the inputs that come with them."""
    inputs: list[_Input]
    begun = False

    def again(self):
        """Ask once more after a stop that an input did not confirm."""
        return self.stop()


class _Radios(_Source):
    """This computer's radios. `HostRadioService` starts them as one and undoes all when one
    refuses, so they share a refusal. It goes on saying `running` after a radio died."""

    def __init__(self, ctx, id, options):
        self.ctx, self.id, self.options = ctx, id, options
        self.inputs = [_Input(kind, "", name) for kind, (_, name) in _RADIOS.items()
                       if options.get(kind, kind == "wifi")]

    @staticmethod
    def families(entry):
        return ((_RADIOS[entry.kind][0], None),)

    def start(self, stopped):
        service = self.ctx.service("hostradio")
        if service is None:
            return _all(self.inputs, "refused", _unavailable(self.ctx, "hostradio"))
        self.begun = True
        result = service.start(self.id, dict(self.options), stopped=stopped)
        if result.get("ok") is False:
            return _all(self.inputs, "refused", result.get("reason") or "This computer's radios did not start.")
        looks = self.look()
        # A radio that is gone at the first look never listened for this survey.
        return {entry: _Look("refused", look.reason) if look.state == "lost" else look
                for entry, look in looks.items()}

    def look(self):
        return {entry: getattr(self, "_" + entry.kind)() for entry in self.inputs}

    def _wifi(self):
        status = self.ctx.service("hostradio").status()
        if status.get("session_id") != self.id:
            return _Look("lost", "This computer's Wi-Fi was stopped elsewhere.")
        workers = status.get("workers") or []
        about = ", ".join(adapter_name(row) for row in workers)
        left = [row for row in workers if not row.get("given_up")]
        if not left:
            reason = next((row["error"] for row in workers if row.get("error")), "")
            return _Look("lost", reason or status.get("reason") or "No Wi-Fi adapter is left.", about)
        words = [row.get("error") for row in left] + [status.get("fallback")]
        return _Look("running", " ".join(filter(None, words)), about)

    def _ble(self):
        status = self.ctx.service("host_ble").status()
        reason = status.get("reason", "")
        if not status.get("running"):
            return _Look("lost", reason or "Bluetooth stopped.")
        return _Look("running", reason)

    def _deep_scan(self):
        status = self.ctx.service("deepscan").status()
        about = ", ".join(row["interface"] for row in status.get("listeners", ()) if row.get("interface"))
        if about:
            about += f", {status.get('plan') or 'balanced'} plan"
        if not status.get("running"):
            return _Look("lost", status.get("reason") or "Deep scan stopped.", about)
        return _Look("running", status.get("reason", ""), about)

    def stop(self):
        service = self.ctx.service("hostradio")
        # STOP ALL may have told the radios first. Their session is gone then, and a second
        # stop waits for the first one. A session that began since is not this survey's.
        with radio_control:
            if service.status().get("session_id") in (self.id, None):
                service.stop()
        return self._released()

    def again(self):
        for entry in self.inputs:
            if entry.state == "unconfirmed":
                service = self.ctx.service(_RADIOS[entry.kind][0])
                if not service.running():
                    service.stop()
        return self._released()

    def _released(self):
        said = {}
        for entry in self.inputs:
            reason = None
            if entry.kind == "ble":
                status = self.ctx.service("host_ble").status()
                if status.get("recovery") == "release_unconfirmed":
                    reason = status.get("reason", "")
            elif entry.kind == "deep_scan":
                status = self.ctx.service("deepscan").status()
                if status.get("restoration_uncertain"):
                    reason = status.get("reason", "")
            said[entry] = _Look("released") if reason is None else _Look("unconfirmed", reason)
        return said


class _Boards(_Source):
    """The boards with a report feed. The feed goes on saying `running` when a board is gone,
    and takes its reports again when it is back."""

    def __init__(self, ctx, id, ports):
        self.ctx, self.id, self.ports = ctx, id, ports
        self.inputs = [_Input("board", port, port) for port in ports]

    @staticmethod
    def families(entry):
        return (("board", entry.key),)

    def start(self, stopped):
        feed = self.ctx.service("boards")
        if feed is None:
            return _all(self.inputs, "refused", _unavailable(self.ctx, "boards"))
        result = feed.start(self.id, {"ports": list(self.ports)}, stopped=stopped)
        if result.get("stopped"):
            return _all(self.inputs, "refused", result["reason"])
        self.begun = True
        if not result.get("running") or result.get("session_id") != self.id:
            return _all(self.inputs, "refused", result.get("reason") or "Another session owns the board feed.")
        started = result.get("ports") or ()
        looks = {entry: _Look("refused", f"{entry.key} is not connected.")
                 for entry in self.inputs if entry.key not in started}
        self.inputs = [entry for entry in self.inputs if entry.key in started]
        return looks | {entry: _Look("running") for entry in self.inputs}

    def look(self):
        feed = self.ctx.service("boards")
        if feed.status().get("session_id") != self.id:
            return _all(self.inputs, "lost", "The board feed was stopped elsewhere.")
        connected = feed.connected()
        return {entry: _Look("running") if entry.key in connected
                else _Look("lost", f"{entry.key} is not connected.") for entry in self.inputs}

    def stop(self):
        feed = self.ctx.service("boards")
        status = feed.status()
        # A feed that is stopping, or did not settle, has no session any more. A second stop
        # waits for the first.
        if status.get("session_id") == self.id or status.get("busy") or status.get("settling"):
            status = feed.stop()
            if status.get("ok") is False and status.get("settling"):
                return _all(self.inputs, "unconfirmed", status.get("reason", ""))
        return _all(self.inputs, "released")


class _Detectors(_Source):
    """Detector links. The survey ends its own listening and never the link."""

    def __init__(self, ctx, ports):
        self.ctx = ctx
        self.inputs = [_Input("detector", port, port) for port in ports]

    @staticmethod
    def families(entry):
        return (("dragon", entry.key),)

    def start(self, stopped):
        self.begun = True
        return {entry: _Look("refused", look.reason) if look.state == "lost" else look
                for entry, look in self.look().items()}

    def look(self):
        linked = detector_ports(self.ctx)
        return {entry: _Look("running") if entry.key in linked
                else _Look("lost", f"{entry.key} is not connected as a detector.") for entry in self.inputs}

    def stop(self):
        return _all(self.inputs, "released")


class _Nodes(_Source):
    """Scanner nodes. `ScannerRun` starts with no node there, its `run_state` stays `run` when
    one is unplugged, and it sends a node that is back its plan and start again."""

    def __init__(self, ctx, id, nodes, scan):
        self.ctx, self.id = ctx, id
        self.request = {**(scan or {}), "nodes": list(nodes)}
        self.inputs = [_Input("node", node, "scanner node " + node) for node in nodes]

    @staticmethod
    def families(entry):
        return (("qm_node", entry.key),)

    def start(self, stopped):
        run = self.ctx.service("scanners")
        if run is None:
            return _all(self.inputs, "refused", _unavailable(self.ctx, "scanners"))
        self.begun = True
        result = run.start(self.id, self.request, stopped=stopped)
        if result.get("ok") is False:
            reason = result.get("reason") or "The scanner nodes did not start."
            # Any other refusal sent nothing, so there is nothing here to stop.
            self.begun = reason == STOPPED_STARTING
            if reason == "Already running":
                reason = "Another scan uses the scanner nodes."
            return _all(self.inputs, "refused", reason)
        return self.look()

    def _linked(self):
        links = self.ctx.service("qm_links")
        return {node.id: node for node in self.ctx.service("node_registry").snapshot()
                if node.link_state == "ready" and links.reach(node.id)}

    def look(self):
        run = self.ctx.service("scanners")
        status = run.status()
        if status.get("session_id") != self.id:
            return _all(self.inputs, "lost", "The scan was stopped elsewhere.")
        # Read before the plans, so that a node linked in between is in both.
        linked = self._linked()
        planned = run.preview(self.request)
        return {entry: self._read(status["nodes"].get(entry.key), entry.key in linked,
                                  entry.key in planned) for entry in self.inputs}

    @staticmethod
    def _read(node, linked, planned):
        if not linked:
            return _Look("lost", "The node is not connected.")
        if node is None:
            # The run keeps no state for a node it has sent no plan.
            return (_Look("starting", "The node has not confirmed its start.") if planned
                    else _Look("refused", "This node can scan nothing that was chosen."))
        plan = node.get("plan_state") or ""
        if plan.startswith("rejected:"):
            return _Look("refused", f"The node refused its plan: {plan.partition(':')[2]}.")
        run = node.get("run_state")
        if run == "run":
            return _Look("running")
        if run == "err":
            return _Look("refused", "The node refused its start.")
        if run == "unsent":
            return _Look("refused", "The start was not sent to the node.")
        return _Look("starting", "The node has not confirmed its start.")

    def stop(self):
        run = self.ctx.service("scanners")
        if run.status()["session_id"] == self.id:
            run.stop()
        return self._released(run)

    def again(self):
        run = self.ctx.service("scanners")
        # A run that began since is another's.
        if not run.running():
            run.stop()
        return self._released(run)

    def _released(self, run):
        # Only the node's answer to a stop counts. Its health can be older than its start, and a
        # node that left the registry has none.
        unstopped = run.status()["unstopped"]
        return {entry: _Look("unconfirmed", "The node did not answer the stop.")
                if entry.key in unstopped else _Look("released") for entry in self.inputs}


def _all(inputs, state, reason=""):
    return {entry: _Look(state, reason) for entry in inputs}


def _unavailable(ctx, name):
    return ctx.service_error(name) or "This input is not available."


def adapter_name(row):
    name = row.get("label") or row.get("interface", "")
    bands = " and ".join(row.get("bands") or ())
    return f"{name} ({bands} GHz)" if bands else name


def detector_ports(ctx) -> tuple[str, ...]:
    """The connected detectors whose reports the detector link reads."""
    if ctx.ingestor is None:
        return ()
    return tuple(sorted(dev.port for dev in ctx.device_manager.list_connected()
                        if dev.firmware == DETECTOR
                        and isinstance(ctx.ingestor.parser_for(dev.port), DragonDetectorProtocol)))


@dataclass(frozen=True)
class _Report:
    transport: str
    address: str
    address_type: str
    name: str
    rssi: float | None
    heard_at: float
    source: object
    receiver: dict | None
    verdicts: list
    security: str = ""
    channel: int | None = None
    frequency: int | None = None
    band: str = ""


class _RedactedLog(EvidenceLog):
    def append(self, alert):
        return super().append(redacted(alert))


class _Survey:
    """One survey from its admission on. `state`, `rows` and the counts are read and changed
    under the engine's lock. Only its own thread calls into a source."""

    def __init__(self, ctx, id, plan, settings, previous, stopped):
        self.id = id
        self.plan = plan
        self.settings = settings
        self.previous = previous
        self.state = "starting"
        self.started = self.ended = self.ends = None
        self.limit = None
        self.why = ""
        self.halt = threading.Event()
        self.stopped = stopped
        self.sources = []
        if plan.detectors:
            self.sources.append(_Detectors(ctx, plan.detectors))
        if plan.boards:
            self.sources.append(_Boards(ctx, id, plan.boards))
        if plan.hostradio is not None:
            self.sources.append(_Radios(ctx, id, plan.hostradio))
        if plan.nodes:
            self.sources.append(_Nodes(ctx, id, plan.nodes, plan.scan))
        self.inputs = [entry for source in self.sources for entry in source.inputs]
        self.owners = {key: entry for source in self.sources for entry in source.inputs
                       for key in source.families(entry)}
        self.rows = BoundedTable(3000, _retire_first)
        self.history = LiveRing(50)
        self.pending = queue.Queue(maxsize=4096)
        kind = EvidenceLog if plan.full_log else _RedactedLog
        self.log = kind(install.alerts_dir() / "recon" / f"{id}.jsonl")
        self.sequence = 0
        self.worker = None
        self.observations = self.alerts = self.lost = self.unread = self.unaddressed = 0
        self.salt = token_bytes(32)
        self.seen: dict[str, set] = {}
        self.distinct: dict[str, int] = {}
        self.transports: set[str] = set()

    def owner(self, sources):
        for ref in sources:
            if ref is None:
                continue
            entry = self.owners.get((ref.family, ref.id)) or self.owners.get((ref.family, None))
            if entry is not None and entry.state != "refused":
                return entry
        return None

    def forget_addresses(self):
        self.seen = {}
        self.salt = b""

    def count_address(self, report):
        seen = self.seen.setdefault(report.transport, set())
        if len(seen) >= DISTINCT_LIMIT:
            return
        text = json.dumps((report.address_type, report.address.upper())).encode()
        seen.add(blake2s(text, key=self.salt, digest_size=16).digest())
        self.distinct[report.transport] = len(seen)

    def answer(self):
        return {"id": self.id, "state": self.state, "inputs": [
            {"input": entry.name, "state": entry.state, "reason": entry.reason}
            for entry in self.inputs]}


class ReconMode:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._survey: _Survey | None = None
        self._refused = None
        self._serials: dict[str, set[str]] = {}
        self._last_stem = ""
        self._stem_suffix = 0
        self._closed = False

    def _drive_running(self):
        drive = self._ctx.service("drive")
        if drive is not None:
            state = drive.state() if hasattr(drive, "state") else drive.status()
            if isinstance(state, dict) and (state.get("running") or state.get("state") in ("running", "waiting", "stopping")):
                return True
        watch = self._ctx.service("alert_watch")
        return watch is not None and getattr(watch, "_session", None) is not None

    def _new_id(self, full):
        stem = "recon_" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self._stem_suffix = self._stem_suffix + 1 if stem == self._last_stem else 0
        self._last_stem = stem
        if self._stem_suffix:
            stem += f"-{self._stem_suffix}"
        return stem + "_full" * full

    def start(self, plan: Plan) -> dict:
        """Start a survey and wait for its first input, at most ten seconds. One that is still
        `starting` then goes on by itself under the id given here."""
        said = self.admit(plan)
        return self.settled(said["id"]) if said["ok"] else said

    def admit(self, plan: Plan, stopped=None) -> dict:
        """Take the plan and start its thread. A caller that holds a lock for the admission
        frees it before it waits in `settled`. *stopped* says whether STOP ALL was pressed since
        the caller was asked, so that work done before this call hides no press."""
        stopped = stopped or self._ctx.admit()
        if self._drive_running():
            return _no("Stop and save the drive before starting Recon.")
        loaded = self._ctx.load_settings()
        settings = loaded.get("alerts", {}) if isinstance(loaded, dict) else {}
        ports = {*plan.boards, *plan.detectors}
        serials = [(device.port, device.serial_number)
                   for device in self._ctx.device_manager.list_connected()
                   if device.port in ports and device.serial_number] if ports else []
        with self._changed:
            if self._closed:
                return _no("The application is closing.")
            if self.running():
                return _no(BUSY)
            survey = _Survey(self._ctx, self._new_id(plan.full_log), plan, settings, self._survey,
                             stopped)
            if not survey.inputs:
                return _no("Choose at least one input.")
            # STOP ALL tells a survey that is there. This one is not there yet.
            with stop_gate.beginning(stopped) as late:
                if late:
                    return _no(safety.STOPPED_FIRST.format("survey"))
                for port, serial in serials:
                    self._serials.setdefault(port, set()).add(serial)
                self._survey = survey
                self._refused = None
            survey.worker = threading.Thread(target=self._run, args=(survey,),
                                             name="recon-survey", daemon=True)
            try:
                survey.worker.start()
            except RuntimeError:
                self._survey = survey.previous
                raise
            return {"ok": True, "reason": "", "id": survey.id}

    def settled(self, id: str) -> dict:
        def starting():
            survey = self._survey
            return survey is not None and survey.id == id and survey.state == "starting"

        with self._changed:
            self._changed.wait_for(lambda: not starting(), WAIT_SECONDS)
            if self._refused and self._refused["id"] == id:
                return _no(" ".join(dict.fromkeys(row["reason"] for row in self._refused["inputs"])))
            survey = self._survey
            if survey is not None and survey.id == id and survey.started is None and survey.why == "itself":
                return _no("Recon stopped by itself.")
            return {"ok": True, "reason": "", "id": id}

    def _run(self, survey):
        subscriptions = []
        try:
            for channel in ("observation", "frame", "detector"):
                subscriptions.append(self._ctx.hub.subscribe(
                    channel, lambda item, channel=channel: self._offer(survey, channel, item)))
            for source in survey.sources:
                # The count of STOP ALL goes up before the services are told one by one.
                if survey.stopped():
                    self._ask(survey, "stop_all")
                if survey.halt.is_set():
                    break
                self._settle(survey, self._asked(source, lambda source=source: source.start(survey.stopped),
                                                 "refused", "This input could not start."))
            self._listen(survey)
        except Exception:
            log.exception("The survey %s stopped by itself", survey.id)
            with self._changed:
                survey.why = survey.why or "itself"
        finally:
            self._finish(survey, subscriptions)

    def _asked(self, source, ask, state, words):
        """One input that raises must not end the others."""
        try:
            return ask()
        except Exception:
            log.exception("A survey input failed")
            return _all(source.inputs, state, words)

    def _settle(self, survey, looks):
        """Take over what the sources said, and begin when the first input runs."""
        begins = False
        with self._changed:
            now = time.time()
            for entry, look in looks.items():
                # What refused never ran, so it is not lost, and what another session runs is not
                # this survey's. Only a node is sent its plan and start again.
                if entry.state == "refused" and (entry.kind != "node" or look.state == "lost"):
                    continue
                if look.state == "lost" and entry.state != "lost":
                    entry.lost_at, entry.back_at = now, None
                elif look.state == "running":
                    if entry.since is None:
                        entry.since = time.monotonic()
                    if entry.lost_at and not entry.back_at:
                        entry.back_at = now
                entry.state, entry.reason = look.state, look.reason
                entry.about = look.about or entry.about
            if survey.started is None and not survey.halt.is_set() and any(
                    entry.state == "running" for entry in looks):
                with stop_gate.beginning(survey.stopped) as late:
                    if not late:
                        begins = True
                        survey.started = now
                        survey.state = "running"
                        survey.previous = None
                        if survey.plan.minutes is not None:
                            survey.ends = now + survey.plan.minutes * 60
                            survey.limit = time.monotonic() + survey.plan.minutes * 60
            self._changed.notify_all()
        if begins:
            survey.log.mark("start", time_utc=now)

    def _listen(self, survey):
        look = time.monotonic() + LOOK_SECONDS
        while not survey.halt.is_set() and not self._hopeless(survey):
            # STOP ALL can pass over a service that is still busy with the stop before it.
            if survey.stopped():
                self._ask(survey, "stop_all")
                return
            now = time.monotonic()
            if survey.limit is not None and now >= survey.limit:
                self._ask(survey, "limit")
                return
            if now >= look:
                for source in survey.sources:
                    self._settle(survey, self._asked(source, source.look, "lost",
                                                     "This input could not be read."))
                look = time.monotonic() + LOOK_SECONDS
                continue
            self._take(survey, 0.2)

    def _hopeless(self, survey):
        """Whether no input can come back. A lost board, detector or node can."""
        def gone():
            return all(entry.state == "refused" or entry.state == "lost" and entry.kind in _RADIOS
                       for entry in survey.inputs)

        if not gone():
            return False
        # STOP ALL tells each source by itself. One that was told first must not make the
        # survey say that its input died.
        if survey.started is not None and not survey.halt.wait(0.5):
            self._ask(survey, "stop_all" if survey.stopped() else "no_input")
        return True

    def _take(self, survey, timeout):
        try:
            entry, channel, item = survey.pending.get(timeout=timeout) if timeout else (
                survey.pending.get_nowait())
        except queue.Empty:
            return False
        try:
            with self._lock:
                survey.observations += 1
                entry.count()
            self._process(survey, channel, item)
        except Exception:
            with self._lock:
                survey.unread += 1
            if survey.unread == 1:
                log.exception("A report could not be read. Later ones are only counted")
        finally:
            survey.pending.task_done()
        return True

    def _finish(self, survey, subscriptions):
        try:
            with self._changed:
                if survey.state == "running" or survey.halt.is_set():
                    survey.state = "stopping"
                self._changed.notify_all()
            self._release(survey)
            for unsubscribe in subscriptions:
                unsubscribe()
            while self._take(survey, 0):
                pass
        except Exception:
            log.exception("The survey %s did not end cleanly", survey.id)
        finally:
            ended = time.time()
            if survey.started is not None:
                survey.log.mark("end", time_utc=ended, why=survey.why or "itself")
            with self._changed:
                survey.ended = ended
                survey.why = survey.why or "itself"
                survey.state = "ended"
                survey.forget_addresses()
                if (survey.started is None and not survey.halt.is_set()
                        and all(entry.state in ("refused", "unconfirmed") for entry in survey.inputs)):
                    self._refused = {"id": survey.id, "at": ended, "inputs": [
                        {"input": entry.name, "reason": entry.reason} for entry in survey.inputs]}
                    # One that is owed a stop stays, so that it can be asked again.
                    if all(entry.state == "refused" for entry in survey.inputs):
                        self._survey = survey.previous
                survey.previous = None
                self._changed.notify_all()

    def _release(self, survey):
        for source in reversed(survey.sources):
            if not source.begun:
                with self._changed:
                    for entry in source.inputs:
                        if entry.state == "starting":
                            entry.state, entry.reason = "released", "It was not started."
                continue
            looks = self._asked(source, source.stop, "unconfirmed", "The stop failed.")
            with self._changed:
                for entry, look in looks.items():
                    if entry.state != "refused":
                        entry.state, entry.reason = look.state, look.reason
                    elif entry.kind == "node" and look.state == "unconfirmed":
                        # A node that refused a start or a later plan may still scan.
                        entry.state, entry.reason = look.state, f"{entry.reason} {look.reason}"
                self._changed.notify_all()

    def _ask_again(self, survey):
        try:
            for source in survey.sources:
                if any(entry.state == "unconfirmed" for entry in source.inputs):
                    looks = self._asked(source, source.again, "unconfirmed", "The stop failed.")
                    with self._changed:
                        for entry, look in looks.items():
                            if entry.state == "unconfirmed":
                                entry.state, entry.reason = look.state, look.reason
        finally:
            with self._changed:
                survey.state = "ended"
                self._changed.notify_all()

    def _ask(self, survey, why):
        with self._changed:
            if survey.state in ("starting", "running"):
                survey.why = why
                survey.state = "stopping"
                survey.halt.set()
                self._changed.notify_all()

    def _offer(self, survey, channel, item):
        if (channel == "detector" and item.transport == "drone-mesh"
                and item.session_id != survey.id):
            return
        entry = survey.owner(item.sources if channel == "detector" else (item.source,))
        if entry is None:
            return
        try:
            survey.pending.put_nowait((entry, channel, item))
        except queue.Full:
            with self._lock:
                survey.lost += 1

    def _process(self, survey, channel, item):
        if channel == "detector":
            report = _Report(
                item.transport, item.key, "", item.name, item.rssi_peak, item.time_utc,
                item.sources[0], item.receiver,
                [Verdict(item.category, item.label, item.confidence, "; ".join(item.evidence), item.vendor)])
        elif channel == "frame":
            report = _Report("wifi", item.address, "", "", item.rssi, item.heard_at, item.source,
                             self._place(item.heard_at), classify_frame(item),
                             channel=item.channel, frequency=item.frequency_mhz)
        else:
            place = ({"lat": item.lat, "lon": item.lon} if item.lat is not None
                     else self._place(item.heard_at))
            report = _Report(
                item.kind, item.address, item.address_type, item.name, item.rssi, item.heard_at,
                item.source, place, classify_wifi(item) if item.kind == "wifi" else classify_ble(item),
                item.auth, item.channel, item.frequency_mhz, item.band)
        if not report.address:
            with self._lock:
                survey.unaddressed += 1
            return
        self._consider(survey, report)

    def _place(self, heard_at):
        # A detector's report gets no place: its key names a port and a category, so two
        # devices far apart would read as one that follows.
        position = self._ctx.service("position")
        fix = position.nearest(heard_at) if position is not None else None
        return {"lat": fix.lat, "lon": fix.lon} if freshness(fix, heard_at) == "fresh" else None

    def _consider(self, survey, report):
        verdict = max(report.verdicts, key=lambda hit: GRADES[hit.confidence]) if report.verdicts else None
        categories = survey.settings.get("recon_categories")
        enabled = set(categories) & _RECON_CATEGORIES if isinstance(categories, list) else _DEFAULT_CATEGORIES
        display_min = GRADES.get(survey.settings.get("recon_display_min", "low"), 1)
        alert_min = GRADES.get(survey.settings.get("recon_alert_min", "medium"), 2)
        transport, address, heard_at, receiver = (
            report.transport, report.address, report.heard_at, report.receiver)
        with self._lock:
            survey.transports.add(transport)
            if transport not in INPUT_KEYED:
                survey.count_address(report)
            key = (transport, report.address_type, address)
            old = survey.rows.get(key)
            if old and old["confidence"] != "none" and (verdict is None or GRADES[verdict.confidence] < GRADES[old["confidence"]]):
                verdict = Verdict(old["category"], old["label"], old["confidence"], "; ".join(old["evidence"]), old["vendor"])
            grade = GRADES[verdict.confidence] if verdict else 0
            flagged = bool(verdict and verdict.category in enabled and grade >= display_min)
            previous_seen = old["last_seen"] if old else None
            previous_alert = old["alerted_at"] if old else None
            changed = bool(old and verdict and (old["category"], old["confidence"]) != (verdict.category, verdict.confidence))
            places = old["places"] if old else LiveRing(30)
            if receiver is not None and not (verdict and "hint only" in verdict.evidence.casefold()):
                earlier = places.items()
                if not earlier or heard_at - earlier[len(earlier) - 1]["at"] >= 60:
                    places.add({"at": heard_at, "lat": receiver["lat"], "lon": receiver["lon"]})
            points = places.items()
            follow = bool(flagged and len(points) >= 3 and points[len(points) - 1]["at"] - points[0]["at"] >= 600
                          and any(_meters(points[0], point) >= 800 for point in points[1:]))
            follow_started = follow and not (old and old["follow"])
            # A frame says nothing of these, and must not blank what a listing said.
            kept = old or {"security": "", "band": "", "channel": None, "frequency_mhz": None}
            row = {
                "key": f"{transport}:{report.address_type}:{address}", "transport": transport, "address": address,
                "address_type": report.address_type, "name": report.name or (old["name"] if old else ""),
                "first_seen": old["first_seen"] if old else heard_at, "last_seen": heard_at,
                "count": old["count"] + 1 if old else 1, "rssi": report.rssi,
                "best_rssi": max((v for v in (report.rssi, old["best_rssi"] if old else None) if v is not None), default=None),
                "category": verdict.category if verdict else "", "confidence": verdict.confidence if verdict else "none",
                "label": verdict.label if verdict else "Unclassified", "evidence": (verdict.evidence,) if verdict else (),
                "vendor": verdict.vendor if verdict else "", "flagged": flagged,
                "security": report.security or kept["security"], "channel": report.channel or kept["channel"],
                "frequency_mhz": report.frequency or kept["frequency_mhz"], "band": report.band or kept["band"],
                "source": report.source, "receiver": receiver, "alerted_at": previous_alert,
                "logged_at": old["logged_at"] if old else None,
                "places": places, "follow": follow,
            }
            survey.rows.put(key, row)
            if not flagged:
                return
            should_alert = follow_started or (grade >= alert_min and (previous_alert is None or
                previous_seen is not None and heard_at - previous_seen >= 900))
            should_log = changed or should_alert or row["logged_at"] is None or heard_at - row["logged_at"] >= 30
            if not should_log:
                return
            survey.sequence += 1
            alert = Alert(
                id=f"recon-{survey.id}-{survey.sequence}", time_utc=heard_at, category=verdict.category,
                label=verdict.label, confidence=verdict.confidence,
                evidence=(verdict.evidence, "Possible co-travel; identity and intent unknown") if follow_started else (verdict.evidence,),
                transport=transport, key=address, name=row["name"], vendor=verdict.vendor,
                rssi_peak=row["best_rssi"], count=row["count"], first_seen=row["first_seen"],
                last_seen=heard_at, sources=(report.source,) if report.source is not None else (),
                receiver=receiver, priority=grade, state="new", incident="", session_id=None,
            )
            if should_alert:
                row["alerted_at"] = heard_at
                survey.history.add(alert)
                survey.alerts += 1
        # Neither a listener nor a slow disk may hold up a reader of the state.
        if should_alert:
            self._ctx.hub.publish("alert", alert)
        if survey.log.append(alert):
            with self._lock:
                row["logged_at"] = heard_at

    def stop(self) -> dict:
        return self._end("person")

    def _end(self, why):
        with self._changed:
            survey = self._survey
            if survey is None:
                return {"id": "", "state": "idle", "inputs": []}
            if survey.state in ("starting", "running"):
                self._ask(survey, why)
            elif survey.state == "stopping":
                if why == "person":
                    return survey.answer()
                if why == "stop_all" and survey.why == "no_input":
                    survey.why = why
            elif any(entry.state == "unconfirmed" for entry in survey.inputs):
                survey.state = "stopping"
                survey.worker = threading.Thread(target=self._ask_again, args=(survey,),
                                                 name="recon-release", daemon=True)
                survey.worker.start()
            else:
                return {"id": "", "state": survey.state, "inputs": []}
            if survey.worker is not threading.current_thread():
                self._changed.wait_for(lambda: survey.state != "stopping", WAIT_SECONDS)
            return survey.answer()

    def state(self) -> dict:
        with self._lock:
            survey = self._survey
            if survey is None:
                return {
                    "ok": True, "running": False, "id": "", "state": "idle", "started": None, "ended": None,
                    "ends": None, "why": "", "refused": self._refused, "inputs": [], "rules": {},
                    "devices": 0, "heard_now": 0, "flagged": 0, "flagged_now": 0, "distinct": {},
                    "transports": {}, "observations": 0, "alerts": 0, "lost": 0, "unread": 0,
                    "unaddressed": 0, "retired": 0, "history_dropped": 0, "logged": 0, "log_errors": 0,
                    "log_error": "", "low_space": 0, "log": "", "history": [],
                }
            rows = survey.rows.rows()
            now = time.time()
            live = survey.state in LIVE
            transports = {key: {"listed": 0, "flagged": 0} for key in sorted(survey.transports)}
            for row in rows:
                held = transports[row["transport"]]
                held["listed"] += 1
                held["flagged"] += row["flagged"]
            return {
                "ok": True, "running": live, "id": survey.id, "state": survey.state,
                "started": survey.started, "ended": survey.ended, "ends": survey.ends, "why": survey.why,
                "refused": self._refused, "inputs": [entry.to_json(live) for entry in survey.inputs],
                "rules": {key: survey.settings[key] for key in
                          ("recon_categories", "recon_display_min", "recon_alert_min") if key in survey.settings},
                "devices": len(rows), "heard_now": sum(now - row["last_seen"] <= 60 for row in rows),
                "flagged": sum(row["flagged"] for row in rows),
                "flagged_now": sum(row["flagged"] and now - row["last_seen"] <= 60 for row in rows),
                "distinct": dict(survey.distinct), "transports": transports,
                "observations": survey.observations, "alerts": survey.alerts, "lost": survey.lost,
                "unread": survey.unread, "unaddressed": survey.unaddressed, "retired": survey.rows.retired,
                "history_dropped": survey.history.dropped, "logged": survey.log.saved,
                "log_errors": survey.log.errors, "log_error": survey.log.last_error,
                "low_space": survey.log.dropped,
                "log": survey.log.path.name if survey.started is not None else "",
                "history": [alert.to_json() for alert in reversed(survey.history.items())],
            }

    def devices(self, view="flagged", sort="threat", limit=100):
        with self._lock:
            rows = self._rows()
            if view == "flagged":
                rows = [row for row in rows if row["flagged"]]
            if sort == "signal":
                rows.sort(key=lambda row: (row["rssi"] is not None, row["rssi"] or -128), reverse=True)
            elif sort == "recent":
                rows.sort(key=lambda row: row["last_seen"], reverse=True)
            else:
                now = time.time()
                rows.sort(key=lambda row: (now - row["last_seen"] <= 60, row["flagged"],
                                           GRADES[row["confidence"]], row["rssi"] or -128), reverse=True)
            return [self._public(row) for row in rows[:max(0, min(int(limit), 500))]]

    def detail(self, key):
        with self._lock:
            for row in self._rows():
                if row["key"] == key:
                    return self._public(row)
            return None

    @staticmethod
    def _public(row):
        return {key: value for key, value in row.items() if key not in ("source", "places")} | {
            "sources": [row["source"].to_json()] if row["source"] is not None else [],
            "places": row["places"].items(),
        }

    def _rows(self):
        return self._survey.rows.rows() if self._survey is not None else []

    def serials(self) -> dict[str, set[str]]:
        """The serial numbers of the boards given to a survey since the app started, by port, for
        a view that must hide them. A board can leave the app while its port still stands here."""
        with self._lock:
            return {port: set(serials) for port, serials in self._serials.items()}

    def running(self) -> bool:
        """Whether a survey is on, from its admission until the last input has answered. Takes
        no lock, for what STOP ALL says."""
        survey = self._survey
        return survey is not None and survey.state in LIVE

    def cancel_all(self):
        self._end("stop_all")

    def close(self):
        with self._lock:
            self._closed = True
        self._end("closed")


def _no(reason):
    return {"ok": False, "reason": reason, "id": ""}


def build(ctx):
    return ReconMode(ctx)
