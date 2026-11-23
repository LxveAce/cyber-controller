"""Profile loader — reconcile the rich firmware-profile JSON schema with the
hardware-validated flash core.

The shipped ``src/config/profiles/*.json`` use a rich schema:

    {"id", "name", "description", "backend", "protocol",
     "boards": [{"name","chip","flash_size","flash_mode","flash_freq",...}],
     "default_baud", "firmware_urls": {"latest": "..."}, ...}

The flat ``flash_engine.FirmwareProfile`` dataclass only understood
``{name,board,backend,files,baud,chip,erase_first,extra_args}`` — so loading a
shipped profile dropped EVERY rich key (the keys don't intersect) and produced an
esptool ``write_flash`` with **zero** address/binary pairs (a silently broken flash).

This module is the adapter. It maps a JSON profile ``id`` to a concrete
:mod:`src.core.flash_core` profile (which already encodes the correct per-board
variant selection, merged-vs-multi image model, and per-chip bootloader offsets,
including the ESP32-C5 0x2000 gotcha) and exposes helpers the flash engine uses to
select a chip and resolve the download URL.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, NamedTuple

log = logging.getLogger(__name__)

# JSON profile id -> flash_core PROFILES key. (The flash core keys differ in a few
# cases: ghost_esp->ghostesp, esp32_div->esp32-div, minigotchi->minigotchi-v3,
# flipper_momentum->momentum, flipper_unleashed->unleashed, *_*->*-*.)
CORE_ID_MAP: dict[str, str] = {
    "marauder": "marauder",
    "esp32_div": "esp32-div",
    "bruce": "bruce",
    "ghost_esp": "ghostesp",
    "halehound": "halehound",
    "meshtastic": "meshtastic",
    "flock_you": "flock-you",
    "oui_spy": "oui-spy",
    "sky_spy": "sky-spy",
    "airtag_scanner": "airtag-scanner",
    "cyt_ng": "cyt-ng",
    "rtl8720": "rtl8720",
    "bluejammer_esp32": "bluejammer-esp32",
    "bluejammer_bw16": "bluejammer-bw16",
    "minigotchi": "minigotchi-v3",
    "flipper_momentum": "momentum",
    "flipper_unleashed": "unleashed",
    "flipper_roguemaster": "roguemaster",
    # ids that are already canonical / new profiles map to themselves; unknown -> custom
}


def core_id_for(json_id: str) -> str:
    """Return the flash_core profile id for a JSON profile id (defaults to itself,
    then to 'custom' for a truly unknown local .bin profile)."""
    if not json_id:
        return "custom"
    return CORE_ID_MAP.get(json_id, json_id)


def load_rich(path: str | Path) -> dict[str, Any]:
    """Load the full rich profile JSON dict (nothing dropped)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def list_boards(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the profile's board list (rich schema), or an empty list."""
    boards = data.get("boards")
    return boards if isinstance(boards, list) else []


def select_board(data: dict[str, Any], board_name: str | None = None) -> dict[str, Any] | None:
    """Pick a board entry by name, else the first board, else None."""
    boards = list_boards(data)
    if not boards:
        return None
    if board_name:
        for b in boards:
            if b.get("name") == board_name:
                return b
    return boards[0]


def select_chip(data: dict[str, Any], requested_chip: str | None = None, board_name: str | None = None) -> str:
    """Resolve the esptool chip id for a flash.

    Precedence: explicit *requested_chip* > the chosen board's ``chip`` >
    ``"auto"`` (which signals the engine to run chip detection).
    """
    if requested_chip:
        return requested_chip
    # Multi-chip profile with no specific board chosen: DON'T pin the first board's chip — return
    # "auto" so the engine runs chip detection. Otherwise a profile whose boards span chips (e.g.
    # m5stick_nemo: M5StickC Plus2 = esp32, M5Cardputer/M5Stick-S3 = esp32s3; or marauder's esp32/
    # s2/s3/c5 boards) pins the FIRST board's chip and sends the wrong --chip to every other board,
    # which esptool aborts on. Single-chip profiles keep their chip (no needless detection round-trip).
    if not board_name:
        chips = {str(b.get("chip")) for b in (data.get("boards") or []) if b.get("chip")}
        if len(chips) > 1:
            return "auto"
    board = select_board(data, board_name)
    if board and board.get("chip"):
        return str(board["chip"])
    return "auto"


def default_baud(data: dict[str, Any]) -> int:
    """Resolve the device's serial-MONITOR baud (profile ``default_baud`` key; e.g. 115200 for
    Marauder), defaulting to 921600. Distinct from the flash baud, which flash_engine derives
    from ``flash_baud``/``baud``."""
    try:
        return int(data.get("default_baud") or 921600)
    except (TypeError, ValueError):
        return 921600


def expected_sha256(data: dict[str, Any], version: str = "latest") -> str | None:
    """Return a pinned SHA-256 for a firmware version, if the profile declares one.

    Looked up under ``firmware_sha256: {version: hex}`` or a per-url ``sha256`` map.
    Returning None means 'not pinned' (the vault will warn but not block).
    """
    pins = data.get("firmware_sha256")
    if isinstance(pins, dict):
        val = pins.get(version) or pins.get("latest")
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return None


def firmware_url(data: dict[str, Any], version: str = "latest") -> str | None:
    """Resolve the firmware download URL for a version from ``firmware_urls``."""
    urls = data.get("firmware_urls")
    if isinstance(urls, dict):
        return urls.get(version) or urls.get("latest")
    return None


#: The keys of a profile that are words for people. They can stand at any place.
FOR_PEOPLE = frozenset({"name", "description", "note"})

#: The keys the code reads at each place of a profile where the shipped ones have keys.
#: ``github_release`` and ``pinned_release`` are ``resolver_params`` under each resolver, and a
#: ``pinned asset`` is one of ``resolver_params.assets`` under the second. A table of data (a chip
#: table, ``label_map``, ``zip_member_map``, ``url_sources``, ``pinned_files``, ``firmware_urls``)
#: is no place, and neither is a board: their keys are the profile's own data.
KEYS_READ: dict[str, frozenset[str]] = {
    "profile": frozenset({
        "id", "core_id", "label", "repo", "backend", "protocol", "danger", "supports_suicide",
        "image_model", "app_offset", "default_baud", "resolver", "resolver_params",
        "variants_for_chip", "default_variant", "boards", "firmware_urls", "firmware_sha256",
        "support_files", "flash_freq_by_chip", "flash_mode", "bsl_trigger", "nrf_dfu_tool",
        "nrf_dfu_transport", "nrf_dfu_baud", "nrf_dfu_flow_control", "nrf_dfu_pkg_generate"}),
    "github_release": frozenset({
        "api_url", "asset_match", "chip_map", "emit", "on_error", "per_board_zip",
        "chip_zip_boards", "chip_uf2_boards"}),
    "pinned_release": frozenset({"tag", "url_sources", "assets"}),
    "asset_match": frozenset({
        "include_regex", "regex_flags", "include_suffixes", "exclude_substrings", "expand"}),
    "emit": frozenset({
        "label_strategy", "label_map", "label_template", "label_group", "label_suffix_rules",
        "launcher_from_group", "launcher_label_suffix", "offset", "merged", "zip_member",
        "zip_member_ending", "zip_member_map", "flash_method"}),
    "chip_map": frozenset({"strategy", "chip", "source", "rules", "default"}),
    "per_board_zip": frozenset({
        "boards", "zip_template", "offsets", "support_member_templates", "console_image",
        "app_member_template"}),
    "chip_zip_boards": frozenset({
        "zip_regex", "boards_by_chip", "chip_group", "version_group", "asset_name_template",
        "label_template", "zip_name_template", "member_template"}),
    "chip_uf2_boards": frozenset({
        "zip_regex", "boards_by_chip", "chip_group", "version_group", "asset_name_template",
        "label_template", "zip_name_template", "member_template"}),
    "pinned asset": frozenset({"source", "chip", "label", "offset", "merged", "bundle", "sha256"}),
    "support_files": frozenset({
        "source", "raw_base", "branches", "support_dir_by_chip", "bootloader_path",
        "partitions_path", "partitions_offset", "include_boot_app0", "boot_app0_path",
        "boot_app0_offset", "pinned_files", "verify_sha256"}),
    "default_variant": frozenset({"strategy", "prefer", "by_chip"}),
    "nrf_dfu_pkg_generate": frozenset({"hw_version", "sd_req"}),
}

NOT_FIXED = ("The firmware is not published as a fixed version yet, so there is nothing to "
             "download.")
WHICH_FILE = "The app cannot tell which file of the release to download for this firmware."


class NoFile(NamedTuple):
    """Why a profile can find no file of its release, known before anything is fetched."""

    #: Where in the profile that is, as ``resolver_params.api_url``.
    key: str
    #: The sentence for a person.
    reason: str


def not_fixed(value: Any) -> bool:
    """Whether *value*, an address or a SHA-256 of a profile, stands for one still to come: it
    holds a ``<...>``, or it begins with ``verify:``."""
    return isinstance(value, str) and (("<" in value and ">" in value)
                                       or value.startswith("verify:"))


def _chip_map_taken(spec: Any) -> bool:
    """Whether ``flash_core._chip_from_spec`` can go by *spec*: one fixed chip, or rules, each
    a fragment of a file's name and the chip it stands for."""
    if not isinstance(spec, dict):
        return False
    if spec.get("strategy", "fixed") == "fixed":
        return isinstance(spec.get("chip"), str) and spec["chip"] != ""
    rules = spec.get("rules")
    return isinstance(rules, list) and len(rules) > 0 and all(
        isinstance(rule, list) and len(rule) == 2 and all(isinstance(word, str) for word in rule)
        for rule in rules)


def why_no_file(profile: dict[str, Any]) -> NoFile | None:
    """Why *profile* can find no file of its release, or None when its resolver can look for one.

    Nothing is fetched: the profile is read the way its resolver in ``flash_core`` reads it. A
    pinned address or SHA-256 the resolver hands on, and the address of a release, have to be
    fixed. A release of GitHub has to be one release, with a match that is an object holding a
    key the resolver reads, no list of assets, and a chip_map the resolver takes, or none where
    every board is of the ESP32 family. A part the resolver reads that is of another type than
    it takes cannot tell which file either.
    """
    params = profile.get("resolver_params") or {}
    resolver = profile.get("resolver")
    if resolver in ("pinned_release", "github_release") and not isinstance(params, dict):
        return NoFile("resolver_params", WHICH_FILE)
    if resolver == "pinned_release":
        sources = params.get("url_sources") or {}
        assets = params.get("assets") or []
        if not isinstance(sources, dict):
            return NoFile("resolver_params.url_sources", WHICH_FILE)
        if not isinstance(assets, list):
            return NoFile("resolver_params.assets", WHICH_FILE)
        for number, asset in enumerate(assets):
            if not isinstance(asset, dict):
                return NoFile(f"resolver_params.assets[{number}]", WHICH_FILE)
            source = asset.get("source")
            if not_fixed(sources.get(source)):
                return NoFile(f"resolver_params.url_sources.{source}", NOT_FIXED)
            if not_fixed(asset.get("sha256")):
                return NoFile(f"resolver_params.assets[{number}].sha256", NOT_FIXED)
        return None
    if resolver != "github_release":
        return None
    address = params.get("api_url")
    if not_fixed(address):
        return NoFile("resolver_params.api_url", NOT_FIXED)
    match = params.get("asset_match", {})
    if not isinstance(match, dict):
        return NoFile("resolver_params.asset_match", WHICH_FILE)
    # With no key it reads, the resolver takes every .bin of the release.
    if "asset_match" in params and not KEYS_READ["asset_match"] & set(match):
        return NoFile("resolver_params.asset_match", WHICH_FILE)
    if isinstance(params.get("assets"), list):
        return NoFile("resolver_params.assets", WHICH_FILE)
    if str(address or "").rstrip("/").endswith("/releases"):
        return NoFile("resolver_params.api_url", WHICH_FILE)
    if "chip_map" in params:
        if not _chip_map_taken(params["chip_map"]):
            return NoFile("resolver_params.chip_map", WHICH_FILE)
    # With none, the resolver stamps every build esp32, unless it expands the builds itself.
    elif (not match.get("expand") and isinstance(boards := profile.get("boards"), list)
          and any(_of_no_esp32(board) for board in boards)):
        return NoFile("resolver_params.chip_map", WHICH_FILE)
    emit = params.get("emit", {})
    if not isinstance(emit, dict):
        return NoFile("resolver_params.emit", WHICH_FILE)
    if not isinstance(emit.get("zip_member_map", {}), dict):
        return NoFile("resolver_params.emit.zip_member_map", WHICH_FILE)
    if not isinstance(emit.get("zip_member_ending", ""), str):
        return NoFile("resolver_params.emit.zip_member_ending", WHICH_FILE)
    return None


def _of_no_esp32(board: Any) -> bool:
    """Whether *board* names a chip that is not of the ESP32 family."""
    chip = board.get("chip") if isinstance(board, dict) else None
    return isinstance(chip, str) and not chip.startswith("esp32")
