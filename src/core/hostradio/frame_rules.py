"""Receive-only rules for monitor-mode Wi-Fi frames."""

from itertools import islice

from ..oui import lookup_vendor
from ..field.files import BoundedTable, LiveRing
from ..field.observation import FrameEvent
from ..field.source import SourceRef


FLOCK_PREFIXES = frozenset(
    "70C94E 3C9180 D8F3BC 803049 B83532 145AFC 744CA1 083A88 9C2F9D C03532 "
    "940853 E4AAEA F46ADD E00AF6 24B2B9 00F48D D03957 E8D0FC E04F43 B81EA4 "
    "700894 588E81 EC1BBD 5800E3 9035EA 5C93A2 646E69 14B5CD B41E52 00037F "
    "826BF2".split()
)
FLOCK_FINGERPRINT = "2,12,127,221:506f9a16030103,45,191,221:0050f208000000"
BROADCAST = "FF:FF:FF:FF:FF:FF"
REMOTE_ID_MARKERS = (bytes.fromhex("fa0bbc0d"), bytes.fromhex("903ae60d"))


def _mac(value):
    if not isinstance(value, str):
        return None
    parts = value.upper().split(":")
    if len(parts) != 6 or any(len(part) != 2 for part in parts):
        return None
    try:
        bytes.fromhex("".join(parts))
    except ValueError:
        return None
    return ":".join(parts)


def _flock(value):
    return bool(value and value.replace(":", "")[:6] in FLOCK_PREFIXES)


def maker_for_client(address):
    mac = _mac(address)
    if mac is None:
        return "", "Invalid client address"
    first = int(mac[:2], 16)
    if first & 2:
        return "", "Locally administered or randomized address has no registered maker"
    if first & 1:
        return "", "Group address has no client maker"
    maker = lookup_vendor(mac)
    if not maker:
        return "", "No IEEE maker found for client address"
    return maker, f"{maker} IEEE registration; client device identity unverified"


def _subtype(value):
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return None


def _ies(ies):
    if isinstance(ies, str):
        try:
            ies = bytes.fromhex(ies)
        except ValueError:
            return []
    if isinstance(ies, (bytes, bytearray, memoryview)):
        found = []
        offset = 0
        while offset + 2 <= len(ies):
            element, length = ies[offset], ies[offset + 1]
            if offset + 2 + length > len(ies):
                vendor = bytes(ies).find(bytes.fromhex("dd07506f9a"), offset + 2)
                if vendor >= 0 and vendor < offset + 36:
                    offset = vendor
                    continue
                break
            offset += 2
            end = offset + length
            found.append((element, bytes(ies[offset:end])))
            offset = end
        return found
    if isinstance(ies, (list, tuple)):
        found = []
        for item in ies:
            if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], int):
                payload = item[1]
                if isinstance(payload, str):
                    try:
                        payload = bytes.fromhex(payload)
                    except ValueError:
                        continue
                if isinstance(payload, (bytes, bytearray)):
                    found.append((item[0], bytes(payload)))
        return found
    return []


def ie_fingerprint(ies) -> str:
    parts = []
    for element, payload in _ies(ies):
        if element == 0 and not payload:
            continue
        if element == 221:
            parts.append(f"221:{payload[:8].hex()}")
        else:
            parts.append(str(element))
    if "221:506f9a16030103" in parts and parts[:3] != ["2", "12", "127"]:
        first = parts.index("221:506f9a16030103")
        parts = ["2", "12", "127"] + parts[first:]
    return ",".join(parts)


def _wildcard(ies):
    return any(element == 0 and not payload for element, payload in _ies(ies))


def flock_tier(frame) -> str | None:
    sender = _mac(frame.get("addr2"))
    receiver = _mac(frame.get("addr1"))
    bssid = _mac(frame.get("addr3"))
    subtype = _subtype(frame.get("subtype"))
    if _flock(sender):
        if subtype == 0x40 and _wildcard(frame.get("ies")):
            if ie_fingerprint(frame.get("ies")) == FLOCK_FINGERPRINT or frame.get("hopping"):
                return "medium"
        return "low"
    if _flock(receiver) or (subtype in (0x40, 0x50, 0x80, 0xD0) and _flock(bssid)):
        return "low"
    return None


class HoppingWatch:
    def __init__(self):
        self._seen = BoundedTable(512, lambda row: (row["at"],))

    def feed(self, address, frequency_mhz, now):
        if address is None or not isinstance(frequency_mhz, int):
            return False
        old = self._seen.get(address)
        hopped = bool(old and now - old["at"] <= 3 and abs(old["frequency"][0] - frequency_mhz) >= 25)
        self._seen.put(address, {"at": now, "frequency": (frequency_mhz,)})
        return hopped


class DeauthCounter:
    def __init__(self):
        self._senders = BoundedTable(4, lambda row: (row["at"],))
        self._all = LiveRing(24)
        self._last = float("-inf")

    def feed(self, sender, broadcast, now):
        if sender is None:
            return None
        old = self._senders.get(sender)
        ring = old["ring"] if old else LiveRing(24)
        ring.add((now, bool(broadcast)))
        self._senders.put(sender, {"at": now, "ring": ring})
        self._all.add((now, bool(broadcast)))
        rows = [(at, flag) for at, flag in ring.items() if now - at <= 3]
        count = len(rows)
        bcast = sum(flag for _, flag in rows)
        any_bcast = sum(flag for at, flag in self._all.items() if now - at <= 3)
        if now - self._last < 15 or not (count >= 12 or bcast >= 6 or any_bcast >= 24):
            return None
        self._last = now
        return {"sender": sender, "count": count, "bcast": bcast, "any": any_bcast}


