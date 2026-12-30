import hashlib
import os
import struct
import subprocess
import sys
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.core import esp_image_semantics as esp
from src.core import firmware_file as ff
from src.core import firmware_files, kept_files
from src.core.firmware import fetch
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import BoardRead, Expect
from src.core.firmware.schema import Sha256
from tests.esp_image_vectors import (
    MIB,
    PARTITION_TABLE_OFFSET,
    PARTITIONS_4MB,
    arduino_esp8266_bytes,
    binary_partition_table,
    esp8266_rom_image_bytes,
    esp_image_bytes,
    merged_image_bytes,
)


def sha(data):
    return Sha256(hashlib.sha256(data).hexdigest())


def flip(data, offset):
    damaged = bytearray(data)
    damaged[offset] ^= 1
    return bytes(damaged)


def signed(data):
    return data + hashlib.sha256(data).digest()


BOOT = esp_image_bytes(kind="bootloader", chip_id=0, flash_size_code=2)
APP = esp_image_bytes(kind="app", chip_id=9, flash_size_code=3)
ROM = esp8266_rom_image_bytes((0x40100000, b"123456789"))
NO_HASH = flip(BOOT[:-32], 23)
PADDED = signed(flip(BOOT[:-32], 112))
ODD = signed(BOOT[:28] + struct.pack("<I", 3) + b"abc" + bytes(12) + bytes([0xEF ^ 96]))
TWO = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2, extra_segments=((0, b"abcd"),))


@pytest.fixture
def stage(data_root, monkeypatch):
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)

    def make(data, name="chosen.bin"):
        path = Path(firmware_files.folder()) / name
        path.write_bytes(data)
        result = fetch.staged(name, sha(data), store="firmware-files", role="chosen")
        assert isinstance(result, fetch.KeptFile)
        return result

    return make


def refused(result, why, name="chosen.bin"):
    assert isinstance(result, Refused)
    assert result.why == why and result.ask is None and result.opened is False
    assert name in result.reason and result.reason.endswith(".")


@pytest.mark.parametrize("data,note", [
    (NO_HASH, "no appended SHA-256"),
    (PADDED, "nonzero checksum padding"),
    (ODD, "not four-byte aligned"),
], ids=["no-digest", "padding", "odd"])
def test_observations_preserve_proof_and_do_not_mask_damage(stage, data, note):
    from src.core.firmware import images

    expect = Expect("bootloader")
    result = images.check(stage(data), expect, takes=frozenset())
    assert result.proved == {"structure"}
    assert len(result.notes) == 1 and note in result.notes[0]
    bad = flip(data, -1 if data == NO_HASH else -33)
    refused(images.check(stage(bad), expect, takes=frozenset()), "checksum")


@pytest.mark.parametrize("data,rule,where", [
    (flip(APP, 0), "magic", "0x0"),
    (APP[:23], "truncated", "0x0"),
    (APP[:31], "truncated", "segment 0"),
    (TWO[:298], "truncated", "segment 1"),
    (APP[:-33], "truncated", "checksum"),
    (APP[:-32], "truncated", "SHA-256"),
    (APP[:-1], "truncated", "SHA-256"),
    (flip(APP, -33), "checksum", hex(len(APP) - 33)),
    (flip(APP, -1), "hash", hex(len(APP) - 32)),
    (flip(BOOT, 112), "hash", "0x80"),
    (BOOT[:28] + b"\xff" * 4 + BOOT[32:], "truncated", "segment 0"),
], ids=["magic", "header", "segment-header", "later-payload", "checksum-missing",
        "digest-missing", "digest-short", "checksum", "digest", "padding", "size"])
def test_broken_image(stage, data, rule, where):
    from src.core.firmware import images

    result = images.check(stage(data), Expect("app"), takes=frozenset())
    refused(result, rule)
    assert where in result.reason


def test_strict_policy_still_runs_before_checksum_and_digest():
    for data, error in [(flip(NO_HASH, -1), "must carry"), (ODD[:32], "aligned"),
                        (flip(PADDED, -1), "padding")]:
        with pytest.raises(esp.SemanticValidationError, match=error):
            esp.validate_esp_image(data, image_offset=0, region_end=len(data), kind="bootloader",
                                   expected_chip_id=0, expected_flash_size_code=2)


