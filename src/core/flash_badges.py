"""One row per firmware profile for pages and scripts. If a profile cannot be flashed
here, include a reason and its one-word category. The engine checks again at run time.
The list must never promise more than the engine can do.
"""
from __future__ import annotations

import functools
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from src.core import flash_backends, flash_inventory, profile_loader, qflipper_tool
from src.core.backends import adb_backend, rtl8720_backend
from src.core.flash_backends import BACKENDS, Backend
from src.core.flash_engine import FirmwareProfile, write_mode
from src.core.resources import resource_path

PROFILES_DIR = resource_path("src", "config", "profiles")

#: Some source_only_empty profiles also publish binaries. For example, poseidon pins the SHA-256
#: of a release image.
CONFIRMED_BINARY_FALLBACK: frozenset[str] = frozenset({"m5gotchi", "porkchop", "poseidon"})

#: Profiles that resolve to no image to write: a folder listing of downloads (kali_arm) or an
#: install script with no image among its files (raspyjack). Per their notes.
NO_FLASHABLE_IMAGE: frozenset[str] = frozenset({"kali_arm", "raspyjack"})

NO_QFLIPPER = ("Needs qFlipper, which is not installed. Get it from the Flipper Zero card on the "
               "Dashboard.")
NO_QFLIPPER_OTHER = ("Needs qFlipper-cli, which was not found on this computer. Install qFlipper "
                     "for this system and put qFlipper-cli on PATH, then try again.")
NO_QFLIPPER_CLI = ("Needs qFlipper-cli, which was not found on this computer. The qFlipper app "
                   "with a window is here, and it can install the package by hand.")
YOUR_FILE = ("Needs a firmware file from this computer. It is flashed as a file of your own, not "
             "from this list.")
NO_IMAGE = ("The app has no single image of this firmware to write, so there is nothing to "
            "flash.")
SD_CARD = "Writing SD card images is not available in the workspace yet."
OWN_FLOW = "Not flashed from this list. Use the Orbic / rayhunter card on the Dashboard."
SOURCE_ONLY = "The project publishes source code only, so there is no firmware file to flash."
UNREADABLE = "The app's own file for this firmware cannot be read, so it cannot be flashed."
UNKNOWN_TOOL = ("The app does not know the tool this firmware is flashed with, so it cannot flash "
                "it.")

#: The backends that are not offered and have words of their own: the kind of reason, and the words.
_NOT_IN_WORKSPACE: dict[str, tuple[str, str]] = {
    "sd": ("sd card", SD_CARD),
    "sd-image": ("sd card", SD_CARD),
    "adb": ("own flow", OWN_FLOW),
}

#: What a row's file comes from, by the profile's resolver. Any other resolver finds none.
_FILE_OF: dict[str, str] = {"github_release": "release", "pinned_release": "pinned",
                            "local": "yours"}

#: The backends whose profile can name the program the flash starts, by the key that names it.
#: The flash looks for that program before the names of the backend's record.
_PROGRAM_OF_PROFILE: dict[str, str] = {"nrf_dfu": "nrf_dfu_tool"}

#: A row's ``tool_found`` where its tool is not here and its flash fetches the tool first.
FETCH = "fetch"

HARDWARE_PROVEN_BUILDS: dict[str, frozenset[str]] = {
    "cc2538_bsl": frozenset(),
    "hackrf_spiflash": frozenset(),
    "nrf_dfu": frozenset(),
    "dfu": frozenset(),
}


def hardware_proven(backend: str, build: str = "") -> bool | None:
    proven = HARDWARE_PROVEN_BUILDS.get(backend)
    return build in proven if proven is not None else None

#: The kinds of reason under which there is no file to flash, whatever the resolver.
_NO_FILE: frozenset[str] = frozenset({"no file", "not published", "source only", "no image"})


def tool_installed(backend: str) -> bool:
    """Whether the tool *backend* needs is on this computer, as the flash looks for it. Yes for a
    backend that needs none, and no for a name the app has no record of.

    Looks at files and PATH only. It runs on every page render, so it must never start a process.
    """
    record = BACKENDS.get(backend)
    if record is None:
        return False
    if record.programs:
        return flash_backends.program(backend) is not None
    if backend == "qflipper":
        return qflipper_tool.find_qflipper().cli is not None
    if backend == "rtl8720":
        return rtl8720_backend.ambd_tool_available()
    if backend == "adb":
        return adb_backend.find_adb() is not None
    return not record.tool


def _source_only_reason(pid: str, profile: dict[str, Any]) -> str | None:
    """A source-only reason, unreadable params, or None when neither prevents a flash."""
    params = profile.get("resolver_params") or {}
    if not isinstance(params, dict):
        return UNREADABLE
    on_error = params.get("on_error")
    if on_error == "source_only_empty" and pid not in CONFIRMED_BINARY_FALLBACK:
        return SOURCE_ONLY
    return None


