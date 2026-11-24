"""Board-first flash data layer — the board->firmware index + an HONEST per-pair badge.

FlashTab today is firmware-first: a flat list of ~50 firmwares that assumes you already know which
one fits the board you plugged in. Board-first inverts that — pick your hardware, see only the
firmware that runs on it, each row badged with the truth about whether CC can flash it right now.
This module is the DATA half (Atlas owns it); FlashTab (Spade) is the chrome that renders it.

Two pieces:

- :func:`badge_for` — a PURE function ``(profile, board) -> BadgeResult`` deriving one honest badge
  from facts already in the profile + a few small, source-grounded exception constants. It never
  over-promises: ✅ ``PROVEN`` is reserved for owner-HIL-confirmed pairs (the allowlist is EMPTY
  today and fills in the W5 bench audit); a backend merely existing is at most ⚠️ ``EXPERIMENTAL``.
- :func:`build_board_index` — the inverse join over every profile's ``boards[]``: a
  ``(board_name, chip) -> [variant records]`` map, each variant carrying its badge.

The badge is a property of the (board, firmware) **pair**, not the firmware: one profile can flash
one board over esptool and another over uf2 (CatSniffer, WHAD ButteRFly), so :func:`badge_for`
resolves the board's effective backend before badging.

Honesty is the whole point. This is a static UI hint; the flash engine remains the authoritative gate
(it resolves releases at flash time and hard-aborts a staged/source-only profile regardless of what
badge the UI showed).
"""
from __future__ import annotations

import functools
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from src.core import flash_backends, profile_loader, qflipper_tool
from src.core.backends import adb_backend, rtl8720_backend
from src.core.flash_backends import BACKENDS, Backend
from src.core.flash_engine import FirmwareProfile
from src.core.resources import resource_path

PROFILES_DIR = resource_path("src", "config", "profiles")


class Badge(Enum):
    """One honest flash-readiness badge for a (board, firmware) pair."""

    PROVEN = "proven"              # ✅ owner-HIL-confirmed on this exact board
    EXPERIMENTAL = "experimental"  # ⚠️ bundled backend + a real binary, not yet HIL-confirmed
    NEEDS_TOOL = "needs_tool"      # 🔒 flashing needs an external tool CC does not bundle
    SOURCE_ONLY = "source_only"    # ⛔ no prebuilt binary (source-first / staged / no image)


BADGE_EMOJI: dict[Badge, str] = {
    Badge.PROVEN: "✅",
    Badge.EXPERIMENTAL: "⚠️",
    Badge.NEEDS_TOOL: "🔒",
    Badge.SOURCE_ONLY: "⛔",
}

# ── source-grounded exception constants (see the reform spec for each provenance) ────────────────

#: ✅ owner-HIL-confirmed (profile_id, board_name) pairs. EMPTY today — the W5 per-board bench audit
#: fills it one confirmed pair at a time. A backend existing or a "HARDWARE-VALIDATED" profile tag
#: does NOT earn ✅; the owner physically flashing the pair does.
HIL_PROVEN: frozenset[tuple[str, str]] = frozenset()

#: on_error=source_only_empty profiles whose NOTES confirm real shipped release binaries (assets
#: verified live) — the exception that keeps them ⚠️ instead of ⛔. poseidon pins the SHA-256 of its
#: release image, which only a shipped binary can have.
CONFIRMED_BINARY_FALLBACK: frozenset[str] = frozenset({"m5gotchi", "porkchop", "poseidon"})

#: Unpublished / placeholder-pinned profiles the flash core hard-aborts as STAGED (an unresolved
#: "<commit>"/"<pinned-sha>" ref → the URL 404s). flash_core.py's staged guard names bluestress.
STAGED_UNPUBLISHED: frozenset[str] = frozenset({"bluestress"})

#: Profiles that resolve to NO flashable image: a download directory INDEX (kali_arm) or a
#: git-clone/install-script overlay with zero image assets (raspyjack). Per their notes.
NO_FLASHABLE_IMAGE: frozenset[str] = frozenset({"kali_arm", "raspyjack"})

#: Flash backend -> the external tool the user must install. CC does NOT bundle these. esptool
#: (frozen into the exe), uf2 (drag-drop) and sd (built-in imaging) need no third-party tool.
BACKEND_TOOL: dict[str, str] = {name: backend.tool for name, backend in BACKENDS.items()
                                if backend.tool}


@dataclass
class BadgeResult:
    """A badge plus a plain-language reason (and the tool name when ``NEEDS_TOOL``)."""

    badge: Badge
    reason: str
    external_tool: str = ""

    @property
    def emoji(self) -> str:
        return BADGE_EMOJI[self.badge]


def _effective_backend(profile: dict[str, Any], board: dict[str, Any] | None) -> str:
    """The backend that flashes THIS board: a per-board override wins over the profile default
    (esptool), because one profile can flash different boards over different backends."""
    be = (board or {}).get("backend") or profile.get("backend") or "esptool"
    return str(be).strip().lower()


