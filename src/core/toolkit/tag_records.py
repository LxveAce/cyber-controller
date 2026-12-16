"""Normalize offline tag reports without retaining identifiers or following links."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping


MAX_MESSAGE = 4096
MAX_RECORDS = 32
MAX_VALUE = 1024
URI_PREFIXES = (
    "", "http://www.", "https://www.", "http://", "https://", "tel:",
    "mailto:", "ftp://anonymous:anonymous@", "ftp://ftp.", "ftps://",
    "sftp://", "smb://", "nfs://", "ftp://", "dav://", "news:",
    "telnet://", "imap:", "rtsp://", "urn:", "pop:", "sip:", "sips:",
    "tftp:", "btspp://", "btl2cap://", "btgoep://", "tcpobex://",
    "irdaobex://", "file://", "urn:epc:id:", "urn:epc:tag:",
    "urn:epc:pat:", "urn:epc:raw:", "urn:epc:", "urn:nfc:",
)


@dataclass(frozen=True, slots=True)
class TagRecord:
    kind: Literal["text", "uri", "other"]
    value: str | None = None
    language: str | None = None


@dataclass(frozen=True, slots=True)
class TagReport:
    technology: Literal["nfc", "lf"]
    reader: Literal["pm0", "proxmark3"]
    reader_variant: str
    reader_revision: str | None
    masked_id: str | None
    tag_type: str | None
    lf_format: str | None
    records: tuple[TagRecord, ...]
    ndef_status: Literal["absent", "parsed", "malformed", "oversize"]
    compatibility_verified: bool = False


def _label(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if type(value) is not str or not value or len(value) > 80 or not value.isprintable():
        raise ValueError("Expected a short printable label")
    return value


def _masked_id(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or not value or len(value) > 64:
        raise ValueError("Invalid identifier")
    digits = value.replace(":", "").replace("-", "").replace(" ", "")
    if not digits or any(c not in "0123456789abcdefABCDEF" for c in digits):
        raise ValueError("Invalid identifier")
    return "*" * max(4, len(digits) - 4) + digits[-4:].upper()


def parse_ndef(message: bytes) -> tuple[TagRecord, ...]:
    """Read one complete, unchunked NDEF message with bounded payloads."""
    if type(message) is not bytes or not message or len(message) > MAX_MESSAGE:
        raise ValueError("Invalid NDEF message size")
    records: list[TagRecord] = []
    at = 0
    while at < len(message):
        if len(records) >= MAX_RECORDS or len(message) - at < 3:
            raise ValueError("Invalid NDEF record header")
        header = message[at]
        first, last = bool(header & 0x80), bool(header & 0x40)
        chunked, short, has_id = bool(header & 0x20), bool(header & 0x10), bool(header & 0x08)
        tnf = header & 0x07
        if first != (len(records) == 0) or chunked or tnf in (6, 7):
            raise ValueError("Unsupported NDEF record layout")
        type_len = message[at + 1]
        at += 2
        size_len = 1 if short else 4
        if len(message) - at < size_len + int(has_id):
            raise ValueError("Truncated NDEF length")
        payload_len = int.from_bytes(message[at:at + size_len], "big")
        at += size_len
        id_len = message[at] if has_id else 0
        at += int(has_id)
        if (tnf == 0 and (type_len or id_len or payload_len)) or (tnf == 5 and type_len):
            raise ValueError("Invalid NDEF type fields")
        if payload_len > MAX_VALUE or len(message) - at < type_len + id_len + payload_len:
            raise ValueError("Truncated or oversized NDEF payload")
        record_type = message[at:at + type_len]
        at += type_len + id_len
        payload = message[at:at + payload_len]
        at += payload_len
        record = TagRecord("other")
        if tnf == 1 and record_type == b"T":
            if not payload:
                raise ValueError("Truncated Text record")
            status = payload[0]
            language_len = status & 0x3F
            if status & 0x40 or len(payload) < 1 + language_len:
                raise ValueError("Invalid Text record")
            try:
                language = payload[1:1 + language_len].decode("ascii")
                value = payload[1 + language_len:].decode("utf-16" if status & 0x80 else "utf-8")
            except UnicodeError as exc:
                raise ValueError("Invalid Text encoding") from exc
            record = TagRecord("text", value, language)
        elif tnf == 1 and record_type == b"U":
            if not payload or payload[0] >= len(URI_PREFIXES):
                raise ValueError("Invalid URI record")
            try:
                value = URI_PREFIXES[payload[0]] + payload[1:].decode("utf-8")
            except UnicodeError as exc:
                raise ValueError("Invalid URI encoding") from exc
            record = TagRecord("uri", value)
        records.append(record)
        if last:
            if at != len(message):
                raise ValueError("Trailing bytes after NDEF message")
            return tuple(records)
    raise ValueError("NDEF message has no final record")


def normalize_report(report: Mapping[str, object]) -> TagReport:
    """Accept a synthetic reader report. Reader claims remain unverified metadata."""
    if not isinstance(report, Mapping):
        raise ValueError("Expected a reader report")
    reader = report.get("reader")
    technology = report.get("technology")
    if reader not in ("pm0", "proxmark3") or technology not in ("nfc", "lf"):
        raise ValueError("Unsupported reader or technology")
    variant = _label(report.get("reader_variant"), required=True)
    revision = _label(report.get("reader_revision"))
    tag_type = _label(report.get("tag_type"))
    masked = _masked_id(report.get("id"))
    if technology == "lf":
        if report.get("ndef") is not None:
            raise ValueError("LF report cannot contain NDEF")
        lf_format = _label(report.get("lf_format"), required=True)
        return TagReport(technology, reader, variant, revision, masked, tag_type,
                         lf_format, (), "absent")
    if report.get("lf_format") is not None:
        raise ValueError("NFC report cannot contain an LF format")
    data = report.get("ndef")
    if data is None:
        return TagReport(technology, reader, variant, revision, masked, tag_type,
                         None, (), "absent")
    if type(data) is not bytes:
        raise ValueError("NDEF must be bytes")
    if len(data) > MAX_MESSAGE:
        return TagReport(technology, reader, variant, revision, masked, tag_type,
                         None, (), "oversize")
    try:
        records = parse_ndef(data)
    except ValueError:
        return TagReport(technology, reader, variant, revision, masked, tag_type,
                         None, (), "malformed")
    return TagReport(technology, reader, variant, revision, masked, tag_type,
                     None, records, "parsed")