@pytest.mark.parametrize("offset,value,note", [(1, 0, "segment count"), (1, 17, "segment count"),
                                               (23, 2, "flag")])
def test_unsupported_layout(stage, offset, value, note):
    from src.core.firmware import images

    data = bytearray(BOOT)
    data[offset] = value
    result = images.check(stage(data), Expect("bootloader", "esp32"), takes=frozenset())
    assert not result.proved and note in result.notes[0]
    assert (result.kind, result.chip) == (ff.UNKNOWN, "")
    if offset == 23:
        refused(images.check(stage(flip(data, 127)), result.expect, takes=frozenset()), "checksum")


def test_only_supplied_matching_pin_proves_pin(stage):
    from src.core.firmware import images

    data = esp_image_bytes(kind="app", chip_id=0, flash_size_code=8, spi_mode=0,
                           flash_frequency_code=3, first_segment=b"abcd")
    file = stage(data)
    refused(images.check(file, Expect("app", sha256=sha(APP)), takes=frozenset()), "pin")
    result = images.check(file, Expect("app", sha256=sha(data)), takes=frozenset())
    assert result.proved == {"pin", "structure"} and result.notes == ()
    assert (result.kind, result.chip) == (ff.UNKNOWN, "")


@pytest.mark.parametrize("replacement", [APP[:-1], flip(APP, 40)], ids=["short", "edited"])
def test_changed_copy_even_if_the_new_pin_matches(stage, replacement):
    from src.core.firmware import images

    file = stage(APP)
    Path(file.path).write_bytes(replacement)
    result = images.check(file, Expect("app", sha256=sha(replacement)), takes=frozenset())
    refused(result, "changed")
    if len(replacement) != file.size:
        assert str(file.size) in result.reason and str(len(replacement)) in result.reason


def test_declared_limit_before_open_and_unreadable_copy(stage, monkeypatch):
    from src.core.firmware import images

    file = stage(bytes(MIB + 1))
    denied = Mock(side_effect=PermissionError)
    monkeypatch.setattr(images, "open", denied, raising=False)
    refused(images.check(file, Expect("raw", fits_mb=1), takes=frozenset()), "flash")
    denied.assert_not_called()
    refused(images.check(file, Expect("raw"), takes=frozenset()), "unreadable")


def test_large_image_keeps_head_and_hashes_the_end_in_one_pass(stage, monkeypatch):
    from src.core.firmware import images

    data = APP.ljust(ff.HEAD + 1024, b"\xff")
    file = stage(data)
    assert images.MAX_IMAGE_BYTES == 64 * MIB
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(data) - 1)
    opened = Mock(wraps=open)
    monkeypatch.setattr(images, "open", opened, raising=False)
    result = images.check(file, Expect("app", sha256=sha(data)), takes=frozenset())
    opened.assert_called_once_with(file.path, "rb")
    assert (result.kind, result.chip) == (ff.APP, "esp32s3")
    assert result.proved == {"pin"} and "limit" in result.notes[0]
    Path(file.path).write_bytes(flip(data, -1))
    refused(images.check(file, result.expect, takes=frozenset()), "changed")
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(APP))
    assert images.check(stage(APP), Expect("app"), takes=frozenset()).proved == {"structure"}


@pytest.mark.parametrize("kind,data", [
    ("raw", b"anything"), ("boot data", bytes(8192)), ("other.bin", b"unknown"),
    ("partition table", binary_partition_table(4 * MIB)), ("", b""),
], ids=["raw", "data", "member", "table", "empty"])
def test_no_layout(stage, kind, data):
    from src.core.firmware import images

    result = images.check(stage(data), Expect(kind, "esp32"), takes=frozenset())
    assert result.proved == frozenset() and result.notes
    assert (result.kind, result.chip) == (ff.read(data).kind, "")


