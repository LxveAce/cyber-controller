"""Stream esptool output and fetch firmware from official GitHub releases and
the repository's FlashFiles/ tree.

Ported faithfully from uf_core/flasher.py (universal-flasher) into cyber-controller as the
self-contained flash foundation (src.core.flash_core).

ESP32Marauder v1.12.1 ships board-specific app binaries. There is no generic
esp32 build. Classic boards use _old_hardware or _lddb among others, S3 uses
_multiboardS3. Bootloaders and partitions come from FlashFiles/ under MarauderV4
for classic ESP32, FlipperZeroMultiBoardS3 for S3 and FlipperZeroDevBoard for S2.
The S3 folder also holds the shared boot_app0.bin.

  * Flash offsets: partitions 0x8000, boot_app0 0xE000, app 0x10000 always.
    bootloader 0x1000 on classic ESP32 / S2, 0x0 on S3 / most C-series (incl. C61) / H2,
    and 0x2000 on the ESP32-C5 / P4 / H4 (see _BOOTLOADER_OFFSET / _bootloader_offset below).

Suicide-bundle note (flash_suicide / read_bundle_manifest): this module only FLASHES a
bundle that the Suicide-Marauder repo's provisioner already built (bundle.json + .bins). It
does NOT burn eFuses and does NOT do any T2/secure-boot provisioning or password hashing —
that all happens in the Suicide-Marauder host provisioner, never here.

Firmware profiles share the esptool runner. Module-level Marauder wrappers
keep the GUI and TUI API. Only Marauder supports Suicide-Marauder bundles.

  * 'esp32-div' — cifertech/ESP32-DIV (ESP32-S3, multi-file image; app@0x10000 + boot chain).
  * 'bruce'     — BruceDevices/firmware (per-board MERGED single .bin, flashed at 0x0; auto board->chip map).
  * 'custom' takes local binaries with chip-specific default offsets.

NOTE on ESP32-DIV / Bruce: these are pen-test/RF firmwares that include RF-jamming features
which are ILLEGAL to operate. This module only FLASHES the stock images byte-for-byte; it
adds NO jamming functionality and enables nothing — it is plain firmware flashing.
"""

import contextvars
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack, contextmanager
from enum import Enum
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from src.core import downloads, kept_files, profile_loader, releases, tool_process
from src.core.tool_process import Command, Touch, WriteMark

LATEST_API = "https://api.github.com/repos/justcallmekoko/ESP32Marauder/releases/latest"
RAW_BRANCHES = ("master", "main")
RAW_TMPL = "https://raw.githubusercontent.com/justcallmekoko/ESP32Marauder/{branch}/FlashFiles/{path}"
_UA = {"User-Agent": "headless-marauder-gui"}

# Require HTTPS and check the GitHub allowlist on every redirect. Asset URLs and API responses
# could otherwise send requests to internal services or an attacker-controlled host.
_ALLOWED_HOSTS = frozenset((
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
))
_ALLOWED_HOST_SUFFIX = ".githubusercontent.com"   # e.g. objects-origin.githubusercontent.com


def _host_allowed(host: Optional[str]) -> bool:
    """True if `host` is an exact allowlisted GitHub host or a *.githubusercontent.com host."""
    if not host:
        return False
    h = host.lower()
    h = h.split("@")[-1].split(":")[0]
    return h in _ALLOWED_HOSTS or h.endswith(_ALLOWED_HOST_SUFFIX)


def _require_allowed_url(url: str) -> str:
    """Validate `url` is https:// to an allowlisted host; raise ValueError otherwise.

    Returns the url unchanged on success so it can be used inline.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("refusing empty/invalid download URL")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ValueError(f"refusing non-https URL scheme {parts.scheme!r}: {url!r}")
    if not _host_allowed(parts.hostname):
        raise ValueError(f"refusing URL to non-allowlisted host {parts.hostname!r}: {url!r}")
    return url


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """GitHub redirects releases to objects.githubusercontent.com. Follow only HTTPS
    redirects accepted by ``_host_allowed``. Raise HTTPError for any other destination
    to prevent SSRF.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme.lower() != "https" or not _host_allowed(parts.hostname):
            raise urllib.error.HTTPError(
                newurl, code,
                f"refusing redirect to non-allowlisted location: {newurl!r}",
                headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_AllowlistRedirectHandler())

Line = Callable[[str], None]

IMAGE_MERGED = "merged-single-bin"      # one .bin holds bootloader+partitions+app, flash at its offset
IMAGE_MULTI = "multi-file-offsets"      # app .bin only; needs separate bootloader/partitions/boot_app0

# bootloader sits at 0x0 on S3 and the RISC-V parts (incl. C61), 0x1000 on classic ESP32 / S2.
# An ESP8266 has no second-stage bootloader of this kind: its image begins at 0x0.
_BOOTLOADER_0 = {"esp32s3", "esp32c2", "esp32c3", "esp32c6", "esp32c61", "esp32h2", "esp32h21",
                 "esp32e22", "esp8266"}

# The C5, P4 and H4 ROMs expect the second-stage bootloader at 0x2000. A board flashed at zero
# won't boot. These offsets and their test come from universal-flasher's verified table.
_BOOTLOADER_OFFSET = {"esp32c5": "0x2000", "esp32p4": "0x2000", "esp32h4": "0x2000",
                      "esp32s31": "0x2000"}


def _bootloader_offset(chip: str) -> str:
    """Return the second-stage bootloader flash offset for a chip family.

    Order: explicit per-chip override (C5 / P4 / H4 -> 0x2000), then the _BOOTLOADER_0 rule
    (0x0 for S3 / most C-series incl. C61 / H2, 0x1000 for classic ESP32 / S2)."""
    if chip in _BOOTLOADER_OFFSET:
        return _BOOTLOADER_OFFSET[chip]
    return "0x0" if chip in _BOOTLOADER_0 else "0x1000"


# esptool patches only the header at the write offset. A merged image can have a second-stage
# bootloader deeper in the file (0x1000 on classic ESP32). Its header stores the flash size in
# the high nibble of byte 3. A 16 MB header can pass verification on a 4 MB board and still
# cause a boot loop. Warn on a mismatch without altering the embedded header.
_FLASH_SIZE_CODE_MB = {0x0: 1, 0x1: 2, 0x2: 4, 0x3: 8, 0x4: 16, 0x5: 32, 0x6: 64, 0x7: 128}
_DETECTED_FLASH_RE = re.compile(r"detected flash size:\s*(\d+)\s*MB", re.I)


def declared_flash_size_mb(image: bytes, chip: str) -> Optional[int]:
    """Flash size (MB) declared in a MERGED image's bootloader header, or None if not found.

    The bootloader sits at `_bootloader_offset(chip)` WITHIN the merged blob (0x1000 on classic
    ESP32/S2, 0x0 on S3 / most RISC-V parts, 0x2000 on the C5). A valid ESP image header there
    starts with magic byte 0xE9; the flash-size code is the high nibble of byte 3."""
    if chip == "esp8266":
        # Its images have another layout and another table of size codes.
        # esptool sets the size when it writes an ESP8266 image at offset zero.
        # Nothing in one is held against a board here.
        return None
    off = int(_bootloader_offset(chip), 16)
    if len(image) < off + 4 or image[off] != 0xE9:
        return None
    return _FLASH_SIZE_CODE_MB.get(image[off + 3] >> 4)


def parse_detected_flash_mb(line: str) -> Optional[int]:
    """Pull the board's real flash size (MB) from an esptool 'Detected flash size: 4MB' line."""
    m = _DETECTED_FLASH_RE.search(line or "")
    return int(m.group(1)) if m else None


def flash_size_mismatch_warning(declared_mb: Optional[int], detected_mb: Optional[int]) -> Optional[str]:
    """A warning when a merged image needs MORE flash than the board has (so it won't boot), else None."""
    if declared_mb and detected_mb and declared_mb > detected_mb:
        return (f"[warning] FLASH-SIZE MISMATCH: this firmware image was built for a {declared_mb}MB flash "
                f"but this board has only {detected_mb}MB. The write succeeds and verifies, but the board "
                f"will very likely NOT BOOT - it bootloops on 'Detected size({detected_mb * 1024}k) smaller "
                f"than the size in the binary image header({declared_mb * 1024}k)'. Reflash a build that "
                f"matches your board's {detected_mb}MB flash.")
    return None


_MB = 1024 * 1024
_PARTITION_TABLE_AT = 0x8000
_PARTITION_TABLE_BYTES = 0xC00
_PARTITION_RECORD = 32
#: Where the first partition can begin: after the sector that holds the table.
_PARTITIONS_FROM = 0x9000
#: esptool erases flash in sectors of this size (its ``FLASH_SECTOR_SIZE``), from the start of
#: the sector a write begins in.
SECTOR_BYTES = 0x1000
#: The type and subtype of the two records that begin before that, in a table that lists its
#: bootloader and itself: ESP-IDF's tool lets a table do so from 5.5 on (``gen_esp32part.py``,
#: ``BOOTLOADER_TYPE`` and ``PARTITION_TABLE_TYPE``, each with the subtype ``primary``).
_LISTED_BEFORE_THE_PARTITIONS = ((2, 0), (3, 0))
#: How much of a merged image is read to know what it asks of a board's flash.
MERGED_IMAGE_HEAD = _PARTITION_TABLE_AT + _PARTITION_TABLE_BYTES


class _PartitionBounds(NamedTuple):
    end: Optional[int]
    invalid_table: bool = False


class _TableRecord(NamedTuple):
    type: int
    subtype: int
    offset: int
    size: int
    name: bytes


def _table_records(table: bytes) -> List[_TableRecord]:
    """The 32-byte records up to the first end or checksum mark."""
    found = []
    for at in range(0, len(table) - _PARTITION_RECORD + 1, _PARTITION_RECORD):
        record = table[at:at + _PARTITION_RECORD]
        if record[:2] != b"\xaa\x50":
            break
        offset, size = struct.unpack_from("<II", record, 4)
        found.append(_TableRecord(record[2], record[3], offset, size, record[12:28]))
    return found


class _RecordBounds(Enum):
    PARTITION = 1
    SPECIAL = 2
    BAD_SPECIAL = 3
    EARLY = 4
    EMPTY = 5
    OUTSIDE = 6


def _record_bounds(kind: int, subtype: int, offset: int, size: int) -> _RecordBounds:
    """Whether one table record fits the space its kind may occupy."""
    end = offset + size
    if offset < _PARTITIONS_FROM and (kind, subtype) in _LISTED_BEFORE_THE_PARTITIONS:
        if size == 0 or end >= 0x100000000:
            return _RecordBounds.BAD_SPECIAL
        if kind == 2:
            return (_RecordBounds.SPECIAL if end <= _PARTITION_TABLE_AT
                    else _RecordBounds.BAD_SPECIAL)
        return (_RecordBounds.SPECIAL
                if offset == _PARTITION_TABLE_AT and end <= _PARTITIONS_FROM
                else _RecordBounds.BAD_SPECIAL)
    if size == 0:
        return _RecordBounds.EMPTY
    if end >= 0x100000000:
        return _RecordBounds.OUTSIDE
    if offset < _PARTITIONS_FROM:
        return _RecordBounds.EARLY
    return _RecordBounds.PARTITION


def _partition_bounds(image: bytes) -> _PartitionBounds:
    """Where a merged image's partitions end, and whether a special record is invalid.

    A merged image carries its partition table 0x8000 in: records of 32 bytes that begin with
    AA 50, with the partition's offset and its size as two little-endian numbers at bytes 4
    and 8. The table ends at the first record that does not begin so. None when there is no
    table at that place, or when what is there cannot be one: a partition of no size, or one
    that begins inside the table's own sector.

    A bounded primary bootloader or table record before the partitions says nothing of their
    end. One that begins later is a partition like any other.
    """
    end = None
    table = image[_PARTITION_TABLE_AT:_PARTITION_TABLE_AT + _PARTITION_TABLE_BYTES]
    for record in _table_records(table):
        bounds = _record_bounds(record.type, record.subtype, record.offset, record.size)
        if bounds == _RecordBounds.SPECIAL:
            continue
        if bounds != _RecordBounds.PARTITION:
            return _PartitionBounds(None, bounds == _RecordBounds.BAD_SPECIAL)
        end = max(end or 0, record.offset + record.size)
    return _PartitionBounds(end)


def partitions_end(image: bytes) -> Optional[int]:
    """Where the last partition of a merged image ends, or None without a usable bound."""
    return _partition_bounds(image).end


class MergedImage(NamedTuple):
    """What a merged image says about the flash it was made for.

    Two things in it can be held against a board. The second-stage bootloader's header
    declares a flash size, and the firmware stops when it starts on a smaller chip ("Detected
    size(4096k) smaller than the size in the binary image header(16384k)"). And the partition
    table says where each partition lies, and the bootloader refuses a table that reaches
    past the end of the flash.

    The header does not always bind. Where the bootloader lies at the offset the image is
    written to, esptool sets the header's size to the board's during the write
    (``--flash_size detect``, its ``_update_image_flash_params``), and what the image declared
    never reaches the board. That is so at 0x0: the S3 and most RISC-V parts. On a classic
    ESP32 the bootloader lies 0x1000 into the image, esptool leaves it alone, and it binds.
    esptool 4 also leaves a header alone when the image carries a hash of itself, and says so.
    """

    #: The flash size in MB that the bootloader's header declares, or None.
    header_mb: Optional[int]
    #: esptool sets that size to the board's in the write, unless it says it did not.
    header_is_set_in_the_write: bool
    #: Where the last partition ends, in bytes, or None when no table was found.
    partitions_end: Optional[int]
    #: A primary bootloader or table record before the partitions violates its own bounds.
    invalid_table: bool = False


def read_merged_image(head: bytes, chip: str) -> MergedImage:
    """Read the first ``MERGED_IMAGE_HEAD`` bytes of a merged image made for *chip*."""
    if chip == "esp8266":
        return MergedImage(None, True, None)
    bounds = _partition_bounds(head)
    return MergedImage(declared_flash_size_mb(head, chip), _bootloader_offset(chip) == "0x0",
                       bounds.end, bounds.invalid_table)


def read_boot_files(support: Dict[str, str], chip: str) -> MergedImage:
    """What the boot files of a full write in separate files ask of a board's flash, read as
    the merged image of them would be (``read_merged_image``): *support* is place to path.

    Each file goes at its place in the first ``MERGED_IMAGE_HEAD`` bytes, so the partition
    table is read 0x8000 in and the bootloader at the chip's place for it. esptool sets the
    size in the header of a bootloader it writes there (``--flash_size detect``), so that
    header binds only where esptool says it left it. A file that cannot be read adds nothing:
    the write refuses it before it begins."""
    head = bytearray(b"\xff" * MERGED_IMAGE_HEAD)
    for place, path in sorted(support.items(), key=lambda item: int(item[0], 16)):
        at = int(place, 16)
        if at >= MERGED_IMAGE_HEAD:
            continue
        try:
            with open(path, "rb") as file:
                data = file.read(MERGED_IMAGE_HEAD - at)
        except OSError:
            continue
        head[at:at + len(data)] = data
    return read_merged_image(bytes(head), chip)._replace(header_is_set_in_the_write=True)


