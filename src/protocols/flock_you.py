"""Flock-You protocol — serial parser for the Flock-You ALPR-camera detector firmware.

Flock-You (``colonelpanichacks/flock-you``, Promiscuous WiFi Edition) is a PASSIVE, receive-only
2.4 GHz sniffer that flags Flock Safety ALPR (automated license-plate reader) surveillance
cameras by their WiFi OUI plus a probe-request IE fingerprint. It transmits nothing. This parser
turns its detections into ALPR targets so they surface in the Targets pool and the network graph
for lawful counter-surveillance awareness — you are not attacking anything, you are noticing it.

Serial output (read from upstream ``main.cpp`` on the ``promiscious-dev`` branch):

  * a machine JSON line per detection::

      {"event":"detection","detection_method":"wifi_wildcard_probe_ie_sig","protocol":"wifi_2_4ghz",
       "mac_address":"AA:BB:CC:11:22:33","oui":"AABBCC","device_name":"","rssi":-61,"channel":6,
       "frequency":2437,"ssid":""}

  * and, before it, a human mirror line of the same detection::

      [flockyou] DETECT-SSID type=<frame> mac=<MAC> ssid="<ssid>" rssi=<int> ch=<n> count=<n>
      [flockyou] DETECT-OUI  mac=<MAC> oui=<oui> rssi=<int> ch=<n> addr=<addr2> count=<n>

  * plus ``[flockyou]`` status / heartbeat / boot lines.

A detection is read from the JSON line only. The firmware escapes every byte under 0x20 of a
name in it, so a name heard from the air stays inside its field. The human line prints the
name as it came, so a name with a line end in it writes a line of its own; that line, like
the human line itself, is shown as ``info`` and never makes a camera.

The exact schema can still drift (upstream is an active dev branch, and GPS lat/lon is added
host-side by the Flask API — it is NOT present on the wire). So this parser never raises on a
malformed or partial line.
``verify:`` field-exactness against ONE real device capture before relying on it in the field
(hardware gate).
"""
from __future__ import annotations

import json
import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# A MAC as the firmware's macToStr() prints it: six pairs of hex digits, with colons.
_RE_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_NO_MAC = "A Flock-You line named no MAC address, so the app does not list it as a camera."
# Any other "[flockyou] ..." line (the human DETECT- lines, heartbeat, boot, status) -> info.
_RE_STATUS = re.compile(r"\[flockyou\]\s*(.*)", re.IGNORECASE)


def _to_int(value: object, default: int = 0) -> int:
    """int() that never raises — tolerant of missing / non-numeric / float / inf fields."""
    text = str(value).strip()
    try:
        return int(text)
    except (TypeError, ValueError):
        pass
    try:
        # Tolerate a drifted float like "-61.5" -> -61. OverflowError guards "inf"/"nan".
        return int(float(text))
    except (TypeError, ValueError, OverflowError):
        return default


class FlockYouProtocol(BaseProtocol):
    """Parser for the Flock-You passive ALPR-camera detector.

    Passive / receive-only: there is no command channel to the firmware, so ``get_commands()``
    is empty (a connected Flock-You device is a *sensor*, not a controllable target surface).
    ``parse_line`` reads a detection from the JSON line, and any ``[flockyou]`` line, the human
    mirror line among them, as ``info``; everything else is treated as noise.
    """

    # Passive receive-only sensor: no text CLI, so mark it non-"text-cli" (like halehound) — the
    # connect probe then reports "no-cli" without writing an unsolicited `help` it can't answer.
    driver_type = "controlmap"

    # The firmware is a passive WiFi sniffer; the wardriving rig carries GPS host-side.
    capabilities = frozenset({"wifi", "gps"})

    @property
    def protocol_name(self) -> str:
        return "flock-you"

    # ── Parsing ──────────────────────────────────────────────────────
    def parse_line(self, line: str) -> ParsedEvent | None:
        line = (line or "").strip()
        if not line:
            return None

        # 1) Preferred: the machine JSON detection line. Accept a drifted line that dropped the
        #    "detection" method but still carries an identifier, so a schema change doesn't blind us.
        if line.startswith("{") and ("detection" in line or "mac_address" in line):
            ev = self._parse_json(line)
            if ev is not None:
                return ev
            # JSON was malformed/partial -> fall through to the other shapes rather than drop.

        # 2) Any [flockyou] line, the human DETECT- line among them -> info event, not a target.
        status = _RE_STATUS.search(line)
        if status:
            return ParsedEvent(event_type="info", data={"message": status.group(1).strip()}, raw=line)

        # 3) Unknown line -> noise.
        return None

    @staticmethod
    def _parse_json(line: str) -> ParsedEvent | None:
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            return None
        if not isinstance(obj, dict):
            return None
        # Only treat it as a detection if it looks like one; other JSON stays out of the pool.
        if str(obj.get("event", "")).lower() not in ("detection", "") and "mac_address" not in obj:
            return None
        # The firmware always prints a MAC. Anything else in its place is not the firmware's
        # detection: a name of 32 bytes at most can write a short JSON line in the human line,
        # but not one with a MAC in it.
        mac = obj.get("mac_address") or obj.get("mac") or obj.get("bssid")
        if not (isinstance(mac, str) and _RE_MAC.fullmatch(mac)):
            return ParsedEvent(event_type="info", data={"message": _NO_MAC}, raw=line)
        # The firmware prints small letters. Another source's capitals are the same camera.
        data = {
            "mac": mac.lower(),
            "ssid": str(obj.get("ssid") or obj.get("device_name") or ""),
            "rssi": _to_int(obj.get("rssi")),
            "channel": _to_int(obj.get("channel")),
            "oui": str(obj.get("oui") or "").strip(),
            "detection_method": str(obj.get("detection_method") or "").strip(),
            "frequency": _to_int(obj.get("frequency")),
        }
        return ParsedEvent(event_type="alpr_found", data=data, raw=line)

    # ── Commands (none — passive detector) ───────────────────────────
    def get_commands(self) -> list[CommandInfo]:
        # Flock-You takes no serial commands: it just listens and reports. Nothing to send.
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            return f"{cmd} " + " ".join(str(v) for v in args.values())
        return cmd

    def identify(self, line: str) -> bool:
        low = (line or "").lower()
        if "[flockyou]" in low:
            return True
        return '"detection_method"' in low and '"mac_address"' in low
