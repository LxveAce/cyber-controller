"""FLASH-MERGED-4MB regression tests.

A merged-single-bin firmware carries its own bootloader whose ESP image header declares the
flash size. `write_flash --flash_size detect` only patches the header at the WRITE offset, not a
bootloader deeper inside the blob (0x1000 on classic ESP32), so a merged build for a 16MB board
writes+verifies fine yet boot-loops a 4MB board. These lock the honest-warning detection.

Empirically grounded: the real Bruce-Awok-Mini.bin (flashed onto a 4MB COM19 ESP32) has magic
0xE9 with flash-size nibble 0x4 (=16MB) at offset 0x1000; esptool v5.3.0 prints the board's real
size as "Detected flash size: 4MB".
"""
import pytest

from src.core import flash_core


def _merged(size_code: int, *, at_zero: bool = False) -> bytes:
    """A minimal merged blob with a bootloader ESP image header (magic 0xE9; byte3 high nibble =
    flash-size code, low nibble = an arbitrary freq code) at 0x0 (S3-style) or 0x1000 (classic)."""
    header = bytes([0xE9, 0x02, 0x02, (size_code << 4) | 0x0F])
    if at_zero:
        return header + b"\x00" * 64
    return b"\xFF" * 0x1000 + header + b"\x00" * 64


# ── declared_flash_size_mb ────────────────────────────────────────────────────
def test_declared_16mb_classic_esp32_is_the_bruce_bug():
    assert flash_core.declared_flash_size_mb(_merged(0x4), "esp32") == 16


def test_declared_4mb_classic_esp32():
    assert flash_core.declared_flash_size_mb(_merged(0x2), "esp32") == 4


def test_declared_reads_bootloader_at_zero_for_s3():
    assert flash_core.declared_flash_size_mb(_merged(0x4, at_zero=True), "esp32s3") == 16


def test_declared_none_without_magic():
    # a 0x1004-byte blob of zeros: no 0xE9 magic at the bootloader offset
    assert flash_core.declared_flash_size_mb(b"\x00" * 0x1004, "esp32") is None


def test_declared_none_when_too_short():
    assert flash_core.declared_flash_size_mb(b"\xE9\x00\x00", "esp32") is None


# ── parse_detected_flash_mb ───────────────────────────────────────────────────
def test_parse_detected_flash_real_esptool_lines():
    assert flash_core.parse_detected_flash_mb("Detected flash size: 4MB") == 4
    assert flash_core.parse_detected_flash_mb("   Detected flash size: 16MB") == 16


def test_parse_detected_flash_ignores_other_lines():
    assert flash_core.parse_detected_flash_mb("Connecting....") is None
    assert flash_core.parse_detected_flash_mb("") is None


# ── flash_size_mismatch_warning ───────────────────────────────────────────────
def test_warning_fires_when_image_needs_more_than_board_has():
    w = flash_core.flash_size_mismatch_warning(16, 4)
    assert w is not None
    assert "16MB" in w and "4MB" in w and "NOT BOOT" in w


def test_no_warning_when_sizes_match():
    assert flash_core.flash_size_mismatch_warning(4, 4) is None


def test_no_warning_when_image_smaller_than_board():
    assert flash_core.flash_size_mismatch_warning(4, 16) is None


def test_no_warning_when_either_size_unknown():
    assert flash_core.flash_size_mismatch_warning(None, 4) is None
    assert flash_core.flash_size_mismatch_warning(16, None) is None
    assert flash_core.flash_size_mismatch_warning(None, None) is None


# ── flash_engine glue (covers BOTH the download and local_path merged flash paths) ────────────
from src.core.flash_engine import FirmwareProfile, FlashEngine  # noqa: E402

#: A merged image for a classic ESP32 whose bootloader declares 16MB: the header binds there.
CLASSIC_16MB = flash_core.MergedImage(16, False, None)