def _source_only_reason(pid: str, profile: dict[str, Any]) -> str | None:
    """A plain reason string if this profile has no prebuilt binary to flash, else None."""
    if pid in STAGED_UNPUBLISHED:
        return "The firmware is not published yet, so there is nothing to download."
    if pid in NO_FLASHABLE_IMAGE:
        return "no flashable image — the source is a directory index / install-script overlay"
    on_error = (profile.get("resolver_params") or {}).get("on_error")
    if on_error == "source_only_empty" and pid not in CONFIRMED_BINARY_FALLBACK:
        return "The project publishes source code only, so there is no firmware file to flash."
    return None


def badge_for(profile: dict[str, Any], board: dict[str, Any] | None = None) -> BadgeResult:
    """Derive the honest flash badge for a (profile, board) pair.

    Precedence, first match wins: ✅ owner-HIL → ⛔ source-only (no binary at all) → 🔒 needs an
    external tool → ⚠️ experimental (bundled backend + a real binary, unverified). *board* is a
    single entry from ``profile['boards']``; pass None to badge the profile's first board's context.
    """
    pid = str(profile.get("id") or "")
    pid_n = pid.replace("-", "_").lower()   # ids vary hyphen/underscore (kali-arm vs kali_arm)
    board_name = str((board or {}).get("name") or "")

    if (pid_n, board_name) in HIL_PROVEN:
        return BadgeResult(Badge.PROVEN, "owner HIL-confirmed this firmware on this board")

    reason = _source_only_reason(pid_n, profile)
    if reason is not None:
        return BadgeResult(Badge.SOURCE_ONLY, reason)

    be = _effective_backend(profile, board)
    if be in BACKEND_TOOL:
        tool = BACKEND_TOOL[be]
        return BadgeResult(Badge.NEEDS_TOOL, f"needs {tool} (backend {be}, not bundled)",
                           external_tool=tool)

    return BadgeResult(Badge.EXPERIMENTAL,
                       f"bundled backend ({be}) + a release binary, not yet HIL-confirmed")


#: Backends the workspace flash route drives end to end -> the label a flashable row shows. Every
#: other backend has no working path from the workspace, whatever is installed.
WORKSPACE_BACKENDS: dict[str, str] = {name: backend.label for name, backend in BACKENDS.items()
                                      if backend.offered}

NO_QFLIPPER = ("Needs qFlipper, which is not installed. Get it from the Flipper Zero card on the "
               "Dashboard.")
NO_QFLIPPER_CLI = ("Needs qFlipper-cli, which was not found on this computer. The qFlipper app "
                   "with a window is here, and it can install the package by hand.")
YOUR_FILE = ("Needs a firmware file from this computer. It is flashed as a file of your own, not "
             "from this list.")
NO_IMAGE = ("The app has no single image of this firmware to write, so there is nothing to "
            "flash.")
SD_CARD = "Writing SD card images is not available in the workspace yet."
OWN_FLOW = "Not flashed from this list. Use the Orbic / rayhunter card on the Dashboard."

#: The backends that are not offered and have words of their own: the kind of reason, and the words.
_NOT_IN_WORKSPACE: dict[str, tuple[str, str]] = {
    "sd": ("sd card", SD_CARD),
    "sd-image": ("sd card", SD_CARD),
    "adb": ("own flow", OWN_FLOW),
}

#: What a row's file comes from, by the profile's resolver. Any other resolver finds none.
_FILE_OF: dict[str, str] = {"github_release": "release", "pinned_release": "pinned",
                            "local": "yours"}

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


def workspace_flash_reason(profile: dict[str, Any], installed: Callable[[str], bool]) -> str:
    """Why the workspace cannot flash *profile* on this machine, in plain words. Empty when it can.

    This is the one capability check behind the firmware list. *installed* answers whether a
    backend's external tool is present (:func:`tool_installed` for the real machine). A profile
    that can find no file of its release says so first, whatever flashes it.
    """
    backend = _effective_backend(profile, None)
    return _why_not(profile, backend, _record(backend), installed)[1]


def _record(backend: str) -> Backend:
    """The record of *backend*. A name the app has none for is its own label and tool."""
    return BACKENDS.get(backend) or Backend(backend, backend)


def _why_not(profile: dict[str, Any], backend: str, record: Backend,
             installed: Callable[[str], bool]) -> tuple[str, str, str]:
    """Why the workspace cannot flash *profile* here: the kind of reason, as one of the words a
    row's ``why`` takes, the reason in plain words, and the key of the profile it is about where
    the profile can find no file. Three empty texts when it can be flashed."""
    no_file = profile_loader.why_no_file(profile)
    if no_file:
        why = "not published" if no_file.reason == profile_loader.NOT_FIXED else "no file"
        return why, no_file.reason, no_file.key
    pid = str(profile.get("id") or "").replace("-", "_").lower()
    if pid in NO_FLASHABLE_IMAGE:
        return "no image", NO_IMAGE, ""
    if not record.offered:
        why, reason = _NOT_IN_WORKSPACE.get(backend, ("not shown", _not_shown(record)))
        return why, reason, ""
    reason = _source_only_reason(pid, profile)
    if reason is not None:
        return "source only", reason, ""
    if profile.get("resolver") == "local":
        return "your file", YOUR_FILE, ""
    if record.tool and not installed(backend):
        return "no tool", _not_found(backend, record), ""
    return "", "", ""


