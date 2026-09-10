"""Explain readiness from facts already collected for the selected device.
It never probes, connects, installs, executes, enables, or transmits — it only classifies
supplied strings and returns text. The live serial/handshake/flash paths remain the sole authorities;
this is a read-only explanation layer, the same way ``flash_badges.badge_for`` is an honest static hint
over the flash path.

Reused vocabulary (no new status type is invented here — these are the exact strings the existing
layers already produce; a caller passes them straight through):

* ``status`` — from ``health_monitor.get_device_health()``: one of ``registered`` / ``connected`` /
  ``no-reply`` / ``disconnected`` / ``not_registered`` / ``error``.
* ``health`` — from the connect-time handshake stored on ``models.device.Device.health``:
  ``unknown`` (not probed) / ``alive`` (a text-CLI firmware actually replied) / ``no-reply`` (open text
  CLI, silence) / ``no-cli`` (a stream/control-map node with NO text channel — the handshake sends no
  write and reads no reply, so it is a transport distinction, NOT evidence the firmware answered).
* ``driver_type`` — ``models.device.Device.driver_type``: ``text-cli`` / ``stream`` / ``controlmap``,
  or the ``unsupported`` sentinel from ``core.drivers.UnsupportedDriver`` (CC has no driver for it). A
  value that is none of those is UNRECOGNISED and is classified honestly as unclear, never as ready.
* ``missing_dependency`` — an external host tool the caller already knows is absent, named exactly as
  ``flash_badges.BACKEND_TOOL`` / the ``NEEDS_TOOL`` badge names it (CC bundles none of those). ``""``
  when nothing is missing or the dependency is unknown.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

#: health_monitor statuses that mean a live serial link is open on the port.
_LINK_OPEN_STATUSES = frozenset({"connected", "no-reply"})
#: A newly detected device can have an empty status before its first connection.
_LINK_CLOSED_STATUSES = frozenset({"disconnected", "not_registered", "registered", "error", ""})

#: Share one three-way decision between link_open() and explain_readiness().
_LINK_OPEN = "open"
_LINK_CLOSED = "closed"
_LINK_INDETERMINATE = "indeterminate"  # status is neither a recognised open nor closed value

#: Only an "alive" handshake proves that the firmware replied.
_HEALTH_ANSWERED = frozenset({"alive"})
#: "unknown" means unprobed and "no-reply" means silence. For "no-cli" the handshake neither
#: writes nor reads, so there's no evidence of a reply.
_HEALTH_LINK_OPEN_UNVERIFIED = frozenset({"unknown", "no-reply", "no-cli"})

#: driver_type values CC actually has a working driver for (mirror models.device.Device.driver_type).
_DRIVER_SUPPORTED = frozenset({"text-cli", "stream", "controlmap"})
#: driver_type sentinel meaning CC has no driver for this device kind at all.
_DRIVER_UNSUPPORTED = "unsupported"

#: firmware identifiers that are really "not identified" (mirrors handshake._has_known_firmware).
_UNIDENTIFIED_FIRMWARE = frozenset({"", "generic", "raw", "unknown"})


class ReadinessState(Enum):
    READY = "ready"                              # link open, supported driver, firmware answered (alive)
    DISCONNECTED = "disconnected"                # offline
    UNSUPPORTED = "unsupported"                  # CC has no driver for this device kind
    MISSING_DEPENDENCY = "missing_dependency"    # an external host tool CC does not bundle is absent
    HARDWARE_UNVERIFIED = "hardware_unverified"  # link open, but the firmware response is not verified
    UNKNOWN = "unknown"                          # unrecognised facts


# Human labels for display; the enum ``value`` stays the stable machine key.
STATE_LABEL: dict[ReadinessState, str] = {
    ReadinessState.READY: "Ready",
    ReadinessState.DISCONNECTED: "Disconnected",
    ReadinessState.UNSUPPORTED: "Unsupported device",
    ReadinessState.MISSING_DEPENDENCY: "Missing a required tool",
    ReadinessState.HARDWARE_UNVERIFIED: "Hardware not verified",
    ReadinessState.UNKNOWN: "Status unclear",
}


def _norm(value: object) -> str:
    return str(value or "").strip().lower()


@dataclass(frozen=True)
class DeviceStatusFacts:
    """Facts for one explicitly selected device. Defaults describe a newly detected,
    unprobed device. Pass ``Device.connected`` to override the link state inferred from
    ``status``.
    """

    status: str = ""            # health_monitor.get_device_health()['status']
    health: str = "unknown"     # Device.health (connect-time handshake)
    firmware: str = ""          # Device.firmware
    driver_type: str = "text-cli"  # Device.driver_type
    missing_dependency: str = ""   # an absent external host tool, named as flash_badges does; "" = none
    connected: bool | None = None  # optional explicit link-open override; None => derive from status

    def link_state(self) -> str:
        """Explicit ``connected`` wins. Otherwise normalize case and whitespace in
        ``status`` for both ``link_open`` and ``explain_readiness``. An unrecognized
        value stays ``_LINK_INDETERMINATE``.
        """
        if self.connected is not None:
            return _LINK_OPEN if self.connected else _LINK_CLOSED
        status = _norm(self.status)
        if status in _LINK_OPEN_STATUSES:
            return _LINK_OPEN
        if status in _LINK_CLOSED_STATUSES:
            return _LINK_CLOSED
        return _LINK_INDETERMINATE

    def link_open(self) -> bool:
        """True only for an open link under the same rules as ``explain_readiness``."""
        return self.link_state() == _LINK_OPEN


@dataclass(frozen=True)
class ReadinessReport:
    """The explanation for one device: a single distinct state, a one-line summary, and three plain,
    display-ready lists — what is missing, what is still unknown, and what can be safely INSPECTED next.
    ``inspect_next`` items are read-only guidance (which existing panel to look at); they never tell the
    owner — or the app — to probe, connect, install, or run anything."""

    state: ReadinessState
    summary: str
    missing: tuple[str, ...] = field(default_factory=tuple)
    unknown: tuple[str, ...] = field(default_factory=tuple)
    inspect_next: tuple[str, ...] = field(default_factory=tuple)

    @property
    def label(self) -> str:
        return STATE_LABEL[self.state]

    def to_dict(self) -> dict:
        return {
            "state": self.state.value,
            "label": self.label,
            "summary": self.summary,
            "missing": list(self.missing),
            "unknown": list(self.unknown),
            "inspect_next": list(self.inspect_next),
        }


def _firmware_identified(firmware: str) -> bool:
    return _norm(firmware) not in _UNIDENTIFIED_FIRMWARE


def explain_readiness(facts: DeviceStatusFacts) -> ReadinessReport:
    """Return one verdict from *facts*, in order of precedence. A known closed link
    gives DISCONNECTED because device status cannot be assessed. An indeterminate link
    gives UNKNOWN. A missing driver gives UNSUPPORTED regardless of tools. An
    unrecognized driver gives UNKNOWN because the transport is unclear.

    For a supported open link, a missing host tool gives MISSING_DEPENDENCY. An unprobed
    or silent device, or one without a text handshake, gives HARDWARE_UNVERIFIED. Only
    an ``alive`` reply gives READY. Unrecognized health gives UNKNOWN.
    """
    link = facts.link_state()
    status = _norm(facts.status)
    health = _norm(facts.health)
    driver_type = _norm(facts.driver_type) or "text-cli"
    dependency = str(facts.missing_dependency or "").strip()
    fw_known = _firmware_identified(facts.firmware)

    if link == _LINK_CLOSED:
        if status == "error":
            summary = "The link to this port errored; the device is not reachable right now."
            first_missing = "a working serial link (the last open attempt errored)"
        elif status in ("registered", "not_registered"):
            summary = "This device was detected but has never been connected."
            first_missing = "an open serial link (detected, but never connected)"
        else:
            summary = "This device is not connected."
            first_missing = "an open serial link to the device"
        return ReadinessReport(
            state=ReadinessState.DISCONNECTED,
            summary=summary,
            missing=(first_missing,),
            unknown=(
                "firmware identity, capabilities, and hardware response — all unknown until connected",
            ),
            inspect_next=(
                "Confirm the device is plugged in and the correct port is selected in the Devices tab.",
                "No firmware, capability, or hardware facts can be read while the link is closed.",
            ),
        )

    # An unfamiliar status alone doesn't establish a disconnect.
    if link != _LINK_OPEN:
        return ReadinessReport(
            state=ReadinessState.UNKNOWN,
            summary="This device's connection status is not one CC recognises, so its readiness is unclear.",
            missing=(),
            unknown=(
                f"an unrecognised connection status ({facts.status!r}) — the link cannot be confirmed "
                "open or closed, so nothing device-side can be classified",
            ),
            inspect_next=(
                "Review this device's raw status in the Devices / Health panel.",
                "No readiness can be derived until the connection status is a recognised value "
                "(or an explicit connected/disconnected fact is supplied).",
            ),
        )

    if driver_type == _DRIVER_UNSUPPORTED:
        return ReadinessReport(
            state=ReadinessState.UNSUPPORTED,
            summary="CC has no driver for this device kind, so it cannot exchange commands with it.",
            missing=("a CC driver for this device's transport type",),
            unknown=("whether this device exposes any command channel CC can use",),
            inspect_next=(
                "Review the device's firmware and driver type in the Devices tab.",
                "An unsupported driver type is fail-closed by design; CC will not send commands to it.",
            ),
        )

    # An unknown transport provides no evidence that a driver can handle it.
    if driver_type not in _DRIVER_SUPPORTED:
        return ReadinessReport(
            state=ReadinessState.UNKNOWN,
            summary="This device's driver type is not one CC recognises, so its readiness cannot be classified.",
            missing=(),
            unknown=(
                f"an unrecognised driver type ({facts.driver_type!r}) — CC cannot tell which transport "
                "this is, so readiness cannot be derived",
            ),
            inspect_next=(
                "Review this device's driver type in the Devices tab.",
                "Only a recognised driver (text-cli / stream / control-map) can be assessed for readiness.",
            ),
        )

    if dependency:
        return ReadinessReport(
            state=ReadinessState.MISSING_DEPENDENCY,
            summary=(
                f"A required host tool ('{dependency}') is not present, so CC cannot work with this "
                "device yet."
            ),
            missing=(f"the '{dependency}' host tool (CC does not bundle it)",),
            unknown=("what this device can do once the required tool is available",),
            inspect_next=(
                f"The Flash tab badges which external tool a device needs ('{dependency}' here); "
                "CC bundles none of them.",
                "Installing host tooling is an owner decision made outside CC.",
            ),
        )

    # A stream device has no text handshake. Report that distinction even though its response
    # remains unverified.
    if health in _HEALTH_LINK_OPEN_UNVERIFIED:
        if health == "no-cli":
            summary = (
                "The link is open to a stream / control-map node that has no text command channel, so a "
                "text handshake is inapplicable and the firmware's response cannot be confirmed here."
            )
            missing = ()
            unknown = (
                "the firmware's response — this transport has no text CLI to answer on, so a handshake "
                "is inapplicable and response evidence is unavailable (silence is expected, not a fault)",
            )
            inspect_next = (
                "This device uses a stream / control-map transport (no text CLI); see its driver type in "
                "the Devices tab.",
                "Such nodes are exercised through their own backend/panel, not a text handshake — treat "
                "the firmware response as unconfirmed here rather than answered.",
            )
        elif health == "no-reply":
            summary = (
                "The link is open but the firmware has not replied; the hardware is not verified."
            )
            missing = ("a reply from the firmware over the open link",)
            unknown = (
                "whether the board is running, at the right baud, or correctly flashed",
            )
            inspect_next = (
                "Review baud and firmware for this port in the Devices tab.",
                "A hung, wrong-baud, or mis-flashed board presents exactly like this (open link, no reply).",
            )
        else:
            summary = "The link is open, but the connect-time handshake has not been read yet."
            missing = ("a completed connect-time handshake result",)
            unknown = ("whether the firmware responds, and its identity, until the handshake is read",)
            inspect_next = (
                "The connect-time handshake result appears in the Devices / Health panel once available.",
                "Until then, treat this device's hardware response as unverified.",
            )
        extra_unknown: tuple[str, ...] = ()
        if health != "no-cli" and not fw_known:
            extra_unknown = ("firmware identity is not yet determined",)
        return ReadinessReport(
            state=ReadinessState.HARDWARE_UNVERIFIED,
            summary=summary,
            missing=missing,
            unknown=unknown + extra_unknown,
            inspect_next=inspect_next,
        )

    # A reply proves responsiveness even if the firmware name is still generic.
    if health in _HEALTH_ANSWERED:
        residual_unknown: tuple[str, ...] = ()
        if not fw_known:
            residual_unknown = ("the specific firmware name is not identified (the board did respond)",)
        return ReadinessReport(
            state=ReadinessState.READY,
            summary="This device is connected and its firmware has answered for its kind.",
            missing=(),
            unknown=residual_unknown,
            inspect_next=(),
        )

    return ReadinessReport(
        state=ReadinessState.UNKNOWN,
        summary="This device's health state is not recognised, so its readiness is unclear.",
        missing=(),
        unknown=(f"an unrecognised health value ({facts.health!r}) — cannot classify readiness",),
        inspect_next=(
            "Review this device's raw status in the Devices / Health panel.",
        ),
    )


def facts_from_health(
    health_row: Mapping[str, object],
    *,
    health: str = "unknown",
    driver_type: str = "text-cli",
    missing_dependency: str = "",
    connected: bool | None = None,
) -> DeviceStatusFacts:
    """Read ``status`` and ``firmware_version`` from the supplied health row without
    I/O. The caller supplies Device.health, Device.driver_type and any known
    missing_dependency because the row lacks them.
    """
    return DeviceStatusFacts(
        status=str(health_row.get("status", "") or ""),
        health=health,
        firmware=str(health_row.get("firmware_version", "") or ""),
        driver_type=driver_type,
        missing_dependency=missing_dependency,
        connected=connected,
    )


__all__ = [
    "ReadinessState",
    "STATE_LABEL",
    "DeviceStatusFacts",
    "ReadinessReport",
    "explain_readiness",
    "facts_from_health",
]
