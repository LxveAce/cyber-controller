"""Review local builds against pinned images. No device access or installation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from src.core import firmware_artifact, profile_loader
from src.core.esp_image_semantics import (
    ESP_PARTITION_TABLE_OFFSET,
    ESP_PARTITION_TABLE_SIZE,
    SemanticValidationError,
    parse_binary_partition_table,
)
from src.core.firmware_file import SLOT_DATA_BYTES
from src.core.resources import resource_path

#: The profile's key in ``flash_core.PROFILES``.
PROFILE_ID = "quartermaster-node"
MANIFEST_FIRST = "manifest-first.json"
MANIFEST_UPDATE = "manifest-update.json"

FIRST_INSTALL_NOTE = ("First install writes the whole image from address 0 and erases settings. "
                      "The node loses its light, country and hub settings. A hub also loses "
                      "its wireless nodes.")
UPDATE_NOT_OFFERED = ("Keeping settings requires a matching board chip and partition layout. "
                      "This folder check has no board report.")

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


@dataclass(frozen=True, slots=True)
class BoardReport:
    """Board identity and the raw partition table supplied by the device service."""

    board_id: str
    chip: str
    table: bytes | None


@dataclass(frozen=True, slots=True)
class Part:
    file: str
    offset: int
    sha256: str
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class Handoff:
    """A read-only snapshot for one reviewed choice. It grants no permission to write."""

    review_id: str
    mode: Literal["first", "preserve"]
    board_id: str
    chip: str
    version: str
    build_sha256: str
    layout_sha256: str
    app_sha256: str
    parts: tuple[Part, ...]

    def post_restart(self, board: BoardReport | None, *, version: str | None = None,
                     app_sha256: str | None = None) -> str:
        """Compare a fresh report to this choice without inferring installation success."""
        if board is None:
            return "unknown"
        if (board.board_id, board.chip) != (self.board_id, self.chip):
            return "mismatch"
        if ((version and version != self.version)
                or (board.table and hashlib.sha256(board.table).hexdigest() != self.layout_sha256)
                or (app_sha256 and app_sha256 != self.app_sha256)):
            return "mismatch"
        return "match" if board.table and version and app_sha256 else "unknown"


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
        "installation": "The flash list offers first install. This panel only checks files.",
        "verification": "The flash path checks the downloaded image's SHA-256 before writing. "
                        "A matching file does not prove that a board was flashed.",
        "return_to_service": "After flashing, reconnect the node and check its reported firmware "
                             "and settings. Return to service is not verified here.",
    }


def read_manifest(folder: str | Path, *, board: BoardReport | None = None) -> dict[str, Any]:
    """Review both modes together. A folder alone supplies no board evidence."""
    review, _ = _review(Path(folder), board)
    return review


def handoff(folder: str | Path, review_id: str, *, board: BoardReport,
            confirm_erase: bool = False) -> Handoff:
    """Resolve the exact choice again and return its bytes, never a path to reopen."""
    _, choices = _review(Path(folder), board)
    for choice in choices:
        if choice.review_id != review_id:
            continue
        if choice.mode == "first" and confirm_erase is not True:
            raise Refused("Confirm that first install will erase settings.")
        return choice
    raise Refused("The board, layout or build no longer matches. Review the files again.")


def _review(root: Path, board: BoardReport | None) -> tuple[dict[str, Any], list[Handoff]]:
    pins = offered()
    version = pins["version"]
    by_chip = {build["chip"]: build for build in pins["builds"]}
    first, first_hash = _manifest(root, MANIFEST_FIRST, version)
    updates, update_hash = _manifest(root, MANIFEST_UPDATE, version)
    if not updates.keys() <= first.keys():
        raise Refused(f"{MANIFEST_UPDATE} names a chip without a first-install build.")

    reported_layout = hashlib.sha256(board.table).hexdigest() if board and board.table else None
    choices = []
    first_rows = []
    update_rows = []
    for chip, declared in first.items():
        build = by_chip.get(chip)
        if build is None:
            raise Refused(f"{MANIFEST_FIRST} has a {chip} build, and the app pins none.")
        name = build["file"]
        _check_parts(declared, [(name, 0, build["sha256"])], MANIFEST_FIRST)
        image = _verified_part(root, name, 0, build["sha256"])
        table = image.data[ESP_PARTITION_TABLE_OFFSET:
                           ESP_PARTITION_TABLE_OFFSET + ESP_PARTITION_TABLE_SIZE]
        layout = hashlib.sha256(table).hexdigest()
        app_hash = hashlib.sha256(image.data[_APP_AT:]).hexdigest()
        why = ""
        if board is None or not board.board_id.strip():
            why = "No board identity was reported."
        elif board.chip != chip:
            why = "The reported chip differs from this build."

        modes = [("first", (image,), why)]
        if chip in updates:
            _check_layout(image.data)
            app = name.removesuffix(".bin") + "-app.bin"
            blank_hash = hashlib.sha256(b"\xff" * SLOT_DATA_BYTES).hexdigest()
            expected = [(app, _APP_AT, app_hash), (_OTADATA_FILE, _OTADATA_AT, blank_hash)]
            _check_parts(updates[chip], expected, MANIFEST_UPDATE)
            parts = tuple(_verified_part(root, *part) for part in expected)
            if not why and reported_layout != layout:
                why = "The board partition layout is missing or differs from this build."
            modes.append(("preserve", parts, why))

        for mode, parts, reason in modes:
            review_id = None
            if board is not None and not reason:
                identity = [first_hash, update_hash, board.board_id, reported_layout,
                            chip, version, mode, image.sha256, layout,
                            [(part.file, part.offset, part.sha256) for part in parts]]
                review_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                choices.append(Handoff(review_id, mode, board.board_id, chip, version,
                                       image.sha256, layout, app_hash, parts))
            row = {
                "chip": chip, "mode": mode, "erases_settings": mode == "first",
                "review_id": review_id, "why": reason, "build_sha256": image.sha256,
                "layout_sha256": layout, "app_sha256": app_hash,
                "parts": [{"file": part.file, "offset": part.offset, "bytes": len(part.data),
                           "sha256": part.sha256} for part in parts],
            }
            if mode == "first":
                row.update(file=name, path=str(root / name), offset=build["offset"],
                           bytes=len(image.data), sha256=image.sha256)
                first_rows.append(row)
            else:
                update_rows.append(row)

    available = any(row["review_id"] for row in update_rows)
    if not update_rows:
        reason = "No update manifest was supplied."
    elif board is None:
        reason = UPDATE_NOT_OFFERED
    else:
        reason = next((row["why"] for row in update_rows if row["chip"] == board.chip),
                      "No update matches the reported chip.")
    verification = "The first-install files match the pinned SHA-256 values."
    if update_rows:
        verification += " The update apps match those images and the slot data is blank."
    return {
        "name": pins["name"], "version": version, "first": first_rows,
        "provenance": pins["provenance"], "verification": verification,
        "first_install_note": FIRST_INSTALL_NOTE,
        "update": {"chips": list(updates), "offered": available, "why": reason,
                   "builds": update_rows},
    }, choices


def _check_layout(data: bytes) -> None:
    try:
        partitions = parse_binary_partition_table(data, flash_size_bytes=_FLASH_BYTES)
    except SemanticValidationError:
        raise Refused("The pinned image has no valid partition layout.") from None
    apps = [p for p in partitions if p.type == 0 and p.subtype == 0x10]
    slots = [p for p in partitions if p.type == 1 and p.subtype == 0]
    if (len(apps) != 1 or apps[0].offset != _APP_AT
            or not 0 < len(data) - _APP_AT <= apps[0].size
            or len(slots) != 1 or slots[0].offset != _OTADATA_AT
            or slots[0].size != SLOT_DATA_BYTES
            or any(p.type == 0 and p.subtype == 0 for p in partitions)
            or not any(p.type == 1 and p.subtype == 2 for p in partitions)):
        raise Refused("The partition layout does not support this settings-preserving update.")


def _verified_part(root: Path, name: str, offset: int, expected: str) -> Part:
    try:
        data = firmware_artifact.read_build_file(root, name, _FLASH_BYTES)
    except FileNotFoundError:
        raise Refused(f"{name} is not in the folder.") from None
    except (OSError, firmware_artifact.FirmwareArtifactError):
        raise Refused(f"{name} cannot be read safely.") from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise Refused(f"{name} does not match the pinned build. Its SHA-256 differs.")
    return Part(name, offset, expected, data)


def _manifest(root: Path, name: str, version: str) -> tuple[dict[str, list], str]:
    try:
        raw = firmware_artifact.read_build_file(root, name, _MANIFEST_BYTES)
        manifest = firmware_artifact.decode_build_manifest(raw, name)
    except FileNotFoundError:
        if name == MANIFEST_UPDATE:
            return {}, ""
        raise Refused(f"{name} is not in the folder.") from None
    except (OSError, firmware_artifact.FirmwareArtifactError):
        raise Refused(f"{name} is not a manifest the app can read.") from None
    if manifest.get("name") != _MANIFEST_NAME or manifest.get("version") != version:
        raise Refused(f"{name} does not match the pinned firmware and version {version}.")
    builds = manifest.get("builds")
    if not isinstance(builds, list) or not builds:
        raise Refused(f"{name} names no build.")
    found = {}
    for build in builds:
        family = build.get("chipFamily") if isinstance(build, dict) else None
        chip = _CHIP_OF_FAMILY.get(family) if isinstance(family, str) else None
        parts = build.get("parts") if isinstance(build, dict) else None
        if chip is None or not isinstance(parts, list) or chip in found:
            raise Refused(f"{name} has a build the app cannot place.")
        found[chip] = parts
    return found, hashlib.sha256(raw).hexdigest()


def _check_parts(parts: list, expected: list[tuple[str, int, str]], manifest: str) -> None:
    if len(parts) != len(expected):
        raise Refused(f"{manifest} has the wrong number of files for a build.")
    for part, (name, offset, digest) in zip(parts, expected):
        if (not isinstance(part, dict) or part.get("path") != name
                or type(part.get("offset")) is not int or part["offset"] != offset):
            raise Refused(f"{manifest} must name {name} at {offset:#x}.")
        if part.get("sha256", digest) != digest:
            raise Refused(f"{manifest} gives the wrong SHA-256 for {name}.")
