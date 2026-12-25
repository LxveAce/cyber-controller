"""Private receiver locations from an authorized capture snapshot.

The resolver keeps the bytes, digest and original clocks. It supplies opaque
capture handles and projects these rows before display or disclosure.
"""

import hmac
from hashlib import sha256
from io import BytesIO
from struct import unpack_from

from ...models.capture import CaptureRecord
from ..field.source import sha256_digest
from ..toolkit.block_file import BlockFile, Packet, UnknownBlock
from ..toolkit.capture_flow import classic_frames
from ..toolkit.frame_model import FramePacket
from ..toolkit.packet_index import IndexRow
from ..toolkit.survey_log import PacketLocator
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source

_MAX_BYTES = 2 * 1024 * 1024
_MAX_ROWS = 32_768
_PPI = 192
_GPS_TAG = 30002
_KISMET_PEN = 55922
_MISSING = Position(role="receiver", state="no_position")
_INVALID = Position(role="receiver", state="invalid")
_UNSUPPORTED = Position(role="receiver", state="unsupported")
_WITHHELD = Position(role="receiver", state="withheld")


def _point(lat, lon, crs, method, **details) -> Position:
    if crs not in ("WGS84", "CRS84", "EPSG:4326"):
        return _UNSUPPORTED
    try:
        geometry = Geometry.point(lat=lat, lon=lon)
        return Position(role="receiver", state="placed", geometry=geometry,
                        method=method, **details)
    except ValueError:
        return _INVALID


def capture_row(record: CaptureRecord, *, scope_key: bytes, event: str, source: Source,
                handling: Handling, crs: str = "WGS84") -> Place:
    """A library location applies to the capture as a whole, without a frame or fix time."""
    if handling.withheld:
        position = _WITHHELD
    elif record.gps_lat is None and record.gps_lon is None:
        position = _MISSING
    else:
        position = _point(record.gps_lat, record.gps_lon, crs, "capture")
    return Place(scope_key=scope_key, event=event, source=source, handling=handling,
                 time=Clock(basis="unknown"), links=Links(), position=position,
                 seen={"kind": "event"})


def _gps(data: bytes, order: str, method: str, crs: str) -> Position:
    """Read the fixed-width fields common to PPI GPS and Kismet GPS."""
    if len(data) < 8:
        return _INVALID
    first, second, length, mask = unpack_from(order + "BBHI", data)
    ppi = method == "ppi"
    if ppi:
        if first not in (1, 2) or second or mask & ~0x3FF:
            return _UNSUPPORTED
        length -= 8
    elif first != 0x47 or second != 1 or mask & ~0xDFE:
        return _UNSUPPORTED
    if length != 4 * mask.bit_count() or length + 8 != len(data):
        return _INVALID
    values = iter(unpack_from(f"{order}{mask.bit_count()}I", data, 8))
    fields = {1 << bit: next(values) for bit in range(12) if mask & (1 << bit)}
    flags = fields.get(1, 0)
    if flags & 1:
        return Position(role="receiver", state="no_fix")
    if flags & ~0x3F:
        return _UNSUPPORTED
    if mask & 6 != 6:
        return _INVALID if mask & 6 else _MISSING
    lat, lon = (fields[2], fields[4]) if ppi else (fields[4], fields[2])
    alt = None
    if 8 in fields:
        if fields[8] > 3_600_000_000:
            return _INVALID
        alt = (fields[8] - 1_800_000_000) / 10_000
    accuracy = None
    if 0x80 in fields:
        error = fields[0x80]
        if ppi:
            if error >= 1_000_000_000:
                return _INVALID
            accuracy = error / 1_000_000
        else:
            if not 1_800_000_000 <= error <= 3_600_000_000:
                return _INVALID
            accuracy = (error - 1_800_000_000) / 10_000

    fix = None
    if mask & 0xC00:
        if mask & 0xC00 != 0xC00 or mask & 0x60 or method != "kismet_track":
            return _INVALID
        # The standalone Kismet writer uses microseconds and has no interface ID.
        fix = ((fields[0x400] << 32) | fields[0x800]) / 1000
    elif mask & 0x60:
        fraction = fields.get(0x40, 0)
        if 0x20 not in fields or fraction >= 1_000_000_000:
            return _INVALID
        fix = fields[0x20] * 1000 + fraction / 1_000_000
    return _point((lat - 1_800_000_000) / 10_000_000, (lon - 1_800_000_000) / 10_000_000,
                  crs, method, fixUtcMs=fix, altM=alt, datum="unknown" if alt is not None else None,
                  accuracyM=accuracy, errorBasis="reported" if accuracy is not None else None)


def _ppi(data: bytes, crs: str) -> Position | None:
    if len(data) < 8:
        return _INVALID
    version, flags, end = unpack_from("<BBH", data)
    if version or flags & ~1:
        return _UNSUPPORTED
    if not 8 <= end <= len(data):
        return _INVALID
    cursor = 8
    gps = None
    while cursor < end:
        if end - cursor < 4:
            return _INVALID
        kind, length = unpack_from("<HH", data, cursor)
        cursor += 4
        following = cursor + length
        if flags & 1:
            following = (following + 3) & ~3
        if following > end:
            return _INVALID
        if kind == _GPS_TAG:
            if gps is not None:
                return _INVALID
            gps = data[cursor:cursor + length]
        cursor = following
    return None if gps is None else _gps(gps, "<", "ppi", crs)


