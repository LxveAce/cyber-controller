import hashlib
import struct
import zlib
from pathlib import Path

import pytest

from src.core import firmware_file as ff
from src.core import firmware_files, kept_files
from src.core.firmware import fetch, images
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect
from src.core.firmware.schema import Sha256
from tests.tool_file_vectors import dfuse_file

TAKES = frozenset({ff.DFUSE})


def seal(data):
    return data[:-4] + struct.pack("<I", ~zlib.crc32(data[:-4]) & 0xFFFFFFFF)


def target(*payloads, alt=0):
    elements = b"".join(struct.pack("<II", 0x12345678, len(p)) + p for p in payloads)
    return struct.pack("<6sB259xII", b"Target", alt, len(elements), len(payloads)) + elements


def image(*targets, include_suffix=True):
    body = b"".join(targets)
    size = 11 + len(body) + (16 if include_suffix else 0)
    prefix = struct.pack("<5sBIB", b"DfuSe", 1, size, len(targets))
    return seal(prefix + body + b"\xff" * 8 + b"UFD\x10" + bytes(4))


FIRST = target(b"abc")
SECOND = 11 + len(FIRST)
LAST_ELEMENT = SECOND + 274 + 8 + len(b"def")
MULTI = image(FIRST, target(b"def", b"ghi", alt=2))
SUFFIX = len(MULTI) - 16


@pytest.fixture
def stage(data_root, monkeypatch):
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)

    def make(data):
        name = "chosen.bin"
        (Path(firmware_files.folder()) / name).write_bytes(data)
        digest = Sha256(hashlib.sha256(data).hexdigest())
        file = fetch.staged(name, digest, store="firmware-files", role="chosen")
        assert isinstance(file, fetch.KeptFile)
        return file

    return make


def refused(file, rule, offset=None, *, takes=TAKES):
    result = images.check(file, Expect(ff.DFUSE), takes=takes)
    assert isinstance(result, Refused)
    assert result.why == rule
    assert file.name in result.reason
    assert result.ask is None and result.opened is False
    if offset is not None:
        assert f" at {offset:#x} " in result.reason


@pytest.mark.parametrize("data", [
    dfuse_file(),
    dfuse_file(body=b"z" * (ff.HEAD + 1)),
    MULTI,
    image(FIRST, target(b"def", b"ghi", alt=2), include_suffix=False),
    image(target(), target(b"", b"\x00", b"")),
], ids=["fixture", "long", "whole-size", "without-suffix-size", "mixed-empty"])
def test_proved_structure(stage, data):
    result = images.check(stage(data), Expect(ff.DFUSE), takes=TAKES)
    assert isinstance(result, images.Checked)
    assert result.kind == ff.DFUSE
    assert result.proved == {"structure"} and not result.notes


@pytest.mark.parametrize("offset,value,rule", [
    (0, b"X", "prefix"),
    (5, b"\x02", "prefix"),
    (6, struct.pack("<I", len(MULTI) - 1), "size"),
    (10, b"\x01", "target"),
    (10, b"\x03", "target"),
    (SECOND, b"X", "target"),
    (SECOND + 266, struct.pack("<I", 23), "target"),
    (SECOND + 270, struct.pack("<I", 1), "element"),
    (SECOND + 270, struct.pack("<I", 3), "element"),
    (LAST_ELEMENT + 4, struct.pack("<I", 4), "element"),
    (SUFFIX + 8, b"X", "suffix"),
    (SUFFIX + 11, b"\x0f", "suffix"),
])
def test_bad_field_with_good_crc(stage, offset, value, rule):
    changed = MULTI[:offset] + value + MULTI[offset + len(value):]
    refused(stage(seal(changed)), rule, offset)


@pytest.mark.parametrize("cut", [5, 26, 100, SECOND + 1, LAST_ELEMENT + 6,
                                 LAST_ELEMENT + 9, SUFFIX + 13])
def test_truncated_file(stage, cut):
    if cut < 27:
        refused(stage(MULTI[:cut]), "prefix", 0)
    else:
        refused(stage(MULTI[:cut]), "suffix", cut - 16)


def test_truncated_suffix_when_size_excludes_it(stage):
    data = image(FIRST, include_suffix=False)[:-1]
    refused(stage(data), "suffix", len(data) - 16)


def test_short_target_header_with_intact_suffix(stage):
    refused(stage(image(FIRST[:273])), "target", 10)


def test_short_element_header_with_intact_suffix(stage):
    short = FIRST[:266] + struct.pack("<II", 7, 1) + bytes(7)
    refused(stage(image(short)), "element", 11 + 270)


def test_payload_cannot_cross_into_next_target(stage):
    changed = MULTI[:11 + 274 + 4] + struct.pack("<I", 4) + MULTI[11 + 274 + 8:]
    refused(stage(seal(changed)), "element", 11 + 274 + 4)


@pytest.mark.parametrize("data,offset", [
    (image(), 10),
    (image(target()), 11 + 270),
    (dfuse_file(body=b""), 11 + 274 + 4),
], ids=["no-targets", "no-elements", "no-payload"])
def test_empty(stage, data, offset):
    refused(stage(data), "empty", offset)


def test_empty_before_checksum(stage):
    data = bytearray(image())
    data[-1] ^= 1
    refused(stage(data), "empty", 10)


@pytest.mark.parametrize("offset", [SUFFIX - 1, SUFFIX, -1])
def test_checksum(stage, offset):
    data = bytearray(MULTI)
    data[offset] ^= 1
    refused(stage(data), "checksum", len(data) - 4)


def test_kind_conflicts(stage):
    refused(stage(MULTI), "kind", takes=frozenset({ff.FLIPPER_PACKAGE}))


def test_known_other_kind(stage):
    refused(stage(b"PK\x03\x04"), "kind")


def test_raw(stage):
    result = images.check(stage(MULTI), Expect("raw"), takes=TAKES)
    assert isinstance(result, images.Checked)
    assert result.kind == ff.UNKNOWN and not result.proved
    assert result.notes == ("No structure was checked for raw bytes.",)


def test_over_limit(stage, monkeypatch):
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(MULTI) - 1)
    result = images.check(stage(MULTI), Expect(ff.DFUSE), takes=TAKES)
    assert isinstance(result, images.Checked)
    assert result.kind == ff.UNKNOWN and not result.proved
    assert result.notes == ("The file exceeds the size limit for checking its structure.",)
