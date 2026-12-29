"""Passive classifications over field records."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import NamedTuple

from src.core.ble_beacon import structures
from src.core.ble_numbers import lookup_company
from src.core.field.codec import advertisement_hex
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


@dataclass(frozen=True)
class BleAssessment:
    """Confidence describes a format match. It never authenticates an advertiser."""

    verdicts: tuple[Verdict, ...]
    reason: str

    @property
    def confidence(self) -> str:
        return self.verdicts[0].confidence if self.verdicts else "none"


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
            return _verdict("axon", "low", "Bodyworn advertised name; spoofable, recording unknown")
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


class _Advertisement(NamedTuple):
    name: str
    services: set[int]
    long_services: set[bytes]
    service_data: dict[int, bytes]
    makers: dict[int, bytes]


def _advertisement(raw: str) -> _Advertisement | None:
    pairs = structures(bytes.fromhex(raw))
    if pairs is None:
        return None
    name = ""
    services: set[int] = set()
    long_services: set[bytes] = set()
    service_data: dict[int, bytes] = {}
    makers: dict[int, bytes] = {}
    for kind, body in pairs:
        if kind in (0x08, 0x09):
            name = body.decode("utf-8", errors="replace")[:64]
        elif kind in (0x02, 0x03):
            if len(body) % 2:
                return None
            services.update(int.from_bytes(body[i:i + 2], "little") for i in range(0, len(body), 2))
        elif kind in (0x04, 0x05, 0x06, 0x07):
            width = 4 if kind in (0x04, 0x05) else 16
            if len(body) % width:
                return None
            if width == 16:
                long_services.update(body[i:i + 16] for i in range(0, len(body), 16))
        elif kind == 0x16:
            if len(body) < 2:
                return None
            key = int.from_bytes(body[:2], "little")
            if service_data.setdefault(key, body[2:]) != body[2:]:
                raise ValueError("Ambiguous service data for the same identifier")
        elif kind in (0x20, 0x21):
            width = 4 if kind == 0x20 else 16
            if len(body) < width:
                return None
            if width == 16:
                if body[:16] != _DRAGON_FOX or body[16:17] == b"\x01":
                    long_services.add(body[:16])
        elif kind == 0xFF:
            if len(body) < 2:
                return None
            key = int.from_bytes(body[:2], "little")
            if makers.setdefault(key, body[2:]) != body[2:]:
                raise ValueError("Ambiguous manufacturer data for the same identifier")
    return _Advertisement(name, services, long_services, service_data, makers)


_FLOCK_ACCESSORY = bytes.fromhex("6F2E17DF1418E59FA846329538BBCCE8")
_BISCUIT = bytes.fromhex("4B9131C3C9C5CC8F9E45B51F01C2AF4F")
_DRAGON_FOX = bytes.fromhex("904B5AC6445F268E2B451471010004DD")
_DULT = bytes.fromhex("852A9F57C52AED8826C2F41201001915")
_LOVENSE = bytes.fromhex("53564C0E92A6D5BBD44B")
_TOY_SERVICES = {
    bytes.fromhex(value) for value in (
        "F000BB0304514000B000000000000000",
        "51361500C5E747C78A6E47EBC99D80E8",
        "F0006900110C478BB74B6F403B364A9C",
        "F60402A602934BDB9F206758133F7090",
    )
}


# Indexed by bits 4 and 5 of a Find My frame's status byte, which say what sends it. A homemade tag
# leaves both clear, as an offline Mac does. Drive drops a low grade, so that kind keeps medium.
_FIND_MY_KINDS = (
    ("Apple device or homemade tag", "medium",
     "Apple Find My away frame, Apple device or homemade tag; owner and device identity unverified"),
    ("AirTag", "high", "Apple Find My away frame; owner and device identity unverified"),
    ("Find My accessory", "high",
     "Apple Find My away frame, Find My accessory; maker, owner and device identity unverified"),
    ("Find My headphones", "medium",
     "Apple Find My away frame, Find My headphones; owner and device identity unverified"),
)
_TRACKER_NAMES = frozenset({"Tracker tag", *(kind[0] for kind in _FIND_MY_KINDS)})


def tracker_name(row) -> str:
    """The classifier's own name for a verdict or alert, or nothing.

    A scanner can put private text in a label, so no other label may be shown.
    """
    return row.label if row.category == "airtag" and row.label in _TRACKER_NAMES else ""


def own_label(row) -> str:
    """What may be shown for the label of a verdict or alert: a name the app gave it itself."""
    return tracker_name(row) or next(
        (known["label"] for known in load_categories() if known["key"] == row.category), "Unknown category")


def everyday_apple(row) -> bool:
    """Whether the frame came from a kind that people carry in numbers, not from a marked tracker."""
    return tracker_name(row) in (_FIND_MY_KINDS[0][0], _FIND_MY_KINDS[3][0])


def _payload_ble(name: str, services: set[int], long_services: set[bytes],
                 service_data: dict[int, bytes], makers: dict[int, bytes]) -> Iterator[Verdict]:
    remote = service_data.get(0xFFFA, b"")
    if len(remote) >= 27 and remote[0] == 0x0D:
        yield _verdict("drone", "medium", "Remote ID service payload; aircraft identity self-reported")
    payloads = list(makers.values()) + list(service_data.values()) + list(long_services)
    if any(b"BWCDEVICE" in value or b"ECIVEDCWB" in value for value in payloads):
        yield _verdict("axon", "high", "Body camera payload marker; model and recording unverified")
    if services.intersection({0xFC81, 0xFE6B, 0xFE6C}):
        yield _verdict("axon", "high", "Axon Bluetooth identifier; model and recording unverified")
    if _FLOCK_ACCESSORY in long_services:
        yield _verdict("flock", "high", "Flock accessory service; camera identity and operation unverified")
    if services.intersection({0xFD5F, 0xFEB7, 0xFEB8}) and makers.keys() & {0x0D53, 0x01AB}:
        yield _verdict("glasses", "medium", "Meta maker and service identifiers; model and recording unverified")
    if 0x03C2 in makers and 0xFE45 in services:
        yield _verdict("glasses", "medium", "Snap maker and service identifiers; model and recording unverified")
    raven = services & {0x3100, 0x3200, 0x3300, 0x3400, 0x3500}
    if raven:
        grade = "high" if len(raven) == 5 else "medium"
        yield _verdict("raven", grade, "Raven service identifiers; sensor identity unverified")
    if _BISCUIT in long_services and name.casefold().startswith("biscuit"):
        yield _verdict("hacker", "medium", "Biscuit service and name; device identity unverified")
    if any(value[:10] == _LOVENSE for value in long_services):
        yield _verdict("adult", "high", "Lovense service signature; device identity unverified")
    if makers.get(0x00FF, b"")[:8] == bytes.fromhex("6DB643CE97FE427C"):
        yield _verdict("adult", "high", "LoveSpouse maker payload; device identity unverified")
    if long_services & _TOY_SERVICES or 0x1900 in services:
        yield _verdict("adult", "medium", "Adult device service; device identity unverified")
    if makers.get(0x026C, b"").startswith(b"\xFF\x21") or makers.get(0x0027, b"").startswith(b"SVA"):
        yield _verdict("adult", "medium", "Adult device maker payload; device identity unverified")
    if 0xFD5A in services:
        yield _verdict("samsung_tag", "high", "Samsung SmartTag service; owner and device identity unverified")
    google = service_data.get(0xFEAA, b"")
    if len(google) in {21, 22, 33, 34} and google[:1] in (b"\x40", b"\x41"):
        yield _verdict("google_tag", "high", "Google Find Hub frame; owner and device identity unverified")
    if services.intersection({0xFE33, 0xFE65}):
        yield _verdict("google_tag", "medium", "Chipolo identifier; tracker identity unverified")
    if services.intersection({0xFEED, 0xFEEC, 0xFD84}):
        yield _verdict("tile", "high", "Tile service identifier; owner and device identity unverified")
    # Counted from the frame's type byte: _advertisement has taken the company bytes off.
    apple = makers.get(0x004C, b"")
    if apple.startswith(b"\x12\x19") and len(apple) >= 27:
        label, grade, evidence = _FIND_MY_KINDS[apple[2] >> 4 & 3]
        yield replace(_verdict("airtag", grade, evidence), label=label)
    if apple.startswith(b"\x07\x19") and apple[3:5] == b"\x00\x55":
        yield replace(_verdict("airtag", "medium", "Apple unpaired tracker frame; device identity unverified"),
                      label="AirTag")
    if 0xFD44 in services or _DULT in long_services or 0xFCB2 in services:
        yield replace(_verdict("airtag", "medium", "Find My or tracker service; maker and owner unverified"),
                      label="Tracker tag")
    if apple.startswith(b"\x12\x02"):
        yield replace(_verdict("airtag", "low", "Apple Find My near-owner frame; device identity unverified"),
                      label=_FIND_MY_KINDS[apple[2] >> 4 & 3][0])
    if apple.find(b"\x00\x07") >= 0 and apple.startswith(b"\x08\x07"):
        yield _verdict("listener", "high", "Apple voice-assistant advert; listening activity unverified")
    if services.intersection({0x3081, 0x3082, 0x3083}):
        yield _verdict("hacker", "high", "Flipper service identifier; activity and intent unverified")
    if apple.startswith(b"\x02\x15") and len(apple) >= 23:
        yield _verdict("ibeacon", "high" if len(apple) == 23 else "low", "Apple iBeacon format; beacon purpose unverified")
    if 0xFE07 in services:
        yield _verdict("listener", "medium", "Sonos Bluetooth identifier; listening activity unverified")
    if services.intersection({0x1101}):
        yield _verdict("skimmer", "low", "Serial port service; common benign module")
    if 0xFEAA in services and not google:
        yield _verdict("google_tag", "low", "Google service identifier; tracker identity unverified")
    if 0xFFFA in services and not remote:
        yield _verdict("drone", "low", "Drone service identifier; aircraft identity unverified")
    if 0x060C in makers or services.intersection({0xFD5F, 0xFEB7, 0xFEB8, 0xFE45}):
        yield _verdict("glasses", "low", "Glasses maker or service identifier; model and recording unverified")


def _incomplete(ad: _Advertisement) -> str:
    apple = ad.makers.get(0x004C, b"")
    if apple[:1] in (b"\x12", b"\x07", b"\x08", b"\x02"):
        if len(apple) < 2 or len(apple) < 2 + apple[1]:
            return "Truncated Apple manufacturer frame"
    google = ad.service_data.get(0xFEAA, b"")
    if google[:1] in (b"\x40", b"\x41") and len(google) not in {21, 22, 33, 34}:
        return "Incomplete or unexpected Find Hub frame length"
    remote = ad.service_data.get(0xFFFA, b"")
    if remote.startswith(b"\x0d") and len(remote) < 27:
        return "Truncated Remote ID service data"
    return ""


def assess_advertisement(raw: str | None, *, name: str = "", mfgr_id: int | None = None,
                         public_address: str | None = None) -> BleAssessment:
    """Assess only fields from one report, without combining sightings."""
    parsed = None
    candidates = []
    if raw is not None:
        try:
            advertisement_hex(raw)
        except ValueError:
            return BleAssessment((), "Invalid advertisement hex or size")
        try:
            parsed = _advertisement(raw)
        except ValueError as error:
            return BleAssessment((), str(error))
        if parsed is None:
            return BleAssessment((), "Malformed or truncated advertisement. Classification refused.")
        # The field view excludes test beacons from location history using this hint.
        if _DRAGON_FOX in parsed.long_services:
            hint = _verdict("hacker", "low", "Dragon fox test beacon; hint only, device identity unverified")
            return BleAssessment((hint,), hint.evidence)
        reason = _incomplete(parsed)
        if reason:
            return BleAssessment((), reason)
        if len(parsed.makers) > 1 or (parsed.makers and mfgr_id is not None and mfgr_id not in parsed.makers):
            return BleAssessment((), "Ambiguous manufacturer identifiers. Vendor unverified.")
        candidates.extend(_payload_ble(*parsed))
        name = name or parsed.name
        if parsed.makers:
            mfgr_id = next(iter(parsed.makers))

    named = _named(name, "ble")
    if mfgr_id in _COMPANIES:
        category, grade, reason = _COMPANIES[mfgr_id]
        if mfgr_id == 0x09C8 and (name.startswith("Penguin-") or name == "FS Ext Battery"
                                  or re.fullmatch(r"[0-9]{10}", name)):
            grade = "medium"
            reason = "Xuntong battery identifier and matching name; camera identity unverified"
        candidates.append(_verdict(category, grade, reason, lookup_company(mfgr_id)))
    if named and (named.category != "flock" or mfgr_id in (None, 0x09C8)):
        candidates.append(named)
    if public_address and (hint := _maker(public_address, True)):
        candidates.append(hint)

    if candidates:
        hit = max(candidates, key=lambda item: GRADES[item.confidence])
        if any(item.category != hit.category and item.confidence == hit.confidence for item in candidates):
            return BleAssessment((), "Ambiguous advertisement. Equally strong markers suggest different categories.")
        if raw is None:
            hit = replace(hit, evidence=hit.evidence + "; no payload")
        return BleAssessment((hit,), hit.evidence)
    if parsed is None:
        return BleAssessment((), "No advertisement payload or distinctive identifier")
    if not any(parsed):
        return BleAssessment((), "Empty or generic advertisement. No distinctive identifier.")
    return BleAssessment((), "Ambiguous advertisement. No supported category from these fields.")


def assess_ble(obs: Observation) -> BleAssessment:
    if obs.kind != "ble":
        return BleAssessment((), "Not a BLE observation")
    return assess_advertisement(obs.advertisement_hex, name=obs.name, mfgr_id=obs.mfgr_id,
                                public_address=obs.address if obs.address_type == "public" else None)


def classify_ble(obs: Observation) -> list[Verdict]:
    return list(assess_ble(obs).verdicts)


def _frame_payload(raw: str) -> Verdict | None | bool:
    frame = bytes.fromhex(raw)
    if len(frame) < 24 or len(frame) > 1024:
        return False
    control = int.from_bytes(frame[:2], "little")
    kind = (control >> 2) & 3
    subtype = (control >> 4) & 15
    if kind not in (0, 2) or control & 0x0300 == 0x0300:
        return False
    if kind == 2 or subtype not in (4, 5, 8):
        return None
    start = 24 if subtype == 4 else 36
    if len(frame) < start:
        return False
    pos = start
    match = None
    while pos < len(frame):
        if pos + 2 > len(frame):
            return False
        element, size = frame[pos:pos + 2]
        pos += 2
        if pos + size > len(frame):
            return False
        value = frame[pos:pos + size]
        pos += size
        if element == 0 and size > 32:
            return False
        if element == 221 and value[:4] in (b"\xFA\x0B\xBC\x0D", b"\x90\x3A\xE6\x0D") and len(value) >= 29:
            match = _verdict("drone", "medium", "Remote ID vendor frame; identity and position self-reported", "Remote ID broadcast")
        if element == 221 and b'"pwnd_tot"' in value:
            match = _verdict("hacker", "high", "Pwnagotchi beacon marker; activity and intent unverified")
    return match


def classify_frame(event: FrameEvent) -> list[Verdict]:
    payload = _frame_payload(event.frame_hex) if event.frame_hex is not None else None
    if payload is False:
        return []
    suffix = "; no payload" if event.frame_hex is None else ""
    if event.rule == "drone":
        raw = event.detail.get("remote_id_json")
        decoded = parse_detection_json(raw) if isinstance(raw, str) else None
        if decoded is not None and (decoded.basic_id or decoded.has_drone_location):
            return [_verdict("drone", "high", "Decoded Remote ID broadcast; identity and position self-reported" + suffix, "Remote ID broadcast")]
        return [_verdict("drone", "medium", "Drone frame reported; identity and position self-reported" + suffix, "Remote ID broadcast")]
    if event.rule == "pwnagotchi":
        return [_verdict("hacker", "high", "Pwnagotchi frame signature; activity and intent unknown" + suffix)]
    if event.rule == "deauth":
        return [_verdict("deauth", "medium", "Disconnect frames observed; sender and intent unverified" + suffix)]
    if event.rule == "clash":
        return [_verdict("eviltwin", "medium", "Conflicting access point observed; intent unverified" + suffix)]
    if event.rule == "probe":
        return []
    chosen = _choose(payload if isinstance(payload, Verdict) else None, _maker(event.address, True))
    if chosen and suffix:
        hit = chosen[0]
        return [Verdict(hit.category, hit.label, hit.confidence, hit.evidence + suffix, hit.vendor)]
    return chosen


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
