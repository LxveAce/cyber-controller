import struct

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core.lora.meshcore import decode


def _advert(app):
    signer = Ed25519PrivateKey.generate()
    prefix = signer.public_key().public_bytes_raw() + b"\x98\x76\x54\x32"
    return prefix + signer.sign(prefix + app) + app


def test_signed_advert_with_two_wide_path_entries():
    location = struct.pack("<ii", -12_345_678, 45_000_000)
    payload = _advert(b"\xf2" + location + b"\x01\x02\x03\x04Hill")
    frame = b"\x10abcd\x42wxyz" + payload
    assert decode(frame) == {
        "network": "meshcore",
        "kind": "Advert",
        "node": payload[:8].hex(),
        "public_key": payload[:32].hex(),
        "via_mqtt": False,
        "hops": 2,
        "role": "REPEATER",
        "position": (-12.345678, 45.0),
        "name": "Hill",
    }


def test_rejects_changed_signature_timestamp_or_application():
    payload = _advert(b"\x81Camp")
    for offset in (36, 32, 101):
        changed = bytearray(payload)
        changed[offset] ^= 1
        assert decode(b"\x11\x00" + bytes(changed)) is None


def test_advert_can_omit_fields_but_cannot_truncate_them():
    header = b"\x12\x00"
    assert decode(header + _advert(b""))["hops"] == 0
    unnamed = decode(header + _advert(b"\x8f\xff"))
    assert "name" not in unnamed and "role" not in unnamed
    for app in (b"\x10" + bytes(7), b"\x60abc", bytes(33)):
        assert decode(header + _advert(app)) is None


def test_public_message_id_survives_rerouting_without_naming_a_node():
    payload = bytes.fromhex(
        "11 0e74 ebffd9e2b2c357cf477c6c1aeb26db30 441bbb3c7520d8e1cbb4f6dea64749f3"
    )
    message = decode(b"\x15\x00" + payload)
    assert message == {
        "network": "meshcore",
        "kind": "Channel message",
        "channel": "Public",
        "sender": "Ada",
        "text": "tea: 5?",
        "id": "fb61e84dd1462683",
        "hops": 0,
    }
    assert decode(b"\x17abcd\x81xyz" + payload) == {**message, "hops": None}


def test_public_channel_requires_authenticated_plain_text():
    frame = bytes.fromhex("1500 11 7e47 410f67d698987f9fbbd42d5406c2217f")
    message = decode(frame)
    assert message["sender"] == "" and message["text"] == "hello"
    assert decode(b"\x15\x00\x12" + frame[3:]) is None
    assert decode(frame[:3] + b"\x00\x00" + frame[5:]) is None
    assert decode(frame + b"\x00") is None
    wrong_type = bytes.fromhex("1500 11 785d 3f3b3de25ed38d6b4f11b7607c0b0b2f")
    empty_body = bytes.fromhex("1500 11 7514 eafd135fcda0905f038823ccaba3ab8d")
    assert decode(wrong_type) is None
    assert decode(empty_body) is None


def test_other_kinds_only_label_well_formed_frames():
    assert decode(b"\x09\x00data") == {
        "network": "meshcore", "kind": "Direct message", "hops": 0,
    }
    long_path = b"\x09\x96" + bytes(67)
    for frame in (b"", b"\x49\x00x", b"\x08xx", b"\x09\xc0x", b"\x09\x02xy", long_path):
        assert decode(frame) is None
