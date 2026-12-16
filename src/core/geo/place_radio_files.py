"""Radio files supplied by the local chooser. No paths, persistence or uploads.

RadioFile and RadioRow are private resolver data. Only a RadioReview projection
belongs in a response. The host owns the destination, fresh access checks and
atomic publication of the verified bytes.
"""

import csv
import hmac
import io
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from src.version import __version__
from .. import wardrive, wardrive_import as imports
from ..drive import summary_csv
from ..field import codec
from ..field.observation import Observation
from ..field.source import FileKind, SourceFile, sha256_digest
from ..toolkit import survey_files as survey
from ..toolkit.noir_survey import preview_noir_survey
from ..toolkit.phone_survey import read_phone_survey
from ..toolkit.squach_log import preview_squach_log
from ..toolkit.uno_survey_csv import read_uno_survey_csv
from ..toolkit.uno_survey_json import read_uno_survey_json
from .place_drive import DriveProjection
from .place_privacy import MapAccess, MapProjection, _rows as allowed_places
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source


CSV_HEADER = tuple((
    "radio_v1 source ordinal role method reason lon lat utc_ms basis received_ms "
    "segment quality accuracy_m error_basis alt_m datum channel frequency_mhz band "
    "signal signal_unit count first_ms last_ms raw_time address name auth rcois "
    "mfgr_id address_type estimated seq hdop satellites"
).split())
_NUMERIC = tuple(CSV_HEADER.index(key) for key in (
    "ordinal lon lat utc_ms received_ms accuracy_m alt_m channel frequency_mhz "
    "signal count first_ms last_ms mfgr_id seq hdop satellites"
).split())
_WIGLE = {"WigleWifi-1.4": survey.WIGLE_14, "WigleWifi-1.6": survey.WIGLE_16}
_DIV = {"epoch_ms", "lat", "lon", "ssid", "bssid"}
_ROW_BYTES = 65536
PREVIEW_ROWS = 100


@dataclass(frozen=True, slots=True, repr=False)
class RadioRow:
    place: Place
    address: str = ""
    name: str = ""
    auth: str = ""
    raw_time: str = ""
    rcois: str = ""
    mfgr_id: int | None = None
    seq: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class RadioFile:
    digest: str
    schema: str
    rows: tuple[RadioRow, ...]
    columns: tuple[tuple[str, str | None], ...] = ()
    omissions: tuple[tuple[str, int], ...] = ()
    warnings: tuple[str, ...] = ()
    rejected: tuple[int, ...] = ()
    counts: tuple[tuple[str, int], ...] = ()

    @property
    def places(self):
        return tuple(row.place for row in self.rows)


def _decode(data):
    if not isinstance(data, bytes) or not data or len(data) > imports.TEXT_FILE_LIMIT:
        raise ValueError("Expected a bounded local file")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("Expected UTF-8") from None
    if "\0" in text:
        raise ValueError("Invalid file content")
    return text


def _records(text):
    stream = io.StringIO(text, newline="")
    start = 0

    def lines():
        while line := stream.readline(_ROW_BYTES + 1):
            if stream.tell() - start > _ROW_BYTES:
                raise ValueError("CSV record too long")
            yield line

    try:
        for cells in csv.reader(lines(), strict=True):
            end = stream.tell()
            if len(cells) > 128 or len(text[start:end].encode()) > _ROW_BYTES:
                raise ValueError("CSV record too large")
            start = end
            yield cells
    except csv.Error:
        raise ValueError("Malformed CSV") from None


def _header(names):
    if (not names or len(names) > 128
            or any(not s.strip() or len(s) > 128 or not s.isprintable() for s in names)
            or len({s.strip().casefold() for s in names}) != len(names)):
        raise ValueError("Missing or ambiguous columns")
    return tuple(names)


def column_preview(header, mapping=None):
    """Map source names to flat columns. Never guess axis order from values."""
    header = _header(header)
    proposed = mapping is None
    mapping = {} if proposed else mapping
    if not isinstance(mapping, dict) or mapping.keys() - set(header):
        raise ValueError("Unknown source column")
    result = []
    used = set()
    for name in header:
        known = name.strip().lower()
        known = {"longitude": "lon", "latitude": "lat", "kind": "radio_v1"}.get(known, known)
        target = mapping.get(name, known if known in CSV_HEADER else None)
        if target is not None:
            if (target not in CSV_HEADER or target in used
                    or known in CSV_HEADER and known != target):
                raise ValueError("Ambiguous column mapping")
            used.add(target)
        result.append((name, target))
    if not proposed and not {"lon", "lat"} <= used:
        raise ValueError("Map both coordinate columns explicitly")
    return tuple(result)


