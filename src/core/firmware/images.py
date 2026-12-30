"""Offline firmware checks and a read-only folder report."""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from src.core import esp_image_semantics as esp
from src.core import firmware_file as ff
from src.core import flash_core, kept_files
from src.core.firmware.fetch import KeptFile
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import BoardRead, Expect
from src.core.firmware.readers import ImageError, dfuse, nrfpack, uf
from src.core.firmware.readers import hex as intel_hex

_MIB = 1024 * 1024
MAX_IMAGE_BYTES = 64 * _MIB
_KINDS = frozenset({
    ff.WHOLE, ff.APP, ff.PARTITIONS, ff.ESP8266_IMAGE, ff.INTEL_HEX, ff.UF2,
    ff.DFUSE, ff.NRF_DFU_PACKAGE, ff.FLIPPER_PACKAGE, ff.ARCHIVE,
})
_ESP_LAYOUTS = (ff.APP, "bootloader", ff.WHOLE, ff.ESP8266_IMAGE)


@dataclass(frozen=True, slots=True)
class _Reader:
    read: Callable[[memoryview], str | None]
    overrules: frozenset[str]


_READERS = {
    ff.INTEL_HEX: _Reader(intel_hex.read, frozenset({ff.UNKNOWN})),
    ff.DFUSE: _Reader(dfuse.read, frozenset({ff.UNKNOWN})),
    ff.NRF_DFU_PACKAGE: _Reader(nrfpack.read, frozenset({ff.UNKNOWN, ff.ARCHIVE})),
}


@dataclass(frozen=True, slots=True, init=False)
class Checked:
    """What the bytes establish, optionally compared with a particular board read."""

    file: KeptFile
    expect: Expect
    kind: str
    chip: str
    proved: frozenset[str]
    notes: tuple[str, ...]
    board: BoardRead | None

    def __new__(cls, *args, **kwargs):
        raise TypeError("Only check and against_board make a Checked result.")

    def __setstate__(self, state):
        raise TypeError("A Checked result cannot be restored without checking the file.")


@dataclass(frozen=True, slots=True)
class _Findings:
    kind: str
    chip: str
    proved: frozenset[str]
    notes: tuple[str, ...]


def _read(path: str) -> tuple[int, str, bytes, bytearray | None]:
    with open(path, "rb") as source:
        head = source.read(ff.HEAD)
        size = len(head)
        digest = hashlib.sha256(head)
        data = bytearray(head) if size <= MAX_IMAGE_BYTES else None
        while piece := source.read(_MIB):
            size += len(piece)
            digest.update(piece)
            if size > MAX_IMAGE_BYTES:
                data = None
            elif data is not None:
                data.extend(piece)
    return size, digest.hexdigest(), head, data


def _walk(view: memoryview, start: int, stop: int, kind: str, notes: list[str]) -> int | None:
    def note(message: str) -> None:
        notes.append(f"At 0x{start:x} the {message}.")

    try:
        reader = esp.EspImageReader(view, start, stop, kind)
        end, _ = reader.walk(note)
        return end
    except esp.UnsupportedLayout as exc:
        note(str(exc))
        return None


def _bootloader_chip(view: memoryview, chip: str, notes: list[str]) -> str | None:
    """Read the chip at the planned bootloader offset. Return "" for a missing header
    and None with a note for an unknown chip number."""
    if chip not in ff.CHIP_BY_NUMBER.values():
        return ""
    start = int(flash_core._bootloader_offset(chip), 16)
    number = ff.chip_number_at(view, start)
    if number is None:
        return ""
    named = ff.CHIP_BY_NUMBER.get(number)
    if named is None:
        notes.append(f"At 0x{start:x} the bootloader names chip number {number}, "
                     "which this app does not know.")
    return named


