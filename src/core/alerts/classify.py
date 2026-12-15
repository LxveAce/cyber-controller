"""Passive classifications over field records."""

import re
from dataclasses import dataclass

from src.core.ble_numbers import lookup_company
from src.core.field.mesh import MeshPacket
from src.core.field.observation import FrameEvent, Observation
from src.core.remote_id import parse_detection_json

from .categories import load_categories, maker_hint


GRADES = {"none": 0, "low": 1, "medium": 2, "high": 3}


@dataclass(frozen=True)
class Verdict:
    category: str
    label: str
    confidence: str
    evidence: str
    vendor: str = ""


def _verdict(category: str, confidence: str, evidence: str, vendor: str = "") -> Verdict:
    label = next(row["label"] for row in load_categories() if row["key"] == category)
    return Verdict(category, label, confidence, evidence, vendor[:31])


def _named(name: str, kind: str) -> Verdict | None:
    value = name.casefold().strip()
    if value in {"flock noir", "dragon detector"} or value.startswith("dragon detector "):
        return None
    if not value:
        return None
    if kind == "ble":
        if re.fullmatch(r"fs-[0-9a-f]{4,12}|[0-9]{10}", value) or value == "fs ext battery":
            return _verdict("flock", "low", "Flock-style advertised name; spoofable")
        if "bodyworn" in value:
            return _verdict("axon", "high", "Bodyworn advertised name; model and recording unknown")
    if value.startswith(("biscuit", "flipper", "deauther")) or "pwnagotchi" in value:
        return _verdict("hacker", "low", "Hardware-style advertised name; spoofable")
    if "smarttag" in value:
        return _verdict("samsung_tag", "low", "SmartTag advertised name; spoofable")
    if "airtag" in value:
        return _verdict("airtag", "low", "AirTag advertised name; spoofable")
    if any(part in value for part in ("ray-ban", "rayban", "oakley meta")) or value.startswith("spectacles"):
        return _verdict("glasses", "low", "Glasses advertised name; model and recording unknown")
    if kind == "wifi" and value.startswith(("ab2-", "ab3-", "ab4-", "axon-")):
        return _verdict("axon", "high", "Axon hotspot name pattern; spoofable, recording unknown")
    if value.startswith(("axon", "ab2", "ab3", "ab4")):
        return _verdict("axon", "low", "Axon-style advertised name; spoofable")
    if value == "flock camera" and kind == "wifi":
        return _verdict("flock", "medium", "Flock Camera network name; spoofable, camera unverified")
    if value.startswith(("flock", "penguin", "pigvision")):
        return _verdict("flock", "low", "Flock-style advertised name; spoofable")
    if value.startswith("ring"):
        return _verdict("ring", "low", "Ring-style advertised name; spoofable")
    if value.startswith("raven"):
        return _verdict("raven", "low", "Raven-style advertised name; spoofable")
    if kind == "wifi":
        if value.startswith("pineapple_") or value.startswith("pwned"):
            return _verdict("hacker", "medium", "Distinctive hotspot name; spoofable")
        if "pineapple" in value or "hak5" in value:
            return _verdict("hacker", "low", "Hardware-style hotspot name; spoofable")
        if value.startswith(("viofo_", "viofo-", "blackvue", "70mai_", "thinkware", "nextbase ", "cloudcam_", "hcam-", "ipc_ap_")):
            return _verdict("camera", "low", "Camera-style hotspot name; model and recording unknown")
        if value.startswith("googlehome"):
            return _verdict("listener", "low", "Speaker-style hotspot name; spoofable")
    if value.startswith(("hc-03", "hc-05", "hc-06", "hc-08", "rn42", "bt04-a")):
        return _verdict("skimmer", "low", "Generic serial module name; benign uses common")
    return None


def _choose(*candidates: Verdict | None) -> list[Verdict]:
    matches = [item for item in candidates if item is not None]
    if not matches:
        return []
    return [max(matches, key=lambda item: GRADES[item.confidence])]


def _maker(address: str, public: bool) -> Verdict | None:
    prefix = address.replace(":", "").upper()[:6]
    if prefix == "826BF2":
        return _verdict("flock", "low", "Local address research pattern; no vendor or camera identity")
    if prefix in {"02C0CA", "021337"}:
        return _verdict("hacker", "low", "Local address research pattern; device identity unverified")
    hint = maker_hint(address) if public else None
    return _verdict(*hint) if hint else None


