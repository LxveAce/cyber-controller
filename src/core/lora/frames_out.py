"""Encode public mesh text for the standalone LoRa listener."""

import hmac
import struct
from functools import reduce
from operator import xor

from .meshcore import _PUBLIC_CHANNEL, _PUBLIC_PSK
from .meshtastic_air import _DEFAULT_KEY


def _varint(value):
    if value < 0:
        raise ValueError("negative field")
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def _field(number, value):
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _mt_frame(node_id, preset, packet_id, port, payload):
    if not 1 <= node_id < 0xFFFFFFFF or not 1 <= packet_id < 0x100000000:
        raise ValueError("invalid node or packet id")
    label = preset.title().replace("_", "")
    if label not in ("Longfast", "Longturbo"):
        raise ValueError("unsupported public preset")
    label = "LongFast" if label == "Longfast" else "LongTurbo"
    channel = reduce(xor, label.encode("ascii") + _DEFAULT_KEY)
    data = _field(1, port) + _field(2, payload) + _field(9, 0)
    counter = struct.pack("<QII", packet_id, node_id, 0)
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        from Crypto.Cipher import AES

        encrypted = AES.new(_DEFAULT_KEY, AES.MODE_CTR, nonce=b"", initial_value=counter).encrypt(data)
    else:
        encryptor = Cipher(algorithms.AES(_DEFAULT_KEY), modes.CTR(counter)).encryptor()
        encrypted = encryptor.update(data) + encryptor.finalize()
    frame = struct.pack("<IIIBB2x", 0xFFFFFFFF, node_id, packet_id, 0x63, channel) + encrypted
    if len(frame) > 255:
        raise ValueError("frame too large")
    return frame


def build_mt_text(node_id, text, preset, packet_id):
    payload = text.encode("utf-8")
    if not payload or len(payload) > 200:
        raise ValueError("text length")
    return _mt_frame(node_id, preset, packet_id, 1, payload)


def build_mt_nodeinfo(node_id, long_name, short_name, preset, packet_id):
    user = (_field(1, f"!{node_id:08x}".encode("ascii"))
            + _field(2, long_name.encode("utf-8"))
            + _field(3, short_name.encode("utf-8"))
            + _field(5, 255) + _field(7, 1) + _field(9, 1))
    return _mt_frame(node_id, preset, packet_id, 4, user)


def build_mc_public(name, text, epoch):
    message = f"{name}: {text}".encode("utf-8")
    if not message or len(message) > 140 or not 0 <= epoch < 0x100000000:
        raise ValueError("public message length or time")
    plain = struct.pack("<IB", epoch, 0) + message
    plain += bytes((-len(plain)) % 16)
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    encryptor = Cipher(algorithms.AES(_PUBLIC_PSK), modes.ECB()).encryptor()
    ciphertext = encryptor.update(plain) + encryptor.finalize()
    tag = hmac.digest(_PUBLIC_PSK, ciphertext, "sha256")[:2]
    frame = b"\x15\x00" + bytes((_PUBLIC_CHANNEL,)) + tag + ciphertext
    if len(frame) > 255:
        raise ValueError("frame too large")
    return frame
