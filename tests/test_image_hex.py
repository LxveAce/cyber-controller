import hashlib
from pathlib import Path

import pytest

from src.core import firmware_file as ff
from src.core import firmware_files, kept_files
from src.core.firmware import fetch, images
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect
from src.core.firmware.schema import Sha256
from tests.tool_file_vectors import INTEL_HEX, uf2_file

DATA, EOF = INTEL_HEX.splitlines(keepends=True)
BAD_SUM = INTEL_HEX.replace(b"D4", b"D5")


def record(kind, address=0, data=b"", *, count=None):
    size = len(data) if count is None else count
    body = bytes([size]) + address.to_bytes(2, "big") + bytes([kind]) + data
    return b":" + (body + bytes([-sum(body) & 0xff])).hex().encode()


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


def refused(result, rule, offset=None):
    assert isinstance(result, Refused)
    assert result.why == rule
    assert "chosen.bin" in result.reason
    assert result.ask is None and result.opened is False
    if offset is not None:
        assert f" at {offset:#x} " in result.reason


@pytest.mark.parametrize("kind", [ff.INTEL_HEX, ""])
def test_expected_or_detected_hex(stage, kind):
    result = images.check(stage(INTEL_HEX), Expect(kind), takes=frozenset({ff.INTEL_HEX}))
    assert isinstance(result, images.Checked)
    assert result.kind == ff.INTEL_HEX
    assert result.proved == {"structure"} and not result.notes


@pytest.mark.parametrize("data", [
    b"\r\n" + INTEL_HEX,
    DATA + b":00010001FE",
    b"\r".join([record(2, data=b"\x10\x00"), record(0, 3, b"abc"), record(3, data=bytes(4)),
                b"", record(4, data=b"\xff\xff"), record(0, 0xf000, bytes(range(255))),
                record(5, data=bytes(4)), record(1)]),
    INTEL_HEX.lower().replace(b"\r\n", b"\n\n"),
], ids=["leading-blank", "end-address", "sparse", "lowercase"])
def test_complete_records(stage, data):
    result = images.check(stage(data), Expect(ff.INTEL_HEX), takes=frozenset())
    assert isinstance(result, images.Checked)
    assert result.kind == ff.INTEL_HEX
    assert result.proved == {"structure"} and not result.notes


@pytest.mark.parametrize("data,rule,offset", [
    (b"X" + INTEL_HEX[1:], "record", 0),
    (INTEL_HEX[1:], "record", 0),
    (DATA + b":00000001Fz", "record", len(DATA)),
    (DATA + b":00000001FFF", "record", len(DATA)),
    (DATA + b":00000001", "record", len(DATA)),
    (DATA + record(0, data=b"A", count=2), "length", len(DATA)),
    (record(0, data=bytes(256), count=0), "length", 0),
    (BAD_SUM, "checksum", 0),
    (DATA + b":00000001FE", "checksum", len(DATA)),
    (DATA + record(6), "type", len(DATA)),
    (b"", "eof", 0),
    (DATA, "eof", len(DATA)),
    (INTEL_HEX + EOF, "eof", len(INTEL_HEX)),
    (INTEL_HEX + b"\n" + DATA, "eof", len(INTEL_HEX) + 1),
    (INTEL_HEX + b"?", "eof", len(INTEL_HEX)),
], ids=["colon", "missing-colon", "digit", "odd", "short", "count", "oversize", "data-sum", "end-sum",
        "unknown-type", "empty", "missing-end", "two-ends", "after-end", "junk"])
def test_bad_record(stage, data, rule, offset):
    refused(images.check(stage(data), Expect(ff.INTEL_HEX), takes=frozenset()), rule, offset)


@pytest.mark.parametrize("kind", range(1, 6))
def test_control_count(stage, kind):
    data = DATA + record(kind, data=b"A")
    refused(images.check(stage(data), Expect(ff.INTEL_HEX), takes=frozenset()), "type", len(DATA))


@pytest.mark.parametrize("kind,size", [(2, 2), (3, 4), (4, 2), (5, 4)])
@pytest.mark.parametrize("address", [1, 0x0100])
def test_control_address(stage, kind, size, address):
    data = DATA + record(kind, address, bytes(size))
    refused(images.check(stage(data), Expect(ff.INTEL_HEX), takes=frozenset()), "type", len(DATA))


@pytest.mark.parametrize("data", [uf2_file(), INTEL_HEX, b"\n" + INTEL_HEX],
                         ids=["wrong-kind", "detected", "leading-blank"])
def test_kind_conflicts(stage, data):
    refused(images.check(stage(data), Expect(ff.INTEL_HEX), takes=frozenset({ff.UF2})), "kind")


def test_inconclusive_head_needs_a_verdict_before_tool_check(stage):
    file = stage(b"\n" + BAD_SUM)
    refused(images.check(file, Expect(ff.INTEL_HEX), takes=frozenset({ff.UF2})), "checksum", 1)


def test_incomplete_reader_keeps_the_detected_kind(stage, monkeypatch):
    note = "The reader could not finish."
    reader = images._Reader(lambda view: note, frozenset({ff.ARCHIVE}))
    monkeypatch.setitem(images._READERS, ff.INTEL_HEX, reader)
    file = stage(b"PK\x03\x04")
    result = images.check(file, Expect(ff.INTEL_HEX), takes=frozenset({ff.UF2}))
    assert isinstance(result, images.Checked)
    assert result.kind == ff.ARCHIVE
    assert result.notes == (note,) and not result.proved


@pytest.mark.parametrize("pinned", [False, True])
def test_raw_does_not_check_hex(stage, pinned):
    file = stage(BAD_SUM)
    expect = Expect("raw", sha256=file.sha256 if pinned else None)
    result = images.check(file, expect, takes=frozenset({ff.UF2}))
    assert isinstance(result, images.Checked)
    assert (result.kind, result.chip) == (ff.INTEL_HEX, "")
    assert result.proved == ({"pin"} if pinned else set())
    assert result.notes == ("No structure was checked for raw bytes.",)


def test_wrong_raw_pin(stage):
    expect = Expect("raw", sha256=Sha256("0" * 64))
    refused(images.check(stage(BAD_SUM), expect, takes=frozenset()), "pin")


@pytest.mark.parametrize("kind,data,found", [
    ("raw", BAD_SUM, ff.INTEL_HEX),
    (ff.INTEL_HEX, b"\n" + INTEL_HEX, ff.UNKNOWN),
])
def test_over_limit_keeps_head_kind(stage, monkeypatch, kind, data, found):
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(data) - 1)
    file = stage(data)
    result = images.check(file, Expect(kind, sha256=file.sha256), takes=frozenset({ff.UF2}))
    assert isinstance(result, images.Checked)
    assert result.kind == found and result.proved == {"pin"}
    assert result.notes == ("The file exceeds the size limit for checking its structure.",)