def _clock(raw, writer_utc):
    if not raw:
        return Clock(basis="unknown")
    try:
        seconds = codec.epoch(float(raw))
    except ValueError:
        at = datetime.fromisoformat(raw)
        if at.tzinfo is None:
            if not writer_utc:
                return Clock(basis="unknown")
            at = at.replace(tzinfo=UTC)
        seconds = codec.epoch(at.timestamp())
    return Clock(basis="imported_utc", observedUtcMs=seconds * 1000)


def _position(pair, *, role="receiver", method="unknown", state="no_fix",
              altitude=None, accuracy=None, **other):
    if pair is None:
        return Position(role=role, method=method, state=state)
    return Position(role=role, method=method, state="placed",
                    geometry=Geometry.point(lat=pair[0], lon=pair[1]),
                    altM=altitude, datum="unknown" if altitude is not None else None,
                    accuracyM=accuracy, errorBasis="unknown" if accuracy is not None else None,
                    **other)


def _value(row, key, cast=float):
    return cast(row[key]) if row.get(key) else None


class _Reader:
    def __init__(self, digest, scope_key, handling):
        if type(scope_key) is not bytes or not scope_key:
            raise ValueError("Missing document key")
        self.digest = sha256_digest(digest)
        self.key = scope_key
        self.handling = handling
        self.file = self.ref("file", digest)
        self.rows = []
        self.rejected = []
        self.omitted = Counter()
        self.columns = ()
        self.warnings = []
        self.counts = {}

    def ref(self, *parts):
        return hmac.digest(self.key, json.dumps(parts).encode(), "sha256").hex()

    def finish(self, schema):
        if len(self.rows) > imports.ROW_LIMIT:
            raise ValueError("Too many radio records")
        if self.handling.withheld or self.handling.scope not in ("local", "shared"):
            return RadioFile(self.digest, schema, (),
                             omissions=(("withheld", len(self.rows) + self.omitted.total()),))
        return RadioFile(self.digest, schema, tuple(self.rows), self.columns,
                         tuple((+self.omitted).items()),
                         tuple(self.warnings), tuple(self.rejected), tuple(self.counts.items()))

    def add(self, family, ordinal, clock, position, seen, *, address="", device=None,
            via=None, stream="observations", **details):
        if self.handling.withheld:
            self.omitted["withheld"] += 1
            return
        source = Source(family=family, revision=self.digest, stream=stream,
                        ordinal=ordinal, file=self.file, device=device, via=via)
        subject = self.ref("address", seen["kind"], codec.mac(address)) if address else None
        event = self.ref(self.file, stream, ordinal, len(self.rows) if stream == "radio_v1" else None)
        place = Place(scope_key=self.key, event=event, source=source, handling=self.handling,
                      links=Links(subject=subject), time=clock, position=position, seen=seen)
        self.rows.append(RadioRow(place, address=address, **details))

    def observation(self, family, ordinal, obs, raw, clock):
        pair = (obs.lat, obs.lon) if obs.lat is not None else None
        if pair == (0, 0):
            pair = None
        position = _position(pair, altitude=obs.alt_m, accuracy=obs.accuracy_m)
        seen = dict(kind=obs.kind, signal=obs.rssi, unit="dBm" if obs.rssi is not None else None,
                    channel=obs.channel, frequencyMHz=obs.frequency_mhz, band=obs.band or None,
                    estimated=obs.rssi_estimated, addressType=obs.address_type or None)
        self.add(family, ordinal, clock, position, seen, address=obs.address or "",
                 device=self.ref(obs.source.family, obs.source.id),
                 via=self.ref("via", obs.source.via) if obs.source.via else None,
                 raw_time=raw, name=obs.name or obs.label or "", auth=obs.auth,
                 rcois=obs.rcois, mfgr_id=obs.mfgr_id, seq=obs.seq)

    def collect(self, records, parse):
        for ordinal, record in enumerate(records, 2):
            if ordinal > imports.ROW_LIMIT + 1:
                raise ValueError("Too many source rows")
            try:
                parse(ordinal, record)
            except (ValueError, OverflowError):
                self.omitted["invalid_row"] += 1
                self.rejected.append(ordinal)

    def survey_rows(self, parsed, raw_times, writer_utc, schema=None):
        for rejected in parsed.rejected:
            self.omitted[rejected.reason] += 1
            self.rejected.append(rejected.row_number)
        for row in parsed.rows:
            obs = row.observation
            if parsed.format == "recorder_json":
                raw = str(obs.heard_at)
                clock = Clock(basis="imported_utc", observedUtcMs=obs.heard_at * 1000,
                              receivedUtcMs=obs.received_at * 1000)
            else:
                raw = raw_times[row.row_number]
                clock = _clock(raw, writer_utc)
            self.observation(parsed.format, row.row_number, obs, raw, clock)
        return self.finish(schema or parsed.header_version)

    def wigle(self, first, header, records, writer_utc):
        version = first[0]
        required = _WIGLE[version]
        keys = set()
        for item in first[1:]:
            key, sep, _ = item.partition("=")
            if not sep or not key or key in keys or not item.isprintable():
                raise ValueError("Malformed WiGLE preamble")
            keys.add(key)
        if not set(required) <= set(header):
            raise ValueError("Incomplete WiGLE header")
        self.columns = tuple((key, key if key in survey.WIGLE_16 else None) for key in header)
        self.warnings.append("FirstSeen can describe a summary. A time without a zone needs a known writer.")
        normalized = io.StringIO(newline="")
        writer = csv.writer(normalized)
        # Validate a canonical copy, including any newer fields on older writers.
        profile = "WigleWifi-1.6" if set(header) & {"Frequency", "RCOIs", "MfgrId"} else version
        writer.writerows(((profile, *first[1:]), _WIGLE[profile]))
        times = {}
        for number, cells in enumerate(records, 3):
            if number > imports.ROW_LIMIT + 2:
                raise ValueError("Too many WiGLE records")
            if len(cells) != len(header):
                writer.writerow([])
                continue
            row = dict(zip(header, cells))
            times[number] = row["FirstSeen"]
            if row["Channel"] == "0":
                row["Channel"] = ""
            if row.get("Frequency") == "0":
                row["Frequency"] = ""
            writer.writerow(row.get(key, "") for key in _WIGLE[profile])
        parsed = survey.read_survey_csv(normalized.getvalue())
        return self.survey_rows(parsed, times, writer_utc, version)

    def div(self, ordinal, row):
        addr = codec.mac(row["bssid"].strip())
        stamp = codec.integer(int(row["epoch_ms"]), 0, 253402300799999)
        clock = Clock(basis="imported_utc", observedUtcMs=stamp)
        pair = None
        if row["lat"] or row["lon"]:
            lat, lon = codec.latitude(float(row["lat"])), codec.longitude(float(row["lon"]))
            if (lat, lon) != (0, 0) and row.get("fix") != "0":
                # The legacy whole-file preview keeps only the last row per address.
                text = "epoch_ms,lat,lon,ssid,bssid\n" + wardrive.csv_line(
                    (stamp, lat, lon, row["ssid"], addr), (0, 1, 2))
                point, = imports.div_native_to_points(text, stats={})
                pair = point[:2]
        kind = codec.choice("wifi", "ble", "bt")(row.get("radio", "wifi").lower())
        signal = _value(row, "rssi_dbm", int)
        if signal is not None:
            codec.rssi(signal)
        position = _position(pair, role="aggregate", method="div_representative",
                             altitude=_value(row, "alt_m"), satellites=_value(row, "sats", int),
                             hdop=_value(row, "hdop"))
        self.add("div", ordinal, clock, position,
                 dict(kind=kind, signal=signal, unit="dBm" if signal is not None else None,
                      channel=_value(row, "ch", int)), address=addr, name=row["ssid"],
                 raw_time=row["epoch_ms"], auth=row.get("auth", ""))

    def uno(self, parsed):
        self.warnings.append(parsed.time_basis + ". The observation may predate storage.")
        self.omitted["invalid_row"] += getattr(parsed, "rejected", 0)
        for ordinal, row in enumerate(parsed.rows, 1):
            if hasattr(row, "recorded_at"):
                at = row.recorded_at
                signal = row.signal_percent if row.kind == "wifi" else row.rssi_dbm
                frequency = row.frequency_mhz
            else:
                at, signal = row.time, row.signal if row.kind == "wifi" else row.rssi
                frequency = getattr(row, "frequency", None)
            clock = Clock(basis="imported_utc", receivedUtcMs=at.timestamp() * 1000)
            seen = dict(kind=row.kind, signal=signal, channel=getattr(row, "channel", None),
                        frequencyMHz=frequency, unit="percent" if row.kind == "wifi" else "dBm")
            self.add("uno", ordinal, clock, _position(row.position), seen, address=row.address,
                     name=row.name, auth=getattr(row, "security", None) or "", raw_time=at.isoformat(),
                     stream="accepted")
        return self.finish("uno_csv" if hasattr(parsed, "rejected") else "uno_json")

    def summary(self, data, writer_utc):
        drive = DriveProjection(scope_key=self.key, revision=self.digest, handling=self.handling)
        for page in drive.summary_pages(data, writer_utc=writer_utc):
            self.omitted["invalid_row"] += page.dropped
            self.rejected.extend(n for span in page.dropped_spans for n in span)
            self.rows.extend(RadioRow(p) for p in page.places)
        self.warnings.append("Extrema share a count. Names and channel details stay in the original.")
        return self.finish("summary")

    def aggregate(self, ordinal, point, method):
        lat, lon, name, address = point
        if len(self.rows) >= imports.POINT_LIMIT:
            raise ValueError("Too many network preview points")
        self.add("kismet", ordinal, Clock(basis="unknown"),
                 _position((lat, lon), role="aggregate", method=method),
                 dict(kind="wifi"), address=address, name=name, stream=method)

    def netxml(self, text):
        parents = []
        count = 0
        seen = set()
        for event, node in ElementTree.iterparse(io.StringIO(text), events=("start", "end"),
                                                 forbid_dtd=True):
            if event == "start":
                if len(parents) >= 32 or not parents and node.tag not in ("detection-run", "kismet"):
                    raise ValueError("Unsupported network document")
                parents.append(node)
                continue
            parents.pop()
            if node.tag != "wireless-network":
                continue
            parents[-1].remove(node)
            count += 1
            body = ElementTree.tostring(node)
            if count > imports.ROW_LIMIT or len(body) > _ROW_BYTES:
                raise ValueError("Network document exceeds limits")
            points = imports.netxml_to_points(body)
            if not points:
                self.omitted["invalid_aggregate"] += 1
                self.rejected.append(count)
            elif points[0][3] in seen:
                self.omitted["duplicate_network"] += 1
            else:
                seen.add(points[0][3])
                for key in ("avg", "peak", "min"):
                    try:
                        pair = tuple(float(node.findtext(f"gps-info/{key}-{axis}"))
                                     for axis in ("lat", "lon"))
                    except (TypeError, ValueError):
                        continue
                    if pair == points[0][:2]:
                        self.aggregate(count, points[0], f"netxml_{key}")
                        break
        self.warnings.append("One aggregate per network, using average, peak or minimum coordinates.")
        return self.finish("netxml")

    def flat(self, number, row):
        lat, lon = _value(row, "lat"), _value(row, "lon")
        point = None if lat is None and lon is None else Geometry.point(lat=lat, lon=lon)
        accuracy = _value(row, "accuracy_m")
        position = Position(
            role=codec.choice("receiver", "aggregate")(row.get("role", "receiver")),
            method=row.get("method") or "unknown", geometry=point,
            state=row.get("reason") or ("placed" if point else "no_position"),
            accuracyM=accuracy, quality=row.get("quality") or None,
            errorBasis=row.get("error_basis") or ("unknown" if accuracy is not None else None),
            altM=_value(row, "alt_m"), datum=row.get("datum") or None,
            hdop=_value(row, "hdop"), satellites=_value(row, "satellites", int))
        if position.state == "withheld":
            self.omitted["withheld"] += 1
            return
        utc = _value(row, "utc_ms")
        clock = Clock(basis=row.get("basis") or ("imported_utc" if utc is not None else "unknown"),
                      observedUtcMs=utc, receivedUtcMs=_value(row, "received_ms"),
                      segment=row.get("segment") or None, validFromUtcMs=_value(row, "first_ms"),
                      validToUtcMs=_value(row, "last_ms"))
        kind = codec.choice("radio", "wifi", "ble", "bt")(row.get("radio_v1", "radio").lower())
        seen = dict(kind=kind, channel=_value(row, "channel", int),
                    frequencyMHz=_value(row, "frequency_mhz"), band=row.get("band") or None,
                    addressType=row.get("address_type") or None, signal=_value(row, "signal"),
                    unit=row.get("signal_unit") or None,
                    estimated=codec.choice("0", "1")(row.get("estimated") or "0") == "1")
        if row.get("count"):
            seen["count"] = int(row["count"])
        ordinal = codec.integer(int(row["ordinal"]), 1) if row.get("ordinal") else number
        self.add(row.get("source") or "csv", ordinal,
                 clock, position, seen, stream="radio_v1", address=row.get("address", ""),
                 name=row.get("name", ""), auth=row.get("auth", ""), rcois=row.get("rcois", ""),
                 mfgr_id=_value(row, "mfgr_id", int), raw_time=row.get("raw_time", ""),
                 seq=_value(row, "seq", int))

    def csv(self, text, data, mapping, writer_utc):
        records = _records(text)
        first = next(records, [])
        if not first:
            raise ValueError("Missing CSV header")
        if first[0].startswith("WigleWifi-"):
            if first[0] not in _WIGLE or mapping is not None:
                raise ValueError("Unsupported WiGLE profile")
            if "device=FlockNoir" in first:
                preview = preview_noir_survey(text)
                self.omitted["counts_only"] += preview.rows
                self.counts.update(wifi=preview.wifi_rows, ble=preview.ble_rows,
                                   missing_fixes=preview.missing_fixes)
                self.warnings.append("The board provides counts and estimates accuracy from HDOP.")
                return self.finish("board_1.4")
            if "device=SquachWatch" in first:
                sd = preview_squach_log(text)
                self.omitted.update(counts_only=sd.valid_rows, invalid_row=sd.rejected_rows)
                return self.finish("board_1.6")
            return self.wigle(first, _header(next(records, [])), records, writer_utc)
        header = _header(first)
        if header == summary_csv.HEADER:
            _check_lines(text)
            return self.summary(data, writer_utc)
        if header == survey.RECORDER_CSV:
            times = {}
            for number, cells in enumerate(records, 2):
                if number > imports.ROW_LIMIT + 1:
                    raise ValueError("Too many survey records")
                if len(cells) == len(header):
                    times[number] = cells[header.index("heard_at")]
            self.columns = tuple((name, name) for name in header)
            return self.survey_rows(survey.read_survey_csv(text), times, writer_utc)
        if header[0] == "uptime_ms":
            phone = read_phone_survey(text, recording_ref=self.file)
            self.omitted["counts_only"] += phone.rows
            self.counts.update(wifi=phone.wifi_rows, ble=phone.ble_rows,
                               missing_uptime=phone.missing_uptime_rows,
                               uptime_decreases=phone.uptime_decreases)
            self.warnings.extend((phone.clock_basis, *phone.time_uncertainty))
            return self.finish("phone")
        if header[:3] == ("time", "kind", "address") and "monitor_frequency" in header:
            return self.uno(read_uno_survey_csv(text))
        lower = tuple(name.strip().lower() for name in header)
        if _DIV <= set(lower):
            self.columns = tuple((name, key if key in _DIV | {
                "alt_m", "sats", "hdop", "fix", "radio", "ch", "rssi_dbm", "auth"
            } else None) for name, key in zip(header, lower))
            self.collect(records, lambda n, cells: self.div(n, dict(zip(lower, cells, strict=True))))
            return self.finish("div")
        if header != CSV_HEADER and mapping is None:
            raise ValueError("Review the unknown CSV columns before mapping them")
        self.columns = column_preview(header, mapping)

        def mapped(number, cells):
            row = {key: value for (_, key), value in zip(self.columns, cells, strict=True) if key}
            self.flat(number, row)

        self.collect(records, mapped)
        return self.finish("radio_v1")