def _merged(view: memoryview, chip: str, notes: list[str]) -> bool:
    if chip not in ff.CHIP_BY_NUMBER.values():
        notes.append("The bootloader offset is unknown without a recognized chip.")
        return False
    start = int(flash_core._bootloader_offset(chip), 16)
    table = esp.ESP_PARTITION_TABLE_OFFSET
    size = esp.ESP_PARTITION_TABLE_SIZE
    parts = ff.partitions(bytes(view[table:table + size]))
    end = _walk(view, start, table if parts else len(view), "bootloader", notes)
    if not parts:
        if end is None:
            return False
        first = (end + 0xFFF) & ~0xFFF
        for at in range(first, 0x10000 + 1, 0x1000):
            parts = ff.partitions(bytes(view[at:at + size]))
            if parts:
                break
        else:
            notes.append("No partition table was found from 0x8000 to 0x10000.")
            return False

    complete = end is not None
    apps = 0
    for part in parts:
        if part.type != 0 or part.offset >= len(view):
            continue
        stop = part.offset + part.size
        slot = view[part.offset:stop]
        if not slot or all(b == 0xFF for b in slot) or not any(slot):
            continue
        apps += 1
        if _walk(view, part.offset, stop, ff.APP, notes) is None:
            complete = False
    if not apps:
        notes.append("No populated app partition was identified.")
        return False
    return complete


def _structure(view: memoryview, layout: str, chip: str, notes: list[str]) -> bool:
    if layout == ff.ESP8266_IMAGE or (layout == ff.WHOLE and chip == "esp8266"):
        end = _walk(view, 0, len(view), esp.ESP8266_ROM, notes)
        if end is None:
            return False
        for at in range(end + 1, len(view)):
            if view[at] != view[end]:
                notes.append(f"Bytes after the ESP8266 ROM image at 0x{end:x} were not checked. "
                             f"The trailing fill changes at 0x{at:x}.")
                return False
        return True
    if layout == ff.WHOLE:
        return _merged(view, chip, notes)
    if layout in (ff.APP, "bootloader"):
        return _walk(view, 0, len(view), layout, notes) is not None
    if layout == ff.UF2:
        notes.extend(uf.read(view).notes)
        return True
    if reader := _READERS.get(layout):
        note = reader.read(view)
        if note is not None:
            notes.append(note)
            return False
        return True
    notes.append(f"No structure was checked for {layout or 'unknown'} bytes.")
    return False


def _tool_refusal(name: str, kind: str, takes: frozenset[str]) -> Refused | None:
    if takes and kind not in takes:
        return Refused(f"The selected tool cannot use {name} ({kind}).", "kind")
    return None


def _inspect(path: str, name: str, expect: Expect, takes: frozenset[str],
             file: KeptFile | None = None) -> _Findings | Refused:
    try:
        size, digest, head, data = _read(path)
    except OSError:
        return Refused(f"The file {name} could not be read.", "unreadable")
    if file is not None:
        if size != file.size:
            return Refused(f"{name} now has {size} bytes instead of {file.size}.", "changed")
        if digest != file.sha256:
            return Refused(f"The SHA-256 of {name} has changed since it was measured.", "changed")

    proved = set()
    if expect.sha256 is not None:
        if digest != expect.sha256:
            return Refused(f"{name} does not match the pinned SHA-256.", "pin")
        proved.add("pin")

    found = ff.read(head)
    kind = found.kind
    layout = expect.kind
    reader = _READERS.get(layout)
    defer_kind = reader is not None and kind in reader.overrules
    if layout != "raw" and kind != ff.UNKNOWN and not defer_kind:
        if (layout in _KINDS and layout != kind
                and (layout, kind) != (ff.WHOLE, ff.ESP8266_IMAGE)):
            return Refused(f"{name} has the wrong file type. Found {kind}, "
                           f"expected {layout}.", "kind")
        if refusal := _tool_refusal(name, kind, takes):
            return refusal
        layout = kind

    notes = []
    chip: str | None = found.chip
    if layout == ff.WHOLE and not chip:
        chip = _bootloader_chip(memoryview(head), expect.chip, notes)
    if data is None:
        notes.append("The file exceeds the size limit for checking its structure.")
    else:
        try:
            complete = _structure(memoryview(data), layout, found.chip or expect.chip, notes)
            if complete and chip is not None:
                proved.add("structure")
        except ImageError as exc:
            where = f" at 0x{exc.offset:x}" if exc.offset is not None else ""
            return Refused(f"In {name}{where} the {exc}.", exc.rule)
        except esp.ImageError as exc:
            where = f" at 0x{exc.offset:x}" if exc.rule in ("checksum", "hash") else ""
            return Refused(f"In {name}{where} the {exc}.", exc.rule)
    if defer_kind and "structure" in proved:
        kind = layout
        if refusal := _tool_refusal(name, kind, takes):
            return refusal
    return _Findings(kind, chip or "", frozenset(proved), tuple(notes))


