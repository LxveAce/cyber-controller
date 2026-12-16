"""Decode supplied console blocks into inert, redacted timeline records.

Sequence numbers and session names belong to the supplied capture. They are not
inferred from host clocks or serial ports. A write receipt describes the host
boundary only; it never proves device delivery.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

from src.core.redaction import Known, redact

Channel = Literal["serial", "host", "tool"]
Direction = Literal["in", "out"]
MAX_BLOCKS = 100_000
MAX_LINE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class Block:
    at_ms: int
    channel: Channel
    direction: Direction
    session: str
    sequence: int
    data: bytes


@dataclass(frozen=True, slots=True)
class Receipt:
    at_ms: int
    session: str
    disposition: Literal["definitely_not_written", "delivery_uncertain", "host_write_complete"]
    bytes_requested: int
    bytes_reported: int | None = None


@dataclass(frozen=True, slots=True)
class Span:
    at_ms: int
    channel: Channel
    direction: Direction
    session: str
    kind: Literal["text", "gap", "receipt"]
    text: str
    hex: str | None = None
    missing_blocks: int | None = None
    disposition: str | None = None
    bytes_requested: int | None = None
    bytes_reported: int | None = None


def _uint(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**64


def _visible(value: str) -> str:
    return "".join(char if char.isprintable() else f"\\u{ord(char):04x}" for char in value)


def decode(records: list[Block | Receipt], *, known: Known = Known()) -> tuple[Span, ...]:
    """Return a bounded timeline. Search only Span.text, never supplied bytes.

    A gap or reconnect ends a pending line. A partial UTF-8 character then becomes
    a replacement mark. Hex is withheld for any line changed by redaction.
    """
    if len(records) > MAX_BLOCKS:
        raise ValueError("Too many console records")
    if not isinstance(known, Known):
        raise ValueError("Expected redaction values")
    output: list[Span] = []
    pending: dict[tuple[str, str, str], tuple[int, bytes]] = {}
    last: dict[tuple[str, str], tuple[str, int]] = {}
    previous_time = -1

    def emit(key: tuple[str, str, str]) -> None:
        item = pending.pop(key, None)
        if item is None or not item[1]:
            return
        at_ms, raw = item
        source = raw.decode("utf-8", errors="replace")
        masked = redact(source, known)
        if masked.not_looked_for:
            raise ValueError("Too many private values for redaction")
        output.append(Span(at_ms, key[0], key[1], key[2], "text",
                           _visible(masked.text),
                           None if masked.text != source or "\ufffd" in source else raw.hex(" ")))

    for record in records:
        if not isinstance(record, (Block, Receipt)) or not _uint(record.at_ms):
            raise ValueError("Invalid console record")
        if record.at_ms < previous_time:
            raise ValueError("Console times must be ordered")
        previous_time = record.at_ms
        if type(record.session) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", record.session):
            raise ValueError("Invalid capture session")
        if isinstance(record, Receipt):
            if (record.disposition not in ("definitely_not_written", "delivery_uncertain",
                                            "host_write_complete")
                    or not _uint(record.bytes_requested)
                    or (record.bytes_reported is not None and
                        (not _uint(record.bytes_reported)
                         or record.bytes_reported > record.bytes_requested))):
                raise ValueError("Invalid host write receipt")
            output.append(Span(record.at_ms, "serial", "out", record.session, "receipt",
                               "Host write receipt", disposition=record.disposition,
                               bytes_requested=record.bytes_requested,
                               bytes_reported=record.bytes_reported))
            continue
        if (record.channel not in ("serial", "host", "tool")
                or record.direction not in ("in", "out")
                or not _uint(record.sequence) or type(record.data) is not bytes
                or len(record.data) > MAX_LINE_BYTES):
            raise ValueError("Invalid console block")
        stream = (record.channel, record.direction)
        key = (*stream, record.session)
        old = last.get(stream)
        if old is not None:
            old_session, old_sequence = old
            if old_session != record.session or record.sequence != old_sequence + 1:
                emit((*stream, old_session))
                missing = record.sequence - old_sequence - 1 if old_session == record.session else None
                if missing is not None and missing < 0:
                    raise ValueError("Console sequence went backwards")
                output.append(Span(record.at_ms, *key, "gap", "Capture continuity unknown",
                                   missing_blocks=missing))
        last[stream] = (record.session, record.sequence)
        at_ms, data = pending.get(key, (record.at_ms, b""))
        data += record.data
        while b"\n" in data:
            line, data = data.split(b"\n", 1)
            pending[key] = (at_ms, line + b"\n")
            emit(key)
            at_ms = record.at_ms
        if len(data) > MAX_LINE_BYTES:
            raise ValueError("Console line exceeds limit")
        pending[key] = (at_ms, data)
    for key in tuple(pending):
        emit(key)
    return tuple(sorted(output, key=lambda span: span.at_ms))


def search(spans: tuple[Span, ...], term: str) -> tuple[Span, ...]:
    """Find only previously masked, inert text."""
    if not term or len(term) > 256:
        raise ValueError("Invalid search term")
    return tuple(span for span in spans if term.casefold() in span.text.casefold())
