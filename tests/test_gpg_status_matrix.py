"""A bad GPG status refuses even when the owned run did not finish."""

from __future__ import annotations

import subprocess

import pytest

from src.core import flash_core, os_catalog, tool_process

FINGERPRINT = "1234567890ABCDEF1234567890ABCDEF12345678"
OTHER_FINGERPRINT = "A" * 40
STATUS = {
    "good": f"[GNUPG:] GOODSIG signer\n[GNUPG:] VALIDSIG {FINGERPRINT}\n",
    "bad": "[GNUPG:] BADSIG signer\n",
    "both": f"[GNUPG:] GOODSIG signer\n[GNUPG:] VALIDSIG {FINGERPRINT}\n"
            "[GNUPG:] BADSIG signer\n",
    "revoked": f"[GNUPG:] REVKEYSIG signer\n[GNUPG:] VALIDSIG {FINGERPRINT}\n",
    "expired_key": f"[GNUPG:] EXPKEYSIG signer\n[GNUPG:] VALIDSIG {FINGERPRINT}\n",
    "expired_sig": f"[GNUPG:] EXPSIG signer\n[GNUPG:] VALIDSIG {FINGERPRINT}\n",
    "no_key": "[GNUPG:] ERRSIG signer\n[GNUPG:] NO_PUBKEY signer\n",
    "not_signature": "gpg: no valid OpenPGP data found\n",
    "empty": "",
    "unknown": "[GNUPG:] MYSTERY signer\n",
}
BAD = frozenset(("bad", "both", "revoked", "expired_key", "expired_sig"))
VERIFY = (
    (os_catalog.verify_gpg_detached, ("image", "signature")),
    (os_catalog.verify_gpg_clearsigned, ("hashes",)),
)
RUN = (("completed", 0), ("completed", 1),
       ("cut", 0), ("cut", 1), ("unseen", 0), ("unseen", 1))


@pytest.mark.parametrize("verify,args", VERIFY)
@pytest.mark.parametrize("kind,exit_code", RUN)
@pytest.mark.parametrize("sign,status", STATUS.items())
@pytest.mark.parametrize("pinned", (FINGERPRINT, OTHER_FINGERPRINT))
def test_signature_outcome_matrix(monkeypatch, verify, args, kind, exit_code,
                                  sign, status, pinned):
    code = exit_code
    if kind == "cut":
        code = tool_process.OUTPUT_HELD if exit_code == 0 else tool_process.TIMED_OUT
    gone = kind != "unseen"
    monkeypatch.setattr(os_catalog, "_gpg", lambda: "fake-gpg")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("must use owned capture")))
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k:
                        tool_process.CaptureResult(code, status, "", gone))
    lines = []

    outcome = verify(*args, pinned, lines.append)

    if sign in BAD:
        expected = False
    elif sign == "good" and kind == "completed" and exit_code == 0:
        expected = pinned == FINGERPRINT
    elif sign in ("not_signature", "empty", "unknown") and kind == "completed":
        expected = False
    else:
        expected = None
    assert outcome is expected
    if sign in BAD:
        assert any("NOT valid" in line or "REVOKED or EXPIRED" in line for line in lines)
    if sign in ("not_signature", "empty", "unknown") and kind == "completed":
        assert any("NOT valid for the expected key" in line for line in lines)
    if kind != "completed":
        end = flash_core.tool_ended(code, "fake-gpg", seen_gone=gone, whole=120,
                                    on_port=False, writes_board=False)
        assert any(end.message in line for line in lines)


@pytest.mark.parametrize("verify,args", VERIFY)
@pytest.mark.parametrize("kind,exit_code", RUN)
@pytest.mark.parametrize("status", STATUS.values())
def test_unpinned_signature_never_decides(monkeypatch, verify, args, kind, exit_code, status):
    code = exit_code
    if kind == "cut":
        code = tool_process.OUTPUT_HELD if exit_code == 0 else tool_process.TIMED_OUT
    gone = kind != "unseen"
    calls = []
    monkeypatch.setattr(os_catalog, "_gpg", lambda: "fake-gpg")

    def capture(*_args, **_kwargs):
        calls.append(True)
        return tool_process.CaptureResult(code, status, "", gone)

    monkeypatch.setattr(tool_process, "capture", capture)
    lines = []

    assert verify(*args, None, lines.append) is None
    assert calls == ([] if verify is os_catalog.verify_gpg_clearsigned else [True])
    if calls and kind != "completed":
        end = flash_core.tool_ended(code, "fake-gpg", seen_gone=gone, whole=120,
                                    on_port=False, writes_board=False)
        assert any(end.message in line for line in lines)
