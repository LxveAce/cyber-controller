"""Offline v1 scanner reports and receipts. Payloads have no transport integrity tag."""

import struct
from dataclasses import dataclass, field
from io import BytesIO

from . import wire

VERSION = 1
MAX_BYTES = 1400
_DATA = 4
_ANSWER = 5
_POLL = 0x02
_FORGOTTEN = 0x02
_POLL_RESPONSE = 0x04
_BUSY = 0x08
_HEADER = struct.Struct("<cBBII")
_BATCH = struct.Struct("<IBBB")
_REPORT = struct.Struct("<BI")
_RECEIPT = struct.Struct("<BB")
_COMMAND = struct.Struct("<BB")
_EXTENSION = struct.Struct("<HB")
_ROUTE = struct.Struct("<6sBB")


@dataclass(frozen=True, slots=True)
class Report:
    created_ms: int
    body: str
    record: wire.NodeRecord | wire.Relayed = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "record", wire.decode_report(self.body))


@dataclass(frozen=True, slots=True)
class Data:
    session: int
    seq: int
    clock_ms: int
    last_command: int
    flags: int
    reports: tuple[Report, ...]
    version: int = VERSION

    def __post_init__(self):
        if self.version != VERSION or self.flags & ~0x0F:
            raise ValueError("unsupported data version or flags")


@dataclass(frozen=True, slots=True)
class Command:
    ident: int
    body: str

    def __post_init__(self):
        if (not 1 <= len(self.body) <= 95 or not self.body.startswith("#")
                or not self.body.isascii() or not self.body.isprintable() or "*" in self.body):
            raise ValueError("invalid stored command")


@dataclass(frozen=True, slots=True)
class Relay:
    address: bytes
    kind: int
    commands: tuple[Command, ...]

    def __post_init__(self):
        if len(self.address) != 6 or self.kind not in (0, 1) or len(self.commands) > 4:
            raise ValueError("invalid relay entry")


@dataclass(frozen=True, slots=True)
class Answer:
    session: int
    seq: int
    flags: int = 0
    commands: tuple[Command, ...] = ()
    delay_ms: int | None = None
    relays: tuple[Relay, ...] = ()
    version: int = VERSION

    def __post_init__(self):
        if self.version != VERSION or self.flags & ~0x1F:
            raise ValueError("unsupported answer version or flags")
        if len(self.commands) > 4 or len(self.relays) > 17:
            raise ValueError("too many commands or relays")
        if self.relays and self.delay_ms is None:
            raise ValueError("missing relay delay")

    def acknowledges(self, data: Data) -> bool:
        """Match a delivery receipt within one peer exchange."""
        return (self.session == data.session and self.seq == data.seq
                and not self.flags & (_FORGOTTEN | _POLL_RESPONSE | _BUSY)
                and not data.flags & _POLL)


def _commands(commands: tuple[Command, ...]) -> bytes:
    return b"".join(_COMMAND.pack(cmd.ident, len(cmd.body)) + cmd.body.encode("ascii")
                    for cmd in commands)


def encode(frame: Data | Answer) -> bytes:
    """Serialize one local example, retaining the original spelling of report fields."""
    kind = _DATA if isinstance(frame, Data) else _ANSWER
    try:
        out = bytearray(_HEADER.pack(b"Q", frame.version, kind, frame.session, frame.seq))
        if isinstance(frame, Data):
            out += _BATCH.pack(frame.clock_ms, frame.last_command, frame.flags, len(frame.reports))
            for report in frame.reports:
                out += _REPORT.pack(len(report.body), report.created_ms)
                out += report.body.encode("ascii")
        else:
            out += _RECEIPT.pack(frame.flags, len(frame.commands))
            out += _commands(frame.commands)
            if frame.delay_ms is not None:
                out += _EXTENSION.pack(frame.delay_ms, len(frame.relays))
                for entry in frame.relays:
                    out += _ROUTE.pack(entry.address, entry.kind, len(entry.commands))
                    out += _commands(entry.commands)
    except struct.error as exc:
        raise ValueError("invalid record field") from exc
    if len(out) > MAX_BYTES:
        raise ValueError("record too long")
    return bytes(out)


def decode(payload: bytes) -> Data | Answer:
    """Reject the whole payload on any unsupported or malformed field."""
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise ValueError("invalid record input")
    source = BytesIO(payload)

    def read(size: int) -> bytes:
        chunk = source.read(size)
        if len(chunk) != size:
            raise ValueError("truncated record")
        return chunk

    def unpack(layout: struct.Struct) -> tuple:
        return layout.unpack(read(layout.size))

    def commands(count: int) -> tuple[Command, ...]:
        if count > 4:
            raise ValueError("too many commands")
        result = []
        for _ in range(count):
            ident, size = unpack(_COMMAND)
            result.append(Command(ident, read(size).decode("ascii")))
        return tuple(result)

    magic, version, kind, session, seq = unpack(_HEADER)
    if magic != b"Q" or version != VERSION:
        raise ValueError("unsupported record prefix or version")
    if kind == _DATA:
        clock, last, flags, count = unpack(_BATCH)
        reports = []
        for _ in range(count):
            size, created = unpack(_REPORT)
            reports.append(Report(created, read(size).decode("ascii")))
        frame = Data(session, seq, clock, last, flags, tuple(reports))
    elif kind == _ANSWER:
        flags, count = unpack(_RECEIPT)
        direct = commands(count)
        delay = None
        relays = []
        if source.tell() < len(payload):
            delay, count = unpack(_EXTENSION)
            if count > 17:
                raise ValueError("too many relay entries")
            for _ in range(count):
                address, route_kind, n = unpack(_ROUTE)
                relays.append(Relay(address, route_kind, commands(n)))
        frame = Answer(session, seq, flags, direct, delay, tuple(relays))
    else:
        raise ValueError("unsupported record type")
    if source.tell() != len(payload):
        raise ValueError("trailing record bytes")
    return frame


class Receiver:
    """Count data deliveries in one offline replay, including retries from older sessions."""

    def __init__(self):
        self._latest: dict[tuple[bytes, int], int] = {}
        self.delivered = 0
        self.duplicates = 0

    def receive(self, sender: bytes, payload: bytes) -> Data | None:
        if not isinstance(sender, bytes) or len(sender) != 6:
            raise ValueError("invalid sender address")
        frame = decode(payload)
        if not isinstance(frame, Data):
            raise ValueError("expected data")
        key = sender, frame.session
        previous = self._latest.get(key)
        if previous is not None:
            advance = (frame.seq - previous) & 0xFFFFFFFF
            if advance == 0 or advance >= 1 << 31:
                self.duplicates += 1
                return None
        self._latest[key] = frame.seq
        self.delivered += 1
        return frame
