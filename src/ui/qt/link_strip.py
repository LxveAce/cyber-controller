"""Render relay status and limit bandwidth use from Device.link. Device.apply_link_state
merges the node's link, tier and stats reports. Operate uses that state for the Link
strip, polling interval and stream buttons. These functions need no Qt or I/O.

This is READ-ONLY telemetry — nothing here transmits or drives the relay; it only
describes the link so the operator understands the bandwidth they are working with.
"""
from __future__ import annotations

from dataclasses import dataclass

# Show unknown tier names in grey so new firmware labels remain visible.
_TIER_BADGES: dict[str, tuple[str, str]] = {
    "wifi":   ("Wi-Fi",   "#3fb950"),
    "espnow": ("ESP-NOW", "#d29922"),
    "lora":   ("LoRa",    "#58a6ff"),
}
_MUTED = "#8b949e"
_DOWN = "#f85149"

# LoRa and any link reporting compact mode need slower polling and limits on streaming. A
# compact link can report any tier.
_LOW_BANDWIDTH_TIERS = frozenset({"lora"})

# A 15-second interval keeps status requests from saturating LoRa.
POLL_BASE_MS = 2000
POLL_THROTTLED_MS = 15000

# A relay can go silent without sending DOWN. Allow for the slowest poll before ignoring its
# last tier for streaming and polling decisions.
LINK_STALE_S = 45.0


@dataclass(frozen=True)
class LinkStripView:
    """Hide the strip when the device has reported no link, as with a plain USB target."""

    visible: bool
    text: str
    color: str


def _current_tier(link: dict) -> str:
    """Return the lowercase tier, or '' if unknown. A failover reports the new tier in
    to and leaves the previous tier in the merged dict. Prefer to when the last event
    was a tier change so the badge and bandwidth limits update immediately.
    """
    if link.get("link_event") == "tier" and link.get("to"):
        return str(link["to"]).strip().lower()
    return str(link.get("tier", "")).strip().lower()


def _is_constrained(link: dict) -> bool:
    """Throttle polls and block streams for LoRa or when the firmware reports compact
    framing with mode=compact.
    """
    if not isinstance(link, dict) or not link:
        return False
    if _current_tier(link) in _LOW_BANDWIDTH_TIERS:
        return True
    return str(link.get("mode", "")).strip().lower() == "compact"


def poll_interval_ms(link: dict, base_ms: int = POLL_BASE_MS,
                     throttled_ms: int = POLL_THROTTLED_MS, stale: bool = False) -> int:
    """Return milliseconds between status polls. Slow down on LoRa and compact links to
    avoid saturating the relay, and on stale links because the relay may be gone. Use
    normal timing for Wi-Fi, ESP-NOW and direct connections.
    """
    return throttled_ms if (stale or _is_constrained(link)) else base_ms


def stream_blocked(link: dict, stale: bool = False) -> bool:
    """Block high-bandwidth commands on LoRa, compact or stale links that may lack
    capacity or have gone silent. Allow them on fresh Wi-Fi, ESP-NOW and direct
    connections. Compact console output still passes in either case.
    """
    return stale or _is_constrained(link)


def _badge_label(tier: str) -> str:
    """The display label for a tier slug ('Wi-Fi'/'ESP-NOW'/'LoRa'), or the raw slug for an unknown
    tier (never dropped), or '?' when blank."""
    known = _TIER_BADGES.get(tier)
    if known is not None:
        return known[0]
    return tier or "?"


def _quality_str(link: dict) -> str:
    """Show only reported RSSI, SNR, latency and data rate so partial stats still work.
    LoRa rates such as sf9bw125 encode spreading factor and bandwidth.
    """
    bits: list[str] = []
    rssi = link.get("rssi")
    if isinstance(rssi, int):
        bits.append(f"{rssi} dBm")
    snr = link.get("snr")
    if isinstance(snr, int):
        bits.append(f"snr {snr}")
    latency = link.get("latency_ms")
    if isinstance(latency, int):
        bits.append(f"{latency} ms")
    dr = link.get("dr")
    if dr:
        bits.append(str(dr))
    return " ".join(bits)


def _failover_str(link: dict) -> str:
    """Show the tier change and reason only if the latest event was a failover.
    Otherwise return an empty string.
    """
    if link.get("link_event") != "tier":
        return ""
    frm = str(link.get("from", "")).strip().lower()
    to = str(link.get("to", "")).strip().lower()
    if not frm and not to:
        return ""
    reason = link.get("reason")
    tail = f" ({reason})" if reason else ""
    return f"⇄ {_badge_label(frm)} -> {_badge_label(to)}{tail}"


def _role_peer_str(link: dict) -> str:
    """Role + peer/hop so a multi-node repeater chain is legible: 'relay > nodeA'. Present-only."""
    role = str(link.get("role", "")).strip()
    peer = str(link.get("peer", "")).strip()
    if role and peer:
        return f"{role} > {peer}"
    return role or peer


def link_strip_render(link: dict, stale: bool = False) -> LinkStripView:
    """Hide the strip when Device.link is empty. Otherwise show the tier, quality, role
    and peer, plus failover details if the last event was a tier change. Mark up=0 red
    and DOWN. If the caller reports silence since the last update without a DOWN frame,
    mute the last tier and mark it stale. Read-only.
    """
    if not isinstance(link, dict) or not link:
        return LinkStripView(False, "", _MUTED)

    tier = _current_tier(link)
    badge = _badge_label(tier)
    known = _TIER_BADGES.get(tier)
    color = known[1] if known is not None else _MUTED

    parts: list[str] = []
    if link.get("up") is False:
        parts.append(f"⛌ {badge} DOWN")
        color = _DOWN
    elif stale:
        # Mute the last tier when the relay stops reporting.
        parts.append(f"⚠ {badge} stale")
        color = _MUTED
    else:
        parts.append(f"▮ {badge}")

    for extra in (_quality_str(link), _failover_str(link), _role_peer_str(link)):
        if extra:
            parts.append(extra)

    return LinkStripView(True, "link: " + "  ·  ".join(parts), color)
