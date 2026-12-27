"""Sort and filter a long result before sending its first rows."""

import re
from dataclasses import is_dataclass
from decimal import Decimal
from enum import Enum

from .commands import Paged, Refused, Sift, columns_of

_ADDRESS = re.compile(r"(?:[0-9a-f]{2}[:-])+[0-9a-f]{2}|(?=.*[a-f])[0-9a-f]{8,}")
_DIGITS = re.compile("[0-9]+")


def _natural(text):
    def digits(match):
        part = match[0].lstrip("0") or "0"
        return chr(len(part)) + part

    text = text.lower()
    if not _ADDRESS.fullmatch(text):
        text = _DIGITS.sub(digits, text)
    return text.encode("utf-16-be", "surrogatepass")


def _text(value, words=None):
    if words and isinstance(value, (str, Enum)):
        key = value.value if isinstance(value, Enum) else value
        return words.get(key, key)
    if type(value) is str:
        return value
    if type(value) is bool:
        return "Yes" if value else "No"
    if type(value) is int:
        return str(value)
    if isinstance(value, float):
        if value == 0:
            return "0"
        if 1e-6 <= abs(value) < 1e21:
            return format(Decimal(repr(value)), "f").removesuffix(".0")
        return repr(value).replace("e-0", "e-")
    if isinstance(value, list):
        return ", ".join(_text(item, words) for item in value)
    if is_dataclass(value):
        return ", ".join(_shown(getattr(value, key), shown, labels)
                         for key, _, shown, _, labels in columns_of(type(value)))
    if isinstance(value, Enum):
        return _text(value.value)
    return str(value)


def _shown(value, shown, labels=None):
    if isinstance(value, Enum):
        value = value.value
    if value is None or value == "" or value == []:
        return shown.empty or ""
    text = _text(value, labels)
    return f"{text} {shown.unit}" if shown.unit else text


def listed(rows, sift: Sift | None, *, limit=500) -> Paged:
    if limit < 0:
        raise ValueError("The row limit cannot be negative.")
    limit = min(limit, 500)
    size = len(rows)
    if not rows:
        return Paged([], 0)
    columns = {wire: (name, shown, choices, labels)
               for name, wire, shown, choices, labels in columns_of(type(rows[0]))}
    if sift and sift.sort is not None and sift.sort not in columns:
        raise Refused("invalid", "Choose a sortable column.", field="sift")
    if size <= limit:
        return Paged(rows, size)
    if sift and (words := sift.find.lower().split()):
        fields = [(key, meta, labels) for key, meta, _, labels in columns.values()]

        def matches(row):
            text = " ".join([_shown(getattr(row, key), meta, labels) for key, meta, labels in fields]).lower()
            return all(word in text for word in words)

        rows = [row for row in rows if matches(row)]
    if sift and sift.sort is not None:
        name, shown, choices, labels = columns[sift.sort]

        def order(row):
            value = getattr(row, name)
            if isinstance(value, Enum):
                value = value.value
            if value is None or value == "" or value == []:
                return not sift.down, 0
            if choices:
                value = choices.index(value)
            elif not isinstance(value, (int, float)):
                value = _natural(value if isinstance(value, str) else _shown(value, shown, labels))
            return sift.down, value

        rows = sorted(rows, key=order, reverse=sift.down)
    return Paged(rows[:limit], len(rows), all=size)
