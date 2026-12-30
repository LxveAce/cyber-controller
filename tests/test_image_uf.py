import hashlib
import struct
from pathlib import Path

import pytest

from src.core import firmware_file as ff
from src.core import firmware_files, kept_files
from src.core.firmware import fetch, images
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect
from src.core.firmware.schema import Sha256
from tests.tool_file_vectors import FAMILY_ID, uf2_block, uf2_file


@pytest.fixture
def check(data_root, monkeypatch):
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)

    def inspect(data, kind=ff.UF2):
        name = "chosen.bin"
        (Path(firmware_files.folder()) / name).write_bytes(data)
        digest = Sha256(hashlib.sha256(data).hexdigest())
        file = fetch.staged(name, digest, store="firmware-files", role="firmware")
        assert isinstance(file, fetch.KeptFile)
        return images.check(file, Expect(kind), takes=frozenset({ff.UF2}))

    return inspect


def refused(result, rule, offset):
    assert isinstance(result, Refused)
    assert result.why == rule
    assert result.reason.startswith(f"In chosen.bin at {offset:#x} the ")
    assert result.reason.endswith(".")


@pytest.mark.parametrize("data,rule,offset", [
    (b"", "length", 0),
    (uf2_file()[:-1], "length", 512),
    (uf2_file()[:-512], "count", 512),
    (bytes(1024), "magic", 0),
    (uf2_block(1), "count", 0),
    (uf2_block(0, 0), "count", 0),
    (uf2_block(0, 1) + uf2_block(1, 1), "count", 512),
    (uf2_block(0, 3) + uf2_block(2, 3), "count", 512),
    (uf2_block() + uf2_block(1, 3), "count", 512),
    (uf2_block() + uf2_file(), "count", 512),
], ids=["empty", "short-byte", "short-block", "zeros", "missing-first", "zero-total",
        "number-equals-total", "skipped", "changed-total", "early-restart"])
def test_broken_file(check, data, rule, offset):
    refused(check(data), rule, offset)


@pytest.mark.parametrize("start", [0, 512])
@pytest.mark.parametrize("mark", [0, 4, 508])
def test_each_block_needs_all_three_marks(check, start, mark):
    data = bytearray(uf2_file())
    data[start + mark] ^= 1
    refused(check(data), "magic", start)


def test_payload_must_fit_between_header_and_last_mark(check):
    data = bytearray(uf2_file())
    struct.pack_into("<I", data, 512 + 16, 477)
    refused(check(data), "payload", 512)
    struct.pack_into("<I", data, 512 + 16, 476)
    assert check(data).proved == {"structure"}


@pytest.mark.parametrize("data,families", [
    (uf2_file(), (FAMILY_ID,)),
    (uf2_file() + uf2_block(0, 1, field=7), (FAMILY_ID, 7)),
    (uf2_block(0, 1, flags=0), ()),
    (uf2_file(flags=0), (FAMILY_ID,)),
], ids=["whole", "two-runs", "no-family", "family-on-second"])
def test_complete_runs(check, data, families):
    result = check(data)
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"}
    assert not any("No structure was checked" in note for note in result.notes)
    from src.core.firmware.readers import uf

    answer = uf.read(memoryview(data))
    assert answer.blocks == len(data) // 512
    assert answer.families == families
    assert answer.notes == result.notes
    assert any("target addresses" in note for note in result.notes)
    for family in families:
        assert any(f"{family:#010x}" in note for note in result.notes)


@pytest.mark.parametrize("flag,term", [
    (1, "not main flash"), (0x1000, "file container"),
    (0x4000, "checksum"), (0x8000, "extension tags"),
])
def test_optional_fields_are_reported_once(check, flag, term):
    result = check(uf2_block(flags=flag) + uf2_block(1, flags=flag))
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"}
    assert sum(term in note for note in result.notes) == 1


def test_raw_and_oversize_files_keep_their_limits(check, monkeypatch):
    data = uf2_file()[:-1]
    raw = check(data, "raw")
    assert isinstance(raw, images.Checked) and not raw.proved
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(data) - 1)
    large = check(data)
    assert isinstance(large, images.Checked) and not large.proved
    assert "size limit" in large.notes[0]
