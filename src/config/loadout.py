"""Loadout — which firmwares/hardware the user uses, driving which tabs/features are shown.

A *loadout* lets the GUI hide features the user won't use ("de-bloat") while keeping everything one click
away in Settings. It is orthogonal to the Simple/Pro dual-depth (which controls *depth* within a shown
feature): ``Full Stack + Pro`` == today's full UI. **Fail-open:** an empty/unconfigured/Full-Stack loadout
shows everything, so a missing or broken config never hides functionality.

This module is pure (no Qt) so it unit-tests without a display. The GUI consumes ``visible_tabs()``
(tab-level de-bloat — see ``main_window.apply_loadout``) and persists the loadout in ``settings.json``
under ``interface.loadout``. Firmware-level filtering (``firmware_visible()`` / ``filter_firmwares()``)
is pure logic that no picker consumes yet: wiring it into the Flash firmware list and the
command-palette firmware entries is a tracked follow-up (the same surface-granularity tradeoff as
the per-sub-tab gating noted in ``TAB_REQUIREMENTS``).
See the internal loadout design notes.
"""

from __future__ import annotations

from typing import Iterable

# Selectable firmwares (ids align with the protocol/profile ids).
FIRMWARES = (
    "marauder", "ghostesp", "bruce", "halehound", "esp32_div",
    "flipper", "meshtastic", "bw16", "bluejammer",
)

HARDWARE = (
    "esp32", "bw16", "flipper", "raspberry_pi", "android_adb", "gps", "usb_os",
)

# Device is the fallback for a hidden startup tab. Settings must stay reachable to restore the layout.
WORKSPACE_TOOLS = (
    "hunt", "operate", "crack", "recon", "ruview", "drive", "scanners", "radio",
    "lora", "alerts", "map", "offline-data", "terminal",
)

# Wi-Fi-scanning ESP32 firmwares (gate the scan/target/broadcast tabs).
_SCANNING_FW = frozenset({"marauder", "ghostesp", "bruce", "halehound", "esp32_div"})

ALWAYS = "*"

# A match on any capability makes a tab visible. Keep each top-level tab available because it
# also contains tools that work without a radio, such as the firmware vault and saved maps.
TAB_REQUIREMENTS: "dict[str, object]" = {
    "DEVICE": ALWAYS,
    "HUNT": ALWAYS,
    "OPERATE": ALWAYS,
    "CRACK": ALWAYS,     # the offline Crack Lab (no radio needed)
    "MAP": ALWAYS,       # Wardrive + Multi-Wardrive + Flock Map (Flock loads a saved map hardware-free)
    "Terminal": ALWAYS,
    "Settings": ALWAYS,
}

# Canonical tab order (matches main_window._tab_registry / nav_model.visible_nav); re-inserts tabs in order.
TAB_ORDER = (
    "DEVICE", "HUNT", "OPERATE", "CRACK", "MAP", "Terminal", "Settings",
)


def default_loadout() -> dict:
    """First-run ESP32 Wi-Fi loadout, still unconfigured."""
    return {"full_stack": False, "configured": False,
            "firmwares": ["marauder"], "hardware": ["esp32"]}


def full_stack_loadout() -> dict:
    """Enable every feature."""
    return {"full_stack": True, "configured": True,
            "firmwares": list(FIRMWARES), "hardware": list(HARDWARE)}


def normalize(loadout: "dict | None") -> dict:
    """Coerce a stored loadout into a clean dict; unknown ids dropped. Fail-open on junk."""
    if not isinstance(loadout, dict):
        return default_loadout()
    # A hand-edited list may be null. Ignore it so an invalid loadout cannot hide the tabs.
    fw_raw = loadout.get("firmwares")
    hw_raw = loadout.get("hardware")
    fw = [f for f in fw_raw if f in FIRMWARES] if isinstance(fw_raw, list) else []
    hw = [h for h in hw_raw if h in HARDWARE] if isinstance(hw_raw, list) else []
    return {
        "full_stack": bool(loadout.get("full_stack", False)),
        "configured": bool(loadout.get("configured", False)),
        "firmwares": fw,
        "hardware": hw,
    }


def _valid_selection(items: object, choices: tuple[str, ...]) -> bool:
    return (isinstance(items, list) and len(items) <= len(choices)
            and all(isinstance(item, str) and item in choices for item in items)
            and len(set(items)) == len(items))


def workspace_loadout(value: object) -> dict:
    """Keep the whole rail for older loadouts without an explicit tool selection."""
    stored = value if isinstance(value, dict) else default_loadout()
    if stored.get("full_stack") is True:
        return {**full_stack_loadout(), "tools": list(WORKSPACE_TOOLS)}
    result = normalize(stored)
    result["full_stack"] = False
    result["configured"] = stored.get("configured") is True
    result["firmwares"] = list(dict.fromkeys(result["firmwares"]))
    result["hardware"] = list(dict.fromkeys(result["hardware"]))
    tools = stored.get("tools")
    if (result["configured"] and stored.get("full_stack") is False
            and tools and _valid_selection(tools, WORKSPACE_TOOLS)):
        result["tools"] = [tool for tool in WORKSPACE_TOOLS if tool in tools]
    else:
        result["tools"] = list(WORKSPACE_TOOLS)
    return result


def parse_workspace_loadout(value: object) -> dict:
    """Reject an incomplete or invalid edit before saving any settings."""
    if (not isinstance(value, dict)
            or value.keys() != {"configured", "full_stack", "firmwares", "hardware", "tools"}
            or type(value["configured"]) is not bool or type(value["full_stack"]) is not bool
            or not _valid_selection(value["firmwares"], FIRMWARES)
            or not _valid_selection(value["hardware"], HARDWARE)
            or not _valid_selection(value["tools"], WORKSPACE_TOOLS)):
        raise ValueError("Invalid workspace loadout")
    return workspace_loadout(value)


def is_full_stack(loadout: "dict | None") -> bool:
    """Show all features for Full Stack, empty or unconfigured loadouts."""
    lo = normalize(loadout)
    if lo["full_stack"] or not lo["configured"]:
        return True
    return not lo["firmwares"] and not lo["hardware"]


def capabilities(loadout: "dict | None") -> "set[str]":
    """Expand a loadout into capability tokens (firmware ids + hardware ids + derived groups)."""
    lo = normalize(loadout)
    caps: "set[str]" = set(lo["firmwares"]) | set(lo["hardware"])
    if _SCANNING_FW & set(lo["firmwares"]):
        caps.add("wifi_scanning")
    return caps


def feature_visible(tab: str, loadout: "dict | None") -> bool:
    """Whether *tab* should be shown for this loadout. Fail-open + core tabs always visible."""
    if is_full_stack(loadout):
        return True
    req = TAB_REQUIREMENTS.get(tab, ALWAYS)
    if req == ALWAYS:
        return True
    return bool(set(req) & capabilities(loadout))


def visible_tabs(loadout: "dict | None") -> "list[str]":
    """The tabs to show, in canonical order."""
    return [t for t in TAB_ORDER if feature_visible(t, loadout)]


def firmware_visible(fw_id: str, loadout: "dict | None") -> bool:
    """Full Stack and unconfigured loadouts allow all firmware. The Flash list and
    command palette don't use this filter.
    """
    if is_full_stack(loadout):
        return True
    return fw_id in set(normalize(loadout)["firmwares"])


def filter_firmwares(fw_ids: "Iterable[str]", loadout: "dict | None") -> "list[str]":
    """Apply firmware_visible in input order."""
    return [f for f in fw_ids if firmware_visible(f, loadout)]
