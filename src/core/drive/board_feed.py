"""Forward parsed board sightings to the field hub."""

from threading import Condition, Lock, RLock
from time import monotonic
from uuid import uuid4

from src.core import safety
from src.core.field.alert import Alert
from src.core.field.codec import identifier, sequence
from src.core.field.observation import Observation
from src.core.observe.feed import AtClose, Heard
from src.core.stop_order import Admission
from src.protocols.dragon_detector import NAME as DRAGON
from src.protocols.drone_mesh import DroneFound, DroneSource
from src.protocols.events import ApListed, ApSeen, BleReport, BleSeen, ClientSeen, rssi_of
from src.protocols.quartermaster_node import NAME as QUARTERMASTER

MAILBOX_SIZE = 2048
DRAIN_SECONDS = 5.0
STILL_STOPPING = "Board input is still stopping."


class BoardsUnavailable(ValueError):
    """No requested reader is connected."""


def selected_ports(options):
    if not options:
        return None
    if options.keys() != {"ports"}:
        raise ValueError("Expected board ports.")
    ports = sequence(identifier, 64)(options["ports"])
    if not ports or len(set(ports)) != len(ports):
        raise ValueError("Choose one or more distinct boards.")
    return ports


def session_ports(session):
    return tuple(ref.id for ref in session.sources if ref.family == "board" and ref.via == "boards")


def _observation(event: ApSeen | ClientSeen | BleSeen | BleReport, heard: Heard,
                 session_id: str | None) -> Observation:
    row = dict(address_type="", name="", auth="", band="", rcois="", rssi=event.rssi,
               rssi_estimated=False, heard_at=heard.wall, received_at=heard.wall,
               source=dict(family="board", id=heard.port, via="", hops=None, air=False),
               session_id=session_id)
    if isinstance(event, ApSeen):
        row.update(kind="wifi", address=event.address, channel=event.channel,
                   name="" if event.name_incomplete else event.name or "",
                   auth=event.auth, band=event.band)
    elif isinstance(event, ClientSeen):
        row.update(kind="wifi", address=event.address, channel=event.channel)
    elif isinstance(event, BleSeen):
        label = None if event.label_incomplete else event.label or None
        name = None if event.name_incomplete else event.name
        row.update(kind="ble", address=event.address, label=label, name=name or label or "",
                   name_hex=event.name_hex, mfgr_id=event.company)
        if event.address_type in ("public", "random"):
            row["address_type"] = event.address_type
    else:
        label = None if event.label_truncated or len(event.label) > 64 else event.label
        row.update(kind="ble", label=label, name=label or "")
    return Observation.from_json(row)


def _detector(event: DroneFound, heard: Heard, session_id: str) -> Alert | None:
    if heard.firmware != "drone-mesh":
        return None
    if event.source is DroneSource.MESH and event.rssi is None:
        return None  # A Pilot line continues the preceding Drone report.
    signal = rssi_of(event.rssi)
    if event.source is DroneSource.USB and signal == 0:
        signal = None  # USB also uses zero for a missing reading.
    decoded = bool(event.basic_id) or event.has_drone_location
    row = dict(
        id="drone-" + uuid4().hex, transport="drone-mesh", category="drone", label="Drone",
        key=heard.port + ":drone", session_id=session_id, count=1, rssi_peak=signal,
        sources=[dict(family="board", id=heard.port, via="", hops=None, air=False)],
        time_utc=heard.wall, first_seen=heard.wall, last_seen=heard.wall,
        confidence="high" if decoded else "medium", priority=3 if decoded else 2,
        evidence=["Remote ID reported by the detector board. "
                  "Identity and position are self-reported."],
        name="", vendor="", incident="", receiver=None, state="new",
    )
    return Alert.from_json(row)