def test_expected_kind_and_backend_kinds_are_independent_of_roles(stage):
    from src.core.firmware import images

    file = stage(APP)
    refused(images.check(file, Expect(ff.UF2), takes=frozenset({ff.APP})), "kind")
    refused(images.check(file, Expect("app"), takes=frozenset({ff.UF2})), "kind")
    for kind in ("app", "member.bin"):
        result = images.check(file, Expect(kind), takes=frozenset({ff.APP}))
        assert result.kind == ff.APP and result.chip == "esp32s3"
    unknown = images.check(stage(b"unknown"), Expect("other"), takes=frozenset({ff.APP}))
    assert unknown.kind == ff.UNKNOWN and not unknown.proved


@pytest.mark.parametrize("kind", [ff.ESP8266_IMAGE, ff.WHOLE])
def test_rom_image_and_fill(stage, kind):
    from src.core.firmware import images

    expect = Expect(kind, "esp8266")
    result = images.check(stage(ROM + b"\xaa" * 100), expect, takes=frozenset())
    assert result.proved == {"structure"}
    assert (result.kind, result.chip) == (ff.ESP8266_IMAGE, "esp8266")
    refused(images.check(stage(flip(ROM, -1)), expect, takes=frozenset()), "checksum")


@pytest.mark.parametrize("cut", [None, 0x5000])
def test_rom_proof_does_not_cover_sketch(stage, cut):
    from src.core.firmware import images

    data = arduino_esp8266_bytes()[:cut]
    result = images.check(stage(data), Expect(ff.WHOLE), takes=frozenset())
    assert result.kind == ff.ESP8266_IMAGE and not result.proved
    assert "0x1000" in " ".join(result.notes)


@pytest.mark.parametrize("chip,mb,boot,app", [
    ("esp32", 4, 0x1000, 0x10000), ("esp32s3", 8, 0, 0x20000),
])
def test_every_populated_partition_is_bounded(stage, chip, mb, boot, app):
    from src.core.firmware import images

    data = merged_image_bytes(chip=chip, flash_size_bytes=mb * MIB)[0]
    expect = Expect(ff.WHOLE, chip)

    def inspect(blob):
        return images.check(stage(blob), expect, takes=frozenset())

    valid = inspect(data)
    assert valid.proved == {"structure"} and valid.chip == chip and valid.kind == ff.WHOLE
    refused(images.check(valid.file, Expect("app"), takes=frozenset()), "kind")
    refused(inspect(flip(data, boot)), "magic")
    refused(inspect(flip(data, boot + 32)), "checksum")
    refused(inspect(flip(data, app)), "magic")
    refused(inspect(flip(data, -1)), "hash")
    refused(inspect(data[:-1]), "truncated")
    for offset, length in [(boot, 0x8000), (app, 3 * MIB)]:
        over = bytearray(data.ljust(4 * MIB, b"\xff"))
        struct.pack_into("<I", over, offset + 28, length)
        refused(inspect(over), "truncated")
    missing = inspect(data[:app])
    assert not missing.proved and "app" in " ".join(missing.notes)
    if mb == 8:
        filled = data.ljust(0x2C0000, b"\xff")
        assert inspect(filled + bytes(100)).proved == {"structure"}
        both = filled + data[app:]
        assert inspect(both).proved == {"structure"}
        bad_second = flip(both, -33)
        refused(inspect(bad_second), "checksum")
        refused(inspect(flip(bad_second, app + 23)), "checksum")


def test_populated_data_partition_is_not_an_app(stage):
    from src.core.firmware import images

    data = bytearray(merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0])
    nvs = next(part for part in PARTITIONS_4MB if part.name == "nvs")
    data[nvs.offset:nvs.offset + 4] = b"data"
    result = images.check(stage(data), Expect(ff.WHOLE), takes=frozenset())
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"} and not result.notes