def _check_lines(text):
    for number, line in enumerate(io.StringIO(text, newline="")):
        if number > imports.ROW_LIMIT + 1 or len(line.encode()) > _ROW_BYTES:
            raise ValueError("File exceeds record limits")


def _check_json(text):
    """Limit nesting and individual objects before the survey codecs allocate rows."""
    depth = 0
    starts = []
    quoted = escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char in "[{":
                depth += 1
                if depth > 16:
                    raise ValueError("Survey JSON is too deep")
                if char == "{":
                    starts.append(index)
            elif char in "]}":
                depth -= 1
                if depth < 0 or char == "}" and not starts:
                    raise ValueError("Invalid survey JSON")
                if char == "}":
                    start = starts.pop()
                    if depth and len(text[start:index + 1].encode()) > _ROW_BYTES:
                        raise ValueError("Survey object exceeds the record limit")


def read_radio_file(data: bytes, *, scope_key: bytes, handling=Handling(scope="local"),
                    mapping=None, writer_utc=False) -> RadioFile:
    """Read a reviewed snapshot. Only independent writer evidence establishes UTC."""
    codec.boolean(writer_utc)
    text = _decode(data)
    reader = _Reader(sha256(data).hexdigest(), scope_key, handling)
    start = text.lstrip()[:1]
    try:
        if start == "<":
            return reader.netxml(text)
        if start in ("[", "{"):
            _check_json(text)
        if start == "[":
            return reader.uno(read_uno_survey_json(text))
        if start == "{":
            parsed = survey.read_survey_json(text)
            return reader.survey_rows(parsed, {}, writer_utc, "recorder_json")
        return reader.csv(text, data, mapping, writer_utc)
    except (ElementTree.ParseError, DefusedXmlException, RecursionError, OverflowError,
            OSError, UnicodeError):
        raise ValueError("Invalid radio document") from None


