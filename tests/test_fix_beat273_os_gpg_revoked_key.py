"""GPG can report a valid signature from a revoked or expired key. Reject it for detached and
clearsigned files. A missing key leaves authentication unresolved.
"""
from __future__ import annotations

_FPR = "1234567890ABCDEF1234567890ABCDEF12345678"


def _patch_gpg(monkeypatch, status_out: str):
    import src.core.os_catalog as oc
    from src.core import tool_process

    monkeypatch.setattr(oc, "which", lambda cand: "/usr/bin/gpg")
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k:
                        tool_process.CaptureResult(0, status_out, "", True))
    return oc


def test_detached_refuses_revoked_key(monkeypatch):
    status = f"[GNUPG:] REVKEYSIG 2589C84F Signer\n[GNUPG:] VALIDSIG {_FPR} 2024-01-01\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_detached("x.img", "x.img.sig", _FPR, lambda _s: None) is False


def test_detached_refuses_expired_key(monkeypatch):
    status = f"[GNUPG:] EXPKEYSIG 2589C84F Signer\n[GNUPG:] VALIDSIG {_FPR} 2024-01-01\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_detached("x.img", "x.img.sig", _FPR, lambda _s: None) is False


def test_clearsigned_refuses_revoked_key(monkeypatch):
    status = f"[GNUPG:] REVKEYSIG 2589C84F Signer\n[GNUPG:] VALIDSIG {_FPR} 2024-01-01\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_clearsigned("hashes.txt", _FPR, lambda _s: None) is False


def test_detached_accepts_current_goodsig(monkeypatch):
    status = f"[GNUPG:] GOODSIG 2589C84F Signer\n[GNUPG:] VALIDSIG {_FPR} 2024-01-01\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_detached("x.img", "x.img.sig", _FPR, lambda _s: None) is True


def test_clearsigned_accepts_current_goodsig(monkeypatch):
    status = f"[GNUPG:] GOODSIG 2589C84F Signer\n[GNUPG:] VALIDSIG {_FPR} 2024-01-01\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_clearsigned("hashes.txt", _FPR, lambda _s: None) is True


def test_detached_missing_key_defers_to_sha(monkeypatch):
    status = "[GNUPG:] NO_PUBKEY 2589C84F\n[GNUPG:] ERRSIG 2589C84F 1 8 00 0\n"
    oc = _patch_gpg(monkeypatch, status)
    assert oc.verify_gpg_detached("x.img", "x.img.sig", _FPR, lambda _s: None) is None


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
