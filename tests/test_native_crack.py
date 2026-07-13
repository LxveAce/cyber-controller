"""The WPA tests use the IEEE 802.11i and wpa_supplicant reference vectors and hashcat's mode-22000
examples.
"""
from __future__ import annotations

from src.core import native_crack as nc


def test_pmk_matches_canonical_vectors():
    assert nc.pmk("password", "IEEE").hex() == \
        "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"
    assert nc.pmk("ThisIsAPassword", "ThisIsASSID").hex() == \
        "0dc0d6eb90555ed6419756b9a15ec3e3209b63df707dd508d14581f8982721af"


def test_pmkid_vector_hashcat():
    hs = nc.Handshake(
        kind="pmkid", essid="hashcat-essid",
        ap_mac=bytes.fromhex("fc690c158264"), sta_mac=bytes.fromhex("f4747f87f9f4"),
        pmkid=bytes.fromhex("4d4fe7aac3a2cecab195321ceb99a7d0"))
    assert nc.verify(hs, "hashcat!")
    assert not nc.verify(hs, "wrongpass")


# Keep the example frame in one literal to avoid transcription errors.
_EAPOL_HEX = "0103007502010a0000000000000000000148ce2ccba9c1fda130ff2fbbfb4fd3b063d1a93920b0f7df54a5cbf787b16171000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001630140100000fac040100000fac040100000fac028000"  # noqa: E501


def _eapol_hs():
    eapol = bytes.fromhex(_EAPOL_HEX)
    return nc.Handshake(
        kind="eapol", essid=bytes.fromhex("54502d4c494e4b5f484153484341545f54455354").decode(),
        ap_mac=bytes.fromhex("6466b38ec3fc"), sta_mac=bytes.fromhex("225edc49b7aa"),
        anonce=bytes.fromhex("10e3be3b005a629e89de088d6a2fdc489db83ad4764f2d186b9cde15446e972e"),
        snonce=eapol[17:49], eapol=eapol,
        mic=bytes.fromhex("024022795224bffca545276c3762686f"), key_version=eapol[6] & 0x07)


def test_eapol_mic_vector_hashcat():
    hs = _eapol_hs()
    assert hs.key_version == 2  # WPA2 / HMAC-SHA1
    assert nc.compute_mic(nc.pmk("hashcat!", hs.essid), hs).hex() == \
        "024022795224bffca545276c3762686f"
    assert nc.verify(hs, "hashcat!")
    assert not nc.verify(hs, "wrongpass")


def test_crack_recovers_from_wordlist(tmp_path):
    hs = nc.Handshake(
        kind="pmkid", essid="hashcat-essid",
        ap_mac=bytes.fromhex("fc690c158264"), sta_mac=bytes.fromhex("f4747f87f9f4"),
        pmkid=bytes.fromhex("4d4fe7aac3a2cecab195321ceb99a7d0"))
    wl = tmp_path / "w.txt"
    wl.write_text("short\nnotit123\nhashcat!\nafterwards\n", encoding="utf-8")
    res = nc.crack([hs], str(wl))
    assert res.cracked
    assert res.password == "hashcat!"
    assert res.essid == "hashcat-essid"


def test_crack_honest_negative(tmp_path):
    hs = nc.Handshake(
        kind="pmkid", essid="hashcat-essid",
        ap_mac=bytes.fromhex("fc690c158264"), sta_mac=bytes.fromhex("f4747f87f9f4"),
        pmkid=bytes.fromhex("4d4fe7aac3a2cecab195321ceb99a7d0"))
    wl = tmp_path / "w.txt"
    wl.write_text("aaaaaaaa\nbbbbbbbb\ncccccccc\n", encoding="utf-8")
    res = nc.crack([hs], str(wl))
    assert not res.cracked
    assert res.tried == 3
    assert "not in wordlist" in res.detail


def test_crack_empty_handshakes():
    res = nc.crack([], "nonexistent")
    assert not res.cracked
    assert "nothing to crack" in res.detail