def read_handheld_file(file: SourceFile, data: bytes, *, read, scope_key: bytes,
                       handling=Handling(scope="local")) -> RadioFile:
    """Use the library's files.read adapter and its reviewed SourceFile in memory."""
    text = _decode(data)
    if (file.kind not in (FileKind.WIGLE, FileKind.SUMMARY)
            or file.sha256 != sha256(data).hexdigest() or file.bytes != len(data)):
        raise ValueError("Unexpected or changed handheld file")
    _check_lines(text)
    reader = _Reader(file.sha256, scope_key, handling)

    def accept(obs: Observation):
        if not isinstance(obs, Observation):
            raise ValueError("Expected handheld observations")
        clock = Clock(basis="imported_utc", observedUtcMs=obs.heard_at * 1000)
        reader.observation("handheld", len(reader.rows) + 1, obs, wardrive.wigle_time(obs.heard_at),
                           clock)

    parsed = read(file, data, accept)
    if parsed.kind != file.kind:
        raise ValueError("Handheld format changed")
    if file.kind == FileKind.SUMMARY:
        return reader.summary(data, True)
    if parsed.rows_ok != len(reader.rows) + reader.omitted["withheld"]:
        raise ValueError("Handheld row count changed")
    reader.omitted["invalid_row"] += parsed.rows_bad
    return reader.finish("handheld_1.6")


