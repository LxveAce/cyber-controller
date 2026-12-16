"""Synthetic raw images for the offline partition inspector."""

import struct
from pathlib import Path
from unittest.mock import patch
from uuid import UUID
from zlib import crc32

import pytest

from src.core.toolkit.disk_layout import inspect_image


def mbr(*entries, sectors=128, block=512):
    image = bytearray(sectors * block)
    image[510:512] = b"\x55\xaa"
    for index, (kind, start, length) in enumerate(entries):
        struct.pack_into("<B3xII", image, 450 + index * 16, kind, start, length)
    return image


def test_file_reports_original_slots_and_inclusive_extents(tmp_path):
    raw = mbr((0x83, 24, 104), (0, 0, 0), (0x0C, 1, 23))
    path = tmp_path / "boot.img"
    path.write_bytes(raw)
    layout = inspect_image(path, capacity_bytes=len(raw))
    assert path.read_bytes() == raw
    assert layout.integrity_ok and layout.fits_capacity
    assert layout.scheme == "MBR"
    assert layout.image_bytes == 128 * 512
    assert [(p.number, p.kind, p.first_lba, p.last_lba, p.sectors)
            for p in layout.partitions] == [(1, "0x83", 24, 127, 104), (3, "0x0c", 1, 23, 23)]


@pytest.mark.parametrize("capacity, fits", [
    (None, None), (0, False), (65535, False), (65537, True),
])
def test_capacity_includes_unpartitioned_tail(capacity, fits):
    layout = inspect_image(bytes(mbr((0x83, 1, 1))), capacity_bytes=capacity)
    assert layout.fits_capacity is fits
    assert layout.media_matches is None
    assert layout.display_matches is None


@pytest.mark.parametrize("source,target", [
    ("internal-nand", "sd"), ("sd", "internal-nand"), ("sd", "sd"),
    ("internal-nand", "internal-nand"),
])
def test_media_is_independent_of_capacity(source, target):
    layout = inspect_image(
        bytes(mbr((0x83, 1, 1))), capacity_bytes=65536, image_media=source, target_media=target
    )
    assert layout.fits_capacity and layout.integrity_ok
    assert layout.media_matches is (source == target)


@pytest.mark.parametrize("options", [
    {"capacity_bytes": -1}, {"capacity_bytes": True}, {"capacity_bytes": 1.5},
    {"sector_size": 0}, {"image_media": "flash"}, {"expected_display": " "},
])
def test_invalid_comparison_inputs(options):
    with pytest.raises(ValueError):
        inspect_image(b"", **options)


@pytest.mark.parametrize("path", [
    r"\\.\PhysicalDrive2", "//?/GLOBALROOT/Device/Harddisk0/Partition0",
    r"\Device\HarddiskVolume2", r"\\server\share\disk.img", "PhysicalDrive0",
    "E:", "E:/", "C:drive.img", "disk.img:stream", "NUL.img", "COM9", "conout$",
    "/dev/sda", "/dev/rdisk4", "/dev/disk/by-id/mock", "/proc/self/fd/3",
    "foo/../dev/sda", "mmcblk0", "nvme0n1", "disk2",
])
def test_device_names_never_reach_filesystem(path):
    with (
        patch("builtins.open", side_effect=AssertionError("opened")) as opener,
        patch.object(Path, "lstat", side_effect=AssertionError("queried")) as lookup,
    ):
        with pytest.raises(ValueError, match="local image file"):
            inspect_image(path)
        opener.assert_not_called()
        lookup.assert_not_called()


def test_directory_rejected_before_open(tmp_path):
    with patch("builtins.open", side_effect=AssertionError("opened")):
        with pytest.raises(ValueError, match="regular image"):
            inspect_image(tmp_path)