def test_engine_fails_a_flash_that_will_not_boot():
    """The shared glue used by both flash paths: a merged image demanding 16MB on a 4MB board
    (esptool prints "Detected flash size: 4MB" during the write) is a failed flash, with the reason."""
    eng = FlashEngine()
    lines: list[str] = []
    progress: list[tuple[int, str]] = []

    def run(capture):
        capture("Detected flash size: 4MB")  # what esptool prints mid-write
        return 0

    ret = eng._flash_with_size_warning(CLASSIC_16MB, lines.append,
                                       lambda p, m: progress.append((p, m)), run)
    assert ret.ok is False
    assert any("FLASH-SIZE MISMATCH" in ln for ln in lines)
    percent, message = progress[-1]
    assert percent == 0
    assert message.startswith("Flash failed") and "will not boot" in message
    assert "16MB" in message and "4MB" in message
    assert not any(msg == "Flash complete" for _, msg in progress)


def test_engine_clean_complete_when_sizes_match():
    eng = FlashEngine()
    progress: list[tuple[int, str]] = []

    def run(capture):
        capture("Detected flash size: 16MB")
        return 0

    ret = eng._flash_with_size_warning(CLASSIC_16MB, lambda ln: None,
                                       lambda p, m: progress.append((p, m)), run)
    assert ret.ok is True
    assert progress[-1] == (100, "Flash complete")


def test_engine_no_warning_when_declared_unknown():
    eng = FlashEngine()
    progress: list[tuple[int, str]] = []

    def run(capture):
        capture("Detected flash size: 4MB")
        return 0

    ret = eng._flash_with_size_warning(None, lambda ln: None, lambda p, m: progress.append((p, m)), run)
    assert ret.ok is True
    assert progress[-1] == (100, "Flash complete")


def test_engine_reports_failure_when_flash_fails():
    eng = FlashEngine()
    progress: list[tuple[int, str]] = []
    ret = eng._flash_with_size_warning(CLASSIC_16MB, lambda ln: None,
                                       lambda p, m: progress.append((p, m)), lambda capture: 2)
    assert ret.ok is False
    assert progress[-1] == (0, "Flash failed")


def test_declared_merged_size_reads_a_local_merged_bin(tmp_path):
    """The local_path path: a lone .bin is image_model=MERGED, so a 16MB-built local .bin is caught."""
    p = tmp_path / "local.bin"
    p.write_bytes(b"\xFF" * 0x1000 + bytes([0xE9, 0x02, 0x02, 0x4F]) + b"\x00" * 64)
    eng = FlashEngine()
    assert eng._merged_image(flash_core.IMAGE_MERGED, str(p), "esp32") == CLASSIC_16MB


def test_declared_merged_size_none_for_multifile_and_missing():
    eng = FlashEngine()
    assert eng._merged_image(flash_core.IMAGE_MULTI, __file__, "esp32") is None
    assert eng._merged_image(flash_core.IMAGE_MERGED, "does_not_exist_xyz.bin", "esp32") is None


# ── what the partition table asks ────────────────────────────────────────────
import struct  # noqa: E402


def _table(*partitions, at=0x8000, length=None) -> bytes:
    """A merged image that is nothing but a partition table. A partition is (offset, size)."""
    blob = bytearray(b"\xFF" * (at + 0xC00))
    for n, (offset, size) in enumerate(partitions):
        record = (b"\xaa\x50\x01\x02" + struct.pack("<II", offset, size)
                  + b"part".ljust(16, b"\x00") + bytes(4))
        blob[at + 32 * n:at + 32 * (n + 1)] = record
    marker = at + 32 * len(partitions)
    blob[marker:marker + 2] = b"\xeb\xeb"
    return bytes(blob if length is None else blob[:length])


def test_the_table_asks_for_the_end_of_its_last_partition():
    image = _table((0x9000, 0x6000), (0x10000, 0x300000), (0x310000, 0xF0000))
    assert flash_core.partitions_end(image) == 0x400000


def test_the_last_partition_is_the_one_that_ends_last_wherever_it_stands():
    image = _table((0x310000, 0x2F0000), (0x9000, 0x6000), (0x10000, 0x300000))
    assert flash_core.partitions_end(image) == 0x600000