def classify_wifi(obs: Observation) -> list[Verdict]:
    if obs.kind != "wifi":
        return []
    name = obs.name
    own = None
    suffix = obs.address.replace(":", "")[-6:].casefold()
    if re.fullmatch(r"flock-[0-9a-f]{6}", name.casefold()) and name[-6:].casefold() == suffix:
        own = _verdict("flock", "medium", "Flock setup name matches own address; spoofable")
    return _choose(_named(name, "wifi"), own, _maker(obs.address, True))


_COMPANIES = {
    0x034D: ("axon", "high", "Axon company identifier; model and recording unknown"),
    0x09C8: ("flock", "low", "Xuntong company identifier; shared battery module possible"),
    0x0C19: ("camera", "high", "Arlo company identifier; model and recording unknown"),
    0x0E25: ("camera", "high", "Hikvision company identifier; model and recording unknown"),
    0x05A1: ("camera", "high", "Yi company identifier; model and recording unknown"),
    0x02F2: ("camera", "high", "GoPro company identifier; model and recording unknown"),
    0x08C3: ("google_tag", "medium", "Chipolo company identifier; tracker identity unverified"),
    0x05A7: ("listener", "medium", "Sonos company identifier; listening activity unknown"),
    0x0D53: ("glasses", "low", "Luxottica company identifier; model and recording unknown"),
    0x01AB: ("glasses", "low", "Meta company identifier; model and recording unknown"),
    0x03C2: ("glasses", "low", "Snap company identifier; model and recording unknown"),
}


def classify_ble(obs: Observation) -> list[Verdict]:
    if obs.kind != "ble":
        return []
    named = _named(obs.name, "ble")
    company = None
    if obs.mfgr_id in _COMPANIES:
        category, grade, reason = _COMPANIES[obs.mfgr_id]
        if obs.mfgr_id == 0x09C8 and (obs.name.startswith("Penguin-") or re.fullmatch(r"[0-9]{10}", obs.name)):
            grade = "medium"
            reason = "Xuntong battery identifier and matching name; camera identity unverified"
        company = _verdict(category, grade, reason, lookup_company(obs.mfgr_id))
    if obs.mfgr_id not in (None, 0x09C8) and named and named.category == "flock":
        named = None
    return _choose(company, named, _maker(obs.address, obs.address_type == "public"))


def classify_frame(event: FrameEvent) -> list[Verdict]:
    if event.rule == "drone":
        raw = event.detail.get("remote_id_json")
        decoded = parse_detection_json(raw) if isinstance(raw, str) else None
        if decoded is not None and (decoded.basic_id or decoded.has_drone_location):
            return [_verdict("drone", "high", "Decoded Remote ID broadcast; identity and position self-reported", "Remote ID broadcast")]
        return [_verdict("drone", "medium", "Drone frame reported; identity and position self-reported", "Remote ID broadcast")]
    if event.rule == "pwnagotchi":
        return [_verdict("hacker", "high", "Pwnagotchi frame signature; activity and intent unknown")]
    if event.rule == "deauth":
        return [_verdict("deauth", "medium", "Disconnect frames observed; sender and intent unverified")]
    if event.rule == "clash":
        return [_verdict("eviltwin", "medium", "Conflicting access point observed; intent unverified")]
    if event.rule == "probe":
        return []
    return _choose(_maker(event.address, True))


def classify_operator(packet: MeshPacket) -> list[Verdict]:
    if packet.network != "lorawan":
        return []
    net_id = packet.decoded.get("net_id")
    if not isinstance(net_id, str) or not re.fullmatch(r"[0-9a-fA-F]{6}", net_id) or net_id.upper() in {"000000", "000001"}:
        return []
    operator = packet.decoded.get("operator", "")
    if not isinstance(operator, str):
        operator = ""
    exact = packet.decoded.get("exact") is True
    grade = "high" if exact else "medium"
    qualifier = "allocation match" if exact else "ambiguous allocation match"
    return [_verdict("lorawan", grade, f"LoRaWAN NetID {net_id.upper()} {qualifier}; operator and device unverified", operator)]