def kismet_snapshot(result: dict, *, digest: str, scope_key: bytes,
                    handling=Handling(scope="local")) -> RadioFile:
    """Consume the chooser's closed database result from wardrive_import.import_file."""
    reader = _Reader(digest, scope_key, handling)
    if (result.get("format") != "kismet" or result.get("ok") is not True
            or not isinstance(result.get("points"), (list, tuple))
            or not 0 < len(result["points"]) == result["count"] <= imports.POINT_LIMIT):
        raise ValueError("Expected a reviewed Kismet database preview")
    for ordinal, point in enumerate(result["points"], 1):
        reader.aggregate(ordinal, point, "database_average")
    rejected = codec.integer(result.get("rejected", 0))
    oversize = codec.integer(result.get("skipped_oversize", 0), 0, rejected)
    reader.omitted.update(invalid_aggregate=rejected - oversize, oversized_device=oversize)
    reader.warnings.append("The database preview combines repeated networks and omits individual fixes.")
    return reader.finish("kismet")


def _flat_cells(row):
    p = row.place
    pos, clock, seen = p.position, p.time, p.seen
    lon, lat = pos.geometry.coordinates if pos.geometry else (None, None)
    return (
        seen["kind"], p.source.family, p.source.ordinal, pos.role, pos.method,
        "" if pos.geometry else pos.state, lon, lat, clock.observedUtcMs, clock.basis,
        clock.receivedUtcMs, clock.segment, pos.quality, pos.accuracyM, pos.errorBasis,
        pos.altM, pos.datum, seen.get("channel"), seen.get("frequencyMHz"), seen.get("band"),
        seen.get("signal"), seen.get("unit"), seen.get("count"), clock.validFromUtcMs,
        clock.validToUtcMs, row.raw_time, row.address, row.name, row.auth, row.rcois,
        row.mfgr_id, seen.get("addressType"), int(bool(seen.get("estimated"))), row.seq,
        pos.hdop, pos.satellites,
    )


