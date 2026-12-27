"""Quartermaster serial frames. The link owns line assembly and per-sender counters."""

import re
from dataclasses import dataclass
from functools import reduce
from operator import xor
from typing import Literal, get_args


@dataclass(frozen=True, slots=True)
class Frame:
    type: str
    fields: tuple[str, ...]
    sum_ok: bool
    origin: str | None
    seq: int | None

    @property
    def relay_origin(self) -> str | None:
        """A damaged payload can still have an intact relay envelope."""
        if (self.sum_ok and self.type == "R" and self.origin
                and re.fullmatch(r"[0-9a-f]{12}", self.origin)):
            return self.origin
        return None


@dataclass(frozen=True, slots=True)
class Hello:
    protocol: int
    node_id: str
    firmware: str
    chip: str
    flash_mb: int
    psram_mb: int
    board: str
    capabilities: tuple[str, ...]
    country: str
    plan_version: int
    state: str


@dataclass(frozen=True, slots=True)
class WifiSeen:
    seq: int
    age_ms: int
    bssid: str
    rssi: int
    channel: int
    mhz: int
    auth: int
    pairwise: int
    group: int
    flags: int
    ssid: str

    @property
    def hidden(self) -> bool:
        return not self.ssid.strip("\x00")

    @property
    def wps(self) -> bool:
        return bool(self.flags & 2)


@dataclass(frozen=True, slots=True)
class BleSeen:
    seq: int
    age_ms: int
    address: str
    address_type: int
    rssi: int
    flags: int
    manufacturer: int | None
    name: str


@dataclass(frozen=True, slots=True)
class Status:
    seq: int
    uptime_ms: int
    sweeps: int
    last_sweep_ms: int
    networks: int
    devices: int
    dropped: int
    plan_version: int
    free_heap: int
    state: str


@dataclass(frozen=True, slots=True)
class Ack:
    seq: int
    command: str
    result: str
    detail: str

    @property
    def ok(self) -> bool:
        return self.result == "ok"


@dataclass(frozen=True, slots=True)
class Note:
    seq: int
    text: str


@dataclass(frozen=True, slots=True)
class Cluster:
    seq: int
    channel: int
    pairing_seconds: int
    admitted: int
    state: str
    relayed: int
    dropped: int


@dataclass(frozen=True, slots=True)
class Member:
    seq: int
    node_id: str
    link: str
    heard_ms: int | None
    rssi: int | None
    frames: int
    resent: int
    via: str | None
    hops: int | None


@dataclass(frozen=True, slots=True)
class Candidate:
    seq: int
    node_id: str
    rssi: int
    firmware: str
    board: str


NodeRecord = Hello | WifiSeen | BleSeen | Status | Ack | Note


@dataclass(frozen=True, slots=True)
class Relayed:
    origin: str
    record: NodeRecord


WireRecord = NodeRecord | Cluster | Member | Candidate | Relayed

_MAX_LINE = 240
_UINT32 = 0xFFFFFFFF
_NODE_TYPES = {"H", "W", "B", "S", "A", "L"}
_TYPES = _NODE_TYPES | {"C", "N", "J", "R"}


def _checksum(body: str) -> str:
    return f"{reduce(xor, body.encode('ascii'), 0):02X}"