def flash_needed_mb(image: Optional[MergedImage], *, header_kept: bool = False) -> Optional[int]:
    """The flash in MB a board must have for *image*, as far as the image says, or None.

    *header_kept* is for after a write: esptool said that it did not change the header.
    """
    if image is None:
        return None
    needs = []
    if image.partitions_end:
        needs.append(-(-image.partitions_end // _MB))
    if image.header_mb and (header_kept or not image.header_is_set_in_the_write):
        needs.append(image.header_mb)
    return max(needs) if needs else None


def header_was_kept(line: str) -> bool:
    """True for the line in which esptool says it did not change an image's flash settings.

    4.7.0: "... is protected with a hash checksum, so not changing the flash size setting."
    Both: "... so not changing any flash settings.", for an image it cannot read as one.
    """
    return "so not changing" in (line or "") and "flash" in line


#: The options of a write that leaves a file's bytes as they are. esptool changes the header of
#: an image at the chip's bootloader place unless all three settings are ``keep``, and a setting
#: that is not named it takes from ESPTOOL_FM, ESPTOOL_FF or ESPTOOL_FS where the computer has
#: them (``add_spi_flash_options``, ``_update_image_flash_params``).
AS_IT_IS = ("--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep")

# esptool takes the last flag. A profile that overrides --flash_size detect could leave the
# wrong size in the header and cause a boot loop.
_RESERVED_EXTRA_FLAGS = frozenset({"--flash_size", "--flash-size"})


def strip_reserved_extra_args(extra_args: List[str], on_line: Line) -> List[str]:
    """Drop engine-owned flags (currently --flash_size and its value) from a profile's extra_args,
    warning when one is present, so the engine's `--flash_size detect` safety patch always wins.
    Handles both the space form (`--flash_size 16MB`) and the equals form (`--flash_size=16MB`)."""
    out: List[str] = []
    skip_value = False
    for tok in extra_args:
        if skip_value:
            skip_value = False
            continue
        flag = str(tok).split("=", 1)[0].lower()
        if flag in _RESERVED_EXTRA_FLAGS:
            on_line(f"[warning] ignoring reserved flag {tok!r} in profile extra_args — the flasher "
                    f"controls --flash_size (detect) to prevent a wrong-size bootloop.")
            if "=" not in str(tok):
                skip_value = True
            continue
        out.append(tok)
    return out


_SUPPORT_DIR = {
    "esp32": "MarauderV4",
    "esp32s2": "FlipperZeroDevBoard",
    "esp32s3": "FlipperZeroMultiBoardS3",
}
_BOOT_APP0_PATH = "FlipperZeroMultiBoardS3/boot_app0.bin"
_BOOTLOADER_NAME = "esp32_marauder.ino.bootloader.bin"
_PARTITIONS_NAME = "esp32_marauder.ino.partitions.bin"


#: esptool 4.7 requires underscores. Version 5 accepts them with a warning for each deprecated
#: name (esptool/cli_util.py, Group.get_command, DEPRECATED_OPTIONS and ResetModeType).
_COMMANDS_OF_5 = {"chip_id": "chip-id", "flash_id": "flash-id", "erase_flash": "erase-flash",
                  "write_flash": "write-flash", "read_flash": "read-flash",
                  "verify_flash": "verify-flash"}
_OPTIONS_OF_5 = {"--flash_size": "--flash-size", "--flash_freq": "--flash-freq",
                 "--flash_mode": "--flash-mode"}
#: The options that are followed by a way to reset, and those followed by a word that is kept
#: as it is, whatever it looks like: a port can be called anything.
_RESET_OPTIONS = ("--before", "--after", "-a")
_OPTIONS_WITH_A_WORD = ("--chip", "-c", "--port", "-p", "--baud", "-b")


def esptool_major() -> Optional[int]:
    """The first number of the installed esptool's version, or None when it cannot be learned."""
    try:
        return int((esptool_version() or "").split(".")[0])
    except ValueError:
        return None


def _in_the_names_of_5(args) -> List[str]:
    """*args* as esptool 5 names them: the command, the three options and the ways to reset.

    A way to reset is turned the way esptool turns it itself, every underscore into a dash.
    Only the first word that is a command is one. A word after ``--port``, ``--chip`` or
    ``--baud`` is left as it is.
    """
    words, named, at = [], False, 0
    while at < len(args):
        word = str(args[at])
        option, equals, value = word.partition("=")
        if option in _OPTIONS_OF_5:
            word = _OPTIONS_OF_5[option] + equals + value
        elif word in _RESET_OPTIONS + _OPTIONS_WITH_A_WORD and at + 1 < len(args):
            words.append(word)
            at += 1
            follows = str(args[at])
            word = follows.replace("_", "-") if word in _RESET_OPTIONS else follows
        elif not named and word in _COMMANDS_OF_5:
            word, named = _COMMANDS_OF_5[word], True
        words.append(word)
        at += 1
    return words


def esptool_argv(*args: str) -> List[str]:
    """The command that runs esptool with *args*. Every esptool command of the app is built
    here.

    The words are written the old way everywhere in the app, which every esptool from 4.7 to 5
    takes. An esptool of 5 or later is handed its own names for them, so that it has nothing
    to warn about. Where the version cannot be learned, the old names are kept.
    """
    if (esptool_major() or 0) >= 5:
        args = tuple(_in_the_names_of_5(args))
    # In a frozen build sys.executable is the GUI. Running it with -m esptool can exit zero at
    # the single-instance check without writing anything. Use the dispatcher in src/app.py for
    # the bundled tool.
    if getattr(sys, "frozen", False):
        return [sys.executable, "--_run-esptool", *args]
    return [sys.executable, "-m", "esptool", *args]


def esptool_available() -> bool:
    try:
        result = tool_process.capture(Command(esptool_argv("version"), Touch.COMPUTER),
                                      whole=20)
        return result.code == 0 and result.seen_gone
    except Exception:
        return False


# Global installs can fall outside the project pin. Versions before 4.7 lack support for some
# chips and version 6 drops the underscore aliases.
_SUPPORTED_ESPTOOL = "esptool>=4.7,<6"


def esptool_version() -> Optional[str]:
    """Installed esptool version string (e.g. '5.3.0'), or None if it can't be determined."""
    try:
        import importlib.metadata as _md
        return _md.version("esptool")
    except Exception:
        return None


def esptool_unsupported_reason() -> Optional[str]:
    """Return a reason for unsupported esptool versions. Supported and unreadable
    versions give None because an unknown version must not block a flash.
    """
    v = esptool_version()
    if not v:
        return None
    try:
        parts = v.split("+")[0].split(".")
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return None
    if major >= 6:
        return (f"esptool {v} is unsupported — v6 removed the write_flash/--flash_size/chip_id aliases "
                f"this tool uses. Install a supported version:  pip install '{_SUPPORTED_ESPTOOL}'")
    if (major, minor) < (4, 7):
        return (f"esptool {v} is too old for the chips this tool targets (needs >=4.7). Upgrade:  "
                f"pip install '{_SUPPORTED_ESPTOOL}'")
    return None


_ESPTOOL_VERSION_WARNED = False


def _warn_esptool_version_once(on_line: Line) -> None:
    """Emit the esptool-out-of-range warning at most once per process, on the flash log."""
    global _ESPTOOL_VERSION_WARNED
    if _ESPTOOL_VERSION_WARNED:
        return
    _ESPTOOL_VERSION_WARNED = True
    reason = esptool_unsupported_reason()
    if reason:
        on_line(f"[warn] {reason}")


# Many CP210x and CH340 boards don't reset into the ROM loader automatically. These failures
# usually mean the board never entered download mode.
_DOWNLOAD_MODE_FAIL = (
    "failed to connect", "wrong boot mode detected", "no serial data received",
    "invalid head of packet",
)


#: What esptool 4.7 and 4.8 say as they end with 1 although the command is done. They cannot
#: restart an ESP32-S2 or S3 that was put into download mode with its BOOT button and is
#: reached over the chip's own USB. 4.7 prints the words and 4.8 ends with them. From 4.9
#: esptool restarts such a chip with its watchdog and ends with 0.
_STAYS_IN_DOWNLOAD_MODE = re.compile(
    r"^(?:WARNING: |Error: )?esptool\.py can not exit the download mode over USB\."
    r"(?: To run the app, reset the chip manually\.)?$"
)

#: The cursor and colour codes a tool writes for a terminal.
_TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _plain(line: str) -> str:
    """*line* without the cursor and colour codes of a terminal."""
    return _TERMINAL_CODES.sub("", line)


def _tool_environment() -> Dict[str, str]:
    """The environment a tool is started in: this one, a word that nobody is watching a
    terminal, and the encoding its output is read in.

    esptool 5 writes for a terminal whenever TERM names one, also into a pipe: it takes back
    lines it printed, and draws the progress of a write on one line that ends when the write
    does. With NO_COLOR set it prints plain lines, one for each step of the progress.

    A tool written in Python prints in the encoding it is told here, which is the one its
    output is read in. esptool 5 prints the path of each file it writes, and a path can hold
    any letter. It also prints each line as it comes: esptool 4.7 says that an erase begins
    with a plain ``print``, which Python holds back while its output is a pipe.
    """
    return {**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8:replace",
            "PYTHONUNBUFFERED": "1"}


def _runs_esptool(argv) -> bool:
    """Whether *argv* runs esptool, in one of the two shapes ``esptool_argv`` builds."""
    return list(argv[1:3]) == ["-m", "esptool"] or list(argv[1:2]) == ["--_run-esptool"]


class StreamResult(NamedTuple):
    code: int
    seen_gone: bool


class ToolEnd(NamedTuple):
    ok: bool
    message: str
    wrote: bool | None
    stopped: str


TOOL_STOPPED_SILENT = "silent"
TOOL_STOPPED_CANCELLED = "cancelled"
TOOL_STOPPED_TIMED_OUT = "timed out"
TOOL_STOPPED_OUTPUT_HELD = "output held"
TOOL_STOPPED_NOT_GONE = "not gone"


def tool_not_started(program: str) -> str:
    return f"Nothing was written. The program {program} could not be started."


def tool_ended(code: int, program: str, *, seen_gone: bool = True,
               whole: float | None = None, on_port: bool = True,
               writes_board: bool = True) -> ToolEnd:
    """Decide a flash tool's outcome from its runner answer and observed tree state.

    ``wrote`` is True only for a tool that writes the board, ended with 0 and was seen gone:
    one that ended with an error shows nothing of what it had written by then, and its words
    say that what is on the board is not known. It is False for a tool that could not be
    started and for one that writes no board."""
    if code is tool_process.NOT_STARTED:
        return ToolEnd(False, tool_not_started(program), False, "")
    name = os.path.basename(program)
    not_seen = tool_process.NOT_SEEN_GONE if on_port else tool_process.NOT_SEEN_END
    duration = f" after {tool_process._how_long(whole)}" if whole is not None else ""
    board_unknown = " What is on the board now is not known." if writes_board else ""
    endings = {
        tool_process.SILENT: (
            tool_process.silent_said(name, tool_process.TOOL_SILENCE) + (
                " What it had written to the board is not known." if writes_board else ""),
            TOOL_STOPPED_SILENT),
        tool_process.CANCELLED: (
            (f"Cancelled while {name} was writing. What it had written to the board is not "
             "known." if writes_board else f"Cancelled while {name} was running."),
            TOOL_STOPPED_CANCELLED),
        tool_process.TIMED_OUT: (
            f"The app ended the {name} tool{duration} because it "
            f"{tool_process.END_WORDS[tool_process.TIMED_OUT]}." + board_unknown,
            TOOL_STOPPED_TIMED_OUT),
        tool_process.OUTPUT_HELD: (
            f"The {name} tool {tool_process.END_WORDS[tool_process.OUTPUT_HELD]}, so the "
            "app ended it." + board_unknown, TOOL_STOPPED_OUTPUT_HELD),
    }
    if isinstance(code, tool_process.Cut) and code in endings:
        message, stopped = endings[code]
        if not seen_gone:
            message += " " + not_seen
            if on_port:
                stopped = TOOL_STOPPED_NOT_GONE
        return ToolEnd(False, message, None if writes_board else False, stopped)
    if code == 0 and not seen_gone:
        message = (f"The {name} tool finished, but something it started may still hold the "
                   f"port. {not_seen}" if on_port else f"The {name} tool finished. {not_seen}")
        return ToolEnd(False, message + board_unknown,
                       None if writes_board else False, TOOL_STOPPED_NOT_GONE)
    detail = f" (exit {code})" if code > 0 else ""
    message = ("" if code == 0 else f"The {name} tool ended with an error{detail}." +
               board_unknown)
    if not seen_gone:
        message += " " + not_seen
    return ToolEnd(code == 0 and seen_gone, message,
                   (True if code == 0 else None) if writes_board else False,
                   TOOL_STOPPED_NOT_GONE if not seen_gone else "")


def stream_result(value: int | StreamResult, lines=()) -> StreamResult:
    """Keep the runner's tree observation beside a caller's process code."""
    if isinstance(value, StreamResult):
        return value
    unseen = any(isinstance(line, tool_process.RunnerNotice) and line.endswith(
        (tool_process.NOT_SEEN_GONE, tool_process.NOT_SEEN_END)) for line in lines)
    return StreamResult(value, not unseen)


def _run_stream(argv: Command, on_line: Line, *, result: bool = False) -> int | StreamResult:
    """Stream lines from ``tool_process.run`` and return the code. With *result*, also
    report whether the process tree was seen gone. What the tool touches rides on *argv*.

    If *on_line* raises, end the tree to release the port and return -1 or propagate a
    BaseException. Startup failures return ``tool_process.NOT_STARTED`` (127). Silence
    for ``tool_process.ESPTOOL_SILENCE`` seconds with esptool or ``TOOL_SILENCE``
    otherwise ends the tree and returns ``tool_process.SILENT`` (-1). Report the timeout
    as the last line, without interpreting esptool's final output or adding an exit
    line.

    If esptool failed to enter download mode, include the hold BOOT hint for boards
    without auto-reset.
    """
    esptool = _runs_esptool(argv)
    if esptool:
        _warn_esptool_version_once(on_line)
    saw_download_mode_fail = False
    stays_in_download_mode = False
    seen_gone = True
    regions = WrittenRegions()
    chip = argv[argv.index("--chip") + 1] if "--chip" in argv else ""
    reset_after_write = esptool and "write_flash" in argv and chip in ("esp32s2", "esp32s3")

    def heard(line: str) -> None:
        nonlocal saw_download_mode_fail, stays_in_download_mode, seen_gone
        if isinstance(line, tool_process.RunnerNotice) and line.endswith(
                (tool_process.NOT_SEEN_GONE, tool_process.NOT_SEEN_END)):
            seen_gone = False
        text = _plain(line)
        if isinstance(line, tool_process.CommandEcho):
            on_line(tool_process.CommandEcho(text))
            return
        if isinstance(line, tool_process.RunnerNotice):
            on_line(tool_process.RunnerNotice(text))
            return
        if text.startswith("A fatal error occurred:") and any(
                sig in text.lower() for sig in _DOWNLOAD_MODE_FAIL):
            saw_download_mode_fail = True
        if reset_after_write:
            if _STAYS_IN_DOWNLOAD_MODE.fullmatch(text):
                stays_in_download_mode = regions.verified
            else:
                regions.line(text)
        on_line(text)

    def answer(code: int) -> int | StreamResult:
        return StreamResult(code, seen_gone) if result else code

    try:
        code = tool_process.run(
            argv, heard, echo="$ " + " ".join(argv),
            name="esptool" if esptool else argv[0],
            silence=tool_process.ESPTOOL_SILENCE if esptool else tool_process.TOOL_SILENCE,
            env=_tool_environment())
    except tool_process.TargetChanged:
        raise
    except Exception as e:
        on_line(f"[error] {e}")
        return answer(-1)
    if isinstance(code, tool_process.Cut):
        return answer(code)
    if seen_gone:
        on_line(f"[exit {code}]")
    if code == 1 and seen_gone and stays_in_download_mode and regions.verified:
        # esptool comes to these words only when the command it was given has been done. A
        # command that fails ends with 2 before esptool tries to restart the board.
        on_line("[note] The work is done. esptool could not restart the board over its USB "
                "port. Press the board's reset button to start it.")
        return answer(0)
    if code != 0 and saw_download_mode_fail:
        on_line("[hint] The board never entered download/bootloader mode. Boards with a CP210x or CH340 "
                "USB chip often don't auto-reset into the bootloader: HOLD the BOOT (a.k.a. IO0 / FLASH) "
                "button, tap EN/RST once, keep holding BOOT until 'Connecting…' succeeds, then release. "
                "If it still fails, lower the flash baud (Settings ▸ Flash) and use a data-capable USB "
                "cable — charge-only cables can't flash.")
    return answer(code)


#: esptool's name of a chip family: ESP8266, ESP32, or ESP32 with a letter and a number.
_FAMILY = re.compile(r"ESP8266|ESP32(?:-[A-Z]\d+)?")
#: The families esptool 5.3.0 has, the longer names first. Only the name of a part is read with
#: them: ``ESP32-C6FH4`` begins with ``ESP32-C6``, and ``ESP32-D0WD-V3`` with ``ESP32``.
_FAMILIES = ("ESP32-C61", "ESP32-H21", "ESP32-S31", "ESP32-C2", "ESP32-C3", "ESP32-C5",
             "ESP32-C6", "ESP32-E22", "ESP32-H2", "ESP32-H4", "ESP32-P4", "ESP32-S2", "ESP32-S3",
             "ESP8266", "ESP32")
#: How the name of a classic ESP32's part goes on after ``ESP32``, in esptool 4.7.0 and 5.3.0
#: (``targets/esp32.py``, ``get_chip_description``): ESP32-D0WD, ESP32-D0WDQ6, ESP32-D0WDR2-V3,
#: ESP32-D2WD, ESP32-S0WD, ESP32-S0WDQ6, ESP32-U4WDH, ESP32-PICO-D4, ESP32-PICO-V3.
_CLASSIC_PARTS = ("-D0WD", "-D2WD", "-S0WD", "-U4WD", "-PICO")
#: The id esptool takes after ``--chip`` for each of them.
CHIP_IDS = tuple(family.replace("-", "").lower() for family in _FAMILIES)
#: The two lines in which esptool says what chip it found, and the first word after the marker.
#: A part esptool cannot place in its family is "Unknown ESP32-C3" there, or "unknown".
_FAMILY_LINE = re.compile(r"^\s*Detecting chip type\.\.\.\s*(\S+)")
_PART_LINE = re.compile(r"^\s*(?:Chip type:|Chip is)\s*(?:[Uu]nknown\s+)?(\S+)")


def _chip_id(family: str) -> str:
    """The id esptool takes after ``--chip`` for a family it names: ``ESP32-C61`` is
    ``esp32c61``. That holds for every family esptool has."""
    return family.replace("-", "").lower()


def _family_of_part(part: str) -> Optional[str]:
    """The family a part belongs to, by the part's name: ``ESP32-C6FH4`` is an ``ESP32-C6``.

    A name that goes on with another digit belongs to a family this list does not have, and
    is not read as the shorter one: an ``ESP32-C62`` is not an ``ESP32-C6``. A classic ESP32
    is known by how esptool names its parts, so that the part of a family nobody here has
    heard of is not taken for one. Such a part has no family here, and the board is then not
    flashed. The family line, which esptool prints when it is told no chip, has no such limit.
    """
    for family in _FAMILIES:
        if not part.startswith(family):
            continue
        rest = part[len(family):]
        if rest[:1].isdigit():
            return None
        if family == "ESP32" and rest and not rest.startswith(_CLASSIC_PARTS):
            return None
        return family
    return None


def _chip_said(lines) -> Optional[str]:
    """The esptool chip id of the chip esptool said it found in *lines*, or None.

    esptool says it twice. Told no chip, it finds the family out and prints it on the line it
    began with "Detecting chip type...". That word is esptool's own name of the family, in 4.7
    and in 5, and its id is the name in small letters with the dash left out, also for a family
    this app has never heard of. The part comes on a line of its own ("Chip is ..." in 4,
    "Chip type: ..." in 5), and its family is read with the names esptool has today. The family
    line is taken first, wherever it stands.

    No other line is read. esptool prints the name of the port before it connects, and a port
    can be called after a chip.
    """
    part = None
    for line in lines:
        text = _plain(line or "")
        family = _FAMILY_LINE.match(text)
        if family and _FAMILY.fullmatch(family.group(1)):
            return _chip_id(family.group(1))
        stated = _PART_LINE.match(text)
        if stated and part is None:
            part = _family_of_part(stated.group(1))
    return _chip_id(part) if part else None


#: An esptool the app ends resets no board, and leaves the chip in its loader.
PRESS_RESET = "Press the board's reset button before you use it again."


def _detect_chip(port: str, on_line: Line) -> Optional[str]:
    """Return an esptool chip id or None for any profile. Discard output from a run the
    app ended.
    """
    argv = Command(esptool_argv("--port", port, "chip_id"), Touch.READS_BOARD)
    out_lines: List[str] = []

    def cap(s: str):
        out_lines.append(s)
        on_line(s)

    _run_stream(argv, cap)
    if ended_said(out_lines):
        on_line(f"[note] {PRESS_RESET}")
        return None
    return _chip_said(out_lines)


#: Why a board could not be read for its chip.
NO_ANSWER = "no answer"        # esptool had the port, and no chip answered on it
NO_PORT = "no port"            # the port could not be opened
NO_TOOL = "no tool"            # esptool could not be started
UNKNOWN_CHIP = "unknown chip"  # a chip answered, and esptool cannot say which it is
NOT_READ = "not read"          # esptool ended in a way this app has no word for
ENDED = "ended"                # the app ended esptool, which printed nothing for too long
CANCELLED = "cancelled"        # the work was cancelled: the app ended esptool, or started none


class Board(NamedTuple):
    """What a board said of itself: its chip as esptool names it, and the size of its flash.

    With no chip, ``why`` is the reason, one of the seven words above, and ``said`` is what
    esptool or the system said about it, or for ``ENDED`` what the app said. For
    ``CANCELLED`` it is what the app said as it ended esptool, and empty when it started none.
    """

    chip: Optional[str]
    flash_mb: Optional[int]
    why: str = ""
    said: str = ""


_FATAL = "A fatal error occurred: "


def fatal_said(lines) -> str:
    """What esptool said went wrong, without its mark: the first ``A fatal error occurred:
    ...`` among *lines*, or "" when it said no such thing."""
    for line in lines:
        text = _plain(line or "").strip()
        if text.startswith(_FATAL):
            return text[len(_FATAL):]
    return ""


def _why_no_chip(code: int, lines) -> Tuple[str, str]:
    """Why esptool named no chip in *lines*, and its own word on it.

    The lines are esptool's, the same in 4.7.0 and in 5.3.0:

    - ``Could not open <port>, the port is busy or doesn't exist.``, with the system's reason
      in brackets on the next line (``loader.py``, where the port is opened);
    - ``Failed to connect to <chip>: <reason>`` when nothing answered as a chip in download
      mode does (``loader.py``, ``connect``);
    - ``... Failed to autodetect chip type.`` when a chip answered that esptool cannot place
      (``cmds.py``, ``detect_chip``).

    A Python that does not have the module says ``No module named esptool``, and a program
    that could not be started answers ``tool_process.NOT_STARTED`` from ``_run_stream``. A
    chip that esptool names and this app cannot place is an unknown chip too.
    """
    text = [_plain(line or "").strip() for line in lines]
    fatal = fatal_said(text)
    missing = [line for line in text if "No module named esptool" in line]
    if code is tool_process.NOT_STARTED or missing:
        errors = [line[len("[error] "):] for line in text if line.startswith("[error] ")]
        return NO_TOOL, (missing or errors or [""])[0]
    for at, line in enumerate(text):
        if "the port is busy or doesn't exist" in line:
            system = text[at + 1] if at + 1 < len(text) else ""
            if system.startswith("(") and system.endswith(")"):
                return NO_PORT, system[1:-1]
            return NO_PORT, ""
    if any("Failed to autodetect chip type" in line for line in text):
        return UNKNOWN_CHIP, fatal
    if any(sign in line.lower() for line in text for sign in _DOWNLOAD_MODE_FAIL):
        return NO_ANSWER, fatal.partition(": ")[2]
    named = [line for line in text if _FAMILY_LINE.match(line) or _PART_LINE.match(line)]
    if named:
        return UNKNOWN_CHIP, named[0]
    last = [line for line in text if line and not line.startswith(("$ ", "[exit "))]
    return NOT_READ, fatal or (last[-1] if last else "")


def read_board(port: str, on_line: Line) -> Board:
    """Ask the board on *port* for its chip and its flash size, in one esptool call.

    ``flash_id`` connects as every command does, so esptool names the chip, and then prints
    ``Detected flash size: 4MB``. Nothing is written. A flash whose size esptool does not
    know gives the chip and no size. With no chip there is no size either, and the board
    says why (``_why_no_chip``).

    The chip is read from the lines in which esptool states it (``_chip_said``). The command
    that is echoed first and esptool's own "Serial port ..." line both name the port, and a
    port can be called after the chip that is plugged into it.

    A reading the app ended is no reading, whatever esptool said before: ``ENDED``, with what
    the app said, or ``CANCELLED`` for work that was cancelled.
    """
    argv = Command(esptool_argv("--port", port, "flash_id"), Touch.READS_BOARD)
    said: List[str] = []

    def cap(s: str):
        said.append(s)
        on_line(s)

    code = _run_stream(argv, cap)
    ended = ended_said(said)
    if cancelled(said):
        return Board(None, None, CANCELLED, ended)
    if ended:
        return Board(None, None, ENDED, ended)
    chip = _chip_said(said)
    if not chip:
        return Board(None, None, *_why_no_chip(code, said))
    sizes = [size for size in map(parse_detected_flash_mb, said) if size]
    return Board(chip, sizes[0] if sizes else None)


def ended_said(lines) -> str:
    """What the app said when it ended the tool of a run, from the run's *lines*, or "" when
    the tool was not ended by the app. The runner says it in the last line of the run
    (``tool_process.ended_silent``), and the last line of a run it did not end is another:
    the exit line, or the error of a start that failed."""
    last = lines[-1] if lines else ""
    return last[len(tool_process.ENDED_MARK):] if last.startswith(tool_process.ENDED_MARK) else ""


def cancelled(lines) -> bool:
    """Whether the run of *lines* was cut short because its work was cancelled. The runner says
    so in the run's last line, when the app ended the tool for it and when it started none."""
    last = lines[-1] if lines else ""
    return last.startswith((tool_process.ENDED_MARK + tool_process.WORK_CANCELLED,
                            tool_process.CANCELLED_MARK))


#: These messages mark the start of a whole-chip erase, the ROM loader's erase before writing,
#: or the first block sent. esptool 5.3 adds "memory" to the whole-chip erase message used by
#: 4.7.
_BEGINS_TO_CHANGE = ("Erasing flash", "Writing at 0x")


def began_to_change(lines) -> bool:
    """Whether esptool said in *lines* that it began to erase or to write the board's flash."""
    return any(not isinstance(line, tool_process.CommandEcho)
               and _plain(line).startswith(_BEGINS_TO_CHANGE) for line in lines)


_WROTE_RE = re.compile(
    r"Wrote \d+ bytes(?: \(\d+ compressed\))? at (0x[0-9a-fA-F]+)"
    r"(?: in \d+(?:\.\d+)? seconds(?: \([^()\n]*\))?\.{0,3})?"
)
_VERIFIED = "Hash of data verified."


class WrittenRegions:
    """What esptool said of each region it wrote. The last word on a region counts.

    ``write_flash`` prints ``Wrote N bytes ... at 0x...`` for a region and then, once the MD5 of
    that region in flash matched the image's, ``Hash of data verified.``. A mismatch is a fatal
    error. Two cases print no such line and still end well: a loader that cannot hash, and an
    encrypted write or secure download mode. And esptool 5 can write a region a second time.
    So ``verified`` is: something was written, and the last write of every region was followed
    by esptool's own word that its hash matched.

    Not modelled: the fast reflash of esptool 5 (``--diff-with``), which this app never asks
    for. It prints a ``Wrote`` line for each range of sectors that changed and one hash line
    for the whole file, and is read here as not verified.
    """

    def __init__(self) -> None:
        self._verified: Dict[int, bool] = {}
        self._last: Optional[int] = None

    def line(self, text: str) -> None:
        if isinstance(text, tool_process.CommandEcho):
            return
        text = _plain(text or "").lstrip("\r")
        wrote = _WROTE_RE.fullmatch(text)
        if wrote:
            self._last = int(wrote.group(1), 16)
            self._verified[self._last] = False
        elif text == _VERIFIED and self._last is not None:
            self._verified[self._last] = True

    @property
    def count(self) -> int:
        """How many regions esptool said it wrote."""
        return len(self._verified)

    @property
    def verified(self) -> bool:
        return bool(self._verified) and all(self._verified.values())


def chip_label(chip: str) -> str:
    """An esptool chip id as it is printed on the chip: ``esp32s3`` is ``ESP32-S3``."""
    name = str(chip or "").strip().upper()
    if name.startswith("ESP32") and len(name) > 5 and name[5] != "-":
        return "ESP32-" + name[5:]
    return name


def _open(url: str):
    """The answer to a GET of *url*, for the caller to read in pieces and to close."""
    _require_allowed_url(url)
    req = urllib.request.Request(url, headers=_UA)
    # Resolving several releases can exhaust GitHub's anonymous quota. Send credentials only to
    # api.github.com and never log them. urllib forwards ordinary headers on redirects, so keep
    # this one on the original request.
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok and url.startswith("https://api.github.com/"):
        req.add_unredirected_header("Authorization", f"Bearer {tok}")
    return _OPENER.open(req, timeout=30)


def _http_get(url: str) -> bytes:
    """A small answer, whole: a release's list of its files. One of more than
    ``downloads.MOST_JSON_BYTES`` is refused. A file is not read this way (``download_to``)."""
    return downloads.whole(lambda: _open(url), "GitHub's answer", downloads.MOST_JSON_BYTES)


def _safe_cache_name(name: str) -> str:
    """*name* when it is the plain name of a file in a folder, and else ``downloads.Refused``.

    Shared with the bundle path-traversal check (`_safe_bundle_join`): a release-asset name comes
    from a remote manifest/API and is attacker-influenced, so before it is joined onto a cache
    directory and opened it has to be a name and nothing else. A slash of either kind is refused
    on every system, and with it every folder, every absolute path and every ".." on the way
    (e.g. "..\\..\\evil.bin", "/abs/evil.bin", "a/b.bin"). So is a colon at any place: on Windows
    one after the first sign names a drive ("C:evil.bin") and one further on a stream of another
    file. So is a name that Windows takes for a device, with any ending: on Windows 10 to ask
    for a file called ``COM3.bin`` is to open that port.
    """
    plain = (isinstance(name, str) and name not in ("", ".", "..")
             and not any(sign in name for sign in "/\\:")
             and not kept_files.is_device_name(name))
    if not plain:
        raise downloads.Refused(downloads.not_a_name(name))
    return name


# Jobs on different ports share cache paths. Truncating a file while another job reads it can
# corrupt a bootloader even if esptool exits zero. Lock each destination, reuse matching files
# and publish replacements atomically. Report a sharing violation if the system refuses to
# replace an open file.
# Make each job's private copy under the same lock (copies_into). A later download mustn't
# change the bytes its tool will read.
_cache_locks_guard = threading.Lock()
_cache_path_locks: Dict[str, threading.Lock] = {}
# dest path -> the url this run of the app fetched it from, or held its record against
_downloaded_paths: Dict[str, str] = {}


def _path_lock(path: str) -> threading.Lock:
    """Serialize downloads to each destination, folding case on case-insensitive
    systems. Keep locks for the process lifetime because replacing one as a caller
    acquires it could let two writers through. Only profile builds and store filenames
    need entries.
    """
    path = os.path.normcase(path)
    with _cache_locks_guard:
        lk = _cache_path_locks.get(path)
        if lk is None:
            lk = threading.Lock()
            _cache_path_locks[path] = lk
        return lk


#: The folder the flash of this thread takes its copies into (``copies_into``), or "".
_COPIES_INTO: contextvars.ContextVar[str] = contextvars.ContextVar("copies_into", default="")


@contextmanager
def copies_into(folder: str):
    """While this lasts, ``download_to`` and ``download_and_extract`` give the path of a copy in
    *folder* of the file they kept or found, and not the kept file's own. The copy is made
    under the lock of the kept file, right after the download that asked for it: what the
    flash holds is what it asked for, and no other download can replace it while it is copied.
    It holds for the thread that is in it, as each flash runs in a thread of its own."""
    token = _COPIES_INTO.set(folder)
    try:
        yield
    finally:
        _COPIES_INTO.reset(token)


#: The records of the kept files a flash that may fetch nothing was handed, in order
#: (``only_what_is_kept``), or None where a flash fetches.
_ONLY_KEPT: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    "only_kept", default=None)


@contextmanager
def only_what_is_kept():
    """While this lasts, ``download_to`` and ``download_and_extract`` fetch nothing. They give
    the kept file that is asked for (``downloads.kept_for``), as they would give a download,
    and raise ``downloads.NotKept`` where none is. Yields the records of what they gave, in
    order. It holds for the thread that is in it."""
    taken: list = []
    token = _ONLY_KEPT.set(taken)
    try:
        yield taken
    finally:
        _ONLY_KEPT.reset(token)


def copy_into(path: str, folder: str) -> str:
    """Copy the file at *path* into *folder* under the same name, and give the copy's path. A
    tool that goes by the ending of a file's name reads the copy as it would the file."""
    return shutil.copyfile(path, os.path.join(folder, os.path.basename(path)))


def _handed(path: str) -> str:
    """What a download gives for the kept file at *path*: its copy where the flash asking takes
    copies (``copies_into``), and else *path*. The caller holds the lock of *path*, so the file
    is whole: one that a newer file is taking the place of is in its place again. A copy that
    cannot be made is refused, with the system's reason and no path."""
    folder = _COPIES_INTO.get()
    if not folder:
        return path
    try:
        return copy_into(path, folder)
    except OSError as exc:
        raise downloads.Refused(
            downloads.not_copied(os.path.basename(path), exc.strerror)) from exc


@contextmanager
def _on_this_computer(name: str):
    """While this lasts, a fault of this computer's own disk is refused with the system's reason
    (``downloads.not_read``), for the file the person knows as *name*. What only reads files
    that are here is wrapped in it, never a request: a fault of the disk is no network that did
    not answer, and a flash writes no kept copy in place of the build for it."""
    try:
        yield
    except OSError as exc:
        raise downloads.Refused(downloads.not_read(name, exc.strerror or str(exc))) from exc


def _is_still(dest: str, url: str, said: downloads.Said) -> bool:
    """Whether the file at *dest* is the download of *url* that is asked for now, with what is
    *said* of it, so that it is used again and not fetched.

    In the store a kept download is used again only by its record: never without one, never
    when the record does not fit what is asked for (``downloads.fits``), and never when the
    file has not the SHA-256 its record says. A name alone says nothing: a release gives the
    file of its next version the same one. Where no record is kept, a file is used again only
    in the run of the app that fetched it, from the same address.
    """
    if not os.path.isfile(dest):
        return False
    this_run = _downloaded_paths.get(dest) == url
    if not downloads.keeps_records(os.path.dirname(dest)):
        return this_run
    record = downloads.record_of(dest)
    return (record is not None and downloads.fits(record, url, said, this_run)
            and _sha256_file(dest) == record.sha256)


def _the_kept(dest: str, url: str, said: downloads.Said, name: str, taken: list,
              on_line: Line) -> str:
    """What a download gives for the kept file at *dest* where nothing is fetched: the file
    whose record fits what is asked for (``downloads.kept_for``) and says when it was kept, as
    ``_handed`` gives it. Its SHA-256 is held against its record on what is handed. *name* is
    what the person knows the file as. The caller holds the lock of *dest*."""
    record = downloads.record_of(dest)
    if not os.path.isfile(dest):
        record = None
    if (record is None or downloads.kept_on(record) is None
            or not downloads.kept_for(record, url, said)):
        raise downloads.NotKept(name)
    path = _handed(dest)
    with _on_this_computer(name):
        changed = _sha256_file(path) != record.sha256
    if changed:
        raise downloads.NotKept(name, changed=True)
    taken.append(record)
    on_line(f"[kept] {downloads.shown(name)}: the copy kept on this computer")
    return path


def _have(url: str, dest: str, most: int, on_line: Line) -> None:
    """Have the download of *url* at *dest*: the kept one where it is still that, and else
    fetched now, with *most* bytes at most. The caller holds the lock of *dest*."""
    name, said = downloads.shown(os.path.basename(dest)), downloads.said_at(url)
    with _on_this_computer(name):
        still = _is_still(dest, url, said)
        if still:
            on_line(f"[cache] reusing {name} ({os.path.getsize(dest)} bytes)")
    if not still:
        on_line(f"[download] {name}")
        kept = downloads.keep(lambda: _open(url), dest, url, said, most, on_line)
        on_line(f"[download] {kept.size} bytes -> {name}")
    _downloaded_paths[dest] = url


@downloads.retry_busy_replaces
def download_to(url: str, cache_dir: str, name: str, on_line: Line) -> str:
    """Return the cached path or the flash's private copy (``copies_into``). Release
    asset names are untrusted. Before joining, ``_safe_cache_name`` rejects empty names,
    dots, names containing ``..``, separators, absolute paths, drive or UNC prefixes and
    other non-basenames. Check the final real path stays inside ``cache_dir`` too, since
    links and platform rules can redirect the open.
    """
    safe = _safe_cache_name(name)
    dest = os.path.join(cache_dir, safe)
    real_dir = os.path.realpath(cache_dir)
    real_dest = os.path.realpath(dest)
    if real_dest != os.path.join(real_dir, safe) and not real_dest.startswith(real_dir + os.sep):
        raise ValueError(f"refusing download dest that escapes the cache dir: {dest!r}")
    with _path_lock(dest):
        taken = _ONLY_KEPT.get()
        if taken is not None:
            return _the_kept(dest, url, downloads.said_at(url), safe, taken, on_line)
        _have(url, dest, downloads.MOST_FILE_BYTES, on_line)
        return _handed(dest)


def delete_download(name: str) -> bool:
    """Delete the kept download called *name* and its record (``downloads.delete``), under the
    hold a flash takes on that file while it fetches, checks and copies it, whatever letters
    *name* is written in (``downloads.listed_as``). False when the store keeps no download of
    that name. While a flash holds the file nothing is deleted, and ``kept_files.NotDeleted``
    says so."""
    listed = downloads.listed_as(name)
    if listed is None:
        return False
    hold = _path_lock(os.path.join(downloads.folder(), listed))
    if not hold.acquire(blocking=False):
        raise kept_files.NotDeleted(f"{name} is in use by a flash, so it was not deleted. It "
                                    "can be deleted when the flash is done.")
    try:
        return downloads.delete(listed)
    finally:
        hold.release()


class NotInTheArchive(ValueError):
    """An archive holds no member of the name asked for (``download_and_extract``)."""


def _member_name(archive: str, member: str) -> str:
    """The name the *member* taken out of the archive called *archive* is kept under."""
    return _safe_cache_name(
        f"{os.path.splitext(_safe_cache_name(archive))[0]}_{os.path.basename(member)}")


def kept_name(variant: dict) -> str:
    """The name the file of *variant* that a flash is handed is kept under
    (``download_variant_image``): the member a build names out of its archive, and else the
    build's own file. ``downloads.Refused`` for a name no file is kept under."""
    if variant.get("zip_member"):
        return _member_name(variant.get("zip_name") or variant["name"], variant["zip_member"])
    return _safe_cache_name(variant["name"])


def _the_member_ending_in(zip_path: str, archive: str, ending: str) -> str:
    """The one member of the archive at *zip_path* whose name ends in *ending*, as it is written.
    An archive that holds none, or more than one, is refused: the app takes one, and would not
    know which."""
    import zipfile

    with zipfile.ZipFile(zip_path) as z:
        found = [name for name in z.namelist() if name.endswith(ending)]
    if not found:
        raise downloads.Refused(
            f"Nothing was written. {archive} holds no file that ends in {ending}.")
    if len(found) > 1:
        raise downloads.Refused(f"Nothing was written. {archive} holds {len(found)} files that "
                                f"end in {ending}, and the app takes one.")
    return found[0]


@downloads.retry_busy_replaces
def download_and_extract(url: str, cache_dir: str, asset_name: str, member: str, on_line: Line,
                         by_ending: bool = False) -> str:
    """Return the extracted member's cached path or a private copy (``copies_into``).
    Check both archive and output names with ``_safe_cache_name``. Match by basename so
    nested entries cannot select a traversal path or escape the cache. With *by_ending*,
    require one member with the given suffix and keep its own name.
    """
    import zipfile

    safe_zip = _safe_cache_name(asset_name)
    zip_path = os.path.join(cache_dir, safe_zip)
    real_dir = os.path.realpath(cache_dir)
    if (os.path.realpath(zip_path) != os.path.join(real_dir, safe_zip)
            and not os.path.realpath(zip_path).startswith(real_dir + os.sep)):
        raise ValueError(f"refusing zip dest that escapes the cache dir: {zip_path!r}")
    # Lock the archive while reading it and the member while extracting and copying it. This
    # also excludes delete_download. A suffix match only reveals the member name once the
    # archive is open.
    with _path_lock(zip_path), ExitStack() as held:
        of_build = downloads.said_at(url)
        of_the_build = downloads.Said(firmware=of_build.firmware, release=of_build.release,
                                      build=of_build.build, archive=of_build.archive)
        taken = _ONLY_KEPT.get()
        if taken is None:
            # A chip-wide bundle (e.g. Meshtastic's 170 MB firmware-esp32s3-*.zip) holds many
            # boards' images, so the archive is kept and is not fetched again for each board or
            # member.
            _have(url, zip_path, downloads.MOST_ARCHIVE_BYTES, on_line)
            if by_ending:
                member = _the_member_ending_in(zip_path, asset_name, member)
        want = os.path.basename(member)
        out_path = os.path.join(cache_dir, _member_name(safe_zip, member))
        held.enter_context(_path_lock(out_path))
        if taken is not None:
            # Only the member is asked for: it is kept with a record of its own, and an
            # archive that holds the builds of many boards names one build in its record.
            # A member named by its ending has its name in the archive, which is not read
            # here, so no copy of it is found.
            return _the_kept(out_path, url, of_the_build, want, taken, on_line)
        # A cached member belongs to a particular archive, chip and build. Replacing the archive
        # invalidates that member.
        archive = downloads.record_of(zip_path)
        of_member = of_the_build._replace(archive=archive.sha256 if archive else "",
                                          chip=of_build.chip, label=of_build.label)
        out_name = downloads.shown(os.path.basename(out_path))
        with _on_this_computer(out_name):
            still = _is_still(out_path, url, of_member)
            if still:
                on_line(f"[cache] reusing {out_name} ({os.path.getsize(out_path)} bytes)")
        if not still:
            with _on_this_computer(downloads.shown(safe_zip)), zipfile.ZipFile(zip_path) as z:
                target = next((n for n in z.namelist() if os.path.basename(n) == want), None)
                if target is None:
                    raise NotInTheArchive(
                        f"zip {asset_name!r} has no member named {want!r} "
                        f"(has: {', '.join(z.namelist()[:8])})"
                    )
                # A member gives no more than it declares (zipfile), so its declared size is
                # what is held against the limit, before a byte of it is taken out.
                listed = z.getinfo(target)
                kept = downloads.keep(lambda: z.open(listed), out_path, url,
                                      of_member._replace(size=listed.file_size),
                                      downloads.MOST_MEMBER_BYTES, on_line)
            on_line(f"[extract] {downloads.shown(want)} ({kept.size} bytes) -> {out_name}")
        _downloaded_paths[out_path] = url
        return _handed(out_path)


def verify_sha256(path: str, expected: str, on_line: Line) -> None:
    """Verify the SHA-256 of `path` equals `expected` (hex). Raises ValueError on mismatch.

    Used to gate PINNED firmware (e.g. the BW16/RTL8720 bundle, whose third-party source has no
    upstream signature) so a tampered/changed image is rejected BEFORE it reaches the flasher.
    """
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    got = h.hexdigest()
    if got.lower() != (expected or "").lower():
        raise ValueError(
            f"SHA-256 mismatch for {os.path.basename(path)}: expected {expected}, got {got} "
            "(pinned firmware integrity check failed — refusing to flash)")
    on_line(f"[verify] {os.path.basename(path)} sha256 OK")


def download_variant_image(variant: dict, cache: str, on_line: Line) -> str:
    """Return the cached image path for single and batch flashes so both select the same
    bytes. Fetch the raw asset or extract ``zip_member`` from its board archive.
    ``zip_member_ending`` selects by suffix when names vary between archives.
    ``downloads.Address`` carries the build metadata.
    """
    address = downloads.Address.of(variant)
    archive = variant.get("zip_name") or variant["name"]
    if variant.get("zip_member"):
        return download_and_extract(address, cache, archive, variant["zip_member"], on_line)
    if variant.get("zip_member_ending"):
        return download_and_extract(address, cache, archive, variant["zip_member_ending"],
                                    on_line, by_ending=True)
    return download_to(address, cache, variant["name"], on_line)


def cache_dir() -> str:
    """The folder a flash keeps what it downloads in (``downloads.folder``)."""
    return downloads.folder()


def erase(port: str, chip: str, on_line: Line, mark: WriteMark) -> int:
    return _run_stream(
        Command(esptool_argv("--chip", chip, "--port", port, "erase_flash"), mark), on_line)


def read_partition_table(port: str, chip: str, on_line: Line, folder: str) -> Optional[bytes]:
    """The partition table of the board on *port* as it lies in the board's flash: the 0xC00
    bytes that begin 0x8000 in. None when esptool could not read them. Nothing is written to
    the board. esptool reads them into a file in *folder*, which the caller removes.

    The file's name has no ending, so it is never the name of a kept firmware file."""
    path = os.path.join(folder, "the-boards-partition-table")
    run = stream_result(_run_stream(Command(esptool_argv(
        "--chip", chip, "--port", port, "read_flash", hex(_PARTITION_TABLE_AT),
        hex(_PARTITION_TABLE_BYTES), path), Touch.READS_BOARD), on_line, result=True))
    if run.code != 0 or not run.seen_gone or not os.path.isfile(path):
        return None
    with open(path, "rb") as file:
        return file.read()


def _github_latest(api_url: str) -> Tuple[str, List[Dict]]:
    """GitHub's latest release at the /releases/latest API URL *api_url*, as (tag, raw assets),
    through what is kept of GitHub's answers (``releases.latest``)."""
    answer = releases.latest(api_url, lambda: _http_get(api_url))
    return answer.tag, answer.assets


class FirmwareProfile:
    """Describe the firmware source and layout for the shared ``flash_assets`` writer.
    Each asset has name, url, chip and label. Optional offset and merged fields
    distinguish layouts such as a merged image at 0x0 or an app at 0x10000.

    Profiles have a stable registry id, display label and owner/name repo (None for
    local files). Only Marauder sets supports_suicide. image_model distinguishes
    IMAGE_MERGED from IMAGE_MULTI.
    """

    id: str = "base"
    label: str = "Firmware"
    repo: Optional[str] = None
    supports_suicide: bool = False
    image_model: str = IMAGE_MULTI
    #: Firmware risk applies to the whole image. An empty label means normal. "lab-only"
    #: restricts RF transmission to an authorized lab. "illegal-tx" marks transmitters illegal
    #: to operate, including jammers (FCC 47 U.S.C. 333). The UI displays the warning and still
    #: permits flashing.
    danger: str = ""

    def latest_release(self) -> Tuple[str, List[Dict]]:
        """Return (tag, [ {name, url, chip, label[, offset, merged]} ... ])."""
        raise NotImplementedError

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return [a for a in assets if a.get("chip") == chip]

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    # Merged releases need no support files.
    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        """Return offset->path for bootloader/partitions/boot_app0, or None when the
        firmware ships a merged single image (nothing extra to fetch)."""
        return None

    def app_offset(self, chip: str) -> str:
        """Where the app/merged image is written. Merged images go to 0x0; app-only at
        0x10000."""
        return "0x0" if self.image_model == IMAGE_MERGED else "0x10000"

    def flash_assets(self, port: str, chip: str, app_path: str, on_line: Line,
                     mode: str = "app", baud: int = 921600,
                     support: Optional[Dict[str, str]] = None,
                     app_offset: Optional[str] = None,
                     flash_freq: Optional[str] = None,
                     extra_args: Optional[List[str]] = None, *,
                     mark: WriteMark) -> int:
        """App mode writes only the application. Full mode writes the ``support``
        offset-to-path map first for a blank board. Merged images need no support files.
        Append the profile's ``extra_args`` to esptool's write_flash arguments. *mark* is the
        mark of the write, from the work that holds the board.
        """
        files: List[str] = []
        if mode == "full":
            if support:
                for off, path in support.items():
                    files += [off, path]
            elif self.image_model != IMAGE_MERGED:
                on_line("[error] full flash needs bootloader/partitions/boot_app0 (none provided)")
                return 2
        off = app_offset or self.app_offset(chip)
        files += [off, app_path]

        # Without size detection a 16 MB header can put a 4 MB board into a boot loop.
        extra: List[str] = []
        if flash_freq:
            extra += ["--flash_freq", flash_freq]
        if extra_args:
            # A profile must not be able to override the engine's --flash_size detect safeguard.
            extra += strip_reserved_extra_args(list(extra_args), on_line)
        argv = Command(esptool_argv("--chip", chip, "--port", port, "--baud", str(baud),
                                    "--before", "default_reset", "--after", "hard_reset",
                                    "write_flash", "-z", "--flash_size", "detect", *extra,
                                    *files), mark)
        return _run_stream(argv, on_line)


class MarauderProfile(FirmwareProfile):
    id = "marauder"
    label = "ESP32 Marauder (justcallmekoko)"
    repo = "justcallmekoko/ESP32Marauder"
    supports_suicide = True
    image_model = IMAGE_MULTI

    def latest_release(self) -> Tuple[str, List[Dict]]:
        return get_profile(self.id).latest_release()

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return get_profile(self.id).default_variant(assets, chip)

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        """Download bootloader/partitions/boot_app0 for a full flash. Returns offset->path."""
        sdir = _SUPPORT_DIR.get(chip)
        if not sdir:
            # The profile pins the C5 and C6 boot files for each board and says why a build
            # that names no board gets none.
            return get_profile(self.id).support_files(chip, cache, on_line)
        boot = _fetch_flashfile(f"{sdir}/{_BOOTLOADER_NAME}", os.path.join(cache, f"{chip}_bootloader.bin"), on_line)
        part = _fetch_flashfile(f"{sdir}/{_PARTITIONS_NAME}", os.path.join(cache, f"{chip}_partitions.bin"), on_line)
        bapp = _fetch_flashfile(_BOOT_APP0_PATH, os.path.join(cache, "boot_app0.bin"), on_line)
        bl_off = _bootloader_offset(chip)
        return {bl_off: boot, "0x8000": part, "0xe000": bapp}


def _fetch_flashfile(rel_path: str, dest: str, on_line: Line) -> str:
    cache_dir_, name = os.path.split(dest)
    last = None
    for branch in RAW_BRANCHES:
        url = RAW_TMPL.format(branch=branch, path=rel_path)
        try:
            return download_to(url, cache_dir_, name, on_line)
        except Exception as e:
            last = e
    raise RuntimeError(f"could not fetch {rel_path}: {last}")


# cifertech/ESP32-DIV publishes the app image alone. The boot chain comes from the repository's
# tools directory and depends on the board generation.
#   ESP32-S3 (DIV v2, current): bootloader@0x0,    partitions@0x8000, boot_app0@0xE000,
#                               app@0x10000, flash_mode dio, flash_freq 80m
#   classic ESP32 (DIV v1):     bootloader@0x1000, partitions@0x8000, boot_app0@0xE000,
#                               app@0x10000, flash_mode dio, flash_freq 40m
#
# Flashing does not add or enable jamming.

_DIV_API = "https://api.github.com/repos/cifertech/ESP32-DIV/releases/latest"
_DIV_RAW_TMPL = "https://raw.githubusercontent.com/cifertech/ESP32-DIV/{branch}/{path}"
_DIV_BRANCHES = ("main", "master")
_DIV_BOOTLOADER = "tools/esp32s3/ESP32-DIV.ino.bootloader.bin"
_DIV_PARTITIONS = "tools/esp32s3/ESP32-DIV.ino.partitions.bin"
_DIV_BOOT_APP0 = "tools/esp32-div-flasher/bundled/boot_app0.bin"
_DIV_FLASH_FREQ = {"esp32s3": "80m", "esp32": "40m"}


class Esp32DivProfile(FirmwareProfile):
    id = "esp32-div"
    label = "ESP32-DIV (cifertech)"
    repo = "cifertech/ESP32-DIV"
    supports_suicide = True
    image_model = IMAGE_MULTI

    def latest_release(self) -> Tuple[str, List[Dict]]:
        """Return (tag, assets). Releases bundle the app .bin plus raw Arduino source files
        as separate assets; only the .bin assets are firmware. Each is the APP image
        (-> 0x10000). DIV v2 boards are ESP32-S3."""
        tag, raw = _github_latest(_DIV_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": "esp32s3",
                "label": f"ESP32-DIV app image ({name})",
                "offset": "0x10000",        # release bin is the app image only
                "merged": False,
            })
        return tag, assets

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        # DIV releases are S3 app images; show them for any selected chip rather than hiding
        # everything when detection comes back as classic ESP32 on an older DIV v1 board.
        same = [a for a in assets if a.get("chip") == chip]
        return same if same else list(assets)

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        # Upstream provides boot chains only for classic ESP32 (v1) and ESP32-S3 (v2). Other
        # chips lack the support files for a full flash.
        support_dir = {"esp32": "tools/esp32", "esp32s3": "tools/esp32s3"}.get(chip)
        if support_dir is None:
            raise RuntimeError(f"No auto support-file mapping for {chip}; use local files for a full flash.")
        boot = _fetch_div_file(f"{support_dir}/ESP32-DIV.ino.bootloader.bin",
                               os.path.join(cache, f"div_{chip}_bootloader.bin"), on_line)
        part = _fetch_div_file(f"{support_dir}/ESP32-DIV.ino.partitions.bin",
                               os.path.join(cache, f"div_{chip}_partitions.bin"), on_line)
        bapp = _fetch_div_file(_DIV_BOOT_APP0, os.path.join(cache, "div_boot_app0.bin"), on_line)
        bl_off = _bootloader_offset(chip)
        return {bl_off: boot, "0x8000": part, "0xe000": bapp}

    def app_offset(self, chip: str) -> str:
        return "0x10000"

    def flash_assets(self, port: str, chip: str, app_path: str, on_line: Line,
                     mode: str = "app", baud: int = 921600,
                     support: Optional[Dict[str, str]] = None,
                     app_offset: Optional[str] = None,
                     flash_freq: Optional[str] = None,
                     extra_args: Optional[List[str]] = None, *,
                     mark: WriteMark) -> int:
        freq = flash_freq or _DIV_FLASH_FREQ.get(chip)
        return super().flash_assets(port, chip, app_path, on_line, mode=mode, baud=baud,
                                    support=support, app_offset=app_offset, flash_freq=freq,
                                    extra_args=extra_args, mark=mark)