def test_replaced_image_rejected_before_read(tmp_path):
    first = tmp_path / "original.img"
    second = tmp_path / "replacement.img"
    first.write_bytes(b"")
    second.write_bytes(mbr((0x83, 1, 1)))
    with second.open("rb") as replacement, patch("builtins.open", return_value=replacement):
        with pytest.raises(ValueError, match="changed"):
            inspect_image(first)
        assert replacement.closed


@pytest.mark.parametrize("raw, issue", [
    (b"", "Missing first sector"),
    (bytes(512), "Missing MBR signature"),
    (mbr(), "No usable partition entries"),
    (mbr((0x83, 0, 10)), "outside image"),
    (mbr((0x83, 1, 0)), "Invalid MBR entry"),
    (mbr((0x83, 127, 2)), "outside image"),
    (mbr((0x83, 2, 7), (0x0C, 8, 4)), "overlap"),
    (mbr((0x83, 2, 7))[:-1], "Partial final sector"),
    (mbr((0x0F, 1, 20)), "Missing extended boot record"),
    (mbr((0xEE, 1, 127)), "GPT primary missing header"),
])
def test_bad_or_incomplete_layouts(raw, issue):
    layout = inspect_image(bytes(raw))
    assert not layout.integrity_ok
    assert any(issue in message for message in layout.issues)


def test_extended_partitions_use_relative_offsets_and_stop_at_back_links():
    image = mbr((0x0F, 10, 118))
    image[10 * 512:11 * 512] = mbr((0x83, 1, 8), (0x0F, 10, 108), sectors=1)
    image[20 * 512:21 * 512] = mbr((0x83, 2, 8), sectors=1)
    layout = inspect_image(bytes(image))
    assert layout.integrity_ok
    assert [(p.number, p.first_lba, p.last_lba) for p in layout.partitions] == [
        (1, 10, 127), (5, 11, 18), (6, 22, 29),
    ]
    image[20 * 512:21 * 512] = mbr((0x83, 2, 8), (0x0F, 10, 108), sectors=1)
    assert "overlapping extended partition link" in inspect_image(bytes(image)).issues[0]


LINUX = UUID("0fc63daf-8483-4772-8e79-3d69d8477de4")


