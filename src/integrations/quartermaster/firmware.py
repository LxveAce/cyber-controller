"""Quartermaster first installs use one pinned image per chip. Check the user's copy of
the upstream flasher folder against the same pins before offering any builds. The flash
list and engine handle download, verification and writing.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from src.core import profile_loader
from src.core.resources import resource_path

#: The profile's key in ``flash_core.PROFILES``.
PROFILE_ID = "quartermaster-node"
MANIFEST_FIRST = "manifest-first.json"
MANIFEST_UPDATE = "manifest-update.json"

FIRST_INSTALL_NOTE = ("A first install writes the whole image from address 0. The node loses "
                      "its settings: its light, its country and its hub. A board that was a hub "
                      "loses its wireless nodes too.")
UPDATE_NOT_OFFERED = ("An update that keeps a node's settings is only right for a board whose "
                      "partition layout matches the build, and this app cannot read a board's "
                      "layout. Use a first install.")

_PROFILE_FILE = "quartermaster_node.json"
_MANIFEST_NAME = "Quartermaster Node"
_CHIP_OF_FAMILY = {"ESP32-C5": "esp32c5", "ESP32-C3": "esp32c3", "ESP32-C6": "esp32c6",
                   "ESP32-S3": "esp32s3"}
_APP_AT = 0x20000
_OTADATA_AT = 0xF000
_OTADATA_FILE = "otadata-blank.bin"
#: No image is larger than the flash of the boards it is for.
_FLASH_BYTES = 4 * 1024 * 1024
_MANIFEST_BYTES = 64 * 1024


class Refused(ValueError):
    """A folder of builds the app offers nothing from. Its words are for the person."""


def profile() -> dict[str, Any]:
    """The flash profile, as shipped."""
    return profile_loader.load_rich(resource_path("src", "config", "profiles") / _PROFILE_FILE)


def offered() -> dict[str, Any]:
    """What the flash list flashes for a node: the profile's names, the pinned version, and one
    build a chip with its file name and SHA-256."""
    shipped = profile()
    pinned = shipped["resolver_params"]
    return {
        "profile_id": PROFILE_ID,
        "name": shipped["name"],
        "version": pinned["tag"],
        "provenance": shipped.get("firmware_urls", {}).get("tree", ""),
        "builds": [{"chip": asset["chip"], "file": asset["name"], "sha256": asset["sha256"],
                    "offset": asset["offset"]} for asset in pinned["assets"]],
        "boards": [{"name": board["name"], "chip": board["chip"]}
                   for board in profile_loader.list_boards(shipped)],
        "first_install_note": FIRST_INSTALL_NOTE,
        "update_note": UPDATE_NOT_OFFERED,
        "installation": "First install is available from the flash list. This panel does not report an installation outcome.",
        "verification": "The flash path checks the downloaded image's SHA-256 before writing. A matching file is not proof that a board was flashed.",
        "return_to_service": "After flashing, reconnect the node and check its reported firmware and settings. Return to service is not verified here.",
    }


def read_manifest(folder: str | Path) -> dict[str, Any]:
    """Return first installs for the whole folder or raise Refused on any mismatch.

    For each chip, manifest-first.json must name the pinned file at offset 0. The file
    must be present with the pinned SHA-256. If manifest-update.json exists, check only
    its names and offsets. Never offer updates, read their files or use manifest names
    as paths.
    """
    root = Path(folder)
    pins = offered()
    version = pins["version"]
    by_chip = {build["chip"]: build for build in pins["builds"]}

    first = []
    for chip, parts in _builds(_read_json(root, MANIFEST_FIRST), MANIFEST_FIRST, version):
        build = by_chip.get(chip)
        if build is None:
            raise Refused(f"{MANIFEST_FIRST} has a {chip} build, and the app pins none.")
        if parts != [(build["file"], 0)]:
            raise Refused(f"{MANIFEST_FIRST} does not name {build['file']} at 0 for the "
                          f"{chip} build.")
        data = _bytes_in(root, build["file"], _FLASH_BYTES)
        if hashlib.sha256(data).hexdigest() != build["sha256"]:
            raise Refused(f"{build['file']} is not the {version} build this app knows: its "
                          "SHA-256 differs.")
        first.append({"chip": chip, "file": build["file"], "path": str(root / build["file"]),
                      "offset": build["offset"], "bytes": len(data), "sha256": build["sha256"]})

    update_chips = []
    if (root / MANIFEST_UPDATE).is_file():
        for chip, parts in _builds(_read_json(root, MANIFEST_UPDATE), MANIFEST_UPDATE, version):
            app = f"quartermaster-node-{version}-{chip}-app.bin"
            if parts != [(app, _APP_AT), (_OTADATA_FILE, _OTADATA_AT)]:
                raise Refused(f"{MANIFEST_UPDATE} does not name {app} at {_APP_AT:#x} and "
                              f"{_OTADATA_FILE} at {_OTADATA_AT:#x} for the {chip} build.")
            update_chips.append(chip)

    return {
        "name": pins["name"],
        "version": version,
        "first": first,
        "provenance": pins["provenance"],
        "verification": "The local first-install files match the pinned SHA-256 values. No board was checked.",
        "first_install_note": FIRST_INSTALL_NOTE,
        "update": {"chips": update_chips, "offered": False, "why": UPDATE_NOT_OFFERED},
    }


def _bytes_in(root: Path, name: str, limit: int) -> bytes:
    try:
        with open(root / name, "rb") as file:
            data = file.read(limit + 1)
    except FileNotFoundError:
        raise Refused(f"{name} is not in the folder.") from None
    except OSError:
        raise Refused(f"{name} cannot be read.") from None
    if len(data) > limit:
        raise Refused(f"{name} is larger than a file of that name can be.")
    return data


def _read_json(root: Path, name: str) -> dict[str, Any]:
    data = _bytes_in(root, name, _MANIFEST_BYTES)
    try:
        manifest = json.loads(data)
    except (ValueError, RecursionError):
        raise Refused(f"{name} is not a manifest the app can read.") from None
    if not isinstance(manifest, dict):
        raise Refused(f"{name} is not a manifest the app can read.")
    return manifest


def _builds(manifest: dict[str, Any], name: str,
            version: str) -> list[tuple[str, list[tuple[Any, Any]]]]:
    """Each build of *manifest* as its chip and its parts, each part a file name and an offset
    as the manifest has them."""
    if manifest.get("name") != _MANIFEST_NAME:
        raise Refused(f"{name} is not a manifest of the Quartermaster node firmware.")
    if manifest.get("version") != version:
        raise Refused(f"{name} is of another version than {version}, the one this app knows "
                      "the checksums of.")
    builds = manifest.get("builds")
    if not isinstance(builds, list) or not builds:
        raise Refused(f"{name} names no build.")
    found: list[tuple[str, list[tuple[Any, Any]]]] = []
    for build in builds:
        family = build.get("chipFamily") if isinstance(build, dict) else None
        chip = _CHIP_OF_FAMILY.get(family) if isinstance(family, str) else None
        parts = build.get("parts") if isinstance(build, dict) else None
        if chip is None or not isinstance(parts, list) or any(c == chip for c, _ in found):
            raise Refused(f"{name} has a build the app cannot place.")
        found.append((chip, [_part(part) for part in parts]))
    return found


def _part(part: Any) -> tuple[Any, Any]:
    """A part as its file name and offset. An offset that is no whole number, False and 0.0
    included, is None, which equals no offset the app expects."""
    if not isinstance(part, dict):
        return (None, None)
    offset = part.get("offset")
    return (part.get("path"), offset if type(offset) is int else None)
