import sys

from src.core.lora.meshtastic_air import decode

TEXT = bytes.fromhex(
    "10000000efcdab00674523017a08feed"
    "a02a4f9551f8decbafa50248692def0f89edd0dee4"
)
SENDER = {"network": "meshtastic", "node": "00abcdef", "via_mqtt": True, "hops": 1}


def test_directed_text_is_optional():
    assert decode(TEXT) == {
        **SENDER,
        "text": "Hello mesh!",
        "id": "00abcdef01234567",
        "to": "00000010",
    }
    assert decode(TEXT, include_text=False) == SENDER


def test_signed_position_with_unknown_hops():
    frame = bytes.fromhex("ffffffffefcdab00112233442376feed 3d0b2a02c2487c5e5e1a549d9b46")
    assert decode(frame) == {
        **SENDER,
        "via_mqtt": False,
        "hops": None,
        "position": (-12.3456789, 123.456789),
    }


def test_node_info_uses_last_name_and_checks_identity():
    frame = bytes.fromhex(
        "ffffffffefcdab00ffffffff0077feed"
        "53bcfdf52253cf414e2283255c22bc62f8731b7f65100b0ca20c9227e18a8a05a3"
    )
    assert decode(frame) == {
        **SENDER,
        "via_mqtt": False,
        "hops": None,
        "name": "Juno",
        "short_name": "Jun",
        "role": "ROUTER_LATE",
    }
    mismatch = bytes.fromhex(
        "ffffffffefcdab0004030201721ffeed baea06fdd0d90a693fe050922d24094713c5acdc"
    )
    assert decode(mismatch) == SENDER


def test_unknown_channel_and_truncated_trailing_field_keep_only_sender():
    assert decode(TEXT[:13] + b"\xff" + TEXT[14:]) == SENDER
    assert decode(TEXT[:-1]) == SENDER


def test_no_aes_provider_keeps_sender(monkeypatch):
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.ciphers", None)
    monkeypatch.setitem(sys.modules, "Crypto.Cipher", None)
    assert decode(TEXT) == SENDER


def test_bad_size_type_or_reserved_sender_is_refused():
    assert decode(TEXT[:16]) is None
    assert decode(TEXT.ljust(256, b"\0")) is None
    assert decode(bytearray(TEXT)) is None
    for source in (bytes(4), b"\xff" * 4):
        assert decode(TEXT[:4] + source + TEXT[8:]) is None