def _tool_found(profile: dict[str, Any], backend: str,
                installed: Callable[[str], bool]) -> bool | str:
    """Whether the tool of *profile* is on this computer, looked for as its flash looks for it:
    by the program the profile names first, where its backend takes one, else by *installed*.
    :data:`FETCH` where qFlipper is not here and the flash is set to fetch it first, on a
    computer where it can be fetched."""
    key = _PROGRAM_OF_PROFILE.get(backend)
    first = profile.get(key) if key else None
    if isinstance(first, str) and first:
        return flash_backends.program(backend, first) is not None
    found = installed(backend)
    # The setting as the flash reads it (FlashEngine._tool_and_file).
    if not found and backend == "qflipper" and os.environ.get(
            "CC_QFLIPPER_AUTOFETCH", "").lower() in ("1", "true", "yes") and (
            qflipper_tool.can_provision()):
        return FETCH
    return found


def _why_not(profile: dict[str, Any], backend: str, record: Backend,
             found: bool | str | None) -> tuple[str, str, str]:
    """Why the workspace cannot flash *profile* here: the kind of reason, as one of the words a
    row's ``why`` takes, the reason in plain words, and the key of the profile it is about where
    the profile can find no file. Three empty texts when it can be flashed. *found* says whether
    the tool of its backend is here, None where it needs none."""
    no_file = profile_loader.why_no_file(profile)
    if no_file:
        why = "not published" if no_file.reason == profile_loader.NOT_FIXED else "no file"
        return why, no_file.reason, no_file.key
    pid = str(profile.get("id") or "").replace("-", "_").lower()
    if pid in NO_FLASHABLE_IMAGE:
        return "no image", NO_IMAGE, ""
    reason = _source_only_reason(pid, profile)
    if reason is not None:
        return ("unreadable" if reason == UNREADABLE else "source only"), reason, ""
    if backend not in BACKENDS:
        return "unknown tool", UNKNOWN_TOOL, ""
    if backend in _NOT_IN_WORKSPACE:
        why, reason = _NOT_IN_WORKSPACE[backend]
        return why, reason, ""
    if profile.get("resolver") == "local":
        return "your file", YOUR_FILE, ""
    if found is False:
        return "no tool", _not_found(backend, record), ""
    # Last, because the request's word passes this reason and no other.
    if not record.offered:
        return "not shown", _not_shown(record), ""
    return "", "", ""


def _not_shown(record: Backend) -> str:
    # Of the backends that are not offered, the UF2 copy alone has no tool to name.
    how = record.tool or "a copy to a UF2 drive"
    return (f"No board has shown this firmware flashed with {how} yet, so the workspace does not "
            "offer it. The app can get its file and the command ready.")


def _not_found(backend: str, record: Backend) -> str:
    if backend != "qflipper":
        return f"Needs {record.tool}, which was not found on this computer."
    if qflipper_tool.find_qflipper().gui:
        return NO_QFLIPPER_CLI
    return NO_QFLIPPER if qflipper_tool.can_provision() else NO_QFLIPPER_OTHER


# The first matching group sets display order only. It has no effect on what gets flashed.
_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Wi-Fi / BLE multitools", ("marauder", "ghost", "bruce", "esp32-div", "halehound", "nemo",
                                "t-rex", "esp-at", "poseidon")),
    ("Wardriving", ("wardriver", "wardrive", "quartermaster")),
    ("Mesh / LoRa", ("meshtastic", "meshcore", "mclite", "rnode")),
    ("Sub-GHz / RF & SDR", ("nautilus", "portapack", "mayhem", "catsniffer", "sniffle", "z-stack",
                            "bit pirate")),
    ("Detectors & counter-surveillance", ("airtag", "oui-spy", "sky-spy", "drone", "flock",
                                          "rayhunter", "collector", "whad", "nrf sniffer",
                                          "chasing")),
    ("Pwnagotchi", ("pwnagotchi", "gotchi")),
    ("Flipper Zero", ("flipper",)),
    ("Launchers & OS", ("launcher", "kali", "raspyjack", "lxveos")),
    ("Offensive / lab-only", ("deauth", "jammer", "bluejammer", "nullifier", "wifiduck",
                              "wifi duck", "porkchop", "bluestress", "penetration", "hydra")),
)

CATEGORIES: tuple[str, ...] = tuple(cat for cat, _words in _CATEGORY_RULES) + ("Other",)


def _category(name: str) -> str:
    lowered = name.lower()
    return next((cat for cat, words in _CATEGORY_RULES if any(w in lowered for w in words)),
                "Other")