def encode(command: str, *args: str) -> str:
    """Return one checksummed command including its LF."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,15}", command) or len(args) > 10:
        raise ValueError("invalid command or argument count")
    for arg in args:
        if not arg.isascii() or not arg.isprintable() or "," in arg or "*" in arg:
            raise ValueError("invalid command argument")
    body = ",".join((command, *args))
    if len(body) + 5 > _MAX_LINE:
        raise ValueError("command too long")
    return f"#{body}*{_checksum(body)}\n"


def seq_gap(expected: int, got: int) -> tuple[int, bool]:
    """Return missing lines and whether the sender appears to have restarted."""
    gap = (got - expected) & _UINT32
    return (0, True) if gap >= 1 << 31 else (gap, False)


def _uint(value: str, limit: int = _UINT32) -> int:
    if value.isdecimal() and (number := int(value)) <= limit:
        return number
    raise ValueError("invalid unsigned field")


def _rssi(value: str) -> int:
    if value.removeprefix("-").isdecimal() and -128 <= (number := int(value)) <= 127:
        return number
    raise ValueError("invalid signal strength")


def _node_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{12}", value):
        raise ValueError("invalid node id")
    return value.lower()


def _address(value: str) -> str:
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        raise ValueError("invalid address")
    return value.upper()


def _hex(value: str, digits: int) -> int:
    if len(value) > digits or not re.fullmatch(r"[0-9a-fA-F]+", value):
        raise ValueError("invalid hex field")
    return int(value, 16)


def _name(value: str, max_bytes: int) -> str:
    if len(value) > 2 * max_bytes or not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", value):
        raise ValueError("invalid hex name")
    return bytes.fromhex(value).decode("utf-8", "replace")


def _state(value: str) -> str:
    if value not in ("idle", "run"):
        raise ValueError("invalid node state")
    return value


def parse(line: str) -> Frame | None:
    """Ignore boot text and unknown types. Keep damaged marked lines countable."""
    frame = _frame(line)
    if frame and frame.type and frame.type not in _TYPES:
        return None
    return frame


LineKind = Literal["text", "damaged", "unknown", "unusable", "known"]
LINE_KINDS = get_args(LineKind)


def line_kind(line: str) -> tuple[LineKind, str]:
    frame = _frame(line)
    if frame is None:
        return "text", ""
    if not frame.sum_ok:
        return "damaged", ""
    if frame.type not in _TYPES:
        return "unknown", ""
    origin = frame.relay_origin or ""
    try:
        decode(frame)
    except ValueError:
        return "unusable", origin
    return "known", origin


def unsupported_identity(line: str) -> bool:
    frame = parse(line)
    if not frame or frame.type != "H" or not frame.sum_ok or not frame.fields:
        return False
    version, *rest = frame.fields
    if not version.isdecimal() or version == "1":
        return False
    try:
        _node("H", ("1", *rest))
    except ValueError:
        return False
    return True


def _frame(line: str) -> Frame | None:
    if not line.startswith("@"):
        return None
    if len(line) > _MAX_LINE + 1:
        return Frame("", (), False, None, None)
    text = line.removesuffix("\n").removesuffix("\r")
    body, star, checksum = text[1:].partition("*")
    kind, *payload = body.split(",")
    if kind not in _TYPES and not re.fullmatch("[A-Z]", kind):
        return Frame("", (), False, None, None)
    valid = (
        len(text) < _MAX_LINE
        and text.isascii()
        and text.isprintable()
        and star == "*"
        and checksum == _checksum(body)
    )
    fields = tuple(payload)
    origin = None
    seq = None
    if valid and fields:
        if kind == "R":
            origin = fields[0].lower()
        elif kind != "H" and fields[0].isdecimal():
            number = int(fields[0])
            if number <= _UINT32:
                seq = number
    return Frame(kind, fields, valid, origin, seq)


def _node(kind: str, fields: tuple[str, ...]) -> NodeRecord:
    match kind, fields:
        case "H", (version, ident, fw, chip, flash, psram, board, caps, country, plan, state):
            if version != "1":
                raise ValueError("unsupported node protocol")
            if not fw or not board or not re.fullmatch(r"\d+\.\d+", chip):
                raise ValueError("invalid board identity")
            capabilities = tuple(caps.split("+"))
            if not re.fullmatch(r"[A-Z]{2}|01", country) or not all(capabilities):
                raise ValueError("invalid country or capabilities")
            return Hello(
                1, _node_id(ident), fw, chip, _uint(flash), _uint(psram), board,
                capabilities, country, _uint(plan), _state(state),
            )
        case "W", (seq, age, mac, rssi, channel, mhz, auth, pair, group, flags, ssid):
            return WifiSeen(
                _uint(seq), _uint(age), _address(mac), _rssi(rssi), _uint(channel, 255),
                _uint(mhz, 65535), _uint(auth, 255), _uint(pair, 255), _uint(group, 255),
                _hex(flags, 4), _name(ssid, 32),
            )
        case "B", (seq, age, mac, address_type, rssi, flags, manufacturer, name):
            if manufacturer and len(manufacturer) != 4:
                raise ValueError("invalid manufacturer id")
            return BleSeen(
                _uint(seq), _uint(age), _address(mac), _uint(address_type, 1), _rssi(rssi),
                _hex(flags, 2), _hex(manufacturer, 4) if manufacturer else None, _name(name, 64),
            )
        case "S", (seq, uptime, sweeps, last, networks, devices, dropped, plan, heap, state):
            return Status(
                _uint(seq), _uint(uptime), _uint(sweeps), _uint(last), _uint(networks),
                _uint(devices), _uint(dropped), _uint(plan), _uint(heap), _state(state),
            )
        case "A", (seq, command, result, detail):
            if not 1 <= len(command) <= 16 or result not in ("ok", "err") or len(detail) > 96:
                raise ValueError("invalid acknowledgment")
            return Ack(_uint(seq), command, result, detail)
        case "L", (seq, text) if len(text) <= 96:
            return Note(_uint(seq), text)
    raise ValueError("invalid node record")


def _report(kind: str, fields: tuple[str, ...]) -> NodeRecord | Relayed:
    match kind, fields:
        case "R", (ident, marker, *payload) if marker.startswith("@"):
            origin = _node_id(ident)
            record = _node(marker[1:], tuple(payload))
            if isinstance(record, Hello) and record.node_id != origin:
                raise ValueError("relayed identity mismatch")
            return Relayed(origin, record)
    return _node(kind, fields)


def decode_report(body: str) -> NodeRecord | Relayed:
    """Read a stored node report without a serial checksum or line ending."""
    if len(body) > (250 if body.startswith("@R,") else 206):
        raise ValueError("report too long")
    if not body.startswith("@") or not body.isascii() or not body.isprintable() or "*" in body:
        raise ValueError("invalid report body")
    marker, *fields = body.split(",")
    return _report(marker[1:], tuple(fields))


def decode(frame: Frame) -> WireRecord:
    """Raise ValueError if a marked line cannot be used as board state."""
    if not frame.sum_ok:
        raise ValueError("invalid frame or checksum")
    if frame.type in _NODE_TYPES or frame.type == "R":
        return _report(frame.type, frame.fields)
    match frame.type, frame.fields:
        case "C", (seq, channel, seconds, admitted, state, relayed, dropped):
            return Cluster(
                _uint(seq), _uint(channel), _uint(seconds), _uint(admitted),
                _state(state), _uint(relayed), _uint(dropped),
            )
        case "N", (seq, ident, link, heard, rssi, frames, resent, *route) if len(route) in (0, 2):
            if link not in ("new", "up", "lost") or bool(heard) != bool(rssi):
                raise ValueError("invalid member link")
            via, hops = route if route else ("", "")
            return Member(
                _uint(seq), _node_id(ident), link, _uint(heard) if heard else None,
                _rssi(rssi) if rssi else None, _uint(frames), _uint(resent),
                _node_id(via) if via else None, _uint(hops) if route else None,
            )
        case "J", (seq, ident, rssi, firmware, board) if len(firmware) <= 8 and len(board) <= 8:
            return Candidate(_uint(seq), _node_id(ident), _rssi(rssi), firmware, board)
    raise ValueError("invalid hub record")
