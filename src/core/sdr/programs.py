"""Locate locally installed receiver programs and check their banners."""

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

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


def verify(path: str | Path, name: str) -> ProgramInfo:
    if name not in PROGRAM_NAMES:
        raise ValueError("Unknown receiver program.")
    candidate = local_paths.program_path(path, name)
    if candidate is None:
        raise ValueError(f"Choose the full path to {name} on this computer.")
    return _probe(candidate, name)


def _probe(candidate: Path, name: str) -> ProgramInfo:
    if not candidate.is_file():
        raise ValueError(f"Choose the path to the installed {name} program.")
    flag = "--version" if name in ("rtl_433", "readsb") else "--help"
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
    for known in PROGRAM_NAMES:
        if known == name:
            yield shutil.which(known)
    if os.name == "nt":
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            if root := os.environ.get(key):
                for folder in (name, "rtl-sdr", "HackRF", "PothosSDR"):
                    yield Path(root, folder, name + ".exe")
                    yield Path(root, folder, "bin", name + ".exe")
    else:
        for folder in ("/usr/local/bin", "/usr/bin", "/opt/homebrew/bin", "/opt/local/bin"):
            yield Path(folder, name)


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
