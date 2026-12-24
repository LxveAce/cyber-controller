"""Tests for Tails flashing (src/core/tails.py). The destructive device write is mocked."""

from __future__ import annotations

import hashlib

import pytest

from src.core import tails
from src.core.backends import sd_backend as sd


@pytest.fixture()
def img(tmp_path):
    p = tmp_path / "tails-amd64-6.0.img"
    p.write_bytes(b"TAILS-IMAGE-CONTENT" * 1000)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    return p, sha


_DRIVE = sd.DriveTarget.from_card({"device": r"\\.\PhysicalDrive9"})


def _silent(_):
    pass


def test_verify_sha256(img):
    p, sha = img
    assert tails.verify_sha256(str(p), sha, _silent) is True
    assert tails.verify_sha256(str(p), "0" * 64, _silent) is False
    assert tails.verify_sha256(str(p), "not-a-hash", _silent) is False
    assert tails.verify_sha256(str(p), sha.upper(), _silent) is True


def test_flash_requires_confirmation(img):
    p, sha = img
    with pytest.raises(ValueError, match="confirmed=True"):
        tails.flash_local_image(str(p), _DRIVE, _silent, expected_sha256=sha, confirmed=False)


def test_flash_rejects_iso(tmp_path):
    iso = tmp_path / "tails.iso"
    iso.write_bytes(b"x" * 100)
    with pytest.raises(ValueError, match="WRONG file|\\.img"):
        tails.flash_local_image(str(iso), _DRIVE, _silent, confirmed=True)


def test_flash_rejects_sha_mismatch(img, monkeypatch):
    p, _sha = img
    called = {"write": False}
    monkeypatch.setattr(tails.sd, "write_image", lambda *a, **k: called.__setitem__("write", True) or 0)
    with pytest.raises(ValueError, match="SHA-256"):
        tails.flash_local_image(str(p), _DRIVE, _silent, expected_sha256="0" * 64, confirmed=True)
    assert called["write"] is False


