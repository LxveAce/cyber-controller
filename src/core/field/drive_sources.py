"""Inputs a drive can request and the field events they publish."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from . import streams
from .aircraft import Aircraft
from .alert import Alert
from .codec import boolean
from .drive import DriveSession
from .hub import OTHER_CHANNELS
from .mesh import MeshPacket, MeshPeer
from .observation import FrameEvent, Observation
from .source import SourceRef


@dataclass(frozen=True)
class Feed:
    channel: str
    record: type
    keeps: streams.Stream | streams.Table | None = None
    counts: str | Callable[[object], str] | None = None

    def keys(self) -> tuple[str, ...]:
        if isinstance(self.counts, str):
            return (self.counts,)
        if callable(self.counts) and self.keeps is not None:
            return self.keeps.layers
        return ()


@dataclass(frozen=True)
class DriveSourceSpec:
    name: str
    service: str
    families: tuple[str, ...]
    prefs: tuple[str, ...]
    options: frozenset[str]
    feeds: tuple[Feed, ...]
    inputs: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    hardware: bool = True
    chosen: Callable[[Mapping, Mapping], dict | None] | None = None
    refs: Callable[[str, Mapping], Iterable[SourceRef]] | None = None
    resumed: Callable[[tuple[SourceRef, ...]], dict | None] | None = None
    started: Callable[[object, Mapping], None] | None = None
    available: Callable[[object, Mapping], None] | None = None
    review: tuple[str, object] | None = None
    country_pattern: str | None = None
    # For an input that someone else can stop first, or take over, before the drive ends.
    stop: Callable[[object, DriveSession], dict] | None = None


def _host(request, saved):
    settings = dict(saved)
    settings.update((k, v) for k, v in request.items() if k in HOST.prefs)
    for key in HOST.inputs:
        settings[key] = boolean(settings.get(key, key == "wifi"))
    if not any(settings[key] for key in HOST.inputs):
        raise ValueError("Choose a host radio input.")
    return settings


def _host_refs(name, settings):
    for key, family in HOST.inputs.items():
        if settings[key]:
            yield SourceRef(family, name)


def _host_resume(refs):
    present = {ref.family for ref in refs}
    if present.intersection(HOST.families):
        return {key: family in present for key, family in HOST.inputs.items()}
    return None


def _host_stop(service, session):
    ble = any(ref.family == HOST.inputs["ble"] for ref in session.sources)
    return service.stop_session(session.id, ble=ble)


def _boards(request, saved):
    from src.core.drive.board_feed import selected_ports

    ports = selected_ports(request)
    return {"ports": ports} if ports else None


def _board_refs(name, settings):
    if settings:
        for port in settings["ports"]:
            yield SourceRef(BOARDS.families[0], port, via=name)
    else:
        yield SourceRef(BOARDS.families[0], name)


def _board_resume(refs):
    own = [ref for ref in refs if ref.family in BOARDS.families]
    if not own:
        return None
    ports = tuple(ref.id for ref in own if ref.via == BOARDS.name)
    return {"ports": ports} if ports else {}


def _connected(service, settings):
    from src.core.drive.board_feed import BoardsUnavailable

    ports = settings.get("ports")
    if ports and set(ports).isdisjoint(service.connected()):
        raise BoardsUnavailable("Start failed. None of the selected boards is available.")


def _started(recorder, result):
    if hasattr(recorder, "started_ports"):
        recorder.started_ports = result["ports"]


def _kind(row):
    return row.kind


_INPUTS = MappingProxyType({"wifi": "host_wifi", "ble": "host_ble", "deep_scan": "deepscan"})
_OBSERVATION = Feed("observation", Observation, streams.OBSERVATIONS, _kind)
HOST = DriveSourceSpec(
    "hostradio", "hostradio", tuple(_INPUTS.values()),
    (*_INPUTS, "deep_scan_plan", "deep_scan_adapter", "wifi_adapters", "wifi_bands",
     "wifi_pause", "min_rssi", "ble_source", "ble_random", "ble_interval"),
    frozenset((*_INPUTS, "deep_scan_plan", "wifi_pause", "min_rssi", "wifi_bands", "ble_random",
               "ble_interval", "log_hidden", "power_guard", "direct_scan")),
    (_OBSERVATION, Feed("frame", FrameEvent)), inputs=_INPUTS,
    chosen=_host, refs=_host_refs, resumed=_host_resume, review=("log_hidden", True),
    stop=_host_stop,
)
BOARDS = DriveSourceSpec(
    "boards", "boards", ("board",), (), frozenset(), (_OBSERVATION,),
    chosen=_boards, refs=_board_refs, resumed=_board_resume, started=_started, available=_connected,
)
_SCANNERS = ("country", "bands", "ble")
_AIRCRAFT = ("source", "max_range_km")
_LORA = ("country", "networks", "lorawan")
DRIVE_SOURCES: tuple[DriveSourceSpec, ...] = (
    HOST, BOARDS,
    DriveSourceSpec("scanners", "scanners", ("qm_node",), _SCANNERS, frozenset(_SCANNERS),
                    (_OBSERVATION,), review=("country", "US"), country_pattern="[A-Z]{2}|01"),
    DriveSourceSpec("aircraft", "aircraft", ("aircraft",), _AIRCRAFT, frozenset(_AIRCRAFT),
                    (Feed("aircraft", Aircraft, streams.AIRCRAFT, "aircraft"),)),
    DriveSourceSpec("lora", "lora", ("lora",), _LORA, frozenset(_LORA),
                    (Feed("mesh_node", MeshPeer, streams.MESH_NODES, "mesh"),
                     Feed("mesh_packet", MeshPacket, streams.MESH_PACKETS)),
                    review=("country", ""), country_pattern="(?:[A-Z]{2})?"),
)
OTHER_FAMILIES = ("qm_file", "import", "sdr", "dragon")
WATCH = "alert_watch"
ALERT = Feed("alert", Alert, streams.ALERTS, "alerts")


def source(name: str) -> DriveSourceSpec:
    for spec in DRIVE_SOURCES:
        if spec.name == name:
            return spec
    raise KeyError(name)


def names() -> tuple[str, ...]:
    return tuple(spec.name for spec in DRIVE_SOURCES)


def families() -> frozenset[str]:
    return frozenset(OTHER_FAMILIES).union(*(spec.families for spec in DRIVE_SOURCES))


def reviewed() -> tuple[DriveSourceSpec, ...]:
    specs = (spec for spec in DRIVE_SOURCES if spec.review)
    return tuple(sorted(specs, key=lambda spec: spec.country_pattern is None))


def source_of(family: str) -> DriveSourceSpec | None:
    return next((spec for spec in DRIVE_SOURCES if family in spec.families), None)


def _feeds():
    for spec in DRIVE_SOURCES:
        yield from spec.feeds


def channels() -> Mapping[str, type]:
    return {feed.channel: feed.record for feed in _feeds()}


def count_keys() -> frozenset[str]:
    return frozenset(key for feed in (*_feeds(), ALERT) for key in feed.keys())


def check() -> None:
    if len(set(names())) != len(DRIVE_SOURCES):
        raise ValueError("duplicate drive source")
    owned = set(OTHER_FAMILIES)
    for spec in DRIVE_SOURCES:
        if owned.intersection(spec.families):
            raise ValueError(f"duplicate source family for {spec.name}")
        owned.update(spec.families)
    records = dict(OTHER_CHANNELS)
    counts = {}
    for feed in (*_feeds(), ALERT):
        if records.setdefault(feed.channel, feed.record) is not feed.record:
            raise ValueError(f"conflicting record types for {feed.channel}")
        if feed.keeps is not None and not any(feed.keeps is entry for entry in streams.declared()):
            raise ValueError(f"undeclared stream for {feed.channel}")
        for key in feed.keys():
            if counts.setdefault(key, feed) != feed:
                raise ValueError(f"conflicting feeds for {key}")
