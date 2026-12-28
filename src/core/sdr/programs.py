"""Locate locally installed receiver programs and check their banners."""

import ctypes
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil

from src.config.settings import load_settings
from src.core import local_paths, tool_process

PROGRAM_NAMES = (
    "rtl_433", "rtl_power", "rtl_sdr", "rtl_test", "rtl_fm", "rtl_adsb",
    "readsb", "dump1090", "dump1090-fa", "hackrf_info", "hackrf_sweep",
)


@dataclass(frozen=True)
class ProgramInfo:
    name: str
    path: str
    version: str


def _local_disk(path, mounts):
    if os.name == "nt":
        return (local_paths.is_local_path(str(path)) and
                ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) in (2, 3, 5, 6))
    # Check the innermost mount, including network mounts inside a local volume.
    for root, kind in mounts:
        if path.is_relative_to(root):
            return kind in {"ext2", "ext3", "ext4", "xfs", "apfs", "hfs", "hfsplus", "tmpfs",
                            "btrfs", "overlay", "zfs", "f2fs", "vfat", "msdos", "exfat", "ntfs",
                            "ntfs3", "squashfs", "erofs", "ufs", "iso9660"}
    return False


def _mounts():
    return [] if os.name == "nt" else sorted(
        ((Path(m.mountpoint), m.fstype) for m in psutil.disk_partitions(all=True)),
        key=lambda item: len(item[0].parts), reverse=True)


def _local_file(path, mounts):
    # Follow package-manager links one hop at a time, checking the destination before stat.
    pending = list(reversed(path.parts[1:]))
    current = Path(path.anchor)
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            current = current.parent
            continue
        current /= part
        if not _local_disk(current, mounts):
            raise ValueError("Choose a program on a local disk.")
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and current.is_junction()):
            links += 1
            if links > 40:
                raise ValueError("Too many links in the program path.")
            target = os.readlink(current)
            if os.name == "nt":
                target = target.removeprefix("\\\\?\\")
                if target.startswith("UNC\\") or target.startswith("\\\\"):
                    raise ValueError("Choose a program on a local disk.")
            target = Path(target)
            if target.anchor and not target.is_absolute():
                raise ValueError("The program link has an ambiguous destination.")
            current = Path(target.anchor) if target.is_absolute() else current.parent
            pending.extend(reversed(target.parts[1:] if target.is_absolute() else target.parts))
        elif getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Choose a local executable file.")
    return current


def inspect(path: str | Path, name: str, *, mounts=None) -> Path:
    if name not in PROGRAM_NAMES:
        raise ValueError("Unknown receiver program.")
    candidate = local_paths.program_path(path, name)
    expected = name + ".exe" if os.name == "nt" else name
    if candidate is None or os.path.normcase(candidate.name) != expected:
        raise ValueError(f"Choose the full path to {name} on this computer.")
    target = _local_file(candidate, _mounts() if mounts is None else mounts)
    if not stat.S_ISREG(target.stat().st_mode) or not os.access(target, os.X_OK):
        raise ValueError("Choose an executable file.")
    if not _native_binary(target):
        raise ValueError("Choose an installed program, not a script or shortcut.")
    return candidate


def _native_binary(target):
    with target.open("rb") as stream:
        magic = stream.read(4)
        if os.name == "nt":
            stream.seek(60)
            offset = int.from_bytes(stream.read(4), "little")
            stream.seek(offset)
            return magic.startswith(b"MZ") and stream.read(4) == b"PE\x00\x00"
    if sys.platform == "darwin":
        return magic.hex() in {"cffaedfe", "cefaedfe", "cafebabe", "cafebabf", "feedface", "feedfacf"}
    return magic == b"\x7fELF"


def verify(path: str | Path, name: str) -> ProgramInfo:
    return _probe(inspect(path, name), name)


def probe_flag(name: str) -> str:
    return "--version" if name in ("rtl_433", "readsb") else "--help"


def _probe(candidate: Path, name: str) -> ProgramInfo:
    if not candidate.is_file():
        raise ValueError(f"Choose the path to the installed {name} program.")
    flag = probe_flag(name)
    result = tool_process.capture(
        tool_process.Command([str(candidate), flag], tool_process.Touch.COMPUTER), whole=3)
    banner = result.stdout + "\n" + result.stderr
    # Several rtl utilities print usage to stderr and return 1 for help.
    expected = name.removesuffix("-fa")
    match = re.search(rf"\b{re.escape(expected)}(?:-fa)?\b", banner, re.I)
    if (not result.seen_gone or isinstance(result.code, tool_process.Cut) or not match
            or result.code not in ((0, 1) if flag == "--help" else (0,))):
        raise ValueError("The program did not answer its version or help check.")
    version = re.match(r"[\s,:-]*(?:version[\s:]*)?(v?\d[\w.+-]*)",
                       banner[match.end():], re.I)
    if version is None and not re.search(r"\busage\b", banner, re.I):
        raise ValueError("Unrecognized receiver program output.")
    return ProgramInfo(name, str(candidate), version.group(1)[:40] if version else "help")


def _candidates(name, configured):
    if configured is not None and configured != "":
        yield configured
        return
    for known in PROGRAM_NAMES:
        if known == name:
            yield shutil.which(known)
    yield from _installed(name)


def _installed(name):
    if os.name == "nt":
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            if root := os.environ.get(key):
                for folder in (name, "rtl-sdr", "HackRF", "PothosSDR"):
                    yield Path(root, folder, name + ".exe")
                    yield Path(root, folder, "bin", name + ".exe")
    else:
        for folder in ("/usr/local/bin", "/usr/bin", "/opt/homebrew/bin", "/opt/local/bin"):
            yield Path(folder, name)


def _automatic(name):
    # Do not ask which() to visit untrusted search directories just to draw a page.
    filename = name + ".exe" if os.name == "nt" else name
    for folder in os.get_exec_path():
        if folder:
            yield Path(folder.strip('"'), filename)
    yield from _installed(name)


def locations(paths):
    """Report candidate locations without invoking any program."""
    mounts = _mounts()
    for name in PROGRAM_NAMES:
        saved = paths.get(name, "")
        if not isinstance(saved, str):
            saved = ""
        state = "No program found"
        for path in (saved,) if saved else _automatic(name):
            try:
                candidate = inspect(path, name, mounts=mounts)
            except FileNotFoundError:
                if saved:
                    state = "Missing. New starts blocked."
            except (OSError, ValueError):
                if saved:
                    state = "Cannot check. Review the saved path."
            else:
                yield name, saved, str(candidate), "Found · not tested"
                break
        else:
            yield name, saved, "", state


def _paths():
    sdr = load_settings().get("sdr")
    paths = sdr.get("program_paths") if isinstance(sdr, dict) else None
    return paths if isinstance(paths, dict) else {}


def find(name: str, configured: str | Path | None = None) -> ProgramInfo | None:
    if name not in PROGRAM_NAMES:
        raise ValueError("Unknown receiver program.")
    if configured is None:
        configured = _paths().get(name)
    seen = set()
    for path in _candidates(name, configured):
        if path is None:
            continue
        candidate = local_paths.program_path(path, name)
        if candidate is None:
            if path == configured:
                return None
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            return _probe(candidate, name)
        except (ValueError, OSError):
            continue
    return None


def status() -> list[dict]:
    paths = _paths()
    rows = []
    for name in PROGRAM_NAMES:
        info = find(name, paths.get(name, ""))
        rows.append({"name": name, "available": info is not None,
                     "version": info.version if info else ""})
    return rows
