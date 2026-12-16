"""Private map rows for an authorized mesh peer snapshot."""

from collections.abc import Mapping
from dataclasses import dataclass, replace

from ..field.codec import choice, epoch, integer, nonnegative, number, optional
from ..field.mesh import MeshPeer, MeshPoint
from ..toolkit.survey_log import PacketLocator
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source


_SAMPLES = ("best", "closest", "furthest")
_LOCATION = {"position", "geometry", "coordinates", "position.geometry",
             "position.geometry.coordinates", "lat", "lon", "latitude", "longitude"}


@dataclass(frozen=True, slots=True, repr=False)
class MeshRow:
    place: Place
    origin: str | None
    hops: int | None = None
    rssi_dbm: float | None = None
    snr_db: float | None = None

    def report_age_ms(self, cursor_utc_ms: float) -> float | None:
        reported = self.place.seen.get("reportUtcMs")
        cursor = nonnegative(cursor_utc_ms)
        if reported is None or cursor < reported:
            return None
        return cursor - reported


def _location_withheld(handling: Handling, field: str, role: str) -> bool:
    return any(key in _LOCATION or key.split(".", 1)[0] in (field, role)
               for key in handling.withheld)


def _report(peer: MeshPeer, handling: Handling, precision_bits: int | None,
            received_utc_ms: float | None) -> Position:
    role = "reported_subject"
    if _location_withheld(handling, "reported", role):
        return Position(role=role, state="withheld")
    report = peer.reported
    if report is None:
        return Position(role=role, state="no_position")
    try:
        point = Geometry.point(lat=report["lat"], lon=report["lon"])
        hide_time = {"time", "time.observedUtcMs", "reportUtcMs", "seen.reportUtcMs",
                     "position.fixUtcMs", "fixUtcMs"}.intersection(handling.withheld)
        at = None if hide_time else epoch(report["time"]) * 1000
    except (KeyError, TypeError, ValueError):
        return Position(role=role, state="invalid")
    if peer.origin == "air":
        # The two air decoders reserve different ranges around the origin.
        near_zero = all(abs(axis) < 0.000001 for axis in point.coordinates)
        if point.coordinates == (0, 0) or (peer.network == "meshtastic" and near_zero):
            return Position(role=role, state="no_position")
    age = None
    if at is not None and received_utc_ms is not None and received_utc_ms >= at:
        age = received_utc_ms - at
    return Position(role=role, state="placed", geometry=point, method="self_report",
                    fixUtcMs=at, ageMs=age,
                    errorBasis="precision_cell" if precision_bits is not None else None)


def _receiver(point: MeshPoint, sample: str, handling: Handling) -> Position:
    if _location_withheld(handling, sample, "receiver"):
        return Position(role="receiver", state="withheld", method=sample)
    if point.lat is None and point.lon is None:
        return Position(role="receiver", state="no_fix", method=sample)
    try:
        geometry = Geometry.point(lat=point.lat, lon=point.lon)
        accuracy = None
        if not {"accuracy_m", "accuracyM", "position.accuracyM"}.intersection(handling.withheld):
            accuracy = optional(nonnegative)(point.accuracy_m)
    except ValueError:
        return Position(role="receiver", state="invalid", method=sample)
    return Position(role="receiver", state="placed", method=sample, geometry=geometry,
                    accuracyM=accuracy, errorBasis="unknown" if accuracy is not None else None)


def mesh_rows(peer: MeshPeer, *, scope_key: bytes, event: str, source: Source,
              handling: Handling, links: Links = Links(), precision_bits: int | None = None,
              report_received_utc_ms: float | None = None,
              packets: Mapping[str, PacketLocator] | None = None) -> tuple[MeshRow, ...]:
    """Return the node row followed by each recorded receiver sample.

    The resolver supplies opaque references and any independent evidence of
    report precision, receipt time and frame links. Key frame links by reported,
    best, closest or furthest. A snapshot can span several receptions.
    """
    if not isinstance(peer, MeshPeer):
        raise TypeError("Expected a mesh peer")
    packets = {} if packets is None else packets
    if links.packet is not None or packets.keys() - {"reported", *_SAMPLES}:
        raise ValueError("Identify the mesh claim for each frame")
    if precision_bits is not None:
        integer(precision_bits, 0, 32)
    withheld = set(handling.withheld)
    if {"precisionBits", "seen.precisionBits"} & withheld:
        precision_bits = None
    origin = choice("air", "companion", "import")(peer.origin)
    row_origin = None if "origin" in withheld else origin
    network = choice("meshtastic", "meshcore")(peer.network)
    seen = dict(kind="mesh",
                network=None if {"network", "seen.network"} & withheld else network,
                mqtt=None if {"mqtt", "via_mqtt", "seen.mqtt"} & withheld else peer.via_mqtt)

    def relation(field: str) -> Links:
        if {"packet", "links.packet"} & withheld:
            return links
        return replace(links, packet=packets.get(field))

    hide_receipt = {"time", "time.receivedUtcMs", "receivedUtcMs"} & withheld
    received = None if hide_receipt else optional(nonnegative)(report_received_utc_ms)
    report = _report(peer, handling, precision_bits, received)
    at = report.fixUtcMs
    basis = "host" if origin == "air" else "imported_utc"
    node = Place(
        scope_key=scope_key, event=event, source=source, links=relation("reported"),
        time=Clock(basis=basis if at is not None else "unknown",
                   observedUtcMs=at, receivedUtcMs=received),
        position=report, handling=handling,
        seen=dict(seen, reportUtcMs=at,
                  precisionBits=precision_bits if report.state == "placed" else None),
    )
    rows = [MeshRow(node, row_origin)]
    for sample in _SAMPLES:
        point = getattr(peer, sample)
        if point is None:
            continue
        if not isinstance(point, MeshPoint):
            raise TypeError("Expected a mesh receiver sample")
        hide_sample_time = hide_receipt or {"time_utc", "time.observedUtcMs"} & withheld
        at = None if hide_sample_time else epoch(point.time_utc) * 1000
        basis = "imported_utc" if origin == "import" else "host"
        receiver = Place(
            scope_key=scope_key, event=event,
            source=replace(source, stream=f"{source.stream}.{sample}"),
            links=relation(sample), handling=handling,
            time=Clock(basis=basis if at is not None else "unknown",
                       observedUtcMs=at, receivedUtcMs=at),
            position=_receiver(point, sample, handling), seen=seen,
        )
        rows.append(MeshRow(
            receiver, row_origin,
            hops=None if "hops" in withheld else optional(integer)(point.hops),
            rssi_dbm=None if {"rssi", "rssi_dbm"} & withheld else number(point.rssi),
            snr_db=None if {"snr", "snr_db"} & withheld else number(point.snr),
        ))
    return tuple(rows)