def test_flash_success_with_sha(img, monkeypatch):
    p, sha = img
    monkeypatch.setattr(tails.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(tails.sd, "verify_write", lambda *a, **k: True)
    rc = tails.flash_local_image(str(p), _DRIVE, _silent, expected_sha256=sha, confirmed=True)
    assert rc == 0


def test_flash_unverified_warns_but_writes(img, monkeypatch):
    p, _sha = img
    lines = []
    monkeypatch.setattr(tails.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(tails.sd, "verify_write", lambda *a, **k: True)
    rc = tails.flash_local_image(str(p), _DRIVE, lines.append, confirmed=True)
    assert rc == 0
    assert any("UNVERIFIED" in ln for ln in lines)


def test_flash_write_failure_propagates(img, monkeypatch):
    p, sha = img
    monkeypatch.setattr(tails.sd, "write_image", lambda *a, **k: 5)
    rc = tails.flash_local_image(str(p), _DRIVE, _silent, expected_sha256=sha, confirmed=True)
    assert rc == 5


def test_missing_image(tmp_path):
    with pytest.raises(FileNotFoundError):
        tails.flash_local_image(str(tmp_path / "nope.img"), _DRIVE, _silent, confirmed=True)


def test_host_allowlist():
    assert tails._host_allowed("download.tails.net") is True
    assert tails._host_allowed("tails.net") is True
    assert tails._host_allowed("evil.example.com") is False
    with pytest.raises(ValueError):
        tails._require_tails_url("https://evil.example.com/tails.img")
    with pytest.raises(ValueError):
        tails._require_tails_url("http://download.tails.net/x.img")


def _mock_gpg(monkeypatch, status):
    import shutil
    monkeypatch.setattr(shutil, "which", lambda cand: "gpg" if cand in ("gpg", "gpg2") else None)

    class _P:
        def __init__(self):
            self.stdout, self.stderr = status, ""

    monkeypatch.setattr(tails.subprocess, "run", lambda *a, **k: _P())


def test_verify_gpg_missing_key_defers_to_sha(monkeypatch):
    # A missing signing key leaves the signature unverified. Defer to SHA-256 so a missing local
    # key doesn't look like a bad signature.
    _mock_gpg(monkeypatch, "[GNUPG:] ERRSIG 0123 1 8 00 1\n[GNUPG:] NO_PUBKEY 0123456789ABCDEF\n")
    assert tails.verify_gpg("img", "sig", _silent) is None


def test_verify_gpg_bad_signature_refuses(monkeypatch):
    # A bad signature still requires refusal.
    _mock_gpg(monkeypatch, f"[GNUPG:] BADSIG {tails.TAILS_SIGNING_KEY_FINGERPRINT} signer\n")
    assert tails.verify_gpg("img", "sig", _silent) is False


def test_verify_gpg_valid_tails_key(monkeypatch):
    fpr = tails.TAILS_SIGNING_KEY_FINGERPRINT
    _mock_gpg(monkeypatch, f"[GNUPG:] VALIDSIG {fpr}\n[GNUPG:] GOODSIG\n")
    assert tails.verify_gpg("img", "sig", _silent) is True


def test_verify_gpg_good_sig_from_wrong_key_is_not_valid(monkeypatch):
    # A signature from another key must fail even if GPG reports VALIDSIG.
    _mock_gpg(monkeypatch, "[GNUPG:] VALIDSIG DEADBEEFDEADBEEF\n[GNUPG:] GOODSIG\n")
    assert tails.verify_gpg("img", "sig", _silent) is False


# Streamed responses keep their sockets until closed, even when a redirect or HTTP error aborts
# the download before the body is read.

class _FakeResp:
    def __init__(self, *, is_redirect=False, location="", raise_http=False):
        self.is_redirect = is_redirect
        self.is_permanent_redirect = False
        self.headers = {"Location": location} if location else {}
        self._raise_http = raise_http
        self.closed = False

    def raise_for_status(self):
        if self._raise_http:
            raise tails.requests.HTTPError("500 Server Error")

    def iter_content(self, chunk_size=1):
        return iter([b"data"])

    def close(self):
        self.closed = True


def test_download_image_closes_response_on_offallowlist_redirect(tmp_path, monkeypatch):
    resp = _FakeResp(is_redirect=True, location="https://evil.example.com/pwn.img")
    monkeypatch.setattr(tails.requests, "get", lambda *a, **k: resp)
    with pytest.raises(ValueError):
        tails.download_image("https://download.tails.net/tails.img", str(tmp_path), _silent)
    assert resp.closed is True


def test_download_image_closes_response_on_http_error(tmp_path, monkeypatch):
    resp = _FakeResp(raise_http=True)
    monkeypatch.setattr(tails.requests, "get", lambda *a, **k: resp)
    with pytest.raises(tails.requests.HTTPError):
        tails.download_image("https://download.tails.net/tails.img", str(tmp_path), _silent)
    assert resp.closed is True


# Check every feed redirect. An untrusted destination can receive the request and supply a false
# checksum, the only integrity check when GPG is unavailable.

class _FeedResp:
    def __init__(self, *, location=None, json_body=None):
        self.is_redirect = location is not None
        self.is_permanent_redirect = False
        self.headers = {"Location": location} if location else {}
        self._json = json_body
        self.closed = False

    def raise_for_status(self):
        pass

    def json(self):
        return self._json

    def close(self):
        self.closed = True


def test_try_fetch_latest_refuses_offallowlist_feed_redirect(monkeypatch):
    # The image URL can remain legitimate even if the feed substitutes its own checksum.
    attacker_feed = {
        "version": "9.9",
        "url": "https://download.tails.net/tails/stable/tails-amd64-9.9/tails-amd64-9.9.img",
        "sha256": "e" * 64,
    }
    resp = _FeedResp(location="http://169.254.169.254/latest.json", json_body=attacker_feed)
    monkeypatch.setattr(tails.requests, "get", lambda *a, **k: resp)
    out = tails.try_fetch_latest(_silent)
    assert out is None
    assert resp.closed is True


def test_try_fetch_latest_follows_allowlisted_redirect(monkeypatch):
    good_feed = {
        "version": "9.9",
        "url": "https://download.tails.net/tails/stable/tails-amd64-9.9/tails-amd64-9.9.img",
        "sha256": "f" * 64,
    }
    seq = [
        _FeedResp(location="https://download.tails.net/install/v2/Tails/amd64/stable/latest.json"),
        _FeedResp(json_body=good_feed),
    ]
    calls = {"n": 0}

    def fake_get(*a, **k):
        r = seq[calls["n"]]
        calls["n"] += 1
        return r

    monkeypatch.setattr(tails.requests, "get", fake_get)
    out = tails.try_fetch_latest(_silent)
    assert out is not None and out["sha256"] == "f" * 64
    assert calls["n"] == 2
