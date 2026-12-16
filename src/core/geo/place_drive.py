"""Private Place records for a resolver's authorized drive or trail revision.

Read each stream independently. Keep the original recording for raw clock,
label and file lookups. Apply audience filtering before returning any places.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
import hmac
import io
from itertools import batched
import json

from .. import map_trails
from ..drive import summary_csv
from ..drive.store import SessionStore
from ..field import codec
from ..field.geo import TrackPoint
from ..field.observation import Observation
from ..wardrive_import import ROW_LIMIT, TEXT_FILE_LIMIT
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source


@dataclass(frozen=True, slots=True)
class DriveRow:
    ordinal: int
    places: tuple[Place, ...]
    seq: int | None = None


@dataclass(frozen=True, slots=True)
class DrivePage:
    """Cursors count physical records. Data ordinals start at one after any header."""

    cursor: int
    next_cursor: int
    rows: tuple[DriveRow, ...]

    @property
    def dropped_spans(self) -> tuple[range, ...]:
        spans = []
        start = self.cursor + 1
        for row in self.rows:
            if start < row.ordinal:
                spans.append(range(start, row.ordinal))
            start = row.ordinal + 1
        if start <= self.next_cursor:
            spans.append(range(start, self.next_cursor + 1))
        return tuple(spans)

    @property
    def dropped(self) -> int:
        return self.next_cursor - self.cursor - len(self.rows)

    @property
    def places(self) -> tuple[Place, ...]:
        return tuple(place for row in self.rows for place in row.places)


def _located(read, cursor, rows, end):
    """A full store read ends on a good line. Bisect only damaged ranges."""
    if end - cursor == len(rows):
        yield from enumerate(rows, cursor + 1)
    elif len(rows) == 1:
        yield end, rows[0]
    elif rows:
        half = len(rows) // 2
        left = read(cursor, half)
        if left.rows != rows[:half] or not cursor < left.next_cursor < end:
            raise ValueError("Drive changed during read")
        yield from _located(read, cursor, left.rows, left.next_cursor)
        yield from _located(read, left.next_cursor, rows[half:], end)


@dataclass
class _Continuity:
    stream_ref: str
    previous: DriveRow | None = None
    segment: int = 0
    run: int = 0

    def clock(self, source, basis, seconds, received=None, seq=None, gap=False):
        now = seconds * 1000
        reason = None
        last = self.previous
        if last is None:
            missing = source.ordinal > 1
        else:
            prior = last.places[0]
            missing = source.ordinal != last.ordinal + 1
            if now < prior.time.observedUtcMs:
                self.run += 1
                reason = "reversal"
            elif prior.time.basis != basis:
                reason = "clock_change"
            elif prior.source.receiver != source.receiver:
                reason = "receiver_change"
            elif seq is not None and last.seq is not None and seq != last.seq + 1:
                reason = "sequence"
            elif now - prior.time.observedUtcMs > 30_000:
                reason = "gap"
        if missing:
            reason = "dropped"
        elif gap:
            reason = "recorded"
        if reason:
            self.segment += 1
        return Clock(basis=basis, observedUtcMs=now, receivedUtcMs=received,
                     segment=f"{self.stream_ref}.s{self.segment}",
                     clockRun=f"{self.stream_ref}.r{self.run}",
                     gapBefore=bool(reason), breakReason=reason)


def _receiver(sample):
    if sample.lat is None:
        return Position(role="receiver", state="no_position")
    track = isinstance(sample, TrackPoint)
    return Position(
        role="receiver", state="placed", geometry=Geometry.point(lat=sample.lat, lon=sample.lon),
        method="recorded" if track else "unknown",
        fixUtcMs=sample.time_utc * 1000 if track else None,
        accuracyM=sample.accuracy_m, errorBasis="unknown" if sample.accuracy_m is not None else None,
        altM=sample.alt_m, datum="unknown" if sample.alt_m is not None else None,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class DriveProjection:
    """Use a fresh document key and a stable revision for an append-only source."""

    scope_key: bytes = field(repr=False)
    revision: str
    receiver: str | None = None
    handling: Handling = Handling(scope="local")

    def __post_init__(self):
        if type(self.scope_key) is not bytes or not self.scope_key:
            raise ValueError("Missing document key")
        Source(family="drive", revision=self.revision, stream="track", ordinal=0,
               receiver=self.receiver)

    def _ref(self, *parts):
        payload = json.dumps(parts, separators=(",", ":")).encode()
        return hmac.digest(self.scope_key, payload, "sha256").hex()

    def _position(self, position: Position) -> Position:
        if {"position", "geometry", "coordinates", "position.geometry",
            "position.geometry.coordinates", "lat", "lon"}.intersection(self.handling.withheld):
            return Position(role=position.role, state="withheld")
        return position

    def session_pages(self, store: SessionStore, session_id: str, stream: str, *,
                      page_size: int = 4096, track_basis: str = "imported_utc") -> Iterator[DrivePage]:
        """TrackPoint records UTC but cannot establish which receiver supplied it."""
        codec.choice("observations", "track")(stream)
        codec.choice("gps", "host", "imported_utc")(track_basis)
        codec.integer(page_size, 1, 4096)
        session = self._ref("session", session_id)
        continuity = _Continuity(self._ref(session, stream))

        def read(cursor, limit):
            return store.read(session_id, stream, cursor, limit)

        cursor = 0
        while True:
            page = read(cursor, page_size)
            if page.next_cursor == cursor:
                return
            end = page.next_cursor
            if page.dropped and 0 < len(page.rows) < page_size:
                # A short batch can include a torn tail after its last valid row.
                full = read(cursor, len(page.rows))
                if full.rows != page.rows:
                    raise ValueError("Drive changed during read")
                end = full.next_cursor
            rows = []
            for ordinal, raw in _located(read, cursor, page.rows, end):
                try:
                    if stream == "observations":
                        sample = Observation.from_json(raw)
                        if sample.session_id not in (None, session_id):
                            continue
                    else:
                        sample = TrackPoint.from_json(raw)
                except ValueError:
                    continue
                row = self._sample(session, ordinal, sample, continuity, track_basis, raw)
                rows.append(row)
                continuity.previous = row
            yield DrivePage(cursor, page.next_cursor, tuple(rows))
            if len(page.rows) < page_size:
                return
            cursor = page.next_cursor

    def _sample(self, session, ordinal, sample, continuity, track_basis, raw):
        subject = seq = None
        gap = raw.get("gap_before") is True or raw.get("gapBefore") is True
        if isinstance(sample, Observation):
            ref = sample.source
            imported = ref.family in ("import", "qm_file")
            source = Source(
                family=ref.family, revision=self.revision, stream="observations", ordinal=ordinal,
                receiver=self.receiver, via=self._ref("via", ref.via) if ref.via else None,
                device=None if imported else self._ref("device", ref.family, ref.id),
                file=self._ref("file", ref.id) if imported else None,
            )
            if sample.address:
                subject = self._ref("address", sample.kind, sample.address)
            seq = sample.seq
            clock = continuity.clock(source, "imported_utc" if imported else "host",
                                     sample.heard_at, sample.received_at * 1000, seq, gap)
            seen = dict(kind=sample.kind, channel=sample.channel, frequencyMHz=sample.frequency_mhz,
                        signal=sample.rssi, unit="dBm" if sample.rssi is not None else None,
                        estimated=sample.rssi_estimated, band=sample.band or None,
                        addressType=sample.address_type or None)
        else:
            receiver = raw.get("receiver")
            source = Source(family="drive", revision=self.revision, stream="track", ordinal=ordinal,
                            receiver=self._ref("receiver", receiver)
                            if isinstance(receiver, str) and receiver else self.receiver)
            clock = continuity.clock(source, track_basis, sample.time_utc, gap=gap)
            seen = dict(kind="track", speedMps=sample.speed_mps)
        event = self._ref(session, source.stream, ordinal)
        place = Place(scope_key=self.scope_key, event=event, source=source,
                      links=Links(session=session, subject=subject), time=clock,
                      position=self._position(_receiver(sample)), seen=seen, handling=self.handling)
        return DriveRow(ordinal, (place,), seq)

    def summary_pages(self, data: bytes, *, page_size: int = 4096,
                      writer_utc: bool = False) -> Iterator[DrivePage]:
        """Set writer_utc for the drive writer's UTC fields. Unknown zones stay undated."""
        codec.integer(page_size, 1, 4096)
        codec.boolean(writer_utc)
        if len(data) > TEXT_FILE_LIMIT:
            raise ValueError("Summary exceeds the import limit")
        try:
            lines = io.StringIO(data.decode("utf-8-sig"), newline="")
        except UnicodeDecodeError:
            raise ValueError("Invalid summary encoding") from None
        header = lines.readline()
        summary_csv.read(header)
        start = lines.tell()
        if sum(1 for _ in lines) > ROW_LIMIT:
            raise ValueError("Summary exceeds the import limit")
        lines.seek(start)
        file = self._ref("file", sha256(data).hexdigest())
        cursor = 0
        for batch in batched(lines, page_size):
            rows = []
            for ordinal, line in enumerate(batch, cursor + 1):
                # The summary codec filters bad rows. Keep their original slots.
                parsed = summary_csv.read(header + line)
                if not parsed.rows:
                    continue
                try:
                    row = self._summary_row(file, ordinal, parsed.rows[0], writer_utc)
                except ValueError:
                    continue
                rows.append(row)
            yield DrivePage(cursor, cursor + len(batch), tuple(rows))
            cursor += len(batch)

    def _summary_row(self, file, ordinal, row, writer_utc):
        def timestamp(key):
            value = row[key]
            if not value:
                return None
            try:
                when = datetime.fromisoformat(value)
                if when.tzinfo is None:
                    if not writer_utc:
                        return None
                    when = when.replace(tzinfo=UTC)
                return codec.epoch(when.timestamp()) * 1000
            except (ValueError, OverflowError, OSError):
                return None

        source = Source(family="summary", revision=self.revision, stream="summary",
                        file=file, ordinal=ordinal)
        seen = dict(kind=row["Type"].lower(), count=codec.integer(int(row["Sightings"]), 1))
        start, end = timestamp("FirstSeen"), timestamp("LastSeen")
        places = []
        extrema = [key for key in ("Strongest", "Weakest") if row[key + "RSSI"]]
        for key in extrema or ["Summary"]:
            if extrema:
                point = Geometry.point(lat=float(row[key + "Latitude"]),
                                       lon=float(row[key + "Longitude"]))
                seen.update(signal=int(row[key + "RSSI"]), unit="dBm")
                at = timestamp(key + "Time")
            else:
                point = at = None
            clock = Clock(basis="imported_utc" if at is not None else "unknown",
                          observedUtcMs=at, validFromUtcMs=start, validToUtcMs=end)
            position = Position(role="aggregate", method=key.lower(), geometry=point,
                                state="placed" if point else "no_position")
            places.append(Place(scope_key=self.scope_key, event=self._ref(file, ordinal, key),
                                source=source, links=Links(), time=clock,
                                position=self._position(position),
                                seen=seen, handling=self.handling))
        return DriveRow(ordinal, tuple(places))

    def legacy_trail(self, data: bytes) -> DrivePage:
        """Read the original GeoJSON before the legacy reader flattens line boundaries."""
        if len(data) > map_trails.MOST_BYTES:
            raise ValueError("Trail exceeds the byte limit")
        try:
            document = json.loads(data.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            raise ValueError("Invalid trail document") from None
        if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
            raise ValueError("Expected a trail feature collection")
        features = document.get("features")
        if not isinstance(features, list) or "crs" in document:
            raise ValueError("Expected geographic trail features")
        file = self._ref("file", sha256(data).hexdigest())
        rows = []
        vertices = 0
        for ordinal, feature in enumerate(features, 1):
            if not isinstance(feature, dict) or "crs" in feature:
                continue
            shape = feature.get("geometry")
            if not isinstance(shape, dict) or shape.get("type") not in ("LineString", "MultiLineString"):
                continue
            try:
                geometry = Geometry.from_json(shape)
            except ValueError:
                continue
            parts = (geometry.coordinates,) if geometry.type == "LineString" else geometry.coordinates
            vertices += sum(map(len, parts))
            if vertices > map_trails.MOST_POINTS:
                raise ValueError("Trail exceeds the point limit")
            source = Source(family="trail", revision=self.revision, stream="features",
                            file=file, ordinal=ordinal)
            event = self._ref(file, ordinal)
            position = Position(role="reference", state="placed", method="legacy", geometry=geometry)
            place = Place(scope_key=self.scope_key, event=event, source=source,
                          links=Links(query=event), time=Clock(basis="unknown"),
                          position=self._position(position), seen={"kind": "reference"},
                          handling=self.handling)
            rows.append(DriveRow(ordinal, (place,)))
        if not rows:
            raise ValueError("No complete trail lines")
        return DrivePage(0, len(features), tuple(rows))
