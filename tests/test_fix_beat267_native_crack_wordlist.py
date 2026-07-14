"""Wordlist line endings and repeated network names in local fixtures."""
from __future__ import annotations

import pytest

from src.core import native_crack as nc

_AP1 = bytes.fromhex("aabbccddeef1")
_STA1 = bytes.fromhex("111111111111")
_AP2 = bytes.fromhex("aabbccddeef2")
_STA2 = bytes.fromhex("222222222222")


def _pmkid_hs(essid: str, ap: bytes, sta: bytes, psk: bytes) -> "nc.Handshake":
    the_pmk = nc.pmk(psk, essid)
    return nc.Handshake(kind="pmkid", essid=essid, ap_mac=ap, sta_mac=sta,
                        essid_bytes=essid.encode("utf-8"),
                        pmkid=nc.compute_pmkid(the_pmk, ap, sta))


def test_lone_cr_wordlist_finds_middle_key(tmp_path):
    key = b"correcthorse"
    hs = _pmkid_hs("TestNet-CR", _AP1, _STA1, key)
    wl = tmp_path / "mac.txt"
    wl.write_bytes(b"aaaaaaaa\r" + key + b"\rzzzzzzzz\r")

    res = nc.crack([hs], str(wl))

    assert res.cracked is True, "the lone-CR wordlist's real key must be tested and recovered"
    assert res.password == "correcthorse"
    assert res.tried >= 2, "every CR-separated candidate must be tried, not one concatenated blob"


def test_crlf_wordlist_still_cracks(tmp_path):
    key = b"correcthorse"
    hs = _pmkid_hs("TestNet-CRLF", _AP1, _STA1, key)
    wl = tmp_path / "crlf.txt"
    wl.write_bytes(b"aaaaaaaa\r\n" + key + b"\r\nzzzzzzzz\r\n")

    res = nc.crack([hs], str(wl))

    assert res.cracked is True
    assert res.password == "correcthorse"


def _counting_pmk(monkeypatch):
    calls = {"n": 0}
    real = nc.pmk

    def counting(psk, essid):
        calls["n"] += 1
        return real(psk, essid)

    monkeypatch.setattr(nc, "pmk", counting)
    return calls


def _nonmatching_wordlist(tmp_path) -> str:
    wl = tmp_path / "wl.txt"
    wl.write_bytes(b"aaaaaaaa\nbbbbbbbb\ncccccccc\n")  # 3 valid-length candidates, none matches
    return str(wl)


def test_pmk_derived_once_per_shared_salt(tmp_path, monkeypatch):
    absent = nc.pmk(b"not-in-list-xyz", "SharedNet")
    hs1 = nc.Handshake(kind="pmkid", essid="SharedNet", ap_mac=_AP1, sta_mac=_STA1,
                       essid_bytes=b"SharedNet", pmkid=nc.compute_pmkid(absent, _AP1, _STA1))
    hs2 = nc.Handshake(kind="pmkid", essid="SharedNet", ap_mac=_AP2, sta_mac=_STA2,
                       essid_bytes=b"SharedNet", pmkid=nc.compute_pmkid(absent, _AP2, _STA2))
    calls = _counting_pmk(monkeypatch)

    res = nc.crack([hs1, hs2], _nonmatching_wordlist(tmp_path))

    assert res.cracked is False
    assert calls["n"] == 3, "one PMK per candidate for a shared salt (HEAD recomputes per hs -> 6)"


def test_distinct_essids_derive_each_salt(tmp_path, monkeypatch):
    a1 = nc.pmk(b"not-in-list-xyz", "NetA")
    a2 = nc.pmk(b"not-in-list-xyz", "NetB")
    hs1 = nc.Handshake(kind="pmkid", essid="NetA", ap_mac=_AP1, sta_mac=_STA1,
                       essid_bytes=b"NetA", pmkid=nc.compute_pmkid(a1, _AP1, _STA1))
    hs2 = nc.Handshake(kind="pmkid", essid="NetB", ap_mac=_AP2, sta_mac=_STA2,
                       essid_bytes=b"NetB", pmkid=nc.compute_pmkid(a2, _AP2, _STA2))
    calls = _counting_pmk(monkeypatch)

    res = nc.crack([hs1, hs2], _nonmatching_wordlist(tmp_path))

    assert res.cracked is False
    assert calls["n"] == 6, "two distinct salts x 3 candidates = 6 (no wrong cache collapse)"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