def test_native_declines_aes_cmac_handshake(tmp_path):
    # Unsupported descriptors must be reported separately. Ordinary mismatches could falsely imply
    # the wordlist was exhausted.
    import dataclasses
    cmac = dataclasses.replace(_eapol_hs(), key_version=3)
    assert nc.verify(cmac, "hashcat!") is False
    wl = tmp_path / "w.txt"
    wl.write_text("hashcat!\n", encoding="utf-8")
    res = nc.crack([cmac], str(wl))
    assert not res.cracked
    assert "CMAC" in res.detail or "hashcat" in res.detail


def test_crack_tries_multibyte_8_byte_passphrase(tmp_path):
    """The length limit counts bytes. A multibyte character can change the result."""
    pw = "señor12"                               # 'señor12': 7 code points, 8 UTF-8 bytes (ñ = 2)
    assert len(pw) == 7 and len(pw.encode("utf-8")) == 8
    ap = bytes.fromhex("fc690c158264")
    sta = bytes.fromhex("f4747f87f9f4")
    real_pmkid = nc.compute_pmkid(nc.pmk(pw, "netbyte"), ap, sta)
    hs = nc.Handshake(kind="pmkid", essid="netbyte", ap_mac=ap, sta_mac=sta, pmkid=real_pmkid)
    wl = tmp_path / "w.txt"
    wl.write_text("aaaaaaaa\n" + pw + "\n", encoding="utf-8")
    res = nc.crack([hs], str(wl))
    assert res.cracked and res.password == pw


def test_crack_uses_raw_essid_octets_as_salt(tmp_path):
    """The display string may lose bytes from a non-UTF-8 SSID."""
    raw_essid = b"caf\xe9-net"  # A single Latin-1 accented e is invalid as a standalone UTF-8 byte.
    pw = "password1"
    ap = bytes.fromhex("fc690c158264")
    sta = bytes.fromhex("f4747f87f9f4")
    real_pmkid = nc.compute_pmkid(nc.pmk(pw, raw_essid), ap, sta)   # salt = the raw octets
    hs = nc.Handshake(kind="pmkid", essid=raw_essid.decode("utf-8", "replace"),
                      essid_bytes=raw_essid, ap_mac=ap, sta_mac=sta, pmkid=real_pmkid)
    assert nc.compute_pmkid(nc.pmk(pw, hs.essid), ap, sta) != real_pmkid
    wl = tmp_path / "w.txt"
    wl.write_text("nope1234\n" + pw + "\n", encoding="utf-8")
    res = nc.crack([hs], str(wl))
    assert res.cracked and res.password == pw


def test_native_cracks_supported_and_skips_cmac(tmp_path):
    # An unsupported entry should not invalidate the entire capture.
    import dataclasses
    good = _eapol_hs()
    cmac = dataclasses.replace(good, key_version=3)
    wl = tmp_path / "w.txt"
    wl.write_text("nope1234\nhashcat!\n", encoding="utf-8")
    res = nc.crack([cmac, good], str(wl))
    assert res.cracked and res.password == "hashcat!"


def test_pmk_accepts_bytes_and_str_identically():
    """Equivalent UTF-8 text and bytes must produce identical results."""
    assert nc.pmk(b"password", b"IEEE") == nc.pmk("password", "IEEE")
    assert nc.pmk("ThisIsAPassword", "ThisIsASSID") == nc.pmk(b"ThisIsAPassword", b"ThisIsASSID")


def test_crack_reads_wordlist_as_raw_bytes_not_lossy_utf8(tmp_path):
    """Lossy decoding can silently change an entry and lead to a false negative."""
    key = b"secret\xff9"  # Eight bytes with invalid UTF-8.
    assert len(key) == 8
    ap = bytes.fromhex("fc690c158264")
    sta = bytes.fromhex("f4747f87f9f4")
    real_pmkid = nc.compute_pmkid(nc.pmk(key, b"NetX"), ap, sta)
    hs = nc.Handshake(kind="pmkid", essid="NetX", essid_bytes=b"NetX",
                      ap_mac=ap, sta_mac=sta, pmkid=real_pmkid)
    assert not nc.verify(hs, key.decode("utf-8", "ignore"))
    wl = tmp_path / "w.bin"
    wl.write_bytes(b"tooearly\n" + key + b"\nafterwards\n")
    res = nc.crack([hs], str(wl))
    assert res.cracked
    assert res.password.startswith("secret")           # lossy 'replace' render for display
    assert key.hex() in res.detail  # The note preserves the original bytes.