def _fetch_div_file(rel_path: str, dest: str, on_line: Line) -> str:
    cache_dir_, name = os.path.split(dest)
    last = None
    for branch in _DIV_BRANCHES:
        url = _DIV_RAW_TMPL.format(branch=branch, path=rel_path)
        try:
            return download_to(url, cache_dir_, name, on_line)
        except Exception as e:
            last = e
    raise RuntimeError(f"could not fetch {rel_path}: {last}")


# BruceDevices/firmware publishes a merged Bruce-<env>.bin for each board. The chip-specific
# bootloader offset is already in the image. Keep Bruce-LAUNCHER builds separate in the picker.
# Unrecognised boards default to esp32 and can use the local profile.
# Flashing does not add or enable jamming.

_BRUCE_API = "https://api.github.com/repos/BruceDevices/firmware/releases/latest"
_BRUCE_RE = re.compile(r"^Bruce-(LAUNCHER_)?(.+)\.bin$", re.IGNORECASE)

# Follow the CI build matrix. Test the most specific fragments first so esp32-s3 wins over
# esp32.
_BRUCE_FAMILY_HINTS: Tuple[Tuple[str, str], ...] = (
    ("esp32-s3", "esp32s3"), ("esp32s3", "esp32s3"), ("-s3", "esp32s3"),
    ("cardputer", "esp32s3"), ("sticks3", "esp32s3"), ("cores3", "esp32s3"),
    ("dinmeter", "esp32s3"), ("smoochiee", "esp32s3"), ("reaper", "esp32s3"),
    ("xk404", "esp32s3"), ("es3c28p", "esp32s3"),
    ("t-embed", "esp32s3"), ("t-deck", "esp32s3"), ("t-watch-s3", "esp32s3"),
    ("t-hmi", "esp32s3"), ("t-lora-pager", "esp32s3"), ("t-display-s3", "esp32s3"),
    ("esp32-c5", "esp32c5"), ("esp32c5", "esp32c5"), ("nm-cyd-c5", "esp32c5"),
    ("-c5", "esp32c5"),
    ("esp32-c6", "esp32c6"), ("esp32c6", "esp32c6"), ("nesso-n1", "esp32c6"),
    ("-c6", "esp32c6"),
)


