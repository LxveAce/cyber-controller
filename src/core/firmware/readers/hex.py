"""Check Intel HEX records without mapping their target addresses."""
import binascii
import re

from src.core.firmware.readers import ImageError

_CONTROL_COUNTS = {1: 0, 2: 2, 3: 4, 4: 2, 5: 4}
_MAX_RECORD = 1 + 2 * (5 + 255)


def read(view: memoryview) -> None:
    ended = False
    for line in re.finditer(rb"[^\r\n]+", view):
        start, stop = line.span()
        if ended:
            raise ImageError("eof", start, "Intel HEX file has content after its end record")
        if view[start] != ord(":") or stop - start < 11:
            raise ImageError("record", start, "Intel HEX record needs a colon and at least five bytes")
        if stop - start > _MAX_RECORD:
            if (stop - start) % 2 == 0 or re.search(rb"[^0-9a-fA-F]", view[start + 1:stop]):
                raise ImageError("record", start, "Intel HEX record needs pairs of hex digits")
            raise ImageError("length", start, "Intel HEX record exceeds 255 data bytes")
        try:
            record = binascii.unhexlify(view[start + 1:stop])
        except binascii.Error:
            raise ImageError("record", start, "Intel HEX record needs pairs of hex digits") from None

        count, high, low, kind = record[:4]
        if count != len(record) - 5:
            raise ImageError("length", start, "Intel HEX byte count does not match the data")
        if sum(record) & 0xFF:
            raise ImageError("checksum", start, "Intel HEX record has an incorrect checksum")
        if kind and _CONTROL_COUNTS.get(kind) != count:
            raise ImageError("type", start, "Intel HEX record has an invalid type or byte count")
        if kind >= 2 and (high or low):
            raise ImageError("type", start, "Intel HEX control record needs a zero address")
        ended = kind == 1

    if not ended:
        raise ImageError("eof", len(view), "Intel HEX file is missing its end record")