def gpt(block=512, *, start=60, stop=93, divergent=False, count=128):
    image = mbr((0xEE, 1, 127), block=block)
    entries = bytearray(128 * 128)
    for slot, (first, last, name) in enumerate([(34, 59, "boot"), (start, stop, "données")]):
        struct.pack_into("<16s16sQQ", entries, slot * 128, LINUX.bytes_le,
                         UUID(int=slot + 1).bytes_le, first, last)
        label = name.encode("utf-16-le")
        offset = slot * 128 + 56
        entries[offset:offset + len(label)] = label
    for here, other, array in [(1, 127, 2), (127, 1, 127 - len(entries) // block)]:
        if divergent and here == 127:
            entries[56] = ord("B")
        image[array * block:array * block + len(entries)] = entries
        header = bytearray(92)
        header[:8] = b"EFI PART"
        struct.pack_into("<II", header, 8, 65536, 92)
        struct.pack_into("<QQQQ", header, 24, here, other, 34, 94)
        header[56:72] = UUID(int=42).bytes_le
        struct.pack_into("<QIII", header, 72, array, count, 128, crc32(entries))
        struct.pack_into("<I", header, 16, crc32(header))
        image[here * block:here * block + 92] = header
    return image


@pytest.mark.parametrize("block", [512, 4096])
def test_gpt_mirrors_and_partition_names(block):
    layout = inspect_image(bytes(gpt(block)), sector_size=block)
    assert layout.scheme == "GPT"
    assert layout.issues == ()
    assert layout.sector_size == block
    boot, root = layout.partitions
    assert boot.kind == str(LINUX)
    assert boot.name == "boot" and boot.sectors == 26
    assert root.name == "données" and root.last_lba == 93


@pytest.mark.parametrize("offset, issue", [
    (127 * 512, "backup missing header"),
    (127 * 512 + 56, "backup header CRC mismatch"),
    (95 * 512 + 56, "backup entry array CRC mismatch"),
    (512 + 16, "primary header CRC mismatch"),
    (1024 + 56, "primary entry array CRC mismatch"),
    (450, "Invalid protective MBR"),
])
def test_bad_copy_never_passes_even_when_other_copy_is_readable(offset, issue):
    image = gpt()
    image[offset] ^= 1
    layout = inspect_image(bytes(image))
    assert layout.scheme == "GPT"
    assert not layout.integrity_ok
    assert any(issue in message for message in layout.issues)
    assert [p.name for p in layout.partitions] == ["boot", "données"]


@pytest.mark.parametrize("options, issue", [
    ({"start": 59}, "overlap"),
    ({"start": 33}, "outside usable range"),
    ({"stop": 95}, "outside usable range"),
    ({"stop": 59}, "outside usable range"),
    ({"divergent": True}, "tables disagree"),
    ({"count": 0xffffffff}, "excessive entry array size"),
])
def test_correct_crc_does_not_prove_layout(options, issue):
    layout = inspect_image(bytes(gpt(**options)))
    assert any(issue in message for message in layout.issues)


def pi_image(config, *, fat32=False):
    image = mbr((0x0C if fat32 else 0x06, 1, 127))
    boot = memoryview(image)[512:]
    boot[510:512] = b"\x55\xaa"
    struct.pack_into("<HBHBHHBH", boot, 11, 512, 1, 1, 1, 0 if fat32 else 16,
                     127, 0xf8, 0 if fat32 else 1)
    if fat32:
        struct.pack_into("<I", boot, 36, 1)
        struct.pack_into("<I", boot, 44, 2)
    boot[1024:1035] = b"CONFIG  TXT"
    struct.pack_into("<HI", boot, 1050, 3 if fat32 else 2, len(config))
    boot[1536:1536 + len(config)] = config
    return bytes(image)


@pytest.mark.parametrize("fat32", [False, True])
def test_pi_display_mismatch_from_boot_bytes(fat32):
    raw = pi_image(b"#dtoverlay=pitft28-resistive\n[all]\ndtoverlay=pitft28-capacitive,rotate=90\n",
                   fat32=fat32)
    layout = inspect_image(raw, expected_display="pitft28-resistive")
    assert layout.integrity_ok
    assert layout.image_display == "pitft28-capacitive"
    assert layout.display_matches is False
    assert inspect_image(raw, expected_display="PITFT28-capacitive").display_matches


def test_fragmented_boot_config_and_cyclic_cluster_chain():
    overlay = b"dtoverlay=vc4-kms-dsi-7inch\n"
    image = bytearray(pi_image(b" " * 511 + b"\n" + overlay, fat32=True))
    image[5 * 512:5 * 512 + len(overlay)] = bytes(len(overlay))
    image[6 * 512:6 * 512 + len(overlay)] = overlay
    struct.pack_into("<I", image, 1024 + 3 * 4, 5)
    assert inspect_image(bytes(image)).image_display == "vc4-kms-dsi-7inch"
    struct.pack_into("<I", image, 1024 + 3 * 4, 3)
    assert inspect_image(bytes(image)).image_display is None


@pytest.mark.parametrize("config", [
    b"[pi4]\ndtoverlay=vc4-kms-dsi-7inch\n",
    b"dtoverlay=vc4-kms-dsi-7inch\ndtoverlay=pitft35-resistive\n",
    b"include other.txt\ndtoverlay=pitft28-capacitive\n",
    b"dtoverlay=vc4-kms-v3d\n",
])
def test_ambiguous_display_remains_unknown(config):
    layout = inspect_image(pi_image(config), expected_display="vc4-kms-dsi-7inch")
    assert layout.image_display is None and layout.display_matches is None


def test_declared_pi_display_revision_is_significant():
    layout = inspect_image(bytes(mbr((0x83, 1, 10))), image_display="waveshare_3",
                           expected_display="waveshare_4")
    assert layout.display_matches is False