def _bruce_family(env: str) -> str:
    """Map a Bruce env/board name to an esptool chip family. Defaults to classic 'esp32'
    (the largest CI bucket: CYD boards, M5Stack core/stick, Marauder boards, etc.)."""
    e = env.lower()
    for frag, fam in _BRUCE_FAMILY_HINTS:
        if frag in e:
            return fam
    return "esp32"


class BruceProfile(FirmwareProfile):
    id = "bruce"
    label = "Bruce"
    repo = "BruceDevices/firmware"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        """Return (tag, assets). One MERGED .bin per board, Bruce-<env>.bin (flash @0x0).
        LAUNCHER_* assets are kept as a distinct, separate firmware variant."""
        tag, raw = _github_latest(_BRUCE_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            m = _BRUCE_RE.match(name)
            if not m:
                continue
            is_launcher = bool(m.group(1))
            env = m.group(2)
            fam = _bruce_family(env)
            label = f"Bruce {env}" + (" [LAUNCHER loader]" if is_launcher else "")
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": fam,
                "label": label,
                "offset": "0x0",       # merged image always flashes at 0x0
                "merged": True,
                "launcher": is_launcher,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        for a in cands:
            if not a.get("launcher"):
                return a
        return cands[0] if cands else None

    # merged single image: nothing extra to fetch
    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# A lone local image defaults to a merged binary at zero. A multi-file flash needs an explicit
# offset-to-path map for the support files.

class CustomLocalProfile(FirmwareProfile):
    id = "custom"
    label = "Custom / local .bin"
    repo = None
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        return ("local", [])

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return list(assets)

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    @staticmethod
    def local_asset(path: str, chip: Optional[str] = None,
                    offset: str = "0x0", merged: bool = True) -> Dict:
        """Build an asset dict for a local .bin (no download needed; flash_local uses path)."""
        return {
            "name": os.path.basename(path),
            "url": None,
            "path": path,
            "chip": chip or "esp32",
            "label": f"Local: {os.path.basename(path)}",
            "offset": offset,
            "merged": merged,
        }

    def flash_local(self, port: str, chip: str, app_path: str, on_line: Line,
                    app_offset: str = "0x0", baud: int = 921600,
                    support: Optional[Dict[str, str]] = None,
                    flash_freq: Optional[str] = None,
                    extra_args: Optional[List[str]] = None, *, mark: WriteMark) -> int:
        """Flash local file(s). `support` (offset->path) is optional for a full flash; the
        app image goes at `app_offset` (0x0 for a merged blob, 0x10000 for app-only).
        `extra_args` are extra esptool write_flash options (forwarded to flash_assets)."""
        mode = "full" if support else "app"
        return self.flash_assets(port, chip, app_path, on_line, mode=mode, baud=baud,
                                 support=support, app_offset=app_offset, flash_freq=flash_freq,
                                 extra_args=extra_args, mark=mark)


# GhostESP-Revival/GhostESP uses board names in release assets. Map those names to chip families
# as for Bruce.

_GHOSTESP_API = "https://api.github.com/repos/GhostESP-Revival/GhostESP/releases/latest"

_GHOSTESP_BOARD_CHIPS: Dict[str, str] = {
    "ESP32-S3-DevKitC-1": "esp32s3",
    "ESP32-S3-Zero": "esp32s3",
    "Cardputer": "esp32s3",
    "CYD-2432S028": "esp32",
    "ESP32-C5-DevKitC-1": "esp32c5",
    "ESP32-C6-DevKitC-1": "esp32c6",
    "XIAO_ESP32_S3": "esp32s3",
    "LilyGo-T-Display-S3": "esp32s3",
    "Waveshare-ESP32-S3-Touch-LCD-1.28": "esp32s3",
}


def _ghostesp_chip(name: str) -> str:
    n = name.lower()
    for board, chip in _GHOSTESP_BOARD_CHIPS.items():
        if board.lower() in n:
            return chip
    if "s3" in n:
        return "esp32s3"
    if "c5" in n:
        return "esp32c5"
    if "c6" in n:
        return "esp32c6"
    return "esp32"


class GhostEspProfile(FirmwareProfile):
    id = "ghostesp"
    label = "GhostESP (GhostESP-Revival)"
    repo = "GhostESP-Revival/GhostESP"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_GHOSTESP_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            low = name.lower()
            # GhostESP bundles include merged.bin alongside the split images and ELF. A bare
            # .bin also works.
            is_zip = low.endswith(".zip")
            is_bin = low.endswith(".bin")
            if not (is_zip or is_bin):
                continue
            if is_bin and ("bootloader" in low or "partitions" in low or "boot_app0" in low):
                continue
            chip = _ghostesp_chip(name)
            base = name.rsplit(".", 1)[0].replace("GhostESP_", "").replace("GhostESP-", "")
            entry: Dict = {
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"GhostESP {base}",
                "offset": "0x0",
                "merged": True,
            }
            if is_zip:
                entry["zip_member"] = "merged.bin"
            assets.append(entry)
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        # Prefer a chip-generic build, then a devkit, then whatever is first. (A
        # board-specific build like LilyGo-TDisplayS3-Touch can be picked explicitly.)
        for a in cands:
            if "generic" in a["name"].lower():
                return a
        for a in cands:
            if "devkitc" in a["name"].lower():
                return a
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# JesseCHale/HaleHound-CYD ships a merged FULL image for the 2.8" ESP32-2432S028R.

_HALEHOUND_API = "https://api.github.com/repos/JesseCHale/HaleHound-CYD/releases/latest"


class HaleHoundProfile(FirmwareProfile):
    id = "halehound"
    label = "HaleHound-CYD (JesseCHale)"
    repo = "JesseCHale/HaleHound-CYD"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_HALEHOUND_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            # The OTA file contains only the app. Never write it at zero. Match both spellings
            # excluded by halehound.json because the comparison is case-sensitive.
            if "OTA" in name or "ota" in name:
                continue
            label = "HaleHound CYD"
            if "FULL" in name.upper():
                label += " (merged full)"
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": "esp32",
                "label": label,
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        for a in cands:
            if "FULL" in a["name"].upper():
                return a
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


_RTL8720_BUNDLE_BASE = "https://raw.githubusercontent.com/vampel/vampel.github.io/main"
#: Realtek's AmebaD ImageTool flashes these three images at fixed offsets, plus the SRAM
#: loader. The Vampire Deauther serves them as raw files; we fetch them as one bundle and
#: hand the directory to rtl8720_backend.flash_ambd().
_RTL8720_BUNDLE_FILES = (
    "km0_boot_all.bin",
    "km4_boot_all.bin",
    "km0_km4_image2.bin",
    "imgtool_flashloader_amebad.bin",
)

#: These hashes identify the bundle verified on a BW16. vampel/vampel.github.io@main is unsigned
#: and ImageTool verifies only what it receives. Reject any change and revalidate on hardware
#: before updating the pins.
_RTL8720_BUNDLE_SHA256 = {
    "km0_boot_all.bin": "453c880307fc389009aa8a39c63da3d715b207ad797206c896cc691426daaa64",
    "km4_boot_all.bin": "05fbf808d43113eaf7c11b75091c986b817135f0c52eb9fa94bb9fe9f34b062c",
    "km0_km4_image2.bin": "6f6b12511d3f16e2dff3b136dcc6d6f5a6d48051d848ea5d3bbffe97c19e2e13",
    "imgtool_flashloader_amebad.bin": "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55",
}


class RtlAmeba8720Profile(FirmwareProfile):
    """BW16 / RTL8720DN (Realtek AmebaD), dual-band 2.4/5 GHz WiFi + BLE.

    NOT an Espressif chip — flashed by the ``rtl8720`` backend (Realtek's AmebaD ImageTool /
    rtltool), never esptool. Its "release" is a fixed AmebaD bundle (km0_boot + km4_boot +
    app image2) plus the SRAM loader, served as raw files by the Vampire Deauther repo. The
    engine's ``_flash_rtl8720`` downloads the whole bundle and drives the ImageTool.
    """

    id = "rtl8720"
    label = "BW16 RTL8720DN — Vampire Deauther (AmebaD)"
    repo = "vampel/vampel.github.io"
    supports_suicide = False
    image_model = IMAGE_MERGED  # nominal; the backend handles the real 3-file layout

    def latest_release(self) -> Tuple[str, List[Dict]]:
        assets = [{
            "name": n,
            "url": f"{_RTL8720_BUNDLE_BASE}/{n}",
            "chip": "rtl8720",
            "label": "BW16 Vampire Deauther bundle (dual-band 2.4/5 GHz)",
            "bundle": True,
            "sha256": _RTL8720_BUNDLE_SHA256[n],
        } for n in _RTL8720_BUNDLE_FILES]
        return ("vampire", assets)

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return [a for a in assets if a.get("chip") == "rtl8720"]

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# EmenstaNougat/BlueJammer-V2 uses two boards.
# Lab use only. Operating any mode transmits interference and is illegal under FCC / 47 U.S.C.
# §333 and equivalent law elsewhere. Keep the illegal-tx warning. Cyber Controller flashes the
# precompiled image and reads telemetry for study. It adds no jamming capability. The separate
# Qt controls require a user-captured map before sending anything. Arm and mode require
# confirmation and an RF-shielded enclosure attestation. STOP stays ungated.
#
# The ESP32 release omits boot_app0. The BW16 bundle omits the SRAM loader and relies on the
# pinned rtl8720 copy.
#
# The closed-source firmware has no redistribution grant. Fetch pinned release files at flash
# time and never vendor them.

_BLUEJAMMER_TAG = "v0.2"
_BLUEJAMMER_REL = f"https://github.com/EmenstaNougat/BlueJammer-V2/releases/download/{_BLUEJAMMER_TAG}"
_BJ_ESP_APP = "BlueJammer-V2.ino.bin"
_BJ_ESP_BOOTLOADER = "BlueJammer-V2.ino.bootloader.bin"
_BJ_ESP_PARTITIONS = "BlueJammer-V2.ino.partitions.bin"

#: The v0.2 binaries are unsigned. Reject any change to the pinned bytes. Both AmebaD boot
#: images match the rtl8720 bundle. Only the application differs.
_BLUEJAMMER_SHA256 = {
    _BJ_ESP_APP:        "6c77188ceb44a8a66126b87d51947403492d064f26e5596e21196626fd600a5b",
    _BJ_ESP_BOOTLOADER: "644de0067047e22380034b8989c39e5d2882f7538c698788866ca5130427322e",
    _BJ_ESP_PARTITIONS: "148b959cbff1c38aa8e1d5c0ba9d612c54997b945e56a63f41223eef650653a1",
    "km0_boot_all.bin":   "453c880307fc389009aa8a39c63da3d715b207ad797206c896cc691426daaa64",
    "km4_boot_all.bin":   "05fbf808d43113eaf7c11b75091c986b817135f0c52eb9fa94bb9fe9f34b062c",
    "km0_km4_image2.bin": "615c382d48b89e1faceeba0ac586538894a21d4eeb4dc0c64027fcb271a84ef9",
}


class BlueJammerEsp32Profile(FirmwareProfile):
    """BlueJammer-V2 ESP32 jamming engine. *** LAB-ONLY / ILLEGAL TO OPERATE (FCC §333). ***

    esptool multi-image: app@0x10000 + bootloader@0x1000 + partitions@0x8000, and deliberately
    NO boot_app0 @0xE000 (the upstream flasher omits it). Each bin is SHA-256-pinned. CC flashes
    and reads telemetry; any arm/mode control is a separate consent-gated surface (see the
    section header above), never an unguarded transmit.
    """

    id = "bluejammer-esp32"
    label = "BlueJammer-V2 — ESP32 engine [LAB-ONLY / illegal to operate]"
    repo = "EmenstaNougat/BlueJammer-V2"
    supports_suicide = False
    image_model = IMAGE_MULTI
    danger = "illegal-tx"

    def latest_release(self) -> Tuple[str, List[Dict]]:
        return (_BLUEJAMMER_TAG, [{
            "name": _BJ_ESP_APP,
            "url": f"{_BLUEJAMMER_REL}/{_BJ_ESP_APP}",
            "chip": "esp32",
            "label": "BlueJammer-V2 ESP32 app image [LAB-ONLY / illegal to operate]",
            "offset": "0x10000",
            "merged": False,
            "sha256": _BLUEJAMMER_SHA256[_BJ_ESP_APP],
        }])

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return list(assets)

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        boot = self._fetch_pinned(_BJ_ESP_BOOTLOADER, cache, on_line)
        part = self._fetch_pinned(_BJ_ESP_PARTITIONS, cache, on_line)
        return {"0x1000": boot, "0x8000": part}

    def app_offset(self, chip: str) -> str:
        return "0x10000"

    @staticmethod
    def _fetch_pinned(name: str, cache: str, on_line: Line) -> str:
        p = download_to(f"{_BLUEJAMMER_REL}/{name}", cache, name, on_line)
        verify_sha256(p, _BLUEJAMMER_SHA256[name], on_line)
        return p


class BlueJammerBw16Profile(FirmwareProfile):
    """BlueJammer-V2 BW16/RTL8720DN web controller + UART master.
    *** LAB-ONLY / ILLEGAL TO OPERATE (FCC §333). ***

    Same AmebaD 3-file layout as the rtl8720 (Vampire) profile — flashed by the ``rtl8720``
    backend. km0/km4/image2 come from the BlueJammer v0.2 release; the SRAM loader is reused from
    the rtl8720 bundle (BlueJammer doesn't ship it). Every file SHA-256-pinned. CC has no
    operate/transmit control over this board — control is its self-hosted web UI.
    """

    id = "bluejammer-bw16"
    label = "BlueJammer-V2 — BW16 controller [LAB-ONLY / illegal to operate]"
    repo = "EmenstaNougat/BlueJammer-V2"
    supports_suicide = False
    image_model = IMAGE_MERGED  # nominal; the rtl8720 backend handles the real 3-file layout
    danger = "illegal-tx"

    def latest_release(self) -> Tuple[str, List[Dict]]:
        assets = [{
            "name": n,
            "url": f"{_BLUEJAMMER_REL}/{n}",
            "chip": "rtl8720",
            "label": "BlueJammer-V2 BW16 bundle [LAB-ONLY / illegal to operate]",
            "bundle": True,
            "sha256": _BLUEJAMMER_SHA256[n],
        } for n in ("km0_boot_all.bin", "km4_boot_all.bin", "km0_km4_image2.bin")]
        loader = "imgtool_flashloader_amebad.bin"
        assets.append({
            "name": loader,
            "url": f"{_RTL8720_BUNDLE_BASE}/{loader}",
            "chip": "rtl8720",
            "label": "AmebaD SRAM loader (shared with rtl8720)",
            "bundle": True,
            "sha256": _RTL8720_BUNDLE_SHA256[loader],
        })
        return (_BLUEJAMMER_TAG, assets)

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return [a for a in assets if a.get("chip") == "rtl8720"]

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# Meshtastic (meshtastic/firmware) ships separate factory and app-only update images. Only the
# merged factory image boots at zero.

_MESHTASTIC_API = "https://api.github.com/repos/meshtastic/firmware/releases/latest"

_MESHTASTIC_CHIP_MAP: Dict[str, str] = {
    "heltec-v3": "esp32s3", "heltec-v4": "esp32s3", "heltec-v2": "esp32", "heltec-wsl-v3": "esp32s3",
    "t-beam": "esp32", "t-beam-s3": "esp32s3",
    "t-deck": "esp32s3", "t-watch-s3": "esp32s3",
    "t-lora-v2": "esp32", "t-lora-v2-1-1.6": "esp32",
    "station-g1": "esp32", "station-g2": "esp32s3",
    "xiao-esp32s3": "esp32s3", "xiao-esp32c3": "esp32c3",
    "rak11200": "esp32", "nano-g1": "esp32",
    "pico-v1": "esp32s3", "picomputer-s3": "esp32s3",
    "tlora-t3s3-v1": "esp32s3",
    "wio-tracker-wm1110": "nrf52840",
    "rak4631": "nrf52840",
}


def _meshtastic_chip(board: str) -> str:
    b = board.lower()
    for key, chip in _MESHTASTIC_CHIP_MAP.items():
        if key in b:
            return chip
    if "s3" in b:
        return "esp32s3"
    if "c3" in b:
        return "esp32c3"
    if "c6" in b:
        return "esp32c6"
    if "nrf" in b or "rak" in b or "wio" in b:
        return "nrf52840"
    return "esp32"


# Each chip archive serves several boards. Extract the selected .factory.bin and reuse the
# archive for other boards. Meshtastic formats littlefs at first boot, so the separate
# filesystem and BLE OTA images are optional.
_MESHTASTIC_CHIP_ZIP = re.compile(r"^firmware-(esp32|esp32s2|esp32s3|esp32c3|esp32c6)-(.+)\.zip$")

# Supported PlatformIO environments by chip. This list covers only part of the release.
_MESHTASTIC_BOARDS: Dict[str, List[str]] = {
    "esp32s3": [
        "heltec-v3", "heltec-v4", "heltec-wireless-tracker", "heltec-wireless-tracker-v2",
        "heltec-wsl-v3", "tbeam-s3-core", "t-deck", "t-deck-pro", "t-watch-s3", "t-eth-elite",
        "seeed-xiao-s3", "station-g2", "station-g3", "tlora-t3s3-v1", "tlora-pager",
        "m5stack-cores3", "picomputer-s3", "unphone",
    ],
    "esp32": [
        "tbeam", "tlora-v2-1-1_6", "rak11200", "station-g1", "nano-g1",
        "m5stack-coreink",
    ],
    "esp32c3": ["heltec-hru-3601", "heltec-ht62-esp32c3-sx1262"],
    # The Heltec Mesh Node T114 uses an nRF52840. Its UF2 image belongs to the Nordic bundle and
    # won't appear in an ESP32-C6 archive.
    "esp32c6": ["m5stack-unitc6l", "tlora-c6"],
    "esp32s2": [],
}


class MeshtasticProfile(FirmwareProfile):
    id = "meshtastic"
    label = "Meshtastic (meshtastic)"
    repo = "meshtastic/firmware"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_MESHTASTIC_API)
        chip_zip: Dict[str, Tuple[str, str]] = {}  # chip -> (url, version token)
        for a in raw:
            m = _MESHTASTIC_CHIP_ZIP.match(a.get("name", ""))
            if m:
                chip_zip[m.group(1)] = (a.get("browser_download_url"), m.group(2))
        assets: List[Dict] = []
        for chip, (url, ver) in chip_zip.items():
            for board in _MESHTASTIC_BOARDS.get(chip, []):
                assets.append({
                    "name": f"meshtastic-{board}-{ver}",
                    "url": url,
                    "chip": chip,
                    "label": f"Meshtastic {board}",
                    "offset": "0x0",
                    "merged": True,
                    "zip_name": f"firmware-{chip}-{ver}.zip",   # shared chip-zip cache filename
                    "zip_member": f"firmware-{board}-{ver}.factory.bin",  # MERGED factory image (0x0); the app-only .bin would brick at 0x0
                })
        return tag, assets

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return [a for a in assets if a.get("chip") == chip]

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        for a in cands:
            if "heltec-v3" in a["name"]:
                return a
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# colonelpanichacks/flock-you releases usually contain app-only images. These need a separate
# boot chain. Only a merged factory image belongs at zero.