def _kismet(data: bytes, order: str, crs: str, *, track=False) -> Position | None:
    if len(data) < 5 or unpack_from(order + "I", data)[0] != _KISMET_PEN or data[4] != 0x47:
        return None
    end = len(data)
    if track and end >= 12:
        size = 12 + unpack_from(order + "H", data, 6)[0]
        if end == size + 4 and data.endswith(bytes(4)):
            end = size
    return _gps(data[4:end], order, "kismet_track" if track else "kismet", crs)


def _frame_position(packet: Packet, crs: str) -> Position:
    position = _ppi(packet.data, crs) if packet.interface.link_type == _PPI else None
    for option in packet.options:
        if option.code != 2989:
            continue
        gps = _kismet(option.value, packet.byte_order, crs)
        if gps is not None:
            if position is not None:
                return _INVALID
            position = gps
    return position or _MISSING


def _records(data: bytes, capture: str, crs: str):
    if not data.startswith(b"\x0a\x0d\x0d\x0a"):
        # Strict iteration rejects a cut snapshot, including any places already read.
        for frame in classic_frames(BytesIO(data)):
            position = _ppi(frame.captured, crs) if frame.link_type == _PPI else None
            yield (PacketLocator.from_frame(capture, frame), position or _MISSING,
                   frame.timestamp_ticks * frame.timestamp_scale)
        return

    # Match block_frames' file-wide ordinal while retaining options and track blocks.
    ordinal = 0
    for section_id, section in enumerate(BlockFile.from_bytes(data).sections):
        for block in section.blocks:
            if isinstance(block, Packet):
                locator = PacketLocator(capture, section_id, block.interface_id,
                                        ordinal, block.offset)
                yield locator, _frame_position(block, crs), block.timestamp
                ordinal += 1
            elif isinstance(block, UnknownBlock) and block.block_type == 0xBAD:
                position = _kismet(block.body, section.byte_order, crs, track=True)
                if position is not None:
                    yield (section_id, block.offset), position, None


def _revision(scope_key: bytes, digest: str) -> str:
    return hmac.digest(scope_key, b"capture:" + bytes.fromhex(digest), "sha256").hex()


def _event(scope_key: bytes, revision: str, capture: str,
           record: PacketLocator | tuple[int, int]) -> str:
    # Place identity excludes links. Bind the original locator to the event.
    if isinstance(record, PacketLocator):
        key = f"frame:{record.section}:{record.interface}:{record.ordinal}:{record.offset}"
    else:
        key = f"track:{record[0]}:{record[1]}"
    return hmac.digest(scope_key, f"{capture}:{revision}:{key}".encode(), "sha256").hex()


def packet_rows(data: bytes, *, scope_key: bytes, capture: str, expected_digest: str,
                handling: Handling, crs: str = "WGS84") -> tuple[Place, ...]:
    """Read a complete authorized snapshot within the packet viewer's limits."""
    if not isinstance(data, bytes):
        raise TypeError("Expected immutable capture bytes")
    if len(data) > _MAX_BYTES:
        raise ValueError("Capture exceeds the size limit")
    digest = sha256(data).hexdigest()
    if digest != sha256_digest(expected_digest).lower():
        raise ValueError("Capture digest changed")
    revision = _revision(scope_key, digest)
    rows = []
    for record, position, timestamp in _records(data, capture, crs):
        if len(rows) == _MAX_ROWS:
            raise ValueError("Too many capture rows")
        if handling.withheld:
            position = _WITHHELD
        if isinstance(record, PacketLocator):
            stream = f"frame.{record.section}.{record.interface}"
            ordinal = record.ordinal
            locator = None if handling.withheld else record
            kind = "event"
            at = float(timestamp * 1000) if timestamp is not None else None
            if at is not None and not 0 <= at <= 253402300799999:
                at = None
            basis = "imported_utc"
        else:
            section, ordinal = record
            stream = f"track.{section}"
            locator = None
            kind = "track"
            at = position.fixUtcMs
            basis = "gps"
        if handling.withheld:
            at = None
        source = Source(family="packet", file=capture, revision=revision,
                        stream=stream, ordinal=ordinal)
        event = _event(scope_key, revision, capture, record)
        clock = Clock(basis=basis if at is not None else "unknown",
                      observedUtcMs=at, segment=stream)
        rows.append(Place(scope_key=scope_key, source=source, event=event, handling=handling,
                          time=clock, links=Links(packet=locator), position=position,
                          seen={"kind": kind}))
    return tuple(rows)


def resolve_packet(place: Place, frame: FramePacket | IndexRow, *, scope_key: bytes,
                   capture: str, digest: str) -> PacketLocator | None:
    """Check a candidate from the currently authorized frame index before navigation."""
    if (place.handling.scope not in ("local", "shared") or place.handling.withheld
            or place.position.state == "withheld"):
        return None
    locator = place.links.packet
    if (locator is None or place.source.file != capture
            or place.source.revision != _revision(scope_key, sha256_digest(digest))
            or place.event != _event(scope_key, place.source.revision, capture, locator)):
        return None
    candidate = PacketLocator(capture, frame.section, frame.interface, frame.ordinal,
                              frame.source_offset)
    return locator if locator == candidate else None
