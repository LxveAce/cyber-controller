"""A checksum fetched with an image proves integrity only. Without a verified signature,
disclose that limit even for profiles without a checksum file. Network and device writes
are mocked.
"""
from __future__ import annotations

import hashlib

import pytest

from src.core import os_catalog as oc

_DRIVE = oc.sd.DriveTarget.from_card({"device": r"\\.\PhysicalDrive9"})


@pytest.fixture()
def img(tmp_path):
    p = tmp_path / "os-image.iso"
    p.write_bytes(b"OS-IMAGE-CONTENT" * 2000)
    return str(p), hashlib.sha256(p.read_bytes()).hexdigest()


def _resolved_image_sig(image_id, sha):
    return oc.Resolved(image_id=image_id, version="x", image_url="https://x", image_type="iso",
                       verify_model="image_sig", sha256=sha)


def _no_write(monkeypatch):
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)


def test_bare_sha_without_verified_sig_is_disclosed_not_silent(img, monkeypatch):
    path, sha = img
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: None)  # gpg cannot verify
    lines: list = []
    r = _resolved_image_sig("arch", sha)
    rc = oc.flash_os_image(oc.get_image("arch"), r, path, _DRIVE, lines.append,
                           sig_path=path + ".sig", confirmed=True)
    assert rc == 0
    assert any("integrity check only" in ln.lower() for ln in lines), lines
    # The checksum matched, so a warning that both checks failed would be misleading.
    assert not any("no valid signature/checksum" in ln.lower() for ln in lines), lines


def test_bare_sha_no_sig_file_at_all_still_discloses(img, monkeypatch):
    path, sha = img
    _no_write(monkeypatch)
    lines: list = []
    rc = oc.flash_os_image(oc.get_image("arch"), _resolved_image_sig("arch", sha), path, _DRIVE,
                           lines.append, confirmed=True)
    assert rc == 0
    assert any("integrity check only" in ln.lower() for ln in lines), lines


def test_verified_signature_emits_no_integrity_disclaimer(img, monkeypatch):
    path, sha = img
    _no_write(monkeypatch)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: True)
    lines: list = []
    r = _resolved_image_sig("arch", sha)
    rc = oc.flash_os_image(oc.get_image("arch"), r, path, _DRIVE, lines.append,
                           sig_path=path + ".sig", confirmed=True)
    assert rc == 0
    assert not any("integrity check only" in ln.lower() for ln in lines), lines
