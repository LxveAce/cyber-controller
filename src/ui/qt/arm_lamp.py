"""Shared ARM/SAFE lamp for Devices and Operate. Safe is green, pending amber, armed red
and tx_disabled grey. DeviceTab._arm_lamp_render delegates here so rendering a label
doesn't import the device tab's serial, safety and BlueJammer dependencies.
"""
from __future__ import annotations

# state -> (label text, color). Colors read as a traffic light. Keep in sync with the firmware's
# arm-gate states (LxveOS lxveos.py arm parsing); an unrecognized-but-nonblank token still renders
# verbatim (muted) so a future arm state is never silently lost.
_ARM_LAMP_TABLE: dict[str, tuple[str, str]] = {
    "safe":        ("● SAFE — offensive TX locked",          "#3fb950"),
    "pending":     ("● ARM PENDING — awaiting token",        "#d29922"),
    "armed":       ("● ARMED — offensive TX permitted",      "#f85149"),
    "tx_disabled": ("● TX DISABLED — offensive TX not built", "#6e7681"),
}


def arm_lamp_render(state: str) -> tuple[str, str]:
    """(label text, color) for an arm state. Blank/unknown -> blank (no lamp until the fw speaks).
    A recognized-but-unlisted token still renders verbatim (muted) so a future state isn't lost."""
    if state in _ARM_LAMP_TABLE:
        return _ARM_LAMP_TABLE[state]
    if state:
        return (f"● {state}", "#8b949e")
    return ("", "#8b949e")