_FLOCKYOU_API = "https://api.github.com/repos/colonelpanichacks/flock-you/releases/latest"


class FlockYouProfile(FirmwareProfile):
    id = "flock-you"
    label = "Flock-You (colonelpanichacks)"
    repo = "colonelpanichacks/flock-you"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        try:
            tag, raw = _github_latest(_FLOCKYOU_API)
        except Exception:
            return ("source-only", [])
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            chip = "esp32s3" if "s3" in name.lower() else "esp32"
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"Flock-You {name.replace('.bin', '')}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# colonelpanichacks/oui-spy-unified-blue targets the LILYGO T-Display S3 and XIAO ESP32-S3.

_OUISPY_API = "https://api.github.com/repos/colonelpanichacks/oui-spy-unified-blue/releases/latest"


class OuiSpyProfile(FirmwareProfile):
    id = "oui-spy"
    label = "OUI-Spy Unified Blue (colonelpanichacks)"
    repo = "colonelpanichacks/oui-spy-unified-blue"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        try:
            tag, raw = _github_latest(_OUISPY_API)
        except Exception:
            return ("source-only", [])
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            chip = "esp32s3"
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"OUI-Spy {name.replace('.bin', '')}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# colonelpanichacks/Sky-Spy supports ESP32-S3 and XIAO C5 for drone Remote ID.

