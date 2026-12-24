"""A valid signature covers only the checksums in the signed file. Verify the image against
that list even if the resolver supplied a different hash. Network and device writes are
mocked.
"""
from __future__ import annotations

import hashlib

import pytest

from src.core import os_catalog as oc

_DRIVE = oc.sd.DriveTarget.from_card({"device": r"\\.\PhysicalDrive9"})
_GENUINE = "b" * 64  # Valid SHA-256 format with a different digest.


def _no_write(monkeypatch):
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)


def _image(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"MALICIOUS-OR-REAL-IMAGE" * 1000)
    return str(p), hashlib.sha256(p.read_bytes()).hexdigest()


def _sums_file(tmp_path, listed_sha, image_name):
    f = tmp_path / "SHA256SUMS"
    f.write_text(f"{listed_sha}  {image_name}\n", encoding="utf-8")
    return str(f)


def test_kali_enforces_signed_hash_not_resolve_time_hash(tmp_path, monkeypatch):
    """The unsigned hash matches the image but the signed list disagrees."""
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: True)
    name = "kali-linux-2025.1-live-amd64.iso"
    path, evil_sha = _image(tmp_path, name)
    sums = _sums_file(tmp_path, _GENUINE, name)  # signed list = the genuine (different) hash
    r = oc.Resolved(image_id="kali", version="x", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", checksums_url="https://x", sha256=evil_sha)
    with pytest.raises(ValueError):
        oc.flash_os_image(oc.get_image("kali"), r, path, _DRIVE, lambda s: None,
                          checksums_path=sums, checksums_sig_path=path + ".sig", confirmed=True)


def test_kali_signed_hash_match_still_flashes(tmp_path, monkeypatch):
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: True)
    name = "kali-linux-2025.1-live-amd64.iso"
    path, real_sha = _image(tmp_path, name)
    sums = _sums_file(tmp_path, real_sha, name)
    r = oc.Resolved(image_id="kali", version="x", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", checksums_url="https://x", sha256=real_sha)
    rc = oc.flash_os_image(oc.get_image("kali"), r, path, _DRIVE, lambda s: None,
                           checksums_path=sums, checksums_sig_path=path + ".sig", confirmed=True)
    assert rc == 0


def test_kali_no_gpg_falls_back_to_disclosed_integrity_anchor(tmp_path, monkeypatch):
    """A checksum alone establishes integrity only."""
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: None)
    name = "kali-linux-2025.1-live-amd64.iso"
    path, real_sha = _image(tmp_path, name)
    sums = _sums_file(tmp_path, real_sha, name)
    lines: list = []
    r = oc.Resolved(image_id="kali", version="x", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", checksums_url="https://x", sha256=real_sha)
    rc = oc.flash_os_image(oc.get_image("kali"), r, path, _DRIVE, lines.append,
                           checksums_path=sums, checksums_sig_path=path + ".sig", confirmed=True)
    assert rc == 0
    assert any("signature was not verified" in ln.lower() for ln in lines), lines


def test_parrot_enforces_clearsigned_hash_not_resolve_time_hash(tmp_path, monkeypatch):
    """The clearsigned list takes precedence over the resolver's hash."""
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_clearsigned", lambda *a, **k: True)
    name = "Parrot-security-6.3_amd64.iso"
    path, evil_sha = _image(tmp_path, name)
    sums = _sums_file(tmp_path, _GENUINE, name)
    r = oc.Resolved(image_id="parrot", version="x", image_url="https://x", image_type="iso",
                    verify_model="image_sig", checksums_url="https://x", sha256=evil_sha)
    with pytest.raises(ValueError):
        oc.flash_os_image(oc.get_image("parrot"), r, path, _DRIVE, lambda s: None,
                          checksums_path=sums, confirmed=True)


def test_parrot_clearsigned_hash_match_still_flashes(tmp_path, monkeypatch):
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_clearsigned", lambda *a, **k: True)
    name = "Parrot-security-6.3_amd64.iso"
    path, real_sha = _image(tmp_path, name)
    sums = _sums_file(tmp_path, real_sha, name)
    r = oc.Resolved(image_id="parrot", version="x", image_url="https://x", image_type="iso",
                    verify_model="image_sig", checksums_url="https://x", sha256=real_sha)
    rc = oc.flash_os_image(oc.get_image("parrot"), r, path, _DRIVE, lambda s: None,
                           checksums_path=sums, confirmed=True)
    assert rc == 0


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
