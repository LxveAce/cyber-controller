"""Read complete runs of UF2 blocks without interpreting their payloads."""
from dataclasses import dataclass
from struct import Struct

from src.core.firmware.readers import ImageError

_BLOCK = Struct("<8I476xI")
_MARKS = (0x0A324655, 0x9E5D5157, 0x0AB16F30)
_FAMILY_PRESENT = 0x2000
_EXTENSION_TAGS = 0x8000
_ABSOLUTE_FAMILY = 0xE48BFF57
_RP2_IGNORE_BLOCK = (0x9957E304).to_bytes(4, "little")
_FLAG_NOTES = {
    0x0001: "Blocks marked as not main flash were counted without checking their contents.",
    0x1000: "The UF2 file container was not verified.",
    0x4000: "The UF2 checksum was not verified.",
    _EXTENSION_TAGS: "The UF2 extension tags were not verified.",
}


@dataclass(frozen=True, slots=True)
class Uf2:
    blocks: int
    families: tuple[int, ...]
    notes: tuple[str, ...]


def read(view: memoryview) -> Uf2:
    blocks, remainder = divmod(len(view), _BLOCK.size)
    if not blocks or remainder:
        raise ImageError("length", blocks * _BLOCK.size,
                         f"UF2 block has {remainder} bytes instead of 512")

    families = {}
    seen_flags = 0
    notes = ["The UF2 target addresses were not compared with a board."]
    next_number = run_total = 0
    for offset in range(0, len(view), _BLOCK.size):
        words = _BLOCK.unpack_from(view, offset)
        first, second, flags, _, size, number, total, family, last = words
        if (first, second, last) != _MARKS:
            raise ImageError("magic", offset, "UF2 block has an incorrect magic number")
        if size > 476:
            raise ImageError("payload", offset, f"UF2 payload of {size} bytes exceeds 476 bytes")

        seen_flags |= flags
        if flags & _FAMILY_PRESENT:
            families[family] = None

        if next_number == run_total:
            # For RP2350-E10 picotool writes a single block that declares two.
            if (family == _ABSOLUTE_FAMILY and flags & ~_EXTENSION_TAGS == _FAMILY_PRESENT
                    and number == 0 and total == 2 and size == 256
                    and view[offset + 32:offset + 288] == b"\xef" * 256
                    and (not flags & _EXTENSION_TAGS
                         or view[offset + 288:offset + 292] == _RP2_IGNORE_BLOCK)):
                notes.append(f"At {offset:#x} a picotool workaround block was passed over.")
                continue
            next_number = 0
            run_total = total
        if number >= total:
            raise ImageError("count", offset, f"UF2 block number {number} must be below {total}")
        if number != next_number:
            raise ImageError("count", offset,
                             f"UF2 block number is {number} instead of {next_number}")
        if total != run_total:
            raise ImageError("count", offset,
                             f"UF2 block total changed from {run_total} to {total}")
        next_number += 1

    if not run_total:
        raise ImageError("count", len(view), "UF2 file contains only picotool workaround blocks")
    if next_number != run_total:
        raise ImageError("count", len(view),
                         f"UF2 file ends after {next_number} of {run_total} blocks in its last run")

    if families:
        ids = ", ".join(f"{family:#010x}" for family in families)
        notes.append(f"The UF2 family IDs ({ids}) were not matched against a chip.")
    notes.extend(note for flag, note in _FLAG_NOTES.items() if seen_flags & flag)
    return Uf2(blocks, tuple(families), tuple(notes))
