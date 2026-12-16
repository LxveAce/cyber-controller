"""Read raw disk images offline. Integrity covers partition metadata only."""

from __future__ import annotations

import io
import os
import re
import stat
import struct
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Iterator, Literal
from uuid import UUID
from zlib import crc32

Media = Literal["sd", "internal-nand"]
Scheme = Literal["MBR", "GPT", "unknown"]


@dataclass(frozen=True, slots=True)
class Partition:
    """One-based table slot and inclusive logical block addresses."""

    number: int
    kind: str
    first_lba: int
    last_lba: int
    name: str = ""

    @property
    def sectors(self) -> int:
        return self.last_lba - self.first_lba + 1


@dataclass(frozen=True, slots=True)
class DiskLayout:
    scheme: Scheme
    image_bytes: int
    sector_size: int
    partitions: tuple[Partition, ...]
    issues: tuple[str, ...]
    capacity_bytes: int | None
    image_media: Media | None
    target_media: Media | None
    image_display: str | None
    expected_display: str | None

    @property
    def integrity_ok(self) -> bool:
        return not self.issues

    @property
    def fits_capacity(self) -> bool | None:
        if self.capacity_bytes is None:
            return None
        return self.image_bytes <= self.capacity_bytes

    @property
    def media_matches(self) -> bool | None:
        if self.image_media is None or self.target_media is None:
            return None
        return self.image_media == self.target_media

    @property
    def display_matches(self) -> bool | None:
        if self.image_display is None or self.expected_display is None:
            return None
        return self.image_display.strip().casefold() == self.expected_display.strip().casefold()


_DEVICE = re.compile(
    r"physicaldrive\d+|harddisk(?:volume)?\d+|(?:r?disk\d+|sd[a-z]{1,2}|mmcblk\d+|nvme\d+n\d+)"
    r"(?:[ps]?\d+)?|com\d+|lpt\d+|conin\$|conout\$", re.I
)


