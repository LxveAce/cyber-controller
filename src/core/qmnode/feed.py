"""Place scanner sightings at the host position when they were heard."""

import re

from ..field.geo import placement_accuracy
from ..field.observation import Observation
from ..field.source import SourceRef
from .wire import BleSeen, Frame, Relayed, WifiSeen, WireRecord, decode

AIR_LATE_MS = 15_000

_CIPHERS = {3: "TKIP", 4: "CCMP", 5: "CCMP+TKIP", 8: "GCMP", 9: "GCMP-256"}
_AUTH = {
    2: ("WPA-PSK",),
    3: ("WPA2-PSK",),
    4: ("WPA-PSK", "WPA2-PSK"),
    5: ("WPA2-EAP",),
    6: ("RSN-SAE",),
    7: ("WPA2-PSK", "RSN-SAE"),
    9: ("RSN-OWE",),
    10: ("WPA2-EAP",),
    11: ("RSN-SAE",),
    12: ("RSN-SAE",),
    13: ("RSN-DPP",),
    14: ("WPA2-EAP",),
    15: ("WPA2-EAP",),
    16: ("WPA-EAP",),
}


def _auth(seen: WifiSeen) -> str:
    if seen.auth == 0:
        security = ""
    elif seen.auth in (1, 8):
        security = "[WEP]"
    else:
        cipher = _CIPHERS.get(seen.pairwise, "CCMP")
        security = "".join(f"[{mode}-{cipher}]" for mode in _AUTH.get(seen.auth, ("RSN",)))
    return security + ("[WPS][ESS]" if seen.wps else "[ESS]")


def _band(mhz: int) -> str:
    if 2400 <= mhz < 2500:
        return "2.4"
    if 4900 <= mhz < 5925:
        return "5"
    if 5925 <= mhz <= 7125:
        return "6"
    return ""


def filter_reason(record: WifiSeen | BleSeen, air: bool, received_at: float) -> str | None:
    if air and record.age_ms > AIR_LATE_MS:
        return "late"
    if isinstance(record, BleSeen) and record.rssi == 127:
        return "invalid_signal"
    if received_at < record.age_ms / 1000:
        return "invalid_time"
    return None


class NodeFeed:
    def __init__(self, hub, position, *, scanner_hub=None, registry=None):
        self._hub = hub
        self._position = position
        self._scanner_hub = scanner_hub
        self._registry = registry

    def on_record(self, origin: SourceRef | str, record: Frame | WireRecord, received_at: float) -> None:
        frame = record if isinstance(record, Frame) else None
        if frame:
            try:
                record = decode(frame)
            except ValueError:
                return
        source = origin if isinstance(origin, SourceRef) else SourceRef("qm_node", origin, "", None, False)
        if isinstance(record, Relayed):
            via = source.via if source.id == record.origin else source.id
            source = SourceRef("qm_node", record.origin, via, source.hops, True)
            record = record.record
        if not isinstance(record, (WifiSeen, BleSeen)):
            return
        if source.family != "qm_node" or not re.fullmatch(r"[0-9a-f]{12}", source.id or ""):
            return
        # Link delivery precedes hub listeners. Foreign reports belong only to the
        # partner session, even when its receiver is stopped.
        if source.air and ((self._scanner_hub and self._scanner_hub.foreign_source(source.id))
                           or (self._registry and self._registry.firmware_status(source.id) == "foreign")):
            return
        if filter_reason(record, source.air, received_at):
            return

        heard_at = received_at - record.age_ms / 1000
        fix = self._position.nearest(heard_at) if self._position is not None else None
        if fix and (not fix.sure or fix.quality == "none" or fix.lat is None or fix.lon is None):
            fix = None

        if isinstance(record, WifiSeen):
            name = record.ssid
            radio = dict(
                kind="wifi", address=record.bssid, address_type="",
                auth=_auth(record),
                auth_raw={"auth": record.auth, "pairwise": record.pairwise, "group": record.group},
                channel=record.channel if 1 <= record.channel <= 233 else None,
                frequency_mhz=record.mhz or None, band=_band(record.mhz), mfgr_id=None,
            )
        else:
            name = record.name
            radio = dict(
                kind="ble", address=record.address,
                address_type="random" if record.address_type else "public",
                auth="Misc [LE]", auth_raw=None,
                channel=None, frequency_mhz=None, band="", mfgr_id=record.manufacturer,
            )
        raw = frame.fields[-1] if frame else None
        if raw is None and "\ufffd" not in name:
            raw = name.encode().hex()
        sighting = Observation(
            **radio,
            name=name.replace("\0", ""),
            name_hex=raw,
            rssi=record.rssi if -127 <= record.rssi <= 0 else None,
            rssi_estimated=False,
            flags=record.flags,
            rcois="",
            heard_at=heard_at,
            received_at=received_at,
            lat=fix.lat if fix else None,
            lon=fix.lon if fix else None,
            alt_m=fix.alt_m if fix else None,
            accuracy_m=placement_accuracy(fix, heard_at, air=source.air),
            source=source,
            session_id=None,
            seq=None,
        )
        self._hub.publish("observation", sighting)

    def cancel_all(self):
        pass

    def close(self):
        pass


def build(ctx):
    return NodeFeed(ctx.hub, ctx.service("position"), scanner_hub=ctx.service("qm_hub"),
                    registry=ctx.service("node_registry"))