@dataclass(frozen=True)
class Row:
    """One firmware of the list, as a page or a script reads it."""

    id: str
    #: The display name, which is what ``POST /api/flash`` takes as ``profile_id``.
    name: str
    cat: str
    backend: str
    label: str
    danger: str
    #: Why the workspace cannot flash it on this computer. Empty when it can.
    reason: str
    #: The kind of that reason: "unreadable", "no file", "not published", "source only",
    #: "no image", "unknown tool", "sd card", "own flow", "not shown", "your file" or "no tool".
    #: Empty when it can be flashed.
    why: str
    #: Where the profile is wrong, as ``resolver_params.api_url``, when it can find no file.
    key: str
    #: The tool a person installs for its backend, in words. Empty where none is needed, and
    #: where the app does not know the backend.
    tool: str
    #: Whether that tool was found. None where the row names no tool, and "fetch" where it is not
    #: here and the flash is set to fetch it first (qFlipper with ``CC_QFLIPPER_AUTOFETCH``, on
    #: Windows).
    tool_found: bool | str | None
    #: What its flash does with a serial port (``flash_backends.Backend.port``): "handed",
    #: "freed" or "none". Empty where the file cannot be read.
    port: str
    #: Where its file comes from: "release", "pinned", "yours" or "none".
    file: str
    #: Each board of the profile, as ``{"name", "chip"}``.
    boards: tuple[dict[str, str], ...]
    requirements: dict[str, Any] = field(default_factory=dict)
    #: The mode an esptool flash of the profile is written in when the request names none:
    #: "app" or "full". Empty for every other backend and for a file that cannot be read.
    mode: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read(path: Path) -> dict[str, Any] | None:
    """The profile in *path* as the flash reads it, or None where the flash cannot read it or it
    names no firmware."""
    try:
        profile = FirmwareProfile.from_file(path).raw
    except Exception:  # noqa: BLE001 - a file of any shape is one that cannot be read
        return None
    name = profile.get("name")
    return profile if isinstance(name, str) and name.strip() else None


def profiles() -> dict[str, Path]:
    """Every firmware profile of the app, from the name a person sees to its file.

    A file that cannot be read is listed under its file name, so that a flash of it says why.
    """
    found: dict[str, Path] = {}
    for path in sorted(PROFILES_DIR.glob("*.json")):
        profile = _read(path)
        found[profile["name"] if profile else path.stem] = path
    return found


def _row(name: str, path: Path, installed: Callable[[str], bool], build: str) -> Row:
    profile = _read(path)
    if profile is None:
        return Row(id=path.stem, name=name, cat=_category(name), backend="", label="", danger="",
                   reason=UNREADABLE, why="unreadable", key="", tool="", tool_found=None,
                   port="", file="none", boards=())
    backend, _chip = flash_backends.backend_of(profile, build)
    # A name the app has no record of is its own label, with no tool the app could name.
    record = BACKENDS.get(backend) or Backend(backend)
    found = _tool_found(profile, backend, installed) if record.tool else None
    why, reason, key = _why_not(profile, backend, record, found)
    requirements = flash_inventory.for_profile(profile, build)
    proven = hardware_proven(backend, build)
    if proven is not None:
        requirements["hardware_proven"] = proven
    return Row(
        id=str(profile.get("id") or path.stem),
        name=name,
        cat=_category(name),
        backend=backend,
        label=record.label,
        danger=str(profile.get("danger") or ""),
        reason=reason,
        why=why,
        key=key,
        tool=record.tool,
        tool_found=found,
        port=record.port,
        file="none" if why in _NO_FILE else _FILE_OF.get(str(profile.get("resolver")), "none"),
        boards=tuple({"name": str(board.get("name") or ""), "chip": str(board.get("chip") or "")}
                     for board in profile_loader.list_boards(profile) if isinstance(board, dict)),
        requirements=requirements,
        mode=write_mode(profile.get("flash_mode")) if backend == "esptool" else "",
    )


def rows(installed: Callable[[str], bool] | None = None,
         paths: Mapping[str, Path] | None = None, build: str = "") -> list[Row]:
    """The firmware list: a row for every profile, sorted by group and then by name.

    *installed* answers whether a backend's tool is on this computer. It is :func:`tool_installed`
    when not given, looked up when the list is made, and asked once a backend. *paths* are the
    profiles, from a name to its file, as :func:`profiles` gives them; the app hands in those it
    read at its start, so that the list knows the firmwares its flash route knows. Without them
    the folder is walked now. *build* is the build a flash names: a row is then of the backend
    the flash reaches with it (``flash_backends.backend_of``), so that a build that reaches a
    backend the workspace does not offer gives its row that reason.
    """
    asked = functools.cache(installed or tool_installed)
    made = [_row(name, path, asked, build) for name, path in (profiles() if paths is None
                                                               else paths).items()]
    made.sort(key=lambda row: (CATEGORIES.index(row.cat), row.name.lower()))
    return made


def categories(listing: list[Row]) -> list[str]:
    """The groups that *listing* uses, in the order a page shows them."""
    return [cat for cat in CATEGORIES if any(row.cat == cat for row in listing)]