def _wigle_omission(row):
    p = row.place
    if p.position.role != "receiver":
        return "aggregate"
    if not row.address:
        return "missing_address"
    if not p.position.geometry:
        return p.position.state
    if p.position.geometry.coordinates == (0, 0):
        return "zero_pair_sentinel"
    if p.seen["kind"] not in ("wifi", "ble", "bt"):
        return "unsupported_radio"
    signal = p.seen.get("signal")
    if (p.seen.get("unit") != "dBm" or p.seen.get("estimated") or signal is None
            or not -127 <= signal <= 0 or not signal.is_integer()):
        return "requires_measured_dbm"
    if p.time.observedUtcMs is None and not _first_seen(row):
        return "unknown_time"
    frequency = p.seen.get("frequencyMHz")
    if frequency is not None and not frequency.is_integer():
        return "fractional_mhz"
    if row.mfgr_id is not None and not 0 <= row.mfgr_id <= 65535:
        return "manufacturer_out_of_range"
    return None


def _first_seen(row):
    source = row.place.source
    return row.raw_time if source.family == "wigle" and source.stream == "observations" else ""


def _wigle_cells(row):
    p = row.place
    lon, lat = p.position.geometry.coordinates
    stamp = _first_seen(row) or wardrive.wigle_time(p.time.observedUtcMs / 1000)
    frequency = p.seen.get("frequencyMHz")
    channel = p.seen.get("channel")
    if channel is None and p.seen["kind"] != "wifi":
        channel = 0
    return (row.address, row.name, row.auth, stamp, channel,
            int(frequency) if frequency is not None else None, int(p.seen["signal"]),
            lat, lon, p.position.altM, p.position.accuracyM, row.rcois, row.mfgr_id,
            p.seen["kind"].upper())