_SKYSPY_API = "https://api.github.com/repos/colonelpanichacks/Sky-Spy/releases/latest"


class SkySpyProfile(FirmwareProfile):
    id = "sky-spy"
    label = "Sky-Spy Drone RemoteID (colonelpanichacks)"
    repo = "colonelpanichacks/Sky-Spy"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        try:
            tag, raw = _github_latest(_SKYSPY_API)
        except Exception:
            return ("source-only", [])
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            low = name.lower()
            chip = "esp32s3" if "s3" in low else ("esp32c5" if "c5" in low else "esp32")
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"Sky-Spy {name.replace('.bin', '')}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# ESP32-AirTag-Scanner by MatthewKuKanich.

_AIRTAG_API = "https://api.github.com/repos/MatthewKuKanich/ESP32-AirTag-Scanner/releases/latest"


class AirTagScannerProfile(FirmwareProfile):
    id = "airtag-scanner"
    label = "ESP32 AirTag Scanner (MatthewKuKanich)"
    repo = "MatthewKuKanich/ESP32-AirTag-Scanner"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        try:
            tag, raw = _github_latest(_AIRTAG_API)
        except Exception:
            return ("source-only", [])
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            chip = "esp32s3" if "s3" in name.lower() else "esp32"
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"AirTag Scanner {name.replace('.bin', '')}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# Chasing Your Tail NG by ArgeliusLabs (Chasing-Your-Tail-NG).

_CYTNG_API = "https://api.github.com/repos/ArgeliusLabs/Chasing-Your-Tail-NG/releases/latest"


class CytNgProfile(FirmwareProfile):
    id = "cyt-ng"
    label = "Chasing Your Tail NG (ArgeliusLabs)"
    repo = "ArgeliusLabs/Chasing-Your-Tail-NG"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        try:
            tag, raw = _github_latest(_CYTNG_API)
        except Exception:
            return ("source-only", [])
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not name.endswith(".bin"):
                continue
            chip = "esp32"
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"CYT-NG {name.replace('.bin', '')}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# Next-Flip/Momentum-Firmware publishes Flipper Zero updates as .tgz bundles for qFlipper.

_MOMENTUM_API = "https://api.github.com/repos/Next-Flip/Momentum-Firmware/releases/latest"


def _qflipper_install(app_path: str, on_line: Line, mark: WriteMark) -> int:
    """Write the firmware.dfu *app_path* to a Flipper with qFlipper-cli, for Momentum,
    Unleashed and generic profiles (``qflipper_tool.write_firmware``). The GUI lacks
    ``--install`` and would open without flashing.

    Nothing in the app calls this; the engine writes a Flipper itself. A caller does three
    things first, in this order. It prepares: qFlipper-cli on this computer and the firmware
    taken out of its package (``qflipper_tool.extract_firmware_dfu``) and found not empty. It
    holds the Flipper (``qflipper_tool.the_flipper``) for as long as the write runs. Then it
    marks the write, last, and hands *mark* here. A package that is not taken out is refused,
    and qFlipper-cli is looked for here and never fetched.
    """
    from . import qflipper_tool

    def runner(command: Command, heard: Line) -> StreamResult:
        return _run_stream(command, heard, result=True)

    return qflipper_tool.write_firmware(qflipper_tool.find_qflipper().cli or "", app_path,
                                        on_line, mark, runner=runner)


class MomentumProfile(FirmwareProfile):
    id = "momentum"
    label = "Flipper Momentum (Next-Flip)"
    repo = "Next-Flip/Momentum-Firmware"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_MOMENTUM_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            # Only the .tgz is a qFlipper web update. The ZIP mirrors, SDK and scripts are
            # unsuitable.
            if not (name.endswith(".tgz") or name.endswith(".tar.gz")):
                continue
            if "scripts" in name or "sdk" in name:
                continue
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": "flipper",
                "label": f"Momentum {name}",
                "offset": "0x0",
                "merged": True,
                "flash_method": "qflipper",
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return list(assets)

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def flash_assets(self, port: str, chip: str, app_path: str, on_line: Line,
                     mode: str = "app", baud: int = 921600,
                     support: Optional[Dict[str, str]] = None,
                     app_offset: Optional[str] = None,
                     flash_freq: Optional[str] = None,
                     extra_args: Optional[List[str]] = None, *,
                     mark: WriteMark) -> int:
        # extra_args are esptool-only; the qFlipper CLI installs the DFU and ignores them.
        # app_path is a firmware.dfu already taken out of its package (_qflipper_install).
        return _qflipper_install(app_path, on_line, mark)


# DarkFlippers/unleashed-firmware uses the same qFlipper update format.

_UNLEASHED_API = "https://api.github.com/repos/DarkFlippers/unleashed-firmware/releases/latest"


class UnleashedProfile(FirmwareProfile):
    id = "unleashed"
    label = "Flipper Unleashed (DarkFlippers)"
    repo = "DarkFlippers/unleashed-firmware"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_UNLEASHED_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            # Exclude the SDK, ZIP mirror and scripts so the default is an installable update.
            if not (name.endswith(".tgz") or name.endswith(".tar.gz")):
                continue
            if "scripts" in name or "sdk" in name:
                continue
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": "flipper",
                "label": f"Unleashed {name}",
                "offset": "0x0",
                "merged": True,
                "flash_method": "qflipper",
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        return assets[0] if assets else None

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        return list(assets)

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def flash_assets(self, port: str, chip: str, app_path: str, on_line: Line,
                     mode: str = "app", baud: int = 921600,
                     support: Optional[Dict[str, str]] = None,
                     app_offset: Optional[str] = None,
                     flash_freq: Optional[str] = None,
                     extra_args: Optional[List[str]] = None, *,
                     mark: WriteMark) -> int:
        momentum = MomentumProfile()
        return momentum.flash_assets(port, chip, app_path, on_line, mode, baud, support,
                                     app_offset, flash_freq, extra_args, mark=mark)


# dj1ch/minigotchi-V3 ships merged images per board for classic ESP32 and ESP32-S3.

_MINIGOTCHI_API = "https://api.github.com/repos/dj1ch/minigotchi-V3/releases/latest"
_MINIGOTCHI_RE = re.compile(r"\.bin$", re.IGNORECASE)

_MINIGOTCHI_CHIP_MAP = {
    "cardputer": "esp32s3", "m5cardputer": "esp32s3", "s3": "esp32s3",
    "cyd": "esp32", "esp32": "esp32", "wroom": "esp32",
}


class MinigotchiV3Profile(FirmwareProfile):
    id = "minigotchi-v3"
    label = "MinigotchiV3 (dj1ch)"
    repo = "dj1ch/minigotchi-V3"
    supports_suicide = False
    image_model = IMAGE_MERGED

    def latest_release(self) -> Tuple[str, List[Dict]]:
        tag, raw = _github_latest(_MINIGOTCHI_API)
        assets = []
        for a in raw:
            name = a.get("name", "")
            if not _MINIGOTCHI_RE.search(name):
                continue
            chip = "esp32"
            n = name.lower()
            for frag, c in _MINIGOTCHI_CHIP_MAP.items():
                if frag in n:
                    chip = c
                    break
            assets.append({
                "name": name,
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": f"MinigotchiV3 {name}",
                "offset": "0x0",
                "merged": True,
            })
        return tag, assets

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else (assets[0] if assets else None)

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        same = [a for a in assets if a.get("chip") == chip]
        return same if same else list(assets)

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        return None

    def app_offset(self, chip: str) -> str:
        return "0x0"


# tests/test_generic_equiv.py checks the JSON resolvers against the built-in profiles.

def _regex_flags(names: Optional[List[str]]) -> int:
    flags = 0
    for n in (names or []):
        flags |= int(getattr(re, n, 0))
    return flags


def _chip_from_spec(spec: Dict, name: str, match: Optional["re.Match"]) -> str:
    """Map an asset to a chip family from a chip_map spec (fixed | ordered fragments)."""
    if spec.get("strategy", "fixed") == "fixed":
        return spec["chip"]
    source = spec.get("source", "name")
    if source.startswith("regex_group:") and match is not None:
        hay = match.group(int(source.split(":", 1)[1])) or ""
    else:
        hay = name
    low = hay.lower()
    for frag, fam in spec.get("rules", []):
        if frag in low:
            return fam
    return spec.get("default", "esp32")


def _emit_label(emit: Dict, name: str, match: Optional["re.Match"]) -> str:
    # Prefer the longest matching label_map key. Unmatched assets keep their names.
    if emit.get("label_strategy") == "longest_substring":
        best_frag = None
        best_label = name
        for frag, lbl in (emit.get("label_map") or {}).items():
            if frag in name and (best_frag is None or len(frag) > len(best_frag)):
                best_frag, best_label = frag, lbl
        return best_label
    tmpl = emit.get("label_template")
    if not tmpl:
        return name
    env = ""
    grp = emit.get("label_group")
    if grp is not None and match is not None:
        env = match.group(grp) or ""
    label = tmpl.format(name=name, env=env)
    for frag, suffix in emit.get("label_suffix_rules", []):
        if frag.upper() in name.upper():
            label += suffix
            break
    lg = emit.get("launcher_from_group")
    if lg is not None and match is not None and match.group(lg):
        label += emit.get("launcher_label_suffix", "")
    return label


_DATED_BUILD = re.compile(r"esp32_marauder_v[0-9]+_[0-9]+_[0-9]+_([0-9]{8})_(.+)\.bin")


def _dated_board_builds(boards: List[Dict], assets: List[Dict],
                        by_board: Optional[Dict] = None) -> List[Dict]:
    """Match the complete board suffix. A new Mini variant cannot inherit Mini's chip. A board
    whose boot files the profile pins (``support_files.by_board``) has them on its build."""
    chips = {board["asset"]: board["chip"] for board in boards if "asset" in board}
    newest = {}
    undated = []
    for asset in assets:
        match = _DATED_BUILD.fullmatch(asset["name"])
        if not match:
            undated.append(asset)
            continue
        date, board = match.groups()
        if board not in chips:
            continue
        asset["chip"] = chips[board]
        boot_files = _pinned_boot_files_of(by_board, board, chips[board])
        if boot_files:
            asset["boot_files"] = boot_files
        rank = date, asset.get("updated_at", "")
        if board in newest:
            best, winner = newest[board]
            count = winner.get("older_builds", 0) + 1
            if best >= rank:
                rank, asset = best, winner
            asset["older_builds"] = count
        newest[board] = rank, asset
    return undated + [asset for _, asset in newest.values()]


def _boot_set_of(by_board: Optional[Dict], board: str, chip: str) -> Optional[Dict]:
    """The set of pinned boot files *by_board* holds for *board* with *chip*, or None."""
    for boot_set in (by_board or {}).get("sets", []):
        if board in boot_set["boards"] and boot_set["chip"] == chip:
            return boot_set
    return None


def _pinned_boot_files_of(by_board: Optional[Dict], board: str, chip: str) -> Optional[Dict]:
    """What a build for *board* carries of its pinned boot files: the archive they are taken out
    of, each file's member name, place and SHA-256, and the flash mode, frequency and size the
    bootloader's header was made with. None for a board with no set."""
    boot_set = _boot_set_of(by_board, board, chip)
    if boot_set is None:
        return None
    return {
        "board": board,
        "release": by_board["release"],
        "archive": dict(by_board["archive"]),
        "flash_mode": boot_set["flash_mode"],
        "flash_freq": boot_set["flash_freq"],
        "flash_size": boot_set["flash_size"],
        "files": [{"part": f["part"], "offset": f["offset"], "size": f["size"],
                   "sha256": f["sha256"].lower(),
                   "member": by_board["member"].format(board=board, part=f["part"])}
                  for f in boot_set["files"]],
    }


def _megabytes(size: str) -> int:
    """The whole megabytes of a flash size written as ``8MB``."""
    return int(size.upper().removesuffix("MB"))


def pinned_boot_files(build: Dict, cache: str, on_line: Line,
                      flash_mb: Optional[int] = None) -> Dict[str, str]:
    """Place to path of the boot files *build* carries (``boot_files``), each taken out of the
    archive they are pinned to and held against its SHA-256 before it is handed back.

    The files are pinned for one release, and a build is written with them only when it is of
    that release (its ``release``): a later release can move or resize a partition, and its app
    is not written over the layout of an earlier one.

    Raises ``downloads.Refused`` before anything is fetched for a build of another release, or
    one whose release is not known, when the board's flash is smaller than the flash the files
    were made for, and for a file that is not the one pinned."""
    boot = build["boot_files"]
    release = build.get("release") or ""
    if release != boot["release"]:
        of = f"is of {release}" if release else "is of a release the app does not know"
        raise downloads.Refused(
            f"Nothing was written. The boot files the app pins for {boot['board']} are those of "
            f"{boot['release']}, and this build {of}. A partition layout of one release is not "
            f"written with the app of another. Flash the app alone to a board already running "
            f"this firmware.")
    needs_mb = _megabytes(boot["flash_size"])
    if flash_mb and flash_mb < needs_mb:
        raise downloads.Refused(
            f"Nothing was written. The boot files of {boot['board']} are made for {needs_mb}MB "
            f"of flash, and this board has {flash_mb}MB, so it would not start. Choose the build "
            "for this board, or flash the app alone to a board already running this firmware.")
    archive = boot["archive"]
    address = downloads.Address(_require_allowed_url(archive["url"]))
    address.said = downloads.Said(size=archive.get("size"), digest=archive.get("digest", ""))
    on_line(f"[boot] {boot['board']}: {boot['flash_mode']}, {boot['flash_freq']}, "
            f"{boot['flash_size']}, from {archive['name']} of {boot['release']}")
    support: Dict[str, str] = {}
    for f in boot["files"]:
        path = download_and_extract(address, cache, archive["name"], f["member"], on_line)
        try:
            verify_sha256(path, f["sha256"], on_line)
        except ValueError:
            raise downloads.Refused(
                f"Nothing was written. {f['member']} does not match the SHA-256 this firmware "
                "pins, so it is not the file that was meant.") from None
        on_line(f"[boot] {f['part']} at {f['offset']}")
        support[f["offset"]] = path
    return support


def _resolve_github(cfg: Dict) -> Tuple[str, List[Dict]]:
    """Fetch the latest GitHub release as per-chip assets."""
    p = cfg["resolver_params"]
    am = p.get("asset_match", {})
    if not isinstance(am, dict):
        # Reject malformed asset_match values before treating them as mappings.
        raise ValueError(
            f"resolver_params.asset_match must be an object "
            f"(include_regex/include_suffixes), got {type(am).__name__}: {am!r}"
        )
    # source_only_empty applies only after a successful lookup. An API or network error says
    # nothing about published binaries and may still allow a cached download.
    tag, raw = _github_latest(p["api_url"])
    if am.get("expand") == "chip_zip_boards":
        assets = _expand_chip_zip_boards(p, raw)
        # Meshtastic also ships UF2 builds for Nordic and RP boards. These variants need their
        # own backend even when the profile defaults to esptool.
        if p.get("chip_uf2_boards"):
            assets = assets + _expand_chip_uf2_boards(p, raw)
        return tag, assets
    if am.get("expand") == "per_board_zip":
        return tag, _expand_per_board_zip(p, raw)
    inc_re = re.compile(am["include_regex"], _regex_flags(am.get("regex_flags"))) if am.get("include_regex") else None
    suffixes = am.get("include_suffixes", [".bin"])
    excludes = am.get("exclude_substrings", [])
    chip_map = p.get("chip_map", {"strategy": "fixed", "chip": "esp32"})
    emit = p.get("emit", {})
    assets: List[Dict] = []
    for a in raw:
        name = a.get("name", "")
        match = None
        if inc_re is not None:
            match = inc_re.match(name)
            if not match:
                continue
        elif not any(name.endswith(s) for s in suffixes):
            continue
        if any(x in name for x in excludes):
            continue
        asset: Dict = {
            "name": name,
            "url": a.get("browser_download_url"),
            "chip": _chip_from_spec(chip_map, name, match),
            "label": _emit_label(emit, name, match),
        }
        if emit.get("offset") is not None:
            asset["offset"] = emit["offset"]
        if "merged" in emit:   # only emit the key when the profile sets it (marauder omits it)
            asset["merged"] = bool(emit["merged"])
        if name.endswith(".zip"):
            # A member named whole, or by its ending where each archive names its own.
            for key in ("zip_member", "zip_member_ending"):
                if emit.get(key):
                    asset[key] = emit[key]
        if emit.get("launcher_from_group") is not None:
            asset["launcher"] = bool(match.group(emit["launcher_from_group"])) if match else False
        if emit.get("flash_method"):
            asset["flash_method"] = emit["flash_method"]
        asset.update(downloads.what_a_release_lists(a))
        members = emit.get("zip_member_map") if name.endswith(".zip") else None
        if not members:
            assets.append(asset)
            continue
        # One archive with a build of each board in it: a build for each, by the board's word.
        stem = os.path.splitext(name)[0]
        for word, member in members.items():
            build = f"{stem}-{word}"
            assets.append({**asset, "name": build, "label": _emit_label(emit, build, match),
                           "zip_name": name, "zip_member": member})
    if am.get("expand") == "dated_boards":
        assets = _dated_board_builds(cfg["boards"], assets,
                                     (cfg.get("support_files") or {}).get("by_board"))
    return tag, assets