def test_what_stands_after_the_end_of_the_table_is_not_read():
    image = bytearray(_table((0x9000, 0x6000)))
    stray = 0x8000 + 32 * 2
    image[stray:stray + 32] = (b"\xaa\x50\x01\x02" + struct.pack("<II", 0x10000, 0x7F0000)
                               + b"stray".ljust(16, b"\x00") + bytes(4))
    assert flash_core.partitions_end(bytes(image)) == 0xF000


@pytest.mark.parametrize("image", [
    b"\xFF" * 0x8C00,
    b"",
    _table((0x9000, 0x6000), length=0x8010),
    _table((0x9000, 0)),
    _table((0x8000, 0x1000)),
    _table((0x9000, 0x6000), at=0x9000)[:0x9000] + b"\xFF" * 0xC00,
], ids=["no table", "nothing", "cut off inside the first record", "a partition of no size",
        "a partition inside the table's own sector", "a table at another place"])
def test_what_is_not_a_table_asks_for_nothing(image):
    assert flash_core.partitions_end(image) is None


def _bootloader(size_code: int, at: int) -> bytes:
    return b"\xFF" * at + bytes([0xE9, 0x02, 0x02, (size_code << 4) | 0x0F]) + bytes(64)


def _with_table(head: bytes, *partitions) -> bytes:
    return head.ljust(0x8000, b"\xFF") + _table(*partitions)[0x8000:]


@pytest.mark.parametrize("chip, at, set_in_the_write", [
    ("esp32", 0x1000, False), ("esp32s2", 0x1000, False), ("esp32c5", 0x2000, False),
    ("esp32s3", 0x0, True), ("esp32c3", 0x0, True), ("esp32c6", 0x0, True),
])
def test_a_merged_image_is_read_for_its_header_and_its_table(chip, at, set_in_the_write):
    image = _with_table(_bootloader(0x4, at), (0x10000, 0x3F0000))

    assert flash_core.read_merged_image(image, chip) == flash_core.MergedImage(
        16, set_in_the_write, 0x400000)


@pytest.mark.parametrize("kind, offset, size", [
    (2, 0x0, 0), (2, 0x1000, 0x8000), (3, 0x7000, 0x1000),
    (3, 0x8000, 0), (3, 0x8000, 0x1001),
])
def test_a_bad_special_record_is_distinct_from_no_partition_table(kind, offset, size):
    image = bytearray(_with_table(_bootloader(0x2, 0), (0x10000, 0x3F0000)))
    image[0x8000:0x8020] = (b"\xaa\x50" + bytes((kind, 0)) + struct.pack("<II", offset, size)
                             + b"special".ljust(16, b"\x00") + bytes(4))
    image[0x8020:0x8040] = _table((0x10000, 0x3F0000))[0x8000:0x8020]

    read = flash_core.read_merged_image(bytes(image), "esp32s3")
    assert read.invalid_table is True
    assert read.partitions_end is None


def test_a_bad_special_record_stops_before_the_write_even_without_a_board_size():
    image = bytearray(_with_table(_bootloader(0x2, 0), (0x10000, 0x3F0000)))
    image[0x8000:0x8020] = (b"\xaa\x50\x03\x00" + struct.pack("<II", 0x8000, 0x1001)
                             + b"table".ljust(16, b"\x00") + bytes(4))
    seen = []
    outcome = FlashEngine()._flash_with_size_warning(
        flash_core.read_merged_image(bytes(image), "esp32s3"), seen.append, None,
        lambda capture: pytest.fail("write started"))

    assert outcome.ok is False and outcome.wrote is False
    assert "partition table" in outcome.message


def test_nothing_in_an_esp8266_image_is_held_against_a_board():
    """Its header lies elsewhere and its size codes are others: 4 is 4MB there, and 16MB in the
    table of the ESP32. esptool sets the size in it during the write."""
    image = _with_table(_bootloader(0x4, 0x1000), (0x10000, 0x7F0000))

    assert flash_core.declared_flash_size_mb(image, "esp8266") is None
    read = flash_core.read_merged_image(image, "esp8266")
    assert read == flash_core.MergedImage(None, True, None)
    assert flash_core.flash_needed_mb(read) is None