def _encode(rows, wigle):
    header = survey.WIGLE_16 if wigle else CSV_HEADER
    numeric = wardrive.WIGLE_NUMERIC if wigle else _NUMERIC
    stream = io.BytesIO()
    changes = Counter()
    if wigle:
        stream.write((wardrive.wigle_preamble(__version__) + "\n").encode())
    stream.write((wardrive.csv_line(header) + "\n").encode())
    for row in rows:
        cells = _wigle_cells(row) if wigle else _flat_cells(row)
        if wigle and not _first_seen(row) and row.place.time.observedUtcMs % 1000:
            changes["time_to_seconds"] += 1
        clean = []
        for index, cell in enumerate(cells):
            if isinstance(cell, str):
                value = wardrive.clean_csv_text(cell)
                if value != cell:
                    changes["control_characters"] += 1
                if index not in numeric and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'" + value
                    changes["formula_cells"] += 1
                cell = value
            clean.append(cell)
        line = (wardrive.csv_line(clean, numeric) + "\n").encode()
        if len(line) > _ROW_BYTES or stream.tell() + len(line) > imports.TEXT_FILE_LIMIT:
            raise ValueError("Export exceeds the local file limits")
        stream.write(line)
    data = stream.getvalue()
    text = data.decode()
    if wigle:
        parsed = imports.read_wigle_file(text)
        if parsed.bad or len(parsed.rows) != len(rows):
            raise ValueError("WiGLE read-back failed")
    else:
        records = _records(text)
        if tuple(next(records)) != header:
            raise ValueError("CSV read-back failed")
        for cells, row in zip(records, rows, strict=True):
            values = dict(zip(header, cells, strict=True))
            if (values["radio_v1"] != row.place.seen["kind"]
                    or values["role"] != row.place.position.role):
                raise ValueError("CSV read-back failed")
    return data, dict(changes)