def _expand_chip_zip_boards(p: Dict, raw: List[Dict]) -> List[Dict]:
    """Meshtastic-style: match chip-zip assets, cross-join with a curated board list."""
    czb = p["chip_zip_boards"]
    zip_re = re.compile(czb["zip_regex"])
    boards_by_chip = czb["boards_by_chip"]
    out: List[Dict] = []
    for a in raw:
        name = a.get("name", "")
        m = zip_re.match(name)
        if not m:
            continue
        chip = m.group(czb["chip_group"])
        version = m.group(czb["version_group"])
        for board in boards_by_chip.get(chip, []):
            out.append({
                "name": czb["asset_name_template"].format(board=board, chip=chip, version=version),
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": czb.get("label_template", "{board}").format(board=board, chip=chip, version=version),
                "offset": "0x0",
                "merged": True,
                "zip_name": czb["zip_name_template"].format(chip=chip, version=version),
                "zip_member": czb["member_template"].format(board=board, chip=chip, version=version),
                **downloads.what_a_release_lists(a),
            })
    return out


def _expand_chip_uf2_boards(p: Dict, raw: List[Dict]) -> List[Dict]:
    """For Meshtastic nRF52840, RP2040 and RP2350 boards, pair each board list with its
    ``firmware-{chip}-{ver}.zip``. Select the self-addressing .uf2 member for the BOOT
    volume and ignore .hex and -ota.zip DFU packages. Set ``flash_method="uf2"`` to
    override esptool. No offset is needed.
    """
    cub = p["chip_uf2_boards"]
    zip_re = re.compile(cub["zip_regex"])
    boards_by_chip = cub["boards_by_chip"]
    member_tmpl = cub.get("member_template", "firmware-{board}-{version}.uf2")
    name_tmpl = cub.get("asset_name_template", "meshtastic-{board}-{version}")
    label_tmpl = cub.get("label_template", "{board}")
    zipname_tmpl = cub.get("zip_name_template", "firmware-{chip}-{version}.zip")
    out: List[Dict] = []
    for a in raw:
        name = a.get("name", "")
        m = zip_re.match(name)
        if not m:
            continue
        chip = m.group(cub.get("chip_group", 1))
        version = m.group(cub.get("version_group", 2))
        for board in boards_by_chip.get(chip, []):
            out.append({
                "name": name_tmpl.format(board=board, chip=chip, version=version),
                "url": a.get("browser_download_url"),
                "chip": chip,
                "label": label_tmpl.format(board=board, chip=chip, version=version),
                "zip_name": zipname_tmpl.format(chip=chip, version=version),
                "zip_member": member_tmpl.format(board=board, chip=chip, version=version),
                "flash_method": "uf2",
                **downloads.what_a_release_lists(a),
            })
    return out


def _expand_per_board_zip(p: Dict, raw: List[Dict]) -> List[Dict]:
    """Emit one variant per configured RNode board present in the release. Each board's
    cached zip contains the app (``zip_member`` and ``offset``) and ``support_members``
    with member, offset and optional flag. The bootloader, partitions, boot_app0 and
    optional SPIFFS console image each have their own offset. ``_bootloader_offset``
    depends on the chip (0x0 for S3, 0x1000 for classic ESP32, 0x2000 for C5).
    """
    pbz = p["per_board_zip"]
    by_name = {a.get("name", ""): a for a in raw}
    offs = pbz.get("offsets", {})
    part_off = offs.get("partitions", "0x8000")
    boot_app0_off = offs.get("boot_app0", "0xe000")
    app_off = offs.get("app", "0x10000")
    sm_tmpl = pbz["support_member_templates"]
    console = pbz.get("console_image")
    out: List[Dict] = []
    for b in pbz["boards"]:
        board, chip = b["board"], b["chip"]
        zip_name = pbz["zip_template"].format(board=board)
        asset = by_name.get(zip_name)
        if asset is None:
            continue
        support_members = [
            {"member": sm_tmpl["bootloader"].format(board=board), "offset": _bootloader_offset(chip)},
            {"member": sm_tmpl["partitions"].format(board=board), "offset": part_off},
            {"member": sm_tmpl["boot_app0"].format(board=board), "offset": boot_app0_off},
        ]
        if console:
            support_members.append(
                {"member": console["member"], "offset": console["offset"], "optional": True})
        out.append({
            "name": zip_name,
            "url": asset.get("browser_download_url"),
            "chip": chip,
            "label": b.get("name", board),
            "zip_member": pbz["app_member_template"].format(board=board),
            "offset": app_off,
            "support_members": support_members,
            **downloads.what_a_release_lists(asset),
        })
    return out


def _pinned_url(cfg: Dict, source: str, name: str) -> str:
    base = cfg["resolver_params"]["url_sources"][source]
    url = f"{base.rstrip('/')}/{name}"
    # A placeholder in a pinned ref can lead to an invalid URL or flash offset. Reject
    # unfinished pins before downloading anything.
    if profile_loader.not_fixed(url):
        raise ValueError(
            f"firmware profile {cfg.get('id', '?')!r} is STAGED — its pinned reference is not "
            f"finalized (unresolved placeholder in {url!r}); it is not flashable yet. The pinned "
            "commit/SHA are pending finalization.")
    return url


def _resolve_pinned(cfg: Dict) -> Tuple[str, List[Dict]]:
    """Read pinned assets from config without network discovery."""
    p = cfg["resolver_params"]
    tag = p.get("tag", "pinned")
    assets: List[Dict] = []
    for a in p.get("assets", []):
        asset: Dict = {
            "name": a["name"],
            "url": _pinned_url(cfg, a["source"], a["name"]),
            "chip": a["chip"],
            "label": a.get("label", a["name"]),
        }
        if a.get("offset") is not None:
            asset["offset"] = a["offset"]
        if "merged" in a:   # bundle assets (rtl8720 / bluejammer-bw16) omit the merged key
            asset["merged"] = bool(a["merged"])
        if a.get("bundle"):
            asset["bundle"] = True
        if a.get("sha256"):
            asset["sha256"] = a["sha256"]
        assets.append(asset)
    return tag, assets


def _resolve_local(cfg: Dict) -> Tuple[str, List[Dict]]:
    """Local files come from flash_local."""
    return ("local", [])


def _tree_url(sf: Dict, branch: str, rel_path: str) -> str:
    """Share the raw branch URL between ``_fetch_tree`` and the web manifest so browser
    and desktop fetch the same support file.
    """
    return sf["raw_base"].format(branch=branch).rstrip("/") + "/" + rel_path.lstrip("/")


def _fetch_tree(sf: Dict, rel_path: str, cache: str, dest_name: str, on_line: Line) -> str:
    """Fetch a support file from a repo raw tree, trying configured branches in order. Only a
    branch that does not have the file (404) is passed over: the next one can hold another
    file of the same name. What else a branch meets, a refused download too, is raised. Where
    nothing is fetched (``only_what_is_kept``), a branch the kept file did not come from is
    passed over too, and one whose kept file has changed is raised."""
    absent: Optional[Exception] = None
    for branch in sf.get("branches", ["main", "master"]):
        try:
            return download_to(_tree_url(sf, branch, rel_path), cache, dest_name, on_line)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            absent = exc
        except downloads.NotKept as exc:
            if exc.changed:
                raise
            absent = exc
    raise absent if absent else RuntimeError("no branches configured for support files")


_RESOLVERS = {
    "github_release": _resolve_github,
    "pinned_release": _resolve_pinned,
    "local": _resolve_local,
}


class GenericProfile(FirmwareProfile):
    """Resolve releases, chip variants, defaults, support files and app offsets from
    JSON and a named resolver. Use FirmwareProfile.flash_assets for writes.
    """

    def __init__(self, cfg: Dict) -> None:
        self.cfg = cfg
        # canonical flash-core id (e.g. esp32_div -> esp32-div); falls back to the JSON id.
        self.id = cfg.get("core_id") or cfg["id"]
        self.label = cfg.get("label") or cfg.get("name") or cfg["id"]
        self.repo = cfg.get("repo")
        self.supports_suicide = bool(cfg.get("supports_suicide"))
        self.image_model = cfg.get("image_model", IMAGE_MULTI)
        self.danger = cfg.get("danger", "")
        self.backend = cfg.get("backend", "esptool")

    def latest_release(self) -> Tuple[str, List[Dict]]:
        return _RESOLVERS[self.cfg["resolver"]](self.cfg)

    def variants_for_chip(self, assets: List[Dict], chip: str) -> List[Dict]:
        mode = self.cfg.get("variants_for_chip", "by_chip")
        if mode == "all":
            return list(assets)
        same = [a for a in assets if a.get("chip") == chip]
        if same or mode == "by_chip":
            return same
        return list(assets)  # by_chip_else_all

    def default_variant(self, assets: List[Dict], chip: str) -> Optional[Dict]:
        cands = self.variants_for_chip(assets, chip)
        dv = self.cfg.get("default_variant", {"strategy": "first"})
        strat = dv.get("strategy", "first")
        if strat == "prefer_non_launcher":
            for a in cands:
                if not a.get("launcher"):
                    return a
        elif strat == "prefer_fragment":
            toks: List[str] = []
            by_chip = dv.get("by_chip", {})
            if by_chip.get(chip):
                toks.append(by_chip[chip])
            toks += dv.get("prefer", [])
            for t in toks:
                for a in cands:
                    if t.lower() in a.get("name", "").lower():
                        return a
        return cands[0] if cands else None

    def app_offset(self, chip: str) -> str:
        by_chip = self.cfg.get("app_offset_by_chip") or {}
        if by_chip.get(chip):
            return by_chip[chip]
        return self.cfg.get("app_offset") or ("0x0" if self.image_model == IMAGE_MERGED else "0x10000")

    def support_files(self, chip: str, cache: str, on_line: Line) -> Optional[Dict[str, str]]:
        sf = self.cfg.get("support_files")
        if not sf:
            return None
        if sf["source"] == "repo_tree":
            dirmap = sf.get("support_dir_by_chip")
            if dirmap is not None:
                d = dirmap.get(chip)
                if not d and self._every_board_pins_its_boot_files(chip):
                    # Each build of such a board carries its own (``pinned_boot_files``).
                    raise downloads.Refused(
                        f"Nothing was written. The boot files for {chip_label(chip)} are pinned "
                        "for each board, and this build names none of the boards. Choose the "
                        "build for this board, or flash the app alone to a board already running "
                        "this firmware.")
                if not d:
                    raise RuntimeError(
                        f"No auto support-file mapping for {chip}; use local files for a full flash.")
            else:
                d = ""
            out: Dict[str, str] = {}
            out[_bootloader_offset(chip)] = _fetch_tree(
                sf, sf["bootloader_path"].format(dir=d), cache, f"{self.id}_{chip}_bootloader.bin", on_line)
            out[sf["partitions_offset"]] = _fetch_tree(
                sf, sf["partitions_path"].format(dir=d), cache, f"{self.id}_{chip}_partitions.bin", on_line)
            if sf.get("include_boot_app0") and sf.get("boot_app0_path"):
                out[sf["boot_app0_offset"]] = _fetch_tree(
                    sf, sf["boot_app0_path"].format(dir=d), cache, f"{self.id}_boot_app0.bin", on_line)
            return out
        if sf["source"] == "pinned":
            out = {}
            for nm, meta in sf["pinned_files"].items():
                # Different profiles may both ship bootloader.bin. Include the profile ID in the
                # cache name so one build can't reuse another's bytes and fail its digest check.
                path = download_to(_pinned_url(self.cfg, meta["source"], nm), cache, f"{self.id}_{nm}", on_line)
                if sf.get("verify_sha256"):
                    verify_sha256(path, meta["sha256"], on_line)
                out[meta["offset"]] = path
            return out
        return None

    def has_boot_chain(self, chip: str) -> bool:
        """Whether a full flash of this firmware has what a board with *chip* starts from, its
        bootloader and its partition table, known without fetching anything. A whole image
        carries them, and so does a build that brings its own. Files from the firmware's tree
        go by the chip, and pinned files are the firmware's own."""
        if self.image_model == IMAGE_MERGED:
            return True
        match = (self.cfg.get("resolver_params") or {}).get("asset_match")
        if isinstance(match, dict) and match.get("expand") == "per_board_zip":
            return True
        sf = self.cfg.get("support_files")
        if not sf:
            return False
        if sf["source"] == "repo_tree":
            by_chip = sf.get("support_dir_by_chip")
            return (by_chip is None or bool(by_chip.get(chip))
                    or self._every_board_pins_its_boot_files(chip))
        return sf["source"] == "pinned"

    def _every_board_pins_its_boot_files(self, chip: str) -> bool:
        """Whether the profile lists boards with *chip* and pins boot files for each of them
        (``support_files.by_board``)."""
        by_board = (self.cfg.get("support_files") or {}).get("by_board")
        boards = [b["asset"] for b in self.cfg.get("boards") or []
                  if isinstance(b, dict) and b.get("chip") == chip and b.get("asset")]
        return bool(by_board and boards) and all(
            _boot_set_of(by_board, board, chip) for board in boards)

    def flash_assets(self, port: str, chip: str, app_path: str, on_line: Line,
                     mode: str = "app", baud: int = 921600,
                     support: Optional[Dict[str, str]] = None,
                     app_offset: Optional[str] = None,
                     flash_freq: Optional[str] = None,
                     extra_args: Optional[List[str]] = None, *,
                     mark: WriteMark) -> int:
        # qFlipper-backed firmwares (momentum/unleashed) never use esptool.
        if self.backend == "qflipper":
            return self._flash_qflipper(app_path, on_line, mark)
        # ESP32-DIV uses 80m on S3 and 40m on classic ESP32.
        freq = flash_freq
        if freq is None:
            freq = (self.cfg.get("flash_freq_by_chip") or {}).get(chip)
        return super().flash_assets(port, chip, app_path, on_line, mode=mode, baud=baud,
                                    support=support, app_offset=app_offset, flash_freq=freq,
                                    extra_args=extra_args, mark=mark)

    def _flash_qflipper(self, app_path: str, on_line: Line, mark: WriteMark) -> int:
        """Use the same qFlipper-cli installer as Momentum and Unleashed, on a firmware.dfu
        already taken out of its package (``_qflipper_install``)."""
        return _qflipper_install(app_path, on_line, mark)

    def flash_local(self, *args, **kwargs):
        """Delegate custom files to CustomLocalProfile."""
        return CustomLocalProfile().flash_local(*args, **kwargs)


def _validate_profile_urls(cfg: Dict) -> None:
    """Check resolver api_url and pinned url_sources for allowlisted HTTPS hosts at load
    time to reject malicious profiles early. ``_require_allowed_url`` enforces the rule
    again at fetch time.
    """
    rp = cfg.get("resolver_params") or {}
    urls: List[str] = []
    if isinstance(rp.get("api_url"), str):
        urls.append(rp["api_url"])
    src = rp.get("url_sources")
    if isinstance(src, dict):
        urls.extend(v for v in src.values() if isinstance(v, str))
    by_board = (cfg.get("support_files") or {}).get("by_board")
    if isinstance(by_board, dict):
        urls.append((by_board.get("archive") or {}).get("url"))
    for u in urls:
        _require_allowed_url(u)


def build_generic_profile(cfg: Dict) -> "GenericProfile":
    """Construct a GenericProfile from a parsed profile JSON dict (validates its declared URLs)."""
    _validate_profile_urls(cfg)
    return GenericProfile(cfg)


# The module-level API and preconfigured bundles still use the Marauder instance.
_MARAUDER = MarauderProfile()

