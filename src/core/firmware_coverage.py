"""Verify pinned payloads for shipped firmware profiles without fetching files."""

import re

from src.core import downloads, firmware_artifact, flash_core, profile_loader
from src.core.resources import resource_path
from src.core.storage import paths


def _payload_pins(profile: dict) -> dict[str, str]:
    """The complete set of cache names and hashes a fixed definition can prove offline."""
    params = profile["resolver_params"]
    assets = params["assets"]
    chips = {board["chip"] for board in profile_loader.list_boards(profile)}
    if not assets or not chips or not chips.issubset({asset["chip"] for asset in assets}):
        return {}
    core_id = profile.get("core_id") or profile["id"]
    files = [(flash_core.kept_name(asset), asset) for asset in assets]
    folder = ""
    if any(asset.get("bundle") for asset in assets):
        if not all(asset.get("bundle") is True for asset in assets):
            return {}
        folder = flash_core._safe_cache_name(f"{core_id}_bundle") + "/"
    elif profile.get("image_model") == flash_core.IMAGE_MULTI:
        support = profile.get("support_files") or {}
        if support.get("source") != "pinned" or not support.get("pinned_files"):
            return {}
        for name, info in support["pinned_files"].items():
            files.append((flash_core._safe_cache_name(f"{core_id}_{name}"), info))
    elif (profile.get("image_model") != flash_core.IMAGE_MERGED
          or not all(asset.get("merged") is True for asset in assets)):
        return {}
    pins = {}
    for name, info in files:
        source = params["url_sources"].get(info.get("source"))
        pin = info.get("sha256", "")
        if (not isinstance(source, str) or not source.strip() or profile_loader.not_fixed(source)
                or not re.fullmatch("[0-9a-fA-F]{64}", pin) or folder + name in pins):
            return {}
        pins[folder + name] = pin.lower()
    return pins


def _payload_status(profile: dict) -> tuple[str, str]:
    missing = profile_loader.why_no_file(profile)
    if missing:
        return ("Staged" if missing.reason == profile_loader.NOT_FIXED else "Unverified",
                missing.reason)
    if profile.get("resolver") != "pinned_release":
        return "Unverified", "This definition does not pin a complete set of files."
    pins = _payload_pins(profile)
    if not pins:
        return "Unverified", "The file list or its SHA-256 checksums are incomplete."

    # The usual cache lookup creates the folder and can repair interrupted downloads.
    home = paths.root()
    try:
        for name, pin in pins.items():
            relative = "downloads/" + name
            firmware_artifact._assert_no_symlink_ancestors(home, relative)
            size = (home / relative).lstat().st_size
            if not size:
                return "Unverified", "A required file is empty."
            record = firmware_artifact.FileRecord(relative, size, pin)
            firmware_artifact._read_regular_file(home, record, retain=False,
                                                 max_bytes=downloads.MOST_FILE_BYTES)
    except (OSError, firmware_artifact.FirmwareArtifactError):
        return "Unverified", "A required file is missing, unreadable or failed verification."
    return "Verified offline", "Every required file matches its pinned SHA-256 checksum."


def offline_coverage() -> list[dict]:
    rows = []
    for path in sorted(resource_path("src", "config", "profiles").glob("*.json")):
        try:
            profile = profile_loader.load_rich(path)
            name = profile["name"]
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Missing profile name")
            status, reason = _payload_status(profile)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            name = path.stem
            status, reason = "Unverified", "This definition could not be read."
        rows.append({"id": path.stem, "name": name, "status": status, "reason": reason})
    return rows