def _regular_image(path: str | os.PathLike[str]) -> Path:
    raw = os.fspath(path)
    win = PureWindowsPath(raw)
    if (not raw or "\0" in raw or raw.startswith(("\\", "//", "/\\"))
            or (win.drive and (not win.root or not win.drive.endswith(":")))):
        raise ValueError("Expected a local image file")
    parts = win.parts[1:] if win.anchor else win.parts
    if not parts or (win.root and parts[0].casefold() in {"dev", "proc", "sys"}):
        raise ValueError("Expected a local image file")
    for part in parts:
        if (part.endswith((" ", ".")) or ":" in part or "?" in part
                or PureWindowsPath(part).is_reserved() or _DEVICE.fullmatch(part)):
            raise ValueError("Expected a local image file")
    candidate = Path(raw).absolute()
    for parent in reversed(candidate.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or _reparse(info):
            raise ValueError("Expected an image directory without links")
    return candidate


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def _source(image: bytes | str | os.PathLike[str]) -> Iterator[tuple[BinaryIO, int]]:
    if isinstance(image, bytes):
        with io.BytesIO(image) as stream:
            yield stream, len(image)
        return
    path = _regular_image(image)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or _reparse(before):
        raise ValueError("Expected a regular image file")
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError("Image changed while opening")
        yield stream, opened.st_size


def _read(stream: BinaryIO, offset: int, length: int) -> bytes:
    stream.seek(offset)
    return stream.read(length)


def _mbr(sector: bytes, issues: list[str]) -> list[Partition]:
    parts = []
    for slot in range(4):
        flag, kind, start, count = struct.unpack_from("<B3xB3xII", sector, 446 + 16 * slot)
        if not (flag or kind or start or count):
            continue
        if flag not in (0, 128) or not kind or not count:
            issues.append(f"Invalid MBR entry {slot + 1}")
            continue
        parts.append(Partition(slot + 1, f"0x{kind:02x}", start, start + count - 1))
    return parts


_EXTENDED = {"0x05", "0x0f", "0x85"}


def _logical_partitions(
    stream: BinaryIO, block: int, container: Partition, issues: list[str]
) -> list[Partition]:
    parts = []
    current = container.first_lba
    for number in range(5, 1029):
        sector = _read(stream, current * block, 512)
        if sector[510:] != b"\x55\xaa":
            issues.append(f"Missing extended boot record at sector {current}")
            break
        entries = _mbr(sector, issues)
        if not entries or entries[0].number != 1 or entries[0].kind in _EXTENDED:
            issues.append(f"Invalid logical partition at sector {current}")
            break
        entry = entries[0]
        first = current + entry.first_lba
        last = current + entry.last_lba
        if first <= current or last > container.last_lba:
            issues.append(f"Logical partition {number} outside data area")
            break
        parts.append(Partition(number, entry.kind, first, last))
        if len(entries) == 1:
            break
        link = entries[1]
        # Data offsets use the current record. Links use the extended partition base.
        current = container.first_lba + link.first_lba
        if (len(entries) != 2 or link.number != 2 or link.kind not in _EXTENDED
                or current <= last or current + link.sectors - 1 > container.last_lba):
            issues.append("Invalid or overlapping extended partition link")
            break
    else:
        issues.append("Extended partition chain exceeds 1024 records")
    return parts


@dataclass(frozen=True, slots=True)
class _Table:
    disk_id: bytes
    first: int
    last: int
    stride: int
    entries: bytes


def _gpt_copy(stream: BinaryIO, block: int, end: int, *, backup: bool) -> _Table:
    here, other = (end, 1) if backup else (1, end)
    data = _read(stream, here * block, block)
    if len(data) < 92 or data[:8] != b"EFI PART":
        raise ValueError("missing header")
    revision, size, checksum, reserved = struct.unpack_from("<4I", data, 8)
    if revision != 0x10000 or reserved or not 92 <= size <= len(data):
        raise ValueError("invalid header fields")
    if crc32(data[:16] + bytes(4) + data[20:size]) != checksum:
        raise ValueError("header CRC mismatch")
    current, alternate, first, last, disk_id, lba, count, stride, digest = struct.unpack_from(
        "<4Q16sQ3I", data, 24
    )
    if (current, alternate) != (here, other) or not 1 < first <= last < end:
        raise ValueError("invalid header locations or usable range")
    length = count * stride
    if not count or count > 16384 or stride < 128 or stride & (stride - 1) or length > 8 << 20:
        raise ValueError("invalid or excessive entry array size")
    blocks = (length + block - 1) // block
    low, high = (last + 1, end) if backup else (2, first)
    if lba < low or lba + blocks > high:
        raise ValueError("entry array outside reserved space")
    entries = _read(stream, lba * block, length)
    if len(entries) != length or crc32(entries) != digest:
        raise ValueError("entry array CRC mismatch")
    return _Table(disk_id, first, last, stride, entries)


def _gpt(stream: BinaryIO, block: int, end: int, issues: list[str]) -> list[Partition]:
    copies = []
    for label in ("primary", "backup"):
        try:
            copies.append(_gpt_copy(stream, block, end, backup=label == "backup"))
        except ValueError as exc:
            issues.append(f"GPT {label} {exc}")
    if not copies:
        return []
    table = copies[0]
    if table.disk_id == bytes(16):
        issues.append("Missing GPT disk ID")
    if copies[-1] != table:
        issues.append("GPT primary and backup tables disagree")
    parts = []
    ids = set()
    for offset in range(0, len(table.entries), table.stride):
        kind, uid, start, stop, name = struct.unpack_from("<16s16sQQ8x72s", table.entries, offset)
        if kind == bytes(16):
            continue
        slot = offset // table.stride + 1
        if uid == bytes(16) or uid in ids:
            issues.append(f"Missing or duplicate GPT partition ID in entry {slot}")
        ids.add(uid)
        if not table.first <= start <= stop <= table.last:
            issues.append(f"GPT entry {slot} outside usable range")
            continue
        label = name.decode("utf-16-le", errors="replace").split("\0", 1)[0]
        parts.append(Partition(slot, str(UUID(bytes_le=kind)), start, stop, label))
    return parts


def _layout(
    stream: BinaryIO, size: int, block: int, issues: list[str]
) -> tuple[Scheme, list[Partition]]:
    count = size // block
    if size % block:
        issues.append("Partial final sector")
    if not count:
        issues.append("Missing first sector")
        return "unknown", []
    sector = _read(stream, 0, block)
    signed = sector[510:512] == b"\x55\xaa"
    if not signed:
        issues.append("Missing MBR signature")
    parts = _mbr(sector, issues) if signed else []
    protective = any(part.kind == "0xee" for part in parts)
    scheme: Scheme
    if protective or _read(stream, block, 8) == b"EFI PART":
        scheme = "GPT"
        if (not protective or len(parts) != 1 or parts[0].first_lba != 1
                or parts[0].sectors != min(count - 1, 0xffffffff)):
            issues.append("Invalid protective MBR")
        parts = _gpt(stream, block, count - 1, issues)
    elif signed:
        scheme = "MBR"
    else:
        return "unknown", []
    if not parts:
        issues.append("No usable partition entries")
    previous = None
    for part in sorted(parts, key=lambda p: p.first_lba):
        if part.first_lba < 1 or part.last_lba >= count:
            issues.append(f"Partition {part.number} outside image")
        if previous and part.first_lba <= previous.last_lba:
            issues.append(f"Partitions {previous.number} and {part.number} overlap")
        if not previous or part.last_lba > previous.last_lba:
            previous = part
    extended = [part for part in parts if part.kind in _EXTENDED]
    if len(extended) > 1:
        issues.append("Multiple extended partitions")
    elif extended and not issues:
        parts.extend(_logical_partitions(stream, block, extended[0], issues))
    return scheme, parts


def _boot_config(stream: BinaryIO, part: Partition, block: int) -> bytes:
    """Look for CONFIG.TXT in the fixed FAT root or first FAT32 root cluster."""
    base = part.first_lba * block
    boot = _read(stream, base, 512)
    if boot[510:] != b"\x55\xaa":
        return b""
    bps, cluster, reserved, fats, roots, total, _, fat_size = struct.unpack_from(
        "<HBHBHHBH", boot, 11
    )
    total = total or struct.unpack_from("<I", boot, 32)[0]
    if (bps != block or not 0 < cluster <= 128 or cluster & (cluster - 1)
            or not reserved or fats not in (1, 2) or not 0 < total <= part.sectors):
        return b""
    fat_size = fat_size or struct.unpack_from("<I", boot, 36)[0]
    root = reserved + fats * fat_size
    data = root + (roots * 32 + block - 1) // block
    if not fat_size or data >= total:
        return b""
    root_bytes = roots * 32
    if not roots:
        root_id = struct.unpack_from("<I", boot, 44)[0]
        root = data + (root_id - 2) * cluster
        root_bytes = cluster * block
    if root < reserved + fats * fat_size or root * block + root_bytes > total * block:
        return b""
    directory = _read(stream, base + root * block, min(root_bytes, 65536))
    for pos in range(0, len(directory) - 31, 32):
        entry = directory[pos:pos + 32]
        if not entry[0]:
            return b""
        if entry[:11] == b"CONFIG  TXT" and not entry[11] & 0x18:
            break
    else:
        return b""
    current, size = struct.unpack_from("<HI", entry, 26)
    if not roots:
        current |= struct.unpack_from("<H", entry, 20)[0] << 16
    if not 0 < size <= 32768:
        return b""
    content = bytearray()
    visited = set()
    width = 2 if roots else 4
    while len(content) < size:
        sector = data + (current - 2) * cluster
        if current < 2 or current in visited or sector + cluster > total:
            return b""
        visited.add(current)
        length = min(cluster * block, size - len(content))
        chunk = _read(stream, base + sector * block, length)
        if len(chunk) != length:
            return b""
        content.extend(chunk)
        if len(content) == size:
            break
        if roots and (total - data) // cluster < 4085:
            return b""  # Multi-cluster FAT12 files use packed 12-bit links.
        if (current + 1) * width > fat_size * block:
            return b""
        link = _read(stream, base + reserved * block + current * width, width)
        current = int.from_bytes(link, "little") & 0x0fffffff
    return bytes(content)


def _pi_display(config: bytes) -> str | None:
    """Only infer an unambiguous display overlay independent of board filters."""
    displays = set()
    conditional = False
    prefixes = ("vc4-kms-dsi-", "vc4-kms-dpi-", "pitft", "waveshare", "rpi-display")
    for raw in config.decode("ascii", errors="replace").splitlines():
        line = raw.partition("#")[0].strip().lower()
        if line.startswith("["):
            conditional = line != "[all]"
        if line.startswith("include "):
            return None
        key, _, value = line.partition("=")
        if key.strip() != "dtoverlay":
            continue
        overlay = value.partition(",")[0].strip()
        if overlay.startswith(prefixes):
            if conditional:
                return None
            displays.add(overlay)
    return next(iter(displays)) if len(displays) == 1 else None


def inspect_image(
    image: bytes | str | os.PathLike[str],
    *,
    capacity_bytes: int | None = None,
    image_media: Media | None = None,
    target_media: Media | None = None,
    image_display: str | None = None,
    expected_display: str | None = None,
    sector_size: int = 512,
) -> DiskLayout:
    """Compare a raw image with supplied target details without discovering drives.

    Supply the display variant from the image description when available. Otherwise
    try the first partition's Pi boot file. Unknown comparisons return None.
    A capacity match alone says nothing about media or display compatibility.
    """
    if sector_size not in (512, 4096) or not isinstance(sector_size, int):
        raise ValueError("Expected 512 or 4096 bytes per sector")
    if capacity_bytes is not None and (type(capacity_bytes) is not int or capacity_bytes < 0):
        raise ValueError("Expected a nonnegative byte capacity")
    for medium in (image_media, target_media):
        if medium not in (None, "sd", "internal-nand"):
            raise ValueError("Expected sd or internal-nand media")
    for display in (image_display, expected_display):
        if display is not None and (not isinstance(display, str) or not display.strip()):
            raise ValueError("Expected a display variant")
    issues = []
    with _source(image) as (stream, size):
        scheme, parts = _layout(stream, size, sector_size, issues)
        if not image_display and parts and not issues:
            image_display = _pi_display(_boot_config(stream, parts[0], sector_size))
    return DiskLayout(
        scheme, size, sector_size, tuple(parts), tuple(issues), capacity_bytes,
        image_media, target_media, image_display, expected_display,
    )