class RadioReview:
    """Bind one immutable selection to a local audience and one reviewed destination.

    The host supplies trusted credits, exclusions and an opaque destination handle.
    Close on detach, lock or policy change. A private preview and a private save
    require separate decisions. Neither call writes a file.
    """

    def __init__(self, access: MapAccess, source: RadioFile, *, excluded=(), credits=()):
        self._source = source
        credits = frozenset(credits)
        places = allowed_places(source.places, frozenset(excluded), credits)
        self._view = MapProjection(access, places, credits=credits)
        ids = {p.id for p in places if not p.handling.withheld and p.position.state != "withheld"}
        self._rows = tuple(row for row in source.rows if row.place.id in ids)
        self._pending = None

    def close(self):
        self._pending = None
        self._view.close()

    def summary(self, access):
        self._pending = None
        return self._view.project(access, "file" if access.local and access.role == "operator"
                                  else "remote")

    def preview(self, access, *, destination: str, format="csv", confirmed=False, limit=5):
        self._pending = None
        codec.integer(limit, 0, PREVIEW_ROWS)
        codec.pattern(r"[A-Za-z0-9_-]{1,128}")(destination)
        wigle = codec.choice("csv", "wigle")(format) == "wigle"
        self._view.reveal(access, confirmed=confirmed)
        source = self._source
        omissions = Counter(dict(source.omissions))
        omissions["restricted"] += len(source.rows) - len(self._rows)
        rows = []
        for row in self._rows:
            reason = _wigle_omission(row) if wigle else None
            if reason:
                omissions[reason] += 1
            else:
                rows.append(row)
        data, changes = _encode(rows, wigle)
        warnings = [*source.warnings, "Private file. Names, locations and times can identify a journey.",
                    "Formula prefixes are escaped. Packet links and nested details stay in the source."]
        if wigle:
            warnings.append("WiGLE omits segments, source, clock evidence and signal context. No upload.")
        times = [row.place.time.observedUtcMs for row in rows if row.place.time.observedUtcMs is not None]
        points = [row.place.position.geometry.coordinates for row in rows if row.place.position.geometry]
        view = self._view.project(access, "revealed")
        self._pending = (destination, source.digest, data)
        return dict(
            schema=source.schema, revision=source.digest, destination=destination,
            output="WigleWifi-1.6" if wigle else "radio_v1", dialect="UTF-8, comma, double quote, LF",
            fields=survey.WIGLE_16 if wigle else CSV_HEADER, columns=source.columns,
            count=len(rows), omitted=dict(+omissions), changes=changes, warnings=warnings,
            counts=dict(source.counts),
            credits=view["credits"], rejected=source.rejected[:limit],
            roles=dict(Counter(r.place.position.role for r in rows)),
            clocks=dict(Counter(r.place.time.basis for r in rows)),
            time_range_ms=(min(times), max(times)) if times else None,
            bounds=tuple((min(axis), max(axis)) for axis in zip(*points)) if points else None,
            sample=[dict(kind=r.place.seen["kind"], role=r.place.position.role,
                         method=r.place.position.method, state=r.place.position.state)
                    for r in rows[:limit]], sample_omitted=max(0, len(rows) - limit),
            sha256=sha256(data).hexdigest())

    def export(self, access, *, destination: str, current_digest: str, sha256_hex: str,
               confirmed=False) -> bytes:
        pending, self._pending = self._pending, None
        if (not pending or pending[:2] != (destination, current_digest)
                or sha256(pending[2]).hexdigest() != sha256_hex):
            raise ValueError("Review the current file and destination again")
        self._view.project(access, "revealed")
        self._view.reveal(access, confirmed=confirmed, context="private_file")
        self._view.project(access, "private_file")
        return pending[2]