def _not_shown(record: Backend) -> str:
    # Of the backends that are not offered, the UF2 copy alone has no tool to name.
    how = record.tool or "a copy to a UF2 drive"
    return (f"No board has shown this firmware flashed with {how} yet, so the workspace does not "
            "offer it. The app can get its file and the command ready.")


def _not_found(backend: str, record: Backend) -> str:
    if backend != "qflipper":
        return f"Needs {record.tool}, which was not found on this computer."
    return NO_QFLIPPER_CLI if qflipper_tool.find_qflipper().gui else NO_QFLIPPER


# Groups of the list, in the order a page shows them. A profile goes to the first group whose
# words its display name holds. This decides how the list reads, never what is flashed.
_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Wi-Fi / BLE multitools", ("marauder", "ghost", "bruce", "esp32-div", "halehound", "nemo",
                                "t-rex", "esp-at", "poseidon")),
    ("Wardriving", ("wardriver", "wardrive")),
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
    #: The kind of that reason: "no file", "not published", "source only", "no image",
    #: "sd card", "own flow", "not shown", "your file" or "no tool". Empty when it can be flashed.
    why: str
    #: Where the profile is wrong, as ``resolver_params.api_url``, when it can find no file.
    key: str
    #: The tool a person installs for its backend, in words. Empty where none is needed.
    tool: str
    #: Whether that tool was found. None where no tool is needed.
    tool_found: bool | None
    #: Where its file comes from: "release", "pinned", "yours" or "none".
    file: str
    #: Each board of the profile, as ``{"name", "chip"}``.
    boards: tuple[dict[str, str], ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def profiles() -> dict[str, Path]:
    """Every firmware profile of the app, from the name a person sees to its file.

    A file that cannot be read is listed under its file name, so that a flash of it says why.
    """
    found: dict[str, Path] = {}
    for path in sorted(PROFILES_DIR.glob("*.json")):
        try:
            name = FirmwareProfile.from_file(path).name or path.stem
        except Exception:  # noqa: BLE001 - a broken file is still listed
            name = path.stem
        found[name] = path
    return found


def _row(name: str, path: Path, installed: Callable[[str], bool]) -> Row:
    profile = profile_loader.load_rich(path)
    backend = _effective_backend(profile, None)
    record = _record(backend)
    why, reason, key = _why_not(profile, backend, record, installed)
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
        tool_found=installed(backend) if record.tool else None,
        file="none" if why in _NO_FILE else _FILE_OF.get(str(profile.get("resolver")), "none"),
        boards=tuple({"name": str(board.get("name") or ""), "chip": str(board.get("chip") or "")}
                     for board in profile_loader.list_boards(profile) if isinstance(board, dict)),
    )


def rows(installed: Callable[[str], bool] | None = None) -> list[Row]:
    """The firmware list: a row for every profile, sorted by group and then by name.

    *installed* answers whether a backend's tool is on this computer. It is :func:`tool_installed`
    when not given, looked up when the list is made, and asked once a backend.
    """
    asked = functools.cache(installed or tool_installed)
    made = [_row(name, path, asked) for name, path in profiles().items()]
    made.sort(key=lambda row: (CATEGORIES.index(row.cat), row.name.lower()))
    return made


def categories(listing: list[Row]) -> list[str]:
    """The groups that *listing* uses, in the order a page shows them."""
    return [cat for cat in CATEGORIES if any(row.cat == cat for row in listing)]


def _profiles_dir() -> Path:
    """``src/config/profiles`` relative to this module."""
    return Path(__file__).resolve().parent.parent / "config" / "profiles"


def build_board_index(profiles_dir: str | Path | None = None) -> dict[tuple[str, str], list[dict]]:
    """Inverse-join every profile's ``boards[]`` into a board-keyed index.

    Returns ``{(board_name, chip): [variant, ...]}`` where each variant is
    ``{firmware, profile_id, backend, badge, badge_emoji, reason, external_tool}``. The same
    board named across several profiles collapses to one key with one variant per profile.
    """
    root = Path(profiles_dir) if profiles_dir else _profiles_dir()
    index: dict[tuple[str, str], list[dict]] = {}
    for path in sorted(root.glob("*.json")):
        profile = profile_loader.load_rich(path)
        pid = str(profile.get("id") or path.stem)
        firmware = str(profile.get("name") or pid)
        for board in profile_loader.list_boards(profile):
            key = (str(board.get("name") or ""), str(board.get("chip") or ""))
            res = badge_for(profile, board)
            index.setdefault(key, []).append({
                "firmware": firmware,
                "profile_id": pid,
                "backend": _effective_backend(profile, board),
                "badge": res.badge,
                "badge_emoji": res.emoji,
                "reason": res.reason,
                "external_tool": res.external_tool,
            })
    return index
