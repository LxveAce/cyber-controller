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


@pytest.mark.parametrize("flags", [0, 1], ids=["main-flash", "not-main-flash"])
def test_payload_must_fit_between_header_and_last_mark(check, flags):
    data = bytearray(uf2_block() + uf2_block(1, flags=flags))
    struct.pack_into("<I", data, 512 + 16, 477)
    refused(check(data), "payload", 512)
    struct.pack_into("<I", data, 512 + 16, 476)
    assert check(data).proved == {"structure"}


def picotool_block(flags=0xA000):
    block = bytearray(uf2_block(flags=flags, field=0xE48BFF57))
    block[32:288] = b"\xef" * 256
    if flags & 0x8000:
        struct.pack_into("<I", block, 288, 0x9957E304)
    return block


@pytest.mark.parametrize("flags", [0x2000, 0xA000], ids=["untagged", "tagged"])
@pytest.mark.parametrize("prefix,families", [
    (b"", (0xE48BFF57, FAMILY_ID)),
    (uf2_file(), (FAMILY_ID, 0xE48BFF57)),
], ids=["first", "later"])
def test_picotool_workaround_is_a_complete_run(check, flags, prefix, families):
    from src.core.firmware.readers import uf

    data = prefix + picotool_block(flags) + uf2_file()
    result = check(data)
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"}
    assert sum("picotool" in note for note in result.notes) == 1
    answer = uf.read(memoryview(data))
    assert answer.blocks == len(data) // 512
    assert answer.families == families


@pytest.mark.parametrize("data", [picotool_block(), picotool_block() + picotool_block(0x2000)],
                         ids=["single", "multiple"])
def test_picotool_workarounds_alone_are_incomplete(check, data):
    refused(check(data), "count", len(data))


@pytest.mark.parametrize("data,rule,offset", [
    (picotool_block() + uf2_block(), "count", 1024),
    (picotool_block() + uf2_block(1), "count", 512),
    (picotool_block() + uf2_block() + bytes(512), "magic", 1024),
    (uf2_block() + picotool_block() + uf2_file(), "count", 512),
], ids=["short-run", "missing-first", "bad-mark", "mid-run"])
def test_picotool_workaround_preserves_run_boundaries(check, data, rule, offset):
    refused(check(data), rule, offset)


@pytest.mark.parametrize("offset,value", [
    (8, 0xA001), (8, 0x8000), (16, 255), (20, 1), (24, 3), (28, FAMILY_ID),
    (32, 0xEFEFEF00), (284, 0x00EFEFEF), (288, 0x9957E305),
], ids=["extra-flag", "no-family-flag", "size", "number", "total",
        "family", "first-byte", "last-byte", "tag"])
def test_near_match_cannot_restart_a_run(check, offset, value):
    block = picotool_block()
    struct.pack_into("<I", block, offset, value)
    refused(check(block + uf2_file()), "count", 0 if offset == 20 else 512)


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