class _Run:
    def __init__(self, hub, session_id, ports):
        self.hub = hub
        self.session_id = session_id
        self.ports = ports
        self.dropped = 0
        self.decided = 0
        self.gate = Condition()
        self.publishing = False
        self.stop_lock = Lock()
        self.stop_requests = 0
        self.stopped = False
        self.lost = None
        self.unsettled = False
        self.listening = None

    def listen(self, feed) -> None:
        kinds = (ApSeen, ApListed, ClientSeen, BleSeen, BleReport)
        if self.session_id is not None:
            kinds += (DroneFound,)
        self.listening = feed.on(self.observe, *kinds,
                                 name="drive road", queue=MAILBOX_SIZE, at_close=AtClose.DRAIN,
                                 ports=None if self.ports is None else frozenset(self.ports),
                                 exclude_firmware=frozenset((DRAGON, QUARTERMASTER)),
                                 exclude_rogue=True)

    def observe(self, event, heard):
        item = None
        dropped = isinstance(event, ApListed)
        try:
            if isinstance(event, DroneFound):
                channel = "detector"
                item = _detector(event, heard, self.session_id)
            elif not dropped:
                channel = "observation"
                item = _observation(event, heard, self.session_id)
        except (ValueError, TypeError):
            dropped = True
        with self.gate:
            if self.stopped:
                return
            self.decided += 1
            if dropped:
                self.dropped += 1
            if item is None:
                return
            self.publishing = True
        try:
            self.hub.publish(channel, item)
        finally:
            with self.gate:
                self.publishing = False
                self.gate.notify_all()

    def stop(self):
        with self.stop_lock:
            if self.lost is not None:
                return
            deadline = monotonic() + DRAIN_SECONDS
            closing = self.listening.close(DRAIN_SECONDS)
            with self.gate:
                self.stopped = True
                # A handoff has already used its decision. Only the recorder knows
                # whether it was saved, so a timeout adds uncertainty but no loss.
                self.unsettled = not self.gate.wait_for(
                    lambda: not self.publishing, timeout=max(0, deadline - monotonic()))
            state = self.listening.state()
            self.lost = state.dropped + state.late + closing.lost + (state.calls - self.decided)

    def status(self, running):
        lost = self.lost
        if lost is None:
            state = self.listening.state()
            lost = state.dropped + state.late
        settling = self.unsettled and self.publishing
        return dict(ok=not settling,
                    reason="A board row was still being saved." if settling else "",
                    running=running, session_id=self.session_id if running else None,
                    dropped=self.dropped, ports=self.ports if running else None,
                    lost=lost, settling=settling)


class BoardSource:
    def __init__(self, ingestor, hub, devices=None):
        self._ingestor = ingestor
        self._hub = hub
        self._devices = devices
        self._lock = RLock()
        self._run = None

    def connected(self):
        if self._devices is None or self._ingestor is None:
            return []
        ports = []
        parser_for = getattr(self._ingestor, "parser_for", None)
        for device in self._devices.list_connected():
            try:
                port = identifier(device.port)
            except ValueError:
                continue
            if parser_for:
                parser = parser_for(port)
                if parser is None or getattr(parser, "protocol_name", "") == DRAGON:
                    continue
            ports.append(port)
        return ports

    def status(self) -> dict:
        with self._lock:
            run = self._run
            if run is not None:
                said = run.status(run.stop_requests == 0)
                if run.stop_requests and run.lost is None:
                    # A drive asks this before it makes its session.
                    said.update(busy=True, reason=STILL_STOPPING)
                return said
            available = self._ingestor is not None
            return dict(ok=available, reason="" if available else "Board input unavailable.",
                        running=False, session_id=None, dropped=0, ports=None,
                        lost=0, settling=False)

    def start(self, session_id: str | None, request: dict, *,
              stopped: Admission | None = None) -> dict:
        selected = selected_ports(request)
        with self._lock:
            previous = self._run
            if previous is not None and previous.lost is None:
                if previous.stop_requests:
                    return dict(ok=False, reason=STILL_STOPPING)
                return previous.status(True)
            if self._ingestor is not None:
                started = None
                if selected is not None:
                    connected = set(self.connected())
                    started = tuple(port for port in selected if port in connected)
                    if not started:
                        return dict(ok=False, reason="None of the selected boards is available.")
                run = self._run = _Run(self._hub, session_id, started)
                try:
                    # Asked once STOP ALL can find the run: a press then sees it, or is seen here.
                    if stopped is not None and stopped():
                        self._run = previous
                        return dict(ok=False, stopped=True,
                                    reason=safety.STOPPED_FIRST.format("board feed"))
                    run.listen(self._ingestor.feed)
                except BaseException:
                    self._run = previous
                    raise
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            run = self._run
            if run is None or run.lost is not None:
                return self.status()
            run.stop_requests += 1
        try:
            run.stop()
        except RuntimeError:
            # A reader cannot close itself. Keep any other caller's stop in force.
            with self._lock:
                run.stop_requests -= 1
            raise
        return run.status(False)

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        run = self._run
        return run is not None and run.stop_requests == 0

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        self.stop()


def build(ctx) -> BoardSource:
    return BoardSource(ctx.ingestor, ctx.hub, getattr(ctx, "device_manager", None))
