"""Check the targets, elements and suffix checksum of a DfuSe image."""
import zlib
from struct import Struct

from src.core.firmware.readers import ImageError

_PREFIX = Struct("<5sBIB")
_TARGET = Struct("<6s260xII")
_ELEMENT = Struct("<II")
_SUFFIX = Struct("<8x3sBI")


def read(view: memoryview) -> None:
    suffix = len(view) - _SUFFIX.size
    if suffix < _PREFIX.size:
        raise ImageError("prefix", 0, "DfuSe file is too short for its prefix and suffix")
    magic, version, size, targets = _PREFIX.unpack_from(view)
    if magic != b"DfuSe":
        raise ImageError("prefix", 0, "DfuSe prefix is missing")
    if version != 1:
        raise ImageError("prefix", 5, f"DfuSe version is {version} instead of 1")

    mark, suffix_length, checksum = _SUFFIX.unpack_from(view, suffix)
    size_matches = size in (suffix, len(view))
    if mark != b"UFD":
        if not size_matches:
            raise ImageError("suffix", suffix, "DfuSe suffix is missing or cut short")
        raise ImageError("suffix", suffix + 8, "DfuSe suffix lacks the UFD signature")
    if suffix_length != _SUFFIX.size:
        raise ImageError("suffix", suffix + 11,
                         f"DfuSe suffix length is {suffix_length} instead of 16")
    if not size_matches:
        raise ImageError("size", 6, f"DfuSe size of {size} bytes does not match the file")

    pos = _PREFIX.size
    payload = 0
    data_field = 10
    for _ in range(targets):
        if pos + _TARGET.size > suffix:
            raise ImageError("target", 10, "DfuSe target count exceeds the headers available")
        target = pos
        signature, region, elements = _TARGET.unpack_from(view, target)
        if signature != b"Target":
            raise ImageError("target", target, "DfuSe target signature is missing")
        pos += _TARGET.size
        end = pos + region
        if end > suffix:
            raise ImageError("target", target + 266, "DfuSe target extends into the suffix")

        data_field = target + 270
        for _ in range(elements):
            if pos + _ELEMENT.size > end:
                raise ImageError("element", target + 270,
                                 "DfuSe element count exceeds the headers in the target")
            _, length = _ELEMENT.unpack_from(view, pos)
            data_field = pos + 4
            pos += _ELEMENT.size
            if pos + length > end:
                raise ImageError("element", data_field, "DfuSe element extends past its target")
            payload += length
            pos += length
        if pos != end:
            raise ImageError("element", target + 270, "DfuSe elements leave unused target bytes")

    if pos != suffix:
        raise ImageError("target", 10, "DfuSe targets leave unused bytes before the suffix")
    if not payload:
        raise ImageError("empty", data_field, "DfuSe file contains no element data")
    if checksum != (~zlib.crc32(view[:-4]) & 0xFFFFFFFF):
        raise ImageError("checksum", len(view) - 4, "DfuSe checksum does not match the file")
