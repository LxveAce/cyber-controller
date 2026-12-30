"""Check an nRF DFU manifest and its payloads without extracting the ZIP."""
import json
import stat
import struct
import zipfile
import zlib
from io import BytesIO
from ntpath import splitdrive

from src.core.firmware.readers import ImageError

MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
_IMAGES = ("application", "bootloader", "softdevice", "softdevice_bootloader")
_LOCAL = struct.Struct("<4sBBHHHHIIIHH")
_EXPANDED_LIMIT = "The expanded package exceeds the size limit for checking its files."


def _header(view: memoryview, entry: zipfile.ZipInfo, end: int) -> None:
    at = entry.header_offset
    if at < 0 or at + _LOCAL.size > end:
        raise ImageError("archive", None, "ZIP directory points outside the member data")
    (mark, version, reserved, flags, method, time, date, crc,
     packed, size, length, extra) = _LOCAL.unpack_from(view, at)
    start = at + _LOCAL.size
    encoding = "utf-8" if entry.flag_bits & 0x800 else "cp437"
    stamp = (1980 + (date >> 9), (date >> 5) & 15, date & 31,
             time >> 11, (time >> 5) & 63, (time & 31) * 2)
    # Streaming writers can leave zeros for the descriptor. ZIP64 uses size sentinels.
    if flags & 8:
        crc = crc or entry.CRC
        packed = packed or entry.compress_size
        size = size or entry.file_size
    if (mark != b"PK\x03\x04" or version != entry.extract_version or reserved != entry.reserved
            or flags != entry.flag_bits or method != entry.compress_type or stamp != entry.date_time
            or crc != entry.CRC or packed not in (entry.compress_size, 0xFFFFFFFF)
            or size not in (entry.file_size, 0xFFFFFFFF)
            or start + length + extra + entry.compress_size > end
            or view[start:start + length] != entry.orig_filename.encode(encoding)):
        raise ImageError("archive", at, "ZIP member header disagrees with the directory")


def _directory(view: memoryview, archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo | None]:
    # ZipFile silently shortens a truncated archive comment.
    tail = bytes(view[-(65535 + 22):])
    record = tail.rfind(b"PK\x05\x06")
    length = int.from_bytes(tail[record + 20:record + 22], "little")
    if record < 0 or length != len(archive.comment):
        raise ImageError("archive", None, "ZIP end record is incomplete")
    files = {}
    end = archive.start_dir
    for entry in sorted(archive.infolist(), key=lambda item: item.header_offset, reverse=True):
        _header(view, entry, end)
        end = entry.header_offset
        name = entry.orig_filename
        mode = stat.S_IFMT(entry.external_attr >> 16)
        regular = (not entry.is_dir() and not entry.external_attr & 0x10
                   and mode in (0, stat.S_IFREG))
        files[name] = entry if regular and name not in files else None
    return files


def _references(data: bytearray) -> list[str]:
    def invalid_number(value):
        raise ValueError(value)

    try:
        document = json.loads(data.decode("utf-8"), parse_constant=invalid_number)
    except (ValueError, RecursionError) as exc:
        raise ImageError("manifest", None, "manifest.json file is not valid UTF-8 JSON") from exc
    manifest = document.get("manifest") if isinstance(document, dict) else None
    if not isinstance(manifest, dict):
        raise ImageError("manifest", None, "manifest.json file lacks a manifest object")
    names = []
    for image in _IMAGES:
        pair = manifest.get(image)
        if pair is None:
            continue
        if not isinstance(pair, dict) or "bin_file" not in pair or "dat_file" not in pair:
            raise ImageError("manifest", None, f"{image} image needs both bin_file and dat_file")
        for field in ("bin_file", "dat_file"):
            name = pair[field]
            if not isinstance(name, str) or not name:
                raise ImageError("member", None, f"{image} {field} must be a nonempty file name")
            if (name.startswith("/") or "\\" in name or "\0" in name
                    or any(part == ".." or splitdrive(part)[0] for part in name.split("/"))):
                raise ImageError("member", None, f"{image} {field} must stay inside the package")
            names.append(name)
    if not names:
        raise ImageError("manifest", None, "manifest describes no images")
    return names


def _check(archive: zipfile.ZipFile, entry: zipfile.ZipInfo,
           data: bytearray | None = None) -> str | None:
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return f"ZIP compression method {entry.compress_type} is not supported."
    if entry.flag_bits & 1:
        return "The package contains an encrypted file that could not be checked."
    try:
        with archive.open(entry) as source:
            count = 0
            try:
                while piece := source.read(64 * 1024):
                    count += len(piece)
                    if data is not None:
                        data.extend(piece)
            except zipfile.BadZipFile as exc:
                raise ImageError("checksum", entry.header_offset, "ZIP CRC does not match") from exc
    except (zipfile.BadZipFile, EOFError, zlib.error) as exc:
        raise ImageError("archive", entry.header_offset, "ZIP member cannot be read") from exc
    if count != entry.file_size:
        raise ImageError("archive", entry.header_offset, "ZIP member has the wrong length")
    return None


def read(view: memoryview) -> str | None:
    """Prove package structure or explain why the check could not finish."""
    try:
        with zipfile.ZipFile(BytesIO(view)) as archive:
            files = _directory(view, archive)
            manifest = files.get("manifest.json")
            if manifest is None:
                raise ImageError("manifest", None, "ZIP needs exactly one root file manifest.json")
            if manifest.file_size > MAX_MANIFEST_BYTES:
                return "The manifest.json file exceeds the size limit for checking its contents."
            if manifest.file_size > MAX_EXPANDED_BYTES:
                return _EXPANDED_LIMIT
            data = bytearray()
            if note := _check(archive, manifest, data):
                return note
            payloads = {}
            for name in _references(data):
                entry = files.get(name)
                if entry is None:
                    label = repr(name[:160]) + ("..." if len(name) > 160 else "")
                    raise ImageError("member", None,
                                     f"ZIP must contain exactly one regular file named {label}")
                payloads[name] = entry
            expanded = manifest.file_size + sum(p.file_size for p in payloads.values())
            if expanded > MAX_EXPANDED_BYTES:
                return _EXPANDED_LIMIT
            for entry in payloads.values():
                if note := _check(archive, entry):
                    return note
    except NotImplementedError:
        return "The ZIP uses an unsupported version or compression feature."
    except (zipfile.BadZipFile, UnicodeError, struct.error, EOFError, OSError) as exc:
        raise ImageError("archive", None, "file is not a readable ZIP archive") from exc
    return None