@pytest.mark.parametrize("image, kept, needs", [
    (None, False, None),
    (flash_core.MergedImage(None, False, None), False, None),
    (flash_core.MergedImage(16, False, None), False, 16),
    (flash_core.MergedImage(16, True, None), False, None),
    (flash_core.MergedImage(16, True, None), True, 16),
    (flash_core.MergedImage(16, True, 0x400000), False, 4),
    (flash_core.MergedImage(4, False, 0x600000), False, 6),
    (flash_core.MergedImage(None, True, 0x400001), False, 5),
    (flash_core.MergedImage(8, False, 0x400000), False, 8),
], ids=["no image", "an image that says nothing", "a header that binds",
        "a header esptool sets", "a header esptool said it kept",
        "the table where the header is set",
        "a table that reaches further than the header", "a table that ends inside a megabyte",
        "a header that asks for more than the table"])
def test_the_flash_an_image_needs(image, kept, needs):
    assert flash_core.flash_needed_mb(image, header_kept=kept) == needs


@pytest.mark.parametrize("line, kept", [
    ("Warning: Image file at 0x0 is protected with a hash checksum, so not changing the flash "
     "size setting. Use the --flash_size=keep option instead of --flash_size=detect in order to "
     "remove this warning", True),
    ("Warning: Image file at 0x0 doesn't look like an image file, so not changing any flash "
     "settings.", True),
    ("Image file at 0x0 is not a valid ESP32-S3 image, so not changing any flash settings.", True),
    ("Flash parameters set to 0x0220.", False),
    ("Flash params set to 0x0220", False),
    ("Wrote 1052672 bytes (642318 compressed) at 0x00000000 in 9.6 seconds", False),
    ("", False),
    (None, False),
])
def test_the_line_in_which_esptool_says_it_left_the_header_alone(line, kept):
    """The first is esptool 4.7.0's, the next two are in 4.7.0 and 5.3.0, and "set to" is what
    each prints when it did change the header."""
    assert flash_core.header_was_kept(line) is kept


class _KeptCore:
    """A merged firmware whose build cannot be downloaded: GitHub cannot be reached for it. A
    copy of it was kept by a flash on an earlier day. Its write prints what esptool prints for
    a 4MB board."""

    image_model = flash_core.IMAGE_MERGED
    BUILD = {"name": "fw.bin", "chip": "esp32",
             "url": "https://github.com/someone/firmware/releases/download/v0/fw.bin"}

    def __init__(self):
        self.written = []

    def latest_release(self):
        return ("v0", [self.BUILD])

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def has_boot_chain(self, chip):
        return True

    def support_files(self, chip, cache, on_line):
        return None

    def app_offset(self, chip):
        return "0x0"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.written.append(app_path)
        on_line("Detected flash size: 4MB")
        on_line("Hash of data verified.")
        return 0


def _flash_a_kept_copy(tmp_path, monkeypatch, image: bytes):
    """Flash the kept copy *image* to a board that did not say how large its flash is."""
    import hashlib
    import urllib.error

    from src.core import downloads
    from tests.github_stand_in import serve

    kept = tmp_path / "fw.bin"
    kept.write_bytes(image)
    downloads._write_record(str(kept), downloads.Record(
        _KeptCore.BUILD["url"], hashlib.sha256(image).hexdigest(), len(image), "20261120_140300",
        firmware="marauder", release="v0", build="fw.bin"))
    serve(monkeypatch, {_KeptCore.BUILD["url"]: urllib.error.URLError("no network")})
    core = _KeptCore()
    monkeypatch.setattr(flash_core, "get_profile", lambda k: core)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", None))
    lines: list[str] = []
    progress: list[tuple[int, str]] = []

    def said(percent, message):
        lines.append(message)
        progress.append((percent, message))

    outcome = FlashEngine().flash_outcome(
        "COM_TEST", FirmwareProfile(core_id="marauder", chip="esp32"), said)
    return outcome, core, lines, progress