def test_complete_app_crossing_its_partition_is_truncated(stage):
    from src.core.firmware import images

    data = bytearray(merged_image_bytes(
        chip="esp32", flash_size_bytes=4 * MIB, app_extra_segments=((0x40080100, bytes(4096)),)
    )[0])
    expect = Expect(ff.WHOLE)
    assert images.check(stage(data), expect, takes=frozenset()).proved == {"structure"}
    entries = tuple(replace(part, size=4096) if part.type == 0 else part
                    for part in PARTITIONS_4MB)
    table = binary_partition_table(4 * MIB, entries=entries)
    data[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table
    result = images.check(stage(data), expect, takes=frozenset())
    refused(result, "truncated")
    assert "app segment" in result.reason


@pytest.mark.parametrize("start", [0x1000, 0x10000], ids=["bootloader", "app"])
@pytest.mark.parametrize("field,value,note", [(1, 17, "segment count"), (23, 2, "flag")])
def test_unsupported_merged_header_withholds_structure(stage, start, field, value, note):
    from src.core.firmware import images

    data = bytearray(merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0])
    data[start + field] = value
    result = images.check(stage(data), Expect(ff.WHOLE, "esp32"), takes=frozenset())
    assert result.proved == frozenset()
    assert any(hex(start) in line and note in line for line in result.notes)


def test_whole_without_a_known_offset(stage):
    from src.core.firmware import images

    result = images.check(stage(bytes(100)), Expect(ff.WHOLE), takes=frozenset())
    assert not result.proved and "offset" in result.notes[0]


@pytest.mark.parametrize("raw", [False, True])
def test_found_chip_decides_offset_and_still_counts_for_raw(stage, raw):
    from src.core.firmware import images

    data = merged_image_bytes(chip="esp32s3", flash_size_bytes=8 * MIB)[0]
    if raw:
        data = flip(data, -1)
    expect = Expect("raw" if raw else ff.WHOLE, sha256=sha(data), chip="" if raw else "esp32")
    result = images.check(stage(data), expect, takes=frozenset({ff.UF2}) if raw else frozenset())
    assert result.chip == "esp32s3" and result.kind == ff.WHOLE
    assert result.proved == ({"pin"} if raw else {"pin", "structure"})
    assert bool(result.notes) == raw
    failure = images.against_board(result, BoardRead("esp32"))
    refused(failure, "chip")
    assert failure.chip == "esp32"


@pytest.mark.parametrize("data,expected,read", [
    (APP, "esp32", ""), (APP, "", "esp32"), (b"unknown", "esp32", "esp32s3"),
], ids=["expected-file", "file-read", "expected-read"])
def test_compare_every_known_chip(stage, data, expected, read):
    from src.core.firmware import images

    result = images.check(stage(data), Expect("raw", expected), takes=frozenset())
    failure = images.against_board(result, BoardRead(read))
    refused(failure, "chip")
    assert failure.chip == read


@pytest.mark.parametrize("read,declared", [(1, 2), (2, 1), (1, None), (None, 1), (None, None)])
@pytest.mark.parametrize("extra", [0, 1])
def test_each_flash_limit(stage, read, declared, extra):
    from src.core.firmware import images

    file = stage(bytes(MIB + extra))
    result = images.check(file, Expect("raw", fits_mb=2 if extra else 1), takes=frozenset())
    board = BoardRead("esp32", read)
    bound = images.against_board(result, board, declared_mb=declared)
    if extra and 1 in (read, declared):
        refused(bound, "flash")
        assert bound.chip == board.chip
    else:
        assert bound.board is board and not bound.proved


def test_only_check_and_board_comparison_make_results(stage):
    from src.core.firmware import images

    file = stage(NO_HASH)
    expect = Expect("bootloader", sha256=file.sha256)
    result = images.check(file, expect, takes=frozenset())
    assert isinstance(result, images.Checked) and not hasattr(result, "__dict__")
    with pytest.raises(TypeError):
        images.Checked(file, expect, ff.APP, "", frozenset(), (), None)
    with pytest.raises(TypeError):
        replace(result, chip="esp32")
    with pytest.raises(FrozenInstanceError):
        result.kind = ff.APP
    with pytest.raises(TypeError):
        result.__setstate__([])
    first = BoardRead("esp32")
    second = BoardRead("esp32")
    assert first == second and first is not second
    for board in (first, second):
        bound = images.against_board(result, board)
        assert bound is not result and bound.board is board and result.board is None
        assert bound.file is result.file is file and bound.expect is result.expect is expect
        assert bound.notes == result.notes and bound.notes
        assert bound.proved == result.proved == frozenset({"structure", "pin"})
    assert Path(file.path).read_bytes() == NO_HASH


