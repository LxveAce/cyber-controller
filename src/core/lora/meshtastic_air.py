"""Decode Meshtastic air frames. Public channel data is unauthenticated."""

import struct
from functools import reduce
from operator import xor

_HEADER = struct.Struct("<IIIBB2x")
_BROADCAST = 0xFFFFFFFF
_DEFAULT_KEY = bytes.fromhex("d4f1bb3a20290759f0bcffabcf4e6901")
_PUBLIC_HASHES = frozenset(
    reduce(xor, name.encode() + _DEFAULT_KEY)
    for name in (
        "LongFast", "LongSlow", "LongTurbo", "LongMod", "LongModerate",
        "MediumFast", "MediumSlow", "ShortFast", "ShortSlow", "ShortTurbo",
    )
)
_ROLES = (
    "CLIENT", "CLIENT_MUTE", "ROUTER", "ROUTER_CLIENT", "REPEATER", "TRACKER",
    "SENSOR", "TAK", "CLIENT_HIDDEN", "LOST_AND_FOUND", "TAK_TRACKER",
    "ROUTER_LATE", "CLIENT_BASE",
)


def _decrypt(body: bytes, packet_id: int, source: int) -> bytes:
    counter = struct.pack("<QII", packet_id, source, 0)
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        from Crypto.Cipher import AES

        cipher = AES.new(_DEFAULT_KEY, AES.MODE_CTR, nonce=b"", initial_value=counter)
        return cipher.decrypt(body)

    try:
        decryptor = Cipher(algorithms.AES(_DEFAULT_KEY), modes.CTR(counter)).decryptor()
        return decryptor.update(body) + decryptor.finalize()
    except UnsupportedAlgorithm:
        return b""


def _varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 64, 7):
        if offset >= len(data):
            raise ValueError("truncated varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80 and value < 1 << 64:
            return value, offset
    raise ValueError("oversized varint")


def _fields(data: bytes, expected_wires: dict[int, int]) -> dict:
    fields = {}
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = divmod(tag, 8)
        if not number or len(fields) >= 96 or expected_wires.get(number, wire) != wire:
            raise ValueError("invalid protobuf field")
        if wire == 0:
            fields[number], offset = _varint(data, offset)
            continue
        if wire == 2:
            size, offset = _varint(data, offset)
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
        else:
            raise ValueError("unsupported wire type")
        end = offset + size
        if end > len(data):
            raise ValueError("truncated field")
        fields[number] = data[offset:end]
        offset = end
    return fields


def _text(data: bytes, limit: int) -> str:
    if len(data) > limit * 2:
        return ""
    text = data.decode("utf-8").rstrip("\0")
    return "".join(c for c in text if c.isprintable()).strip()[:limit]


def _node_info(payload: bytes, node: str) -> dict:
    user = _fields(payload, {1: 2, 2: 2, 3: 2, 7: 0})
    if 1 in user and user[1] != f"!{node}".encode():
        return {}
    role = user.get(7, 0)
    info = {"role": _ROLES[role] if role < len(_ROLES) else "CLIENT"}
    if name := _text(user.get(2, b""), 40):
        info["name"] = name
    if short := _text(user.get(3, b""), 8):
        info["short_name"] = short
    return info


def _position(payload: bytes) -> dict:
    fields = _fields(payload, {1: 5, 2: 5})
    if 1 not in fields or 2 not in fields:
        return {}
    lat = int.from_bytes(fields[1], "little", signed=True)
    lon = int.from_bytes(fields[2], "little", signed=True)
    if abs(lat) > 900_000_000 or abs(lon) > 1_800_000_000:
        return {}
    if abs(lat) < 10 and abs(lon) < 10:
        return {}
    return {"position": (lat / 10_000_000, lon / 10_000_000)}


def _details(data: bytes, node: str, destination: int, packet_id: int, include_text: bool) -> dict:
    fields = _fields(data, {1: 0, 2: 2})
    port = fields.get(1)
    payload = fields.get(2, b"")
    if port == 4:
        return _node_info(payload, node)
    if port == 3:
        return _position(payload)
    if port == 1 and include_text:
        text = _text(payload, 240)
        if text:
            message = {"text": text, "id": f"{node}{packet_id:08x}"}
            if destination != _BROADCAST:
                message["to"] = f"{destination:08x}"
            return message
    return {}


def decode(frame: bytes, *, include_text: bool = True) -> dict | None:
    """Return a sender even if the body is unreadable. Disable text without a feed."""
    if not isinstance(frame, bytes) or not _HEADER.size < len(frame) <= 255:
        return None
    destination, source, packet_id, flags, channel = _HEADER.unpack_from(frame)
    if source in (0, _BROADCAST):
        return None
    node = f"{source:08x}"
    initial, remaining = flags >> 5, flags & 7
    result = {
        "network": "meshtastic",
        "node": node,
        "via_mqtt": bool(flags & 0x10),
        "hops": initial - remaining if initial and initial >= remaining else None,
    }
    if channel not in _PUBLIC_HASHES:
        return result
    try:
        data = _decrypt(frame[_HEADER.size:], packet_id, source)
        details = _details(data, node, destination, packet_id, include_text)
    except (ImportError, ValueError):
        return result
    return result | details