def test_a_kept_copy_fails_on_size_mismatch(tmp_path, monkeypatch):
    """A kept copy (the 3rd merged-flash path) must ALSO fail on a size mismatch, not report a
    clean end on a board it will bootloop."""
    outcome, core, lines, progress = _flash_a_kept_copy(
        tmp_path, monkeypatch,
        b"\xFF" * 0x1000 + bytes([0xE9, 0x02, 0x02, 0x4F]) + b"\x00" * 64)  # 16MB header
    assert outcome.ok is False and len(core.written) == 1
    assert any("FLASH-SIZE MISMATCH" in ln for ln in lines)
    # must NOT claim a clean end on a board that will bootloop
    assert not any(msg.startswith("Flashed the copy") for _, msg in progress)
    assert progress and "will not boot" in progress[-1][1]


def test_a_kept_copy_ends_clean_when_sizes_match(tmp_path, monkeypatch):
    """A matching-size kept copy still ends well and says it was the kept copy."""
    outcome, core, _lines, progress = _flash_a_kept_copy(
        tmp_path, monkeypatch,
        b"\xFF" * 0x1000 + bytes([0xE9, 0x02, 0x02, 0x2F]) + b"\x00" * 64)  # 4MB header
    assert outcome.ok is True and len(core.written) == 1
    assert progress[-1][0] == 100
    assert progress[-1][1].startswith("Flashed the copy of fw.bin from release v0, kept on this "
                                      "computer on 2026-11-20 at 14:03.")


# ── strip_reserved_extra_args: a profile must not override the --flash_size detect safeguard ───
def test_strip_reserved_extra_args_space_form():
    lines: list[str] = []
    out = flash_core.strip_reserved_extra_args(["--flash_size", "16MB", "--flash_mode", "dio"], lines.append)
    assert out == ["--flash_mode", "dio"]  # value token dropped too
    assert any("ignoring reserved flag" in ln for ln in lines)


def test_strip_reserved_extra_args_equals_form():
    lines: list[str] = []
    out = flash_core.strip_reserved_extra_args(["--flash_size=16MB", "--flash_freq", "80m"], lines.append)
    assert out == ["--flash_freq", "80m"]
    assert any("ignoring reserved flag" in ln for ln in lines)


def test_strip_reserved_extra_args_hyphen_variant():
    lines: list[str] = []
    out = flash_core.strip_reserved_extra_args(["--flash-size", "4MB"], lines.append)
    assert out == []
    assert lines


def test_strip_reserved_extra_args_passthrough_no_warning():
    lines: list[str] = []
    out = flash_core.strip_reserved_extra_args(["--flash_mode", "dio", "--flash_freq", "80m"], lines.append)
    assert out == ["--flash_mode", "dio", "--flash_freq", "80m"]
    assert not lines


def test_flash_assets_argv_keeps_detect_and_drops_extra_flash_size(tmp_path, monkeypatch):
    """Integration: a profile's extra_args --flash_size cannot defeat the engine's --flash_size detect."""
    app = tmp_path / "app.bin"
    app.write_bytes(b"\xE9\x00\x00\x02" + b"\x00" * 128)
    captured: dict = {}

    def fake_run(argv, on_line):
        captured["argv"] = argv
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)
    custom = flash_core.get_profile("custom")
    rc = custom.flash_assets("COM_X", "esp32", str(app), lambda ln: None, mode="app", baud=115200,
                             extra_args=["--flash_size", "16MB", "--flash_mode", "dio"])
    assert rc == 0
    argv = captured["argv"]
    assert argv.count("--flash_size") == 1                    # only the engine's one survives
    assert argv[argv.index("--flash_size") + 1] == "detect"   # ...and it's detect, not 16MB
    assert "16MB" not in argv
    assert "--flash_mode" in argv and "dio" in argv           # the legit extra_arg is preserved