# Only profiles with an engine block belong here. SD and ADB profiles use their own backends.
_PROFILE_FILES = (
    "marauder.json", "esp32_div.json", "bruce.json", "m5launcher.json", "poseidon.json", "ghost_esp.json", "halehound.json",
    "rtl8720.json", "bluejammer_esp32.json", "bluejammer_bw16.json", "meshtastic.json",
    # nRF BlueNullifier 2 (wirebits, GPL-3.0) is a 2.4 GHz jammer. Lab study only. Operation is
    # illegal. No serial controls. Upstream stores binaries in the repository, so the profile
    # pins the commit and hashes. Hardware validation is pending.
    "nrf_bluenullifier2.json",
    "flock_you.json", "oui_spy.json", "sky_spy.json", "airtag_scanner.json", "cyt_ng.json",
    "minigotchi.json", "flipper_momentum.json", "flipper_unleashed.json", "custom.json",
    # RogueMaster/flipperzero-firmware-wPlugins uses qFlipper like Momentum and Unleashed.
    "flipper_roguemaster.json",
    # n0xa/m5stick-nemo targets both ESP32 and ESP32-S3. The StickCPlus2 and StickS3 need
    # different chip mappings.
    "m5stick_nemo.json",
    # These three merged images still need their offset verified on hardware.
    "trex.json", "mclite.json", "bit_pirate.json",
    # meshcore-dev/MeshCore (MIT) is separate from the laserir/MCLite fork. This LoRa profile
    # selects only the companion release. Its offset still needs hardware verification.
    "meshcore.json",
    # The passive Remote ID receiver (colonelpanichacks/drone-mesh-mapper, MIT per README) ships
    # merged binaries in the repository. Exclude the Apple Find My variant until confirmed
    # receive-only. Hardware verification of the hashes is pending.
    "drone_mesh_mapper.json",
    # n0xa/Nautilus-Firmware (GPL-3.0) supports sub-GHz RX and TX on the LilyGo T-Embed CC1101.
    # The app exposes no operating controls. Select the merged nautilus.bin. Its offset awaits
    # hardware verification.
    "nautilus.json",
    # markqvist/RNode_Firmware (GPL-3.0) ships one archive per board. The boot chain and
    # optional console image share the app's archive but have separate offsets. This profile
    # excludes nRF boards. Hardware verification of the offsets is pending.
    "rnode.json",
    # justcallmekoko/ESP32DualBandWardriver (MIT) is a passive dual-band WiGLE logger. The C5
    # build omits boot_app0. Hashes come from v2.3.0 assets. Offsets await hardware
    # verification.
    "esp32_wardriver.json",
    # tobozo/ESP32-BLECollector (MIT) passively logs BLE adverts to SD. Upstream ships app
    # images only. They require the factory bootloader and a large app partition. No full flash
    # is available.
    "ble_collector.json",
    # Hydra32 / ESP32-Deauther uses pinned hashes and offsets from partitions.csv. Authorized
    # testing only. Deauthentication requires the safety gate.
    "hydra32.json",
    # SpacehuhnTech/esp8266_deauther v2.6.1 ships board-specific images. Hardware validation is
    # pending.
    "esp8266_deauther.json",
    # Devsur11/M5Gotchi and 0ct0sec/M5PORKCHOP use merged ESP32-S3 images. Offsets await
    # hardware verification.
    "m5gotchi.json", "porkchop.json",
    # ESP32 WiFi Penetration Tool (risinek) uses offsets from the v1.0 README and pinned asset
    # hashes. Deauthentication is labelled and gated. Operation hasn't been tested.
    "esp32_wifi_pentest.json",
    # SpacehuhnTech/WiFiDuck covers only the Wi-Fi half here. Exclude the HID companion assets.
    # Keystroke injection is labelled, gated and untested. Hardware validation is pending.
    "wifi_duck.json",
    # BlueStress (LxveLabs) is for lab use only. On-air operation is illegal (FCC 47 U.S.C.
    # 333). The device boots idle and the app gates its controls. The unpublished build has
    # placeholder pins. A real commit and verified digests are required before flashing.
    "bluestress.json",
    # Espressif distributes ESP-AT outside the GitHub allowlist. Use the locally extracted
    # factory image. The ESP32-WROOM-32 bench reference is v2.4.0.
    "esp_at.json",
    # markqvist/RNode_Firmware ships Nordic legacy DFU packages for nRF52840 boards. The
    # licensed-transmission caveat applies. The backend, offsets and hashes await hardware
    # validation.
    "rnode_nrf.json",
    # WHAD ButteRFly (whad-team/butterfly) uses different package formats for Nordic and
    # Makerdiary boards. Active transmission is labelled lab-only. The label doesn't block
    # flashing. Hash verification is pending.
    "whad_butterfly.json",
    # Nordic Semiconductor's nRF Sniffer for 802.15.4 is receive-only. The repository contains a
    # raw HEX file that requires packaging. Fetch only from upstream (license NOASSERTION).
    # Commit and digest verification are pending.
    "nrf802154_sniffer.json",
    # Sniffle (nccgroup, GPL-3.0) includes active scanning and relay functions. Lab use only.
    # The Intel HEX file carries its own addresses. Offset, baud and digest checks await
    # hardware.
    "sniffle.json",
    # Koenkk's Z-Stack coordinator archives contain one HEX file per board. Offset and baud
    # await hardware verification.
    "zstack_coordinator.json",
    # CatSniffer V3 (ElectronicCats, AGPL-3.0) has separate radio and bridge images. Exclude the
    # active transmitter bundled with the passive sniffer. Hashes await hardware verification.
    "catsniffer.json",
    # PortaPack Mayhem (portapack-mayhem) includes EPIRB, SAME, P25 and POCSAG transmitters.
    # Keep the illegal-tx warning. The app only flashes firmware. The archive digest awaits
    # hardware verification.
    "mayhem.json",
    # LxveOS (LxveAce/lxveos) publishes merged ESP32 and ESP32-S3 images in a private ci-latest
    # prerelease. Downloads require authentication. Offensive commands require arming and are
    # lab-only. Hardware flashing requires owner approval pending validation.
    "lxveos.json",
    # Quartermaster Node (valleytechsolutions/Quartermaster, GPL-3.0-only) stores images in the
    # repository with upstream SHA-256 digests. The merged images are for first installs.
    # Preserving settings during an update requires reading the board's partition table.
    "quartermaster_node.json",
)


def _load_profiles() -> Dict[str, FirmwareProfile]:
    import logging

    from src.core.resources import resource_path
    pdir = resource_path("src", "config", "profiles")
    out: Dict[str, FirmwareProfile] = {}
    for fname in _PROFILE_FILES:
        try:
            cfg = json.loads((pdir / fname).read_text(encoding="utf-8"))
            gp = build_generic_profile(cfg)
        except Exception as exc:  # noqa: BLE001 — a bad/malicious profile must not brick the app
            logging.getLogger(__name__).warning("skipping invalid profile %s: %s", fname, exc)
            continue
        out[gp.id] = gp
    return out


PROFILES: Dict[str, FirmwareProfile] = _load_profiles()


def get_profile(profile_id: str) -> FirmwareProfile:
    """Return the FirmwareProfile for an id (raises KeyError on unknown id)."""
    return PROFILES[profile_id]


def list_profiles() -> List[Tuple[str, str]]:
    """Return [(id, label) ...] for every registered profile, in registry order."""
    return [(p.id, p.label) for p in PROFILES.values()]


def latest_release() -> Tuple[str, List[Dict]]:
    """Marauder release assets."""
    return _MARAUDER.latest_release()


def variants_for_chip(assets: List[Dict], chip: str) -> List[Dict]:
    return _MARAUDER.variants_for_chip(assets, chip)


def default_variant(assets: List[Dict], chip: str) -> Optional[Dict]:
    return _MARAUDER.default_variant(assets, chip)


def support_files(chip: str, cache: str, on_line: Line) -> Dict[str, str]:
    """Download Marauder bootloader/partitions/boot_app0. Returns offset->path."""
    # Marauder raises for unmapped chips, so callers always get a dictionary on success.
    result = _MARAUDER.support_files(chip, cache, on_line)
    assert result is not None
    return result


def detect_chip(port: str, on_line: Line) -> Optional[str]:
    """Return an esptool chip id ('esp32', 'esp32s3', ...) or None."""
    return _detect_chip(port, on_line)


def flash(port: str, chip: str, app_path: str, on_line: Line,
          mode: str = "app", baud: int = 921600,
          support: Optional[Dict[str, str]] = None, *, mark: WriteMark) -> int:
    """Marauder app mode updates just the application at 0x10000. Full mode needs
    ``support`` to write the bootloader, partitions and boot_app0 as well for a blank
    board.
    """
    return _MARAUDER.flash_assets(port, chip, app_path, on_line,
                                  mode=mode, baud=baud, support=support, mark=mark)


def _safe_bundle_join(bundle_dir: str, name: str) -> str:
    """Return the joined path inside ``bundle_dir`` or raise ValueError before esptool
    runs. Treat manifest entries as untrusted. Require bare basenames without absolute
    paths, drive or UNC prefixes or ``..``. Check real paths too because symlinks or
    platform rules can redirect a valid name.
    """
    # Require a plain basename on every platform. The cache validator also recognises Windows
    # paths on Unix.
    try:
        _safe_cache_name(name)
    except ValueError as e:
        raise ValueError(f"unsafe manifest file name: {e}")
    joined = os.path.join(bundle_dir, name)
    real_dir = os.path.realpath(bundle_dir)
    real_join = os.path.realpath(joined)
    prefix = real_dir + os.sep
    if real_join != real_dir and not real_join.startswith(prefix):
        raise ValueError(
            f"refusing manifest file name that escapes the bundle dir: {name!r}"
        )
    return joined


def valid_sha256(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _sha256_file(path: str) -> str:
    """Return the lowercase hex SHA-256 of a file's bytes (streamed, constant memory)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_bundle_manifest(bundle_dir: str) -> Dict:
    """Parse <bundle_dir>/bundle.json and return the manifest dict.

    A bundle is produced by the Suicide-Marauder repo's host/provision.py: it's a directory
    holding bundle.json plus the .bin images. The manifest must carry a "files" list whose
    entries each name a file and an offset ("offset_hex" like "0x10000", or an int "offset").
    Each entry may also carry a "sha256" hex digest of the image bytes (newer bundles), which
    flash_suicide enforces before flashing.

    Each entry's file name is validated as a plain basename that resolves inside bundle_dir
    (path-traversal hardening): a non-basename / absolute / drive-or-UNC / ".."-bearing name is
    rejected with ValueError so a tampered manifest can never point the flasher at a file outside
    the bundle.

    Raises FileNotFoundError if bundle.json is missing, ValueError if it's malformed.
    eFuse/T2 provisioning is NOT described or performed here — see the module docstring.
    """
    path = os.path.join(bundle_dir, "bundle.json")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"no bundle.json in {bundle_dir} (expected at {path})")
    try:
        with open(path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"could not read bundle.json: {e}")
    if not isinstance(manifest, dict):
        raise ValueError("bundle.json must contain a JSON object")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError('bundle.json is missing a non-empty "files" list')
    for i, entry in enumerate(files):
        if not isinstance(entry, dict) or not entry.get("file"):
            raise ValueError(f'bundle.json "files"[{i}] must be an object with a "file" key')
        if entry.get("offset_hex") is None and entry.get("offset") is None:
            raise ValueError(f'bundle.json "files"[{i}] is missing an "offset_hex"/"offset"')
        # Parse offsets here so a malformed manifest fails before flashing. The check follows
        # universal-flasher's manifest validation.
        try:
            _bundle_offset(entry)
        except (ValueError, TypeError) as e:
            raise ValueError(f'bundle.json "files"[{i}] has an unparseable offset: {e}')
        # Reject paths that escape the bundle before opening any image or starting esptool.
        try:
            _safe_bundle_join(bundle_dir, entry["file"])
        except ValueError as e:
            raise ValueError(f'bundle.json "files"[{i}] has an unsafe file name: {e}')
    return manifest


def _bundle_offset(entry: Dict) -> int:
    """Resolve a manifest file entry's flash offset to an int (offset_hex wins, then offset)."""
    if entry.get("offset_hex") is not None:
        return int(str(entry["offset_hex"]), 16)
    return int(entry["offset"])


# A preconfigured Suicide-Marauder bundle requires a digest for every present file. The same
# rule applies when the profile supports this flow. Never fall back to a warning for these
# builds.
_SUICIDE_SCHEMA = "suicide-marauder/bundle@1"


def _is_suicide_bundle(manifest: Dict, profile: Optional["FirmwareProfile"] = None) -> bool:
    """True when integrity MUST be enforced strictly (no missing-sha256 TOFU downgrade).

    A bundle is treated as a suicide bundle when its manifest declares the suicide schema
    (`schema`/`bundle_schema` == "suicide-marauder/bundle@1") OR the active firmware profile
    advertises `supports_suicide`. flash_suicide is the Marauder suicide entrypoint, so it defaults
    to the marauder profile (supports_suicide=True) — i.e. the strict path is the default here, and
    warn-and-flash survives only for an explicitly non-suicide/custom bundle.
    """
    schema = manifest.get("schema") or manifest.get("bundle_schema")
    if isinstance(schema, str) and schema.strip() == _SUICIDE_SCHEMA:
        return True
    if profile is not None and getattr(profile, "supports_suicide", False):
        return True
    return False


#: The name of the folder a bundle's images are staged in for a flash, before what ``tempfile``
#: adds. It is one of the names of the folders of flashes (``flash_engine._SCRATCH_NAMES``), so
#: that one that is left is removed a day later.
STAGED_BUNDLE_FOLDER = "suicide_stage_"


def flash_suicide(port: str, chip: str, bundle_dir: str, on_line: Line,
                  baud: int = 921600, profile: Optional["FirmwareProfile"] = None, *,
                  mark: WriteMark) -> int:
    """Flash a pre-provisioned Suicide-Marauder bundle in ONE esptool write_flash.

    Reads bundle.json, validates every listed .bin name is a safe in-bundle basename and exists
    (lists any that don't), verifies each image's SHA-256 against the manifest, warns if the
    manifest's chip disagrees with `chip`, copies each VERIFIED image into a fresh 0700 tempdir and
    re-hashes the staged copy (TOCTOU-safe: verify is atomic with flash), then writes the staged
    offset/path pairs (sorted by offset) in a single `write_flash -z --flash_size detect`. Mirrors
    flash() for reset/size handling. The staging dir is removed afterwards.

    Integrity policy:
      * SUICIDE bundle (manifest schema == "suicide-marauder/bundle@1", or the active profile
        supports the suicide flow — the default here): a MISSING/empty sha256 on a present file is a
        HARD ERROR (abort, rc 2). An anti-forensic build is NEVER flashed un-verified.
      * non-suicide / custom bundle: a missing sha256 warns and is allowed (TOFU, older bundles).
      * Any present sha256 is ENFORCED in BOTH cases.

    A path-traversal-unsafe manifest file name raises ValueError (esptool is never invoked); a
    sha256 mismatch / missing-required-sha256 aborts with rc 2 before any esptool call.

    `profile` defaults to the marauder profile (supports_suicide=True) for back-compat, so a
    call `flash_suicide(port, chip, bundle_dir, on_line, baud=baud, mark=mark)` stays on the
    strict path. *mark* is the mark of the write, from the work that holds the board: nothing
    calls this today, and whatever calls it has to have one.

    This NEVER burns eFuses and does NO T2/secure-boot provisioning — the Suicide-Marauder host
    provisioner does that; here we only flash an already-provisioned bundle. Returns the rc.
    """
    manifest = read_bundle_manifest(bundle_dir)
    strict = _is_suicide_bundle(manifest, profile if profile is not None else _MARAUDER)

    man_chip = manifest.get("chip")
    if man_chip and man_chip != chip:
        on_line(f"[WARNING] bundle chip is {man_chip!r} but flashing as {chip!r} "
                f"— flash will likely fail or brick; double-check the selected chip")

    # Check paths again because callers can supply a manifest directly. Reject unsafe names
    # before esptool runs and report missing files together.
    entries: List[Tuple[int, str, str, Optional[str]]] = []
    missing: List[str] = []
    for entry in manifest["files"]:
        name = entry["file"]
        abs_path = _safe_bundle_join(bundle_dir, name)
        if not os.path.isfile(abs_path):
            missing.append(name)
            continue
        entries.append((_bundle_offset(entry), abs_path, name, entry.get("sha256")))
    if missing:
        on_line("[error] bundle is missing file(s): " + ", ".join(missing))
        return 2

    # Verify every supplied digest before starting esptool. A mismatch always aborts. Only older
    # non-suicide bundles may proceed with a warning when a digest is missing.
    integrity_failed: List[str] = []
    missing_hash: List[str] = []
    for off, abs_path, name, expected in entries:
        if not expected:
            if strict:
                on_line(f"[error] suicide bundle entry {name!r} has NO sha256 — refusing to "
                        f"flash an anti-forensic build without integrity verification")
                missing_hash.append(name)
            else:
                on_line(f"[WARNING] bundle entry {name!r} has no sha256 (older non-suicide "
                        f"bundle); flashing WITHOUT integrity verification for this file (TOFU)")
            continue
        actual = _sha256_file(abs_path)
        if actual.lower() != str(expected).lower():
            on_line(f"[error] sha256 MISMATCH for {name!r}: "
                    f"manifest {str(expected).lower()} != actual {actual}")
            integrity_failed.append(name)
    if missing_hash:
        on_line("[error] aborting flash: suicide bundle requires a sha256 for every file; "
                "missing for: " + ", ".join(missing_hash)
                + " (re-provision with the current Suicide-Marauder provisioner)")
        return 2
    if integrity_failed:
        on_line("[error] aborting flash: integrity check failed for: "
                + ", ".join(integrity_failed)
                + " (bundle may be corrupt or tampered; re-provision and try again)")
        return 2

    # A file can change between verification and use. Stage private copies and check their
    # hashes against the manifest again before letting esptool read them.
    staging = tempfile.mkdtemp(prefix=STAGED_BUNDLE_FOLDER)
    try:
        try:
            os.chmod(staging, 0o700)   # POSIX enforces these permission bits
        except OSError:
            pass
        pairs: List[Tuple[int, str]] = []
        restage_failed: List[str] = []
        for off, abs_path, name, expected in entries:
            # Prefix with the offset so two entries that share a basename (different flash offsets)
            # can't clobber each other's staged copy.
            staged = os.path.join(staging, f"0x{off:x}_{os.path.basename(name)}")
            shutil.copyfile(abs_path, staged)
            if expected:
                staged_hash = _sha256_file(staged)
                if staged_hash.lower() != str(expected).lower():
                    on_line(f"[error] staged-copy sha256 MISMATCH for {name!r} "
                            f"(file changed under us?): manifest {str(expected).lower()} "
                            f"!= staged {staged_hash}")
                    restage_failed.append(name)
            pairs.append((off, staged))
        if restage_failed:
            on_line("[error] aborting flash: staged-copy integrity check failed for: "
                    + ", ".join(restage_failed)
                    + " (bundle changed during staging; re-provision and try again)")
            return 2

        pairs.sort(key=lambda p: p[0])
        files: List[str] = []
        for off, path in pairs:
            files += [f"0x{off:x}", path]

        # Keep size detection consistent with flash() to avoid boot loops on smaller boards.
        argv = Command(esptool_argv("--chip", chip, "--port", port, "--baud", str(baud),
                                    "--before", "default_reset", "--after", "hard_reset",
                                    "write_flash", "-z", "--flash_size", "detect", *files),
                       mark)
        return _run_stream(argv, on_line)
    finally:
        try:
            shutil.rmtree(staging)
        except OSError:
            # A scanner can hold a file open just after esptool read it.
            logging.getLogger(__name__).warning(
                "the folder %s of a flash could not be removed, and is left", staging,
                exc_info=True)
