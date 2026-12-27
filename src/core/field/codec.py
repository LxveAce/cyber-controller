"""Validation at the boundary between field records and JSON."""

import math
import re
from dataclasses import MISSING, dataclass, field, fields
from enum import StrEnum
from typing import Self


def csv_field(s: object) -> str:
    """Escape a text cell for field exports, including spreadsheet formula prefixes."""
    value = "" if s is None else str(s)
    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        value = "'" + value
    if any(c in value for c in ',"\r\n'):
        return '"' + value.replace('"', '""') + '"'
    return value


def text(value, limit: int = 64) -> str:
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError("invalid text")
    return value


def note(value) -> str:
    return text(value, 160)


def mesh_message_text(value) -> str:
    return text(value, 240)


def identifier(value) -> str:
    if not text(value).strip():
        raise ValueError("empty identifier")
    return value


def filename(value) -> str:
    if identifier(value) in (".", "..") or re.search(r'[/\\:\x00-\x1f]', value):
        raise ValueError("expected a file name")
    return value


def pattern(expression: str):
    regex = re.compile(expression)

    def parse(value):
        if not isinstance(value, str) or not regex.fullmatch(value):
            raise ValueError("invalid format")
        return value

    return parse


def choice(*values: str):
    def parse(value):
        if value not in values:
            raise ValueError("invalid choice")
        return value

    return parse


def mac(value) -> str:
    address = text(value).upper()
    if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", address):
        raise ValueError("invalid MAC")
    return address


def hexbytes(value, limit: int = 64) -> str:
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2})*", text(value, limit * 2)):
        raise ValueError("invalid hex bytes")
    return value


def frame_hex(value) -> str | None:
    return None if value is None else hexbytes(value, 1024)


def advertisement_hex(value) -> str | None:
    return None if value is None else hexbytes(value, 255)


def boolean(value) -> bool:
    if type(value) is not bool:
        raise ValueError("expected a boolean")
    return value


def integer(value, low: int = 0, high: int = 2**63 - 1) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid integer")
    return value


def number(value, low: float = -math.inf, high: float = math.inf) -> float:
    if type(value) not in (float, int):
        raise ValueError("expected a number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("number too large") from exc
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError("number out of range")
    return result


def epoch(value) -> float:
    # The upper bound is exclusive, at the start of year 10000 UTC.
    seconds = nonnegative(value)
    if seconds >= 253402300800:
        raise ValueError("invalid epoch seconds")
    return seconds


def export_epoch(value) -> float:
    # Windows date formatters cannot cover the full range of stored timestamps.
    seconds = epoch(value)
    if seconds >= 32535216000:
        raise ValueError("invalid export epoch seconds")
    return seconds


def nonnegative(value) -> float:
    return number(value, 0)


def latitude(value) -> float:
    return number(value, -90, 90)


def longitude(value) -> float:
    return number(value, -180, 180)


def heading(value) -> float:
    return number(value, 0, 360)


def rssi(value) -> int:
    return integer(value, -127, 0)


def optional(parse):
    return lambda value: None if value is None else parse(value)


def sequence(parse, limit: int | None = None):
    def read(values):
        if not isinstance(values, (list, tuple)) or (limit is not None and len(values) > limit):
            raise ValueError("invalid sequence")
        return tuple(parse(v) for v in values)

    return read


def mapping(parse, limit: int | None = None):
    def read(values):
        if not isinstance(values, dict) or (limit is not None and len(values) > limit):
            raise ValueError("invalid mapping")
        return {text(k): parse(v) for k, v in values.items()}

    return read


def structure(**schema):
    def read(values):
        if not isinstance(values, dict):
            raise ValueError("expected an object")
        return {k: parse(values.get(k)) for k, parse in schema.items()}

    return read


def scalar(value):
    if value is None or type(value) is bool:
        return value
    if isinstance(value, str):
        return note(value)
    number(value)
    return value


def json_value(value, depth=0):
    if depth > 16:
        raise ValueError("too many nested values")
    if isinstance(value, dict):
        return {text(k): json_value(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [json_value(v, depth + 1) for v in value]
    return scalar(value)


def checked(parse, *, default=MISSING):
    """Attach a JSON reader to a dataclass field."""
    return field(default=default, metadata={"parse": parse})


def _encode(value):
    if isinstance(value, Record):
        return value.to_json()
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    return value


class Record:
    def to_json(self) -> dict:
        return {f.name: _encode(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_json(cls, d: dict) -> Self:
        if not isinstance(d, dict):
            raise ValueError("expected an object")
        values = {}
        for f in fields(cls):
            try:
                values[f.name] = f.metadata["parse"](d.get(f.name))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid {cls.__name__}.{f.name}") from exc
        return cls(**values)


_ROW_READERS = {"frame_hex": frame_hex, "advertisement_hex": advertisement_hex}
_MESH_ROW_READERS = {**_ROW_READERS, "text": mesh_message_text}


def _rows(values):
    if not isinstance(values, list):
        raise ValueError("expected a list of rows")
    rows = []
    for row in values:
        if not isinstance(row, dict):
            raise ValueError("expected a row object")
        readers = _ROW_READERS
        if row.get("network") in ("meshtastic", "meshcore") and isinstance(row.get("text"), str):
            readers = _MESH_ROW_READERS
        rows.append({text(k): readers.get(k, json_value)(v) for k, v in row.items()})
    return rows


@dataclass(frozen=True)
class Page(Record):
    rows: list[dict] = checked(_rows)
    next_cursor: int = checked(integer)
    dropped: int = checked(integer)