def command(folder, *args):
    return subprocess.run([sys.executable, "-B", "-m", "src.core.firmware.images",
                           str(folder), *args], capture_output=True, text=True, timeout=60)


def test_folder_matches_checker_without_changing_files(stage, tmp_path):
    from src.core.firmware import images

    folder = tmp_path / "images"
    folder.mkdir()
    (folder / "nested").mkdir()
    (folder / "nested" / "bad.bin").write_bytes(flip(APP, -1))
    files = {"z.bin": flip(APP, -33), "a.bin": flip(APP, -1), "b.bin": APP, "d.bin": b"?"}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    run = command(folder)
    assert run.returncode == 1 and not run.stderr
    lines = run.stdout.splitlines()
    assert lines[-1] == "1 checked, 1 unknown, 2 refused."
    failures = []
    for name, data in sorted(files.items()):
        decision = images.check(stage(data, name), Expect(""), takes=frozenset())
        if isinstance(decision, Refused):
            failures.append(f"{decision.why}: {decision.reason}")
        else:
            assert ("structure" in decision.proved) == (name == "b.bin")
    assert lines[:-1] == failures
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == files


def test_folder_escapes_unencodable_names_and_finishes(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    (tmp_path / "a-\u6f22.bin").write_bytes(flip(APP, -1))
    (tmp_path / "b.bin").write_bytes(flip(APP, -33))
    run = command(tmp_path)
    assert run.returncode == 1 and not run.stderr
    first, second, totals = run.stdout.splitlines()
    assert first.startswith("hash: ") and r"a-\u6f22.bin" in first
    assert second.startswith("checksum: ") and "b.bin" in second
    assert totals == "0 checked, 0 unknown, 2 refused."


def test_folder_unreadable_file_makes_inspection_incomplete(tmp_path, monkeypatch, capsys):
    from src.core.firmware import images

    (tmp_path / "denied.bin").write_bytes(APP)
    monkeypatch.setattr(images, "open", Mock(side_effect=PermissionError), raising=False)
    assert images.main([str(tmp_path)]) == 2
    failure, totals = capsys.readouterr().out.splitlines()
    assert failure.startswith("unreadable: ") and "denied.bin" in failure
    assert totals == "0 checked, 0 unknown, 1 refused."


def test_folder_forced_layout_and_incomplete_inspection(tmp_path):
    folder = tmp_path / "known"
    missing = command(folder)
    assert missing.returncode == 2
    assert "known" in missing.stderr and "Traceback" not in missing.stderr
    folder.mkdir()
    (folder / "wrong.bin").write_bytes(bytes(40))
    run = command(folder)
    assert run.returncode == 0 and run.stdout.strip() == "0 checked, 1 unknown, 0 refused."
    run = command(folder, "--kind", "bootloader")
    assert run.returncode == 1 and "magic: " in run.stdout and "wrong.bin" in run.stdout
    run = command(folder, "--kind", ff.WHOLE, "--chip", "esp32")
    assert run.returncode == 1 and "truncated: " in run.stdout and "0x1000" in run.stdout


def test_folder_skips_device_names_and_links_without_opening(monkeypatch, tmp_path, capsys):
    from src.core.firmware import images

    device = Mock()
    device.name = "NUL.bin"
    device.is_file.side_effect = AssertionError("device queried")
    link = Mock()
    link.name = "link.bin"
    link.is_file.side_effect = lambda *, follow_symlinks: follow_symlinks
    denied = Mock()
    denied.name = "denied.bin"
    denied.is_file.side_effect = PermissionError("access denied")
    entries = Mock()
    entries.__enter__ = Mock(return_value=[device, link, denied])
    entries.__exit__ = Mock(return_value=False)
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", lambda path: entries)
        patch.setattr(images, "open", Mock(side_effect=AssertionError("opened")), raising=False)
        assert images.main([str(tmp_path)]) == 2
    assert "denied.bin" in capsys.readouterr().err
