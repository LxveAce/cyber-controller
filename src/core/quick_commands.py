"""Build one-tap Remote buttons from protocol.get_commands() so each command exists on the
firmware. Leave commands requiring arguments to the terminal. Safety levels label dangerous
commands and preserve the user's confirmation choice. No Qt, Flask or serial access.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from src.core import safety
from src.protocols import get_protocol


@dataclass(frozen=True)
class QuickCommand:
    command: str        # the exact string sent to the device (a real protocol command)
    label: str          # human label (the command's description, or the command itself)
    category: str       # grouping category from the protocol
    danger: str         # safety level: "" (safe) | "lab-only" | "illegal-tx"


def _is_one_tap(ci) -> bool:
    """True for an argument-free command: no ``args`` description and no inline ``<placeholder>``."""
    if (getattr(ci, "args", "") or "").strip():
        return False
    return "<" not in getattr(ci, "name", "")


def quick_commands_for(firmware: str) -> List[QuickCommand]:
    """Return protocol commands for one tap, or an empty list for unknown firmware or a missing
    registry. Never raises.
    """
    try:
        proto = get_protocol(firmware)
    except Exception:  # noqa: BLE001 — unknown firmware must degrade to an empty catalog, not crash the page
        return []
    get_commands = getattr(proto, "get_commands", None)
    if not callable(get_commands):
        return []
    try:
        infos = get_commands()
    except Exception:  # noqa: BLE001
        return []
    out: List[QuickCommand] = []
    for ci in infos or []:
        name = getattr(ci, "name", "")
        if not name or not _is_one_tap(ci):
            continue
        out.append(QuickCommand(
            command=name,
            label=(getattr(ci, "description", "") or name),
            category=(getattr(ci, "category", "") or "General"),
            # Descriptions and categories help safety.classify catch dangerous commands with
            # innocuous names.
            danger=safety.classify(name, ci),
        ))
    return out


def grouped_quick_commands(firmware: str) -> List[Tuple[str, List[QuickCommand]]]:
    """`quick_commands_for` grouped by category, preserving first-seen category order."""
    order: List[str] = []
    by_cat: dict[str, List[QuickCommand]] = {}
    for qc in quick_commands_for(firmware):
        if qc.category not in by_cat:
            by_cat[qc.category] = []
            order.append(qc.category)
        by_cat[qc.category].append(qc)
    return [(cat, by_cat[cat]) for cat in order]


# Grouping affects only the Operate grid. Keep every dangerous command under Attack regardless
# of the firmware's category. The safety rules still apply independently.
CANONICAL_GROUPS: Tuple[str, ...] = ("Scanning", "Attack", "Network", "Other")

# Check danger and Attack first when keyword sets overlap.
_ATTACK_WORDS = (
    "deauth", "disassoc", "jam", "beacon", "spam", "flood", "evil", "portal", "attack", "karma",
    "pwn", "rickroll", "badusb", "ducky", "inject", "spoof", "clone", "replay", "bruteforce",
)
_SCAN_WORDS = (
    "scan", "sniff", "list", "find", "probe", "wardrive", "detect", "monitor", "recon", "discover",
    "survey", "search", "capture", "target", "station", "enum", "watch", "analyz",
)
_NETWORK_WORDS = (
    "connect", "join", "ap ", "apstart", "startap", "sta", "dhcp", "dns", "web", "server", "http",
    "telnet", "ping", "ip", "channel", "tcp", "udp", "mac", "hostname", "gateway", "route",
)


def canonical_group(command: str, category: str = "", danger: str = "") -> str:
    """Map a command to one of :data:`CANONICAL_GROUPS`. Dangerous commands (danger truthy) are
    ALWAYS Attack. Otherwise keyword-match command+category: Attack > Scanning > Network > Other."""
    hay = f"{command} {category}".lower()
    if danger:
        return "Attack"
    if any(w in hay for w in _ATTACK_WORDS):
        return "Attack"
    if any(w in hay for w in _SCAN_WORDS):
        return "Scanning"
    if any(w in hay for w in _NETWORK_WORDS):
        return "Network"
    return "Other"


def canonical_grouped_quick_commands(firmware: str) -> List[Tuple[str, List[QuickCommand]]]:
    """`quick_commands_for` folded into the console's canonical buckets, in CANONICAL_GROUPS order.
    Empty buckets are dropped so the grid only shows groups that actually have commands."""
    by_group: dict[str, List[QuickCommand]] = {g: [] for g in CANONICAL_GROUPS}
    for qc in quick_commands_for(firmware):
        by_group[canonical_group(qc.command, qc.category, qc.danger)].append(qc)
    return [(g, by_group[g]) for g in CANONICAL_GROUPS if by_group[g]]
