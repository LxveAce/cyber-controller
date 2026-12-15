"""Plain and timestamped AVR lines for raw Mode S frames."""

import re

FRAME_HEX = re.compile(r"(?:[0-9A-Fa-f]{14}){1,2}")
_LINE = re.compile(r"(?:\*|@([0-9A-Fa-f]{12}))(" + FRAME_HEX.pattern + r");")


def parse(line: str | bytes) -> tuple[int, str] | None:
    """Return receiver ticks (zero for plain lines) and the frame before parity checks."""
    if isinstance(line, bytes):
        line = line[:42].decode("ascii", "replace")
    match = _LINE.match(line)
    if match is None:
        return None
    ticks, frame = match.groups()
    return int(ticks or "0", 16), frame.upper()


def format(ticks: int, frame_hex: str) -> str:
    if not FRAME_HEX.fullmatch(frame_hex):
        raise ValueError("expected 14 or 28 hexadecimal digits")
    stamp = max(0, ticks) % (1 << 48)
    return f"@{stamp:012X}{frame_hex.upper()};\n"