def _fit(file: KeptFile, mb: int | None, chip: str = "") -> Refused | None:
    if mb is not None and file.size > mb * _MIB:
        return Refused(f"{file.name} has {file.size} bytes and exceeds the {mb} MB flash size.",
                       "flash", chip=chip)
    return None


def check(file: KeptFile, expect: Expect, *, takes: frozenset[str]) -> Checked | Refused:
    """Recheck the measured copy, its optional pin and the image layout."""
    if refusal := _fit(file, expect.fits_mb):
        return refusal
    result = _inspect(file.path, file.name, expect, takes, file)
    if isinstance(result, Refused):
        return result
    made = object.__new__(Checked)
    for field, value in (("file", file), ("expect", expect), ("kind", result.kind),
                         ("chip", result.chip), ("proved", result.proved),
                         ("notes", result.notes), ("board", None)):
        object.__setattr__(made, field, value)
    return made


def against_board(checked: Checked, board: BoardRead, *,
                  declared_mb: int | None = None) -> Checked | Refused:
    """Compare all known chips and capacities without treating header settings as board data."""
    file = checked.file
    expected = checked.expect.chip
    if checked.chip and board.chip and checked.chip != board.chip:
        return Refused(f"{file.name} is for {checked.chip}. The board reports {board.chip}.",
                       "chip", chip=board.chip)
    known = checked.chip or board.chip
    if expected and known and expected != known:
        source = file.name if checked.chip else "The board"
        return Refused(f"The plan for {file.name} requires {expected}. {source} reports {known}.",
                       "chip", chip=board.chip)
    for mb in (board.flash_mb, declared_mb):
        if refusal := _fit(file, mb, board.chip):
            return refusal
    made = object.__new__(Checked)
    for field in ("file", "expect", "kind", "chip", "proved", "notes"):
        object.__setattr__(made, field, getattr(checked, field))
    object.__setattr__(made, "board", board)
    return made


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Check ESP images in a local folder.")
    parser.add_argument("folder")
    parser.add_argument("--kind", choices=_ESP_LAYOUTS, default="")
    parser.add_argument("--chip", default="")
    args = parser.parse_args(argv)
    folder = PureWindowsPath(args.folder)
    if folder.drive.startswith("\\\\") or any(kept_files.is_device_name(p) for p in folder.parts):
        parser.error("Choose a local folder.")
    try:
        with os.scandir(args.folder) as entries:
            files = sorted(entries, key=lambda entry: entry.name)
    except OSError as exc:
        print(f"Cannot inspect {args.folder}: {exc}.", file=sys.stderr)
        return 2

    expect = Expect(args.kind, args.chip)
    checked = unknown = refused = 0
    incomplete = False
    for entry in files:
        if kept_files.is_device_name(entry.name):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError as exc:
            print(f"Cannot inspect {entry.name}: {exc}.", file=sys.stderr)
            incomplete = True
            continue
        result = _inspect(entry.path, entry.name, expect, frozenset())
        if isinstance(result, Refused):
            print(f"{result.why}: {result.reason}")
            refused += 1
            if result.why == "unreadable":
                incomplete = True
        elif "structure" in result.proved:
            checked += 1
        else:
            unknown += 1
    print(f"{checked} checked, {unknown} unknown, {refused} refused.")
    return 2 if incomplete else int(refused > 0)


if __name__ == "__main__":
    raise SystemExit(main())
