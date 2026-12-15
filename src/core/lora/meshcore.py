"""Decode MeshCore packet labels, signed adverts and Public channel text."""

import hmac
import struct
from hashlib import sha256


_KINDS = {
    0: "Request",
    1: "Response",
    2: "Direct message",
    3: "Ack",
    4: "Advert",
    5: "Channel message",
    6: "Channel data",
    7: "Sign-in request",
    8: "Path",
    9: "Trace",
    10: "Multipart",
    11: "Control",
    15: "Custom",
}
_ROLES = {1: "COMPANION", 2: "REPEATER", 3: "ROOM_SERVER", 4: "SENSOR"}
_ADVERT = struct.Struct("<32s4s64s")
_PUBLIC_PSK = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
_PUBLIC_CHANNEL = sha256(_PUBLIC_PSK).digest()[0]


def decode(frame: bytes) -> dict | None:
    if not isinstance(frame, bytes) or len(frame) < 3 or frame[0] & 0xC0:
        return None
    kind, route = divmod(frame[0], 4)
    path_offset = 5 if route in (0, 3) else 1
    if path_offset >= len(frame):
        return None
    width_code, count = divmod(frame[path_offset], 64)
    path_size = (width_code + 1) * count
    start = path_offset + 1 + path_size
    if width_code == 3 or path_size > 64 or start >= len(frame):
        return None

    fields = {}
    if kind == 4:
        fields = _advert(frame[start:])
    elif kind == 5:
        fields = _public_text(frame[start:])
    if fields is None:
        return None
    hops = count if route in (0, 1) or count == 0 else None
    return {"network": "meshcore", "kind": _KINDS.get(kind, "Packet"), "hops": hops, **fields}


def _verified(key: bytes, signature: bytes, signed: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        try:
            from nacl.exceptions import BadSignatureError
            from nacl.signing import VerifyKey
        except ImportError:
            return False
        try:
            VerifyKey(key).verify(signed, signature)
        except (BadSignatureError, ValueError):
            return False
    else:
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(signature, signed)
        except (InvalidSignature, UnsupportedAlgorithm, ValueError):
            return False
    return True


def _printable(data: bytes, limit: int) -> str:
    if len(data) > 2 * limit:
        return ""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return "".join(ch for ch in text if ch.isprintable()).lstrip()[:limit]


def _advert(payload: bytes) -> dict | None:
    if not _ADVERT.size <= len(payload) <= _ADVERT.size + 32:
        return None
    key, timestamp, signature = _ADVERT.unpack_from(payload)
    app = payload[_ADVERT.size:]
    if not _verified(key, signature, key + timestamp + app):
        return None

    details = {"node": key[:8].hex(), "public_key": key.hex(), "via_mqtt": False}
    if not app:
        return details
    flags = app[0]
    location_size = 8 if flags & 0x10 else 0
    name_offset = 1 + location_size + 2 * (flags & 0x60).bit_count()
    if len(app) < name_offset:
        return None
    if role := _ROLES.get(flags & 0x0F):
        details["role"] = role
    if location_size:
        lat, lon = struct.unpack_from("<ii", app, 1)
        if (lat or lon) and abs(lat) <= 90_000_000 and abs(lon) <= 180_000_000:
            details["position"] = (lat / 1_000_000, lon / 1_000_000)
    if flags & 0x80:
        name = _printable(app[name_offset:], 32).rstrip()
        if name:
            details["name"] = name
    return details


def _public_text(payload: bytes) -> dict | None:
    if len(payload) < 19 or payload[0] != _PUBLIC_CHANNEL:
        return None
    ciphertext = payload[3:]
    if len(ciphertext) % 16:
        return None
    tag = hmac.digest(_PUBLIC_PSK, ciphertext, "sha256")[:2]
    if not hmac.compare_digest(payload[1:3], tag):
        return None

    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        return None
    try:
        decryptor = Cipher(algorithms.AES(_PUBLIC_PSK), modes.ECB()).decryptor()
        plain = decryptor.update(ciphertext) + decryptor.finalize()
    except UnsupportedAlgorithm:
        return None
    if plain[4] & 0xFC:
        return None
    message = _printable(plain[5:].partition(b"\0")[0], 240)
    sender, separator, body = message.partition(": ")
    text = (body if separator else message).rstrip()
    if not text:
        return None
    return {
        "channel": "Public",
        "sender": sender[:32] if separator else "",
        "text": text,
        "id": sha256(payload).hexdigest()[:16],
    }
