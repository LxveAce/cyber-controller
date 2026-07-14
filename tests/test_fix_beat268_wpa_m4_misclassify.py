"""Message 4 can resemble message 2. Counting both would report a spurious handshake."""
from __future__ import annotations

import struct

import pytest

from src.core import native_crack as nc
from src.core import wpa_capture as wc

_ESSID = "test-net-4way"
_PW = "correcthorse"
_AP = bytes.fromhex("aabbccddeeff")
_STA = bytes.fromhex("112233445566")
_ANONCE = bytes(range(32))          # non-zero ANonce
_SNONCE = bytes(range(32, 64))      # non-zero SNonce (a real M2)
_ZERO_NONCE = b"\x00" * 32          # M4's standard-mandated all-zero Key Nonce


def _pcap(frames, linktype=105):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)
    for fr in frames:
        out += struct.pack("<IIII", 0, 0, len(fr), len(fr)) + fr
    return out


def _beacon(ap, ssid):
    hdr = b"\x80\x00" + b"\x00\x00" + b"\xff\xff\xff\xff\xff\xff" + ap + ap + b"\x00\x00"
    fixed = b"\x00" * 8 + b"\x64\x00" + b"\x01\x04"
    return hdr + fixed + b"\x00" + bytes([len(ssid)]) + ssid.encode()


def _key_pdu(nonce, mic, key_info):
    body = (b"\x02" + struct.pack(">H", key_info) + b"\x00\x10" + b"\x00" * 8
            + nonce + b"\x00" * 16 + b"\x00" * 8 + b"\x00" * 8
            + mic + b"\x00\x00")
    return b"\x01\x03" + struct.pack(">H", len(body)) + body


def _m1_frame(ap, sta):
    pdu = _key_pdu(_ANONCE, b"\x00" * 16, 0x008a)   # ACK + pairwise + v2, no MIC
    dot11 = b"\x08\x02" + b"\x00\x00" + sta + ap + sta + b"\x00\x00"   # FromDS
    return dot11 + b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + pdu


def _sta_to_ap_frame(ap, sta, pdu):
    dot11 = b"\x08\x01" + b"\x00\x00" + ap + sta + ap + b"\x00\x00"    # ToDS (M2 and M4 direction)
    return dot11 + b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + pdu


def _real_m2_pdu(ap, sta):
    the_pmk = nc.pmk(_PW, _ESSID)
    zeroed = _key_pdu(_SNONCE, b"\x00" * 16, 0x010a)   # MIC + pairwise + v2
    tmp = nc.Handshake(kind="eapol", essid=_ESSID, ap_mac=ap, sta_mac=sta,
                       anonce=_ANONCE, snonce=_SNONCE, eapol=zeroed, key_version=2)
    mic = nc.compute_mic(the_pmk, tmp)
    return _key_pdu(_SNONCE, mic, 0x010a)


def _m4_pdu():
    # M4: {MIC=1, ACK=0}, Secure=1, pairwise, all-zero Key Nonce. The MIC value is irrelevant - an
    # M4-derived handshake can never verify, which is exactly why it must not be emitted.
    return _key_pdu(_ZERO_NONCE, b"\x11" * 16, 0x030a)   # Secure + MIC + pairwise + v2


def _parse(tmp_path, frames) -> list:
    cap = tmp_path / "cap.pcap"
    cap.write_bytes(_pcap(frames))
    return [h for h in wc.parse_capture(str(cap)) if h.kind == "eapol"]


def test_m4_zero_snonce_not_emitted(tmp_path):
    eapols = _parse(tmp_path, [_beacon(_AP, _ESSID), _m1_frame(_AP, _STA),
                               _sta_to_ap_frame(_AP, _STA, _m4_pdu())])

    assert eapols == [], "an all-zero-SNonce M4 must not become an unverifiable handshake"


def test_full_4way_yields_only_real_m2(tmp_path):
    eapols = _parse(tmp_path, [_beacon(_AP, _ESSID), _m1_frame(_AP, _STA),
                               _sta_to_ap_frame(_AP, _STA, _real_m2_pdu(_AP, _STA)),
                               _sta_to_ap_frame(_AP, _STA, _m4_pdu())])

    assert len(eapols) == 1, "only the real M2 handshake should survive (not the bogus M4 twin)"
    assert eapols[0].snonce == _SNONCE
    assert nc.verify(eapols[0], _PW), "the surviving handshake must be the crackable M2"


def test_real_m2_still_yields_crackable_handshake(tmp_path):
    eapols = _parse(tmp_path, [_beacon(_AP, _ESSID), _m1_frame(_AP, _STA),
                               _sta_to_ap_frame(_AP, _STA, _real_m2_pdu(_AP, _STA))])

    assert len(eapols) == 1
    assert nc.verify(eapols[0], _PW)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