class ClashWatch:
    def __init__(self):
        self._seen = BoundedTable(4096, lambda row: (row["at"],))
        self._last = BoundedTable(4096, lambda row: (row["at"],))

    def feed(self, bssid, channel, protected, now):
        if bssid is None:
            return None
        old = self._seen.get(bssid)
        row = {"channel": channel, "at": now, "protected": protected, "protected_at": now}
        # A beacon cut short before its capability field keeps the last privacy it was heard with.
        if protected is None and old and old["protected"] is not None:
            row["protected"], row["protected_at"] = old["protected"], old["protected_at"]
        self._seen.put(bssid, row)
        if not old:
            return None
        moved = old["channel"] != channel and now - old["at"] <= 5
        flipped = (protected is not None and old["protected"] not in (None, protected)
                   and now - old["protected_at"] <= 5)
        if not moved and not flipped:
            return None
        last = self._last.get(bssid)
        if last and now - last["at"] < 30:
            return None
        self._last.put(bssid, {"at": now})
        if moved:
            return f"Same access point {bssid} on channels {old['channel']} and {channel}"
        return f"Same access point {bssid} both open and protected within 5 s"


class FrameRules:
    def __init__(self, watch_makers):
        self.watch_makers = {name.casefold().strip() for name in watch_makers
                             if isinstance(name, str) and name.strip()}
        self.hopping = HoppingWatch()
        self.deauth = DeauthCounter()
        self.clash = ClashWatch()
        self.clients = BoundedTable(4096, lambda row: (row["at"],))
        self._emitted = BoundedTable(8192, lambda row: (row["at"],))

    def feed(self, frame: dict, now) -> list[FrameEvent]:
        subtype = _subtype(frame.get("subtype"))
        addr1, addr2, addr3 = (_mac(frame.get(key)) for key in ("addr1", "addr2", "addr3"))
        if subtype is None or not any((addr1, addr2, addr3)):
            return []
        channel = frame.get("channel")
        frequency = frame.get("freq_mhz")
        rssi = frame.get("rssi")
        source = frame.get("source") or SourceRef("deepscan", "monitor", "", None, False)
        if isinstance(source, dict):
            source = SourceRef.from_json(source)
        raw = frame.get("raw_hex", "")
        if not isinstance(raw, str):
            raw = ""
        try:
            raw_bytes = bytes.fromhex("".join(islice(raw, 2048)))
        except ValueError:
            raw_bytes = b""
        events = []

        def emit(rule, address, detail=None, *, gap=0, count=1):
            if address is None:
                return
            key = (rule, address)
            previous = self._emitted.get(key)
            if previous and now - previous["at"] < gap:
                return
            frame_hex = raw_bytes[0:1024 if rule in ("drone", "pwnagotchi") else 512].hex() or None
            event = FrameEvent(rule, address, addr3, channel, frequency, rssi, count,
                               detail or {}, now, source, frame_hex)
            events.append(event)
            if gap:
                self._emitted.put(key, {"at": now})

        hopping = subtype == 0x40 and _wildcard(frame.get("ies")) and self.hopping.feed(addr2, frequency, now)
        candidate = dict(frame, hopping=hopping)
        tier = flock_tier(candidate)
        if tier:
            direct = _flock(addr2)
            address = addr2 if direct else (addr1 if _flock(addr1) else addr3)
            detail = {"tier": tier, "second_hand": not direct}
            if direct and subtype == 0x40 and _wildcard(frame.get("ies")):
                emit("probe", address, detail | {"hopping": hopping,
                                               "fingerprint": ie_fingerprint(frame.get("ies"))}, gap=1)
            for rule, value in (("addr1", addr1), ("addr2", addr2), ("addr3", addr3)):
                if _flock(value):
                    emit(rule, value, detail, gap=1)
        if hopping and addr2:
            emit("hopping", addr2, {"tier": tier or "none"}, gap=1)

        ies = _ies(frame.get("ies"))
        beacon_rid = subtype == 0x80 and any(
            any(marker in payload for marker in REMOTE_ID_MARKERS) for _, payload in ies
        )
        action_rid = subtype == 0xD0 and bytes.fromhex("0409506f9a13") in raw_bytes
        if beacon_rid or action_rid:
            emit("drone", addr2, gap=1)
        if subtype == 0x80 and "pwnagotchi" in str(frame.get("ssid", "")).lower():
            emit("pwnagotchi", addr2, gap=1)

        if subtype in (0x40, 0x08, 0x88):
            for address in ((addr2,) if subtype == 0x40 else (addr1, addr2)):
                if not address or _flock(address):
                    continue
                maker, reason = maker_for_client(address)
                if not maker or not any(name in maker.casefold() for name in self.watch_makers):
                    continue
                old = self.clients.get(address)
                if not old or now - old["at"] >= 2:
                    emit("client", address, {"maker": maker[:64], "reason": reason[:160]}, gap=2)
                self.clients.put(address, {"at": now})

        if subtype in (0xC0, 0xA0):
            burst = self.deauth.feed(addr2, addr1 == BROADCAST, now)
            if burst:
                emit("deauth", addr2, burst, count=burst["count"])
        if subtype == 0x80 and addr3:
            capability = frame.get("capability")
            privacy = None if capability is None else bool(capability & 0x10)
            evidence = self.clash.feed(addr3, channel, privacy, now)
            if evidence:
                emit("clash", addr3, {"evidence": evidence}, gap=30)
        return events
