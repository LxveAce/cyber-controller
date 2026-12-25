"""Forward parsed board sightings to the field hub."""

from threading import RLock

from src.core.field.codec import identifier, sequence
from src.core.field.observation import Observation
from src.core.observe.feed import AtClose, Heard
from src.protocols.dragon_detector import NAME as DRAGON
from src.protocols.events import ApSeen, BleReport, BleSeen, ClientSeen
from src.protocols.quartermaster_node import NAME as QUARTERMASTER

MAILBOX_SIZE = 2048
DRAIN_SECONDS = 5.0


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
                   mfgr_id=event.company)
        if event.address_type in ("public", "random"):
            row["address_type"] = event.address_type
    else:
        label = None if event.label_truncated or len(event.label) > 64 else event.label
        row.update(kind="ble", label=label, name=label or "")
    return Observation.from_json(row)


class _Run:
    def __init__(self, feed, hub, session_id, ports):
        self.hub = hub
        self.session_id = session_id
        self.ports = ports
        self.dropped = 0
        self.listening = feed.on(self.observe, ApSeen, ClientSeen, BleSeen, BleReport,
                                 name="drive road", queue=MAILBOX_SIZE, at_close=AtClose.DRAIN)

    def observe(self, event, heard):
        if self.ports is not None and heard.port not in self.ports:
            return
        if heard.firmware in (DRAGON, QUARTERMASTER):
            return
        if isinstance(event, ApSeen) and event.rogue:
            return
        try:
            item = _observation(event, heard, self.session_id)
        except (ValueError, TypeError):
            self.dropped += 1
            return
        self.hub.publish("observation", item)


class BoardSource:
    def __init__(self, ingestor, hub, devices=None):
        self._ingestor = ingestor
        self._hub = hub
        self._devices = devices
        self._lock = RLock()
        self._active = None
        self._last = None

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
            available = self._ingestor is not None
            run = self._active
            last = run or self._last
            return dict(ok=available, reason="" if available else "Board input unavailable.",
                        running=run is not None, session_id=run.session_id if run else None,
                        dropped=last.dropped if last else 0, ports=run.ports if run else None)

    def start(self, session_id: str | None, request: dict) -> dict:
        selected = selected_ports(request)
        with self._lock:
            if self._ingestor is not None and self._active is None:
                started = None
                if selected is not None:
                    connected = set(self.connected())
                    started = tuple(port for port in selected if port in connected)
                    if not started:
                        return dict(ok=False, reason="None of the selected boards is available.")
                self._active = _Run(self._ingestor.feed, self._hub, session_id, started)
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            run = self._active
            if run is not None:
                self._last = run
                self._active = None
        if run is not None:
            run.listening.close(DRAIN_SECONDS)
        return self.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._active is not None

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        self.stop()


def build(ctx) -> BoardSource:
    return BoardSource(ctx.ingestor, ctx.hub, getattr(ctx, "device_manager", None))
