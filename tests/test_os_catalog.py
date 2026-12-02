"""The OS catalog tests replace network calls and destructive device writes with fakes."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys

import psutil
import pytest

from src.core import flash_core, tool_process
from src.core import os_catalog as oc


def _silent(_):
    pass


def _sha256sums_beside(image_path, sha):
    """The verified hash must come from the signed file, so the fixture needs a matching basename.
    """
    sums = os.path.join(os.path.dirname(image_path), "SHA256SUMS")
    with open(sums, "w", encoding="utf-8") as fh:
        fh.write(f"{sha}  {os.path.basename(image_path)}\n")
    return sums


@pytest.fixture()
def img(tmp_path):
    p = tmp_path / "os-image.iso"
    p.write_bytes(b"OS-IMAGE-CONTENT" * 2000)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    return str(p), sha


def test_load_catalog_lists_exactly_the_known_oses():
    # Review the allowlist whenever the catalog changes.
    ids = {i.id for i in oc.load_catalog()}
    assert ids == {"tails", "kali", "arch", "parrot"}
    arch = oc.get_image("arch")
    assert arch.verify_model == "image_sig" and arch.image_type == "iso"
    kali = oc.get_image("kali")
    assert kali.verify_model == "checksums_sig" and kali.extra.get("kali_variant") == "live-amd64"


def test_load_catalog_includes_parrot():
    ids = {i.id for i in oc.load_catalog()}
    assert "parrot" in ids
    p = oc.get_image("parrot")
    assert p.resolver == "parrot"
    assert p.image_type == "iso"
    assert p.verify_model == "image_sig"
    assert p.gpg_fingerprint == "B711822346552E4D92DA02DF7A8286AF0E81EE4A"
    assert p.extra.get("parrot_edition") == "security"
    assert p.pinned.get("sha256") == \
        "fe8ec64f92d8d629b1fcae85d9fab81c87e3ff30584201e82b7c453a740cefbc"


def test_host_allowlist():
    assert oc._host_allowed("cdimage.kali.org") is True
    assert oc._host_allowed("geo.mirror.pkgbuild.com") is True
    assert oc._host_allowed("download.tails.net") is True
    assert oc._host_allowed("evil.example.com") is False
    with pytest.raises(ValueError):
        oc._require_os_url("https://evil.example.com/x.iso")
    with pytest.raises(ValueError):
        oc._require_os_url("http://cdimage.kali.org/x.iso")  # non-https


def test_parse_sha256sums():
    body = ("a" * 64 + "  kali-linux-2026.2-live-amd64.iso\n"
            + "b" * 64 + " *kali-linux-2026.2-installer-amd64.iso\n")
    assert oc.parse_sha256sums(body, "kali-linux-2026.2-live-amd64.iso") == "a" * 64
    assert oc.parse_sha256sums(body, "kali-linux-2026.2-installer-amd64.iso") == "b" * 64
    assert oc.parse_sha256sums(body, "nope.iso") is None


def test_resolve_kali(monkeypatch):
    body = ("c" * 64 + "  kali-linux-2026.2-live-amd64.iso\n"
            + "d" * 64 + "  kali-linux-2026.2-installer-amd64.iso\n")
    monkeypatch.setattr(oc, "_http_get_text", lambda url, timeout=30: body)
    r = oc.resolve(oc.get_image("kali"), _silent, online=True)
    assert r.source == "online" and r.version == "2026.2"
    assert r.image_url == "https://cdimage.kali.org/current/kali-linux-2026.2-live-amd64.iso"
    assert r.sha256 == "c" * 64 and r.verify_model == "checksums_sig"
    assert r.checksums_sig_url.endswith("SHA256SUMS.gpg")


def test_resolve_arch(monkeypatch):
    feed = {"latest_version": "2026.06.01", "releases": [
        {"version": "2026.05.01", "available": True, "iso_url": "/iso/2026.05.01/archlinux-2026.05.01-x86_64.iso",
         "sha256_sum": "e" * 64, "release_date": "2026-05-01"},
        {"version": "2026.06.01", "available": True, "iso_url": "/iso/2026.06.01/archlinux-2026.06.01-x86_64.iso",
         "sha256_sum": "f" * 64, "pgp_fingerprint": "ABCD1234", "release_date": "2026-06-01"},
    ]}
    monkeypatch.setattr(oc, "_http_get_json", lambda url, timeout=30: feed)
    r = oc.resolve(oc.get_image("arch"), _silent, online=True)
    assert r.version == "2026.06.01" and r.sha256 == "f" * 64
    assert r.image_url == "https://geo.mirror.pkgbuild.com/iso/2026.06.01/archlinux-2026.06.01-x86_64.iso"
    assert r.sig_url == r.image_url + ".sig"
    assert r.gpg_fingerprint == "ABCD1234"  # read per-release from the feed


def test_resolve_parrot(monkeypatch):
    index = ('<a href="6.4/">6.4/</a>\n<a href="7.2/">7.2/</a>\n'
             '<a href="7.3/">7.3/</a>\n<a href="latest/">latest/</a>\n')
    sums = ("md5\n" + "0" * 32 + "  Parrot-security-7.3_amd64.iso\n\n"
            "sha256\n" + "a" * 64 + "  Parrot-security-7.3_amd64.iso\n"
            + "b" * 64 + "  Parrot-home-7.3_amd64.iso\n\n"
            "sha512\n" + "c" * 128 + "  Parrot-security-7.3_amd64.iso\n")

    def fake_get_text(url, timeout=30):
        return sums if url.endswith("signed-hashes.txt") else index

    monkeypatch.setattr(oc, "_http_get_text", fake_get_text)
    r = oc.resolve(oc.get_image("parrot"), _silent, online=True)
    assert r.source == "online" and r.version == "7.3"  # highest semver dir, not "latest"
    assert r.image_url == "https://deb.parrot.sh/parrot/iso/7.3/Parrot-security-7.3_amd64.iso"
    assert r.sha256 == "a" * 64 and r.verify_model == "image_sig"
    assert r.sig_url is None  # no detached per-ISO sig for Parrot
    assert r.gpg_fingerprint == "B711822346552E4D92DA02DF7A8286AF0E81EE4A"


def test_resolve_parrot_offline_uses_pinned():
    r = oc.resolve(oc.get_image("parrot"), _silent, online=False)
    assert r.source == "pinned" and r.version == "7.3"
    assert r.verify_model == "image_sig"
    assert r.sha256 == "fe8ec64f92d8d629b1fcae85d9fab81c87e3ff30584201e82b7c453a740cefbc"


def test_resolve_tails(monkeypatch):
    monkeypatch.setattr(oc._tails, "try_fetch_latest", lambda on: {
        "version": "7.9", "sha256": "1" * 64,
        "url": "https://download.tails.net/tails/stable/tails-amd64-7.9/tails-amd64-7.9.img"})
    r = oc.resolve(oc.get_image("tails"), _silent, online=True)
    assert r.version == "7.9" and r.verify_model == "image_sig"
    assert r.sig_url == "https://tails.net/torrents/files/tails-amd64-7.9.img.sig"
    assert r.sha256 == "1" * 64


def test_resolve_offline_uses_pinned():
    r = oc.resolve(oc.get_image("arch"), _silent, online=False)
    assert r.source == "pinned" and r.version == "2026.06.01"
    assert r.sha256 == "ec7a9c89aed7a59a76266ccf723c5e88480e47d7088c4482436f882fa37c3989"


def test_resolve_falls_back_on_network_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(oc, "_http_get_json", boom)
    r = oc.resolve(oc.get_image("arch"), _silent, online=True)
    assert r.source == "pinned"


def _resolved_image_sig(image_id, sha):
    return oc.Resolved(image_id=image_id, version="x", image_url="https://x", image_type="iso",
                       verify_model="image_sig", sha256=sha)


def test_flash_requires_confirmation(img):
    path, sha = img
    with pytest.raises(ValueError, match="confirmed=True"):
        oc.flash_os_image(oc.get_image("arch"), _resolved_image_sig("arch", sha), path,
                          r"\\.\PhysicalDrive9", _silent, confirmed=False)


def test_flash_image_sig_success_with_sha(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    rc = oc.flash_os_image(oc.get_image("arch"), _resolved_image_sig("arch", sha), path,
                           r"\\.\PhysicalDrive9", _silent, confirmed=True)
    assert rc == 0


def test_flash_rejects_sha_mismatch(img, monkeypatch):
    path, _sha = img
    wrote = {"x": False}
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: wrote.__setitem__("x", True) or 0)
    with pytest.raises(ValueError, match="SHA-256"):
        oc.flash_os_image(oc.get_image("arch"), _resolved_image_sig("arch", "0" * 64), path,
                          r"\\.\PhysicalDrive9", _silent, confirmed=True)
    assert wrote["x"] is False


def test_flash_bad_signature_refuses(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: False)
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    r = _resolved_image_sig("arch", sha)
    with pytest.raises(ValueError, match="signature is NOT valid"):
        oc.flash_os_image(oc.get_image("arch"), r, path, r"\\.\PhysicalDrive9", _silent,
                          sig_path=path + ".sig", confirmed=True)


def test_flash_no_anchor_warns_unverified_before_writing(img, monkeypatch):
    # Erase confirmation still permits the write. Without a hash or signature to verify, the
    # user must see the UNVERIFIED warning before the first write.
    path, _sha = img
    wrote = {"x": False}
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: wrote.__setitem__("x", True) or 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    lines: list = []
    r = _resolved_image_sig("arch", None)
    rc = oc.flash_os_image(oc.get_image("arch"), r, path, r"\\.\PhysicalDrive9",
                           lines.append, confirmed=True)
    assert any("UNVERIFIED" in ln for ln in lines), lines
    assert rc == 0 and wrote["x"] is True


def test_flash_checksums_sig_kali_success(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: True)
    r = oc.Resolved(image_id="kali", version="2026.2", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", sha256=sha)
    rc = oc.flash_os_image(oc.get_image("kali"), r, path, r"\\.\PhysicalDrive9", _silent,
                           checksums_path=_sha256sums_beside(path, sha),
                           checksums_sig_path=path + ".gpg", confirmed=True)
    assert rc == 0


def test_flash_checksums_sig_bad_sig_refuses(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc, "verify_gpg_detached", lambda *a, **k: False)
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    r = oc.Resolved(image_id="kali", version="2026.2", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", sha256=sha)
    with pytest.raises(ValueError, match="SHA256SUMS signature"):
        oc.flash_os_image(oc.get_image("kali"), r, path, r"\\.\PhysicalDrive9", _silent,
                          checksums_path=path, checksums_sig_path=path + ".gpg", confirmed=True)


_PARROT_FPR = "B711822346552E4D92DA02DF7A8286AF0E81EE4A"


def _mock_gpg_status(monkeypatch, status, *, code=0, seen_gone=True, stderr=False):
    monkeypatch.setattr(oc, "_gpg", lambda: "gpg")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("must use owned capture")))
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k:
                        tool_process.CaptureResult(code, "" if stderr else status,
                                                   status if stderr else "", seen_gone))


@pytest.mark.parametrize("verify,args", [
    (oc.verify_gpg_detached, ("img", "sig")),
    (oc.verify_gpg_clearsigned, ("hashes.txt",)),
])
@pytest.mark.parametrize("code,gone", [
    (tool_process.NOT_STARTED, True),
    (tool_process.TIMED_OUT, True),
    (tool_process.OUTPUT_HELD, True),
    (0, False),
    (1, True),
])
def test_gpg_good_status_needs_zero_exit_and_whole_tree(monkeypatch, verify, args, code, gone):
    status = f"[GNUPG:] VALIDSIG {_PARROT_FPR}\n[GNUPG:] GOODSIG\n"
    _mock_gpg_status(monkeypatch, status, code=code, seen_gone=gone)
    lines = []

    assert verify(*args, _PARROT_FPR, lines.append) is not True
    if isinstance(code, tool_process.Cut) or not gone:
        end = flash_core.tool_ended(code, "gpg", seen_gone=gone, whole=120,
                                    on_port=False, writes_board=False)
        assert any(end.message in line for line in lines)


@pytest.mark.parametrize("verify,args", [
    (oc.verify_gpg_detached, ("img", "sig")),
    (oc.verify_gpg_clearsigned, ("hashes.txt",)),
])
@pytest.mark.parametrize("code", [tool_process.NOT_STARTED, tool_process.TIMED_OUT,
                                    tool_process.OUTPUT_HELD])
def test_gpg_cut_bad_status_refuses(monkeypatch, verify, args, code):
    _mock_gpg_status(monkeypatch, f"[GNUPG:] BADSIG {_PARROT_FPR} signer\n", code=code)
    lines = []

    assert verify(*args, _PARROT_FPR, lines.append) is False
    end = flash_core.tool_ended(code, "gpg", whole=120, on_port=False, writes_board=False)
    assert any(end.message in line for line in lines)
    assert any("NOT valid" in line for line in lines)


@pytest.mark.parametrize("verify,args,tail", [
    (oc.verify_gpg_detached, ("img", "sig"), ["sig", "img"]),
    (oc.verify_gpg_clearsigned, ("hashes.txt",), ["hashes.txt"]),
])
def test_gpg_ends_child_that_keeps_good_status_output_open(monkeypatch, verify, args, tail):
    actual_capture = tool_process.capture
    child_pid = []
    child_script = "import threading; threading.Event().wait()"
    script = ("import subprocess, sys\n"
              f"child = subprocess.Popen([sys.executable, '-c', {child_script!r}], "
              "stdout=sys.stdout, stderr=sys.stderr)\n"
              f"print('[GNUPG:] VALIDSIG {_PARROT_FPR}', flush=True)\n"
              "print('[GNUPG:] GOODSIG', flush=True)\n"
              "print('child', child.pid, flush=True)\n")

    def fake_gpg_capture(argv, *, whole):
        assert argv == ["fake-gpg", "--status-fd", "1", "--verify", *tail]
        assert whole == 120

        def saw_line(line, is_error):
            if not is_error and line.startswith("child "):
                child_pid.append(int(line.split()[1]))
                monkeypatch.setattr(tool_process, "LEFT_OPEN", 0)

        return actual_capture([sys.executable, "-c", script], whole=whole, on_line=saw_line)

    monkeypatch.setattr(oc, "_gpg", lambda: "fake-gpg")
    monkeypatch.setattr(tool_process, "capture", fake_gpg_capture)
    lines = []

    assert verify(*args, _PARROT_FPR, lines.append) is None
    assert child_pid
    try:
        child = psutil.Process(child_pid[0])
        child.wait(timeout=10)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass
    assert any("output open" in line for line in lines)


def test_verify_gpg_detached_no_fingerprint_defers_not_trusts(monkeypatch):
    # Without a pinned fingerprint, any key in the keyring could pass. Defer to SHA-256.
    _mock_gpg_status(monkeypatch, "[GNUPG:] VALIDSIG DEADBEEF\n[GNUPG:] GOODSIG\n")
    assert oc.verify_gpg_detached("img", "sig", None, _silent) is None


def test_verify_gpg_detached_missing_pubkey_defers_to_sha(monkeypatch):
    # A fresh keyring can lack the signing key. NO_PUBKEY without VALIDSIG leaves the signature
    # unknown, so SHA-256 still applies.
    _mock_gpg_status(monkeypatch, "[GNUPG:] ERRSIG 0123 1 8 00 1\n[GNUPG:] NO_PUBKEY 0123456789ABCDEF\n", code=1)
    assert oc.verify_gpg_detached("img", "sig", _PARROT_FPR, _silent) is None


def test_verify_gpg_detached_bad_signature_still_refuses(monkeypatch):
    # BADSIG without a missing-key marker is evidence of tampering and must stop the write.
    _mock_gpg_status(monkeypatch, f"[GNUPG:] BADSIG {_PARROT_FPR} signer\n", code=1)
    assert oc.verify_gpg_detached("img", "sig", _PARROT_FPR, _silent) is False


def test_verify_gpg_detached_accepts_completed_status_on_stderr(monkeypatch):
    _mock_gpg_status(monkeypatch, f"[GNUPG:] VALIDSIG {_PARROT_FPR}\n[GNUPG:] GOODSIG\n",
                     stderr=True)
    assert oc.verify_gpg_detached("img", "sig", _PARROT_FPR, _silent) is True


def test_verify_clearsigned_missing_pubkey_defers_to_sha(monkeypatch):
    _mock_gpg_status(monkeypatch, "[GNUPG:] ERRSIG 0123 1 8 00 1\n[GNUPG:] NO_PUBKEY 0123456789ABCDEF\n", code=1)
    assert oc.verify_gpg_clearsigned("hashes.txt", _PARROT_FPR, _silent) is None


def test_flash_kali_missing_pubkey_falls_to_sha_with_note(img, monkeypatch):
    path, sha = img
    _mock_gpg_status(monkeypatch, "[GNUPG:] NO_PUBKEY 0123456789ABCDEF\n")
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    r = oc.Resolved(image_id="kali", version="2026.2", image_url="https://x", image_type="iso",
                    verify_model="checksums_sig", sha256=sha, gpg_fingerprint=_PARROT_FPR)
    msgs: list[str] = []
    rc = oc.flash_os_image(oc.get_image("kali"), r, path, r"\\.\PhysicalDrive9", msgs.append,
                           checksums_path=path, checksums_sig_path=path + ".gpg", confirmed=True)
    assert rc == 0
    assert any("was not verified" in m for m in msgs), msgs


def test_verify_clearsigned_good_matching_fingerprint(monkeypatch):
    _mock_gpg_status(monkeypatch, f"[GNUPG:] VALIDSIG {_PARROT_FPR}\n[GNUPG:] GOODSIG\n",
                     stderr=True)
    assert oc.verify_gpg_clearsigned("hashes.txt", _PARROT_FPR, _silent) is True


def test_verify_clearsigned_wrong_fingerprint_is_false(monkeypatch):
    _mock_gpg_status(monkeypatch, "[GNUPG:] VALIDSIG " + "0" * 40 + "\n[GNUPG:] GOODSIG\n")
    assert oc.verify_gpg_clearsigned("hashes.txt", _PARROT_FPR, _silent) is False


def test_verify_clearsigned_no_fingerprint_or_no_gpg_is_none(monkeypatch):
    _mock_gpg_status(monkeypatch, f"[GNUPG:] VALIDSIG {_PARROT_FPR}\n")
    assert oc.verify_gpg_clearsigned("hashes.txt", None, _silent) is None  # no pinned key
    monkeypatch.setattr(oc, "_gpg", lambda: None)
    assert oc.verify_gpg_clearsigned("hashes.txt", _PARROT_FPR, _silent) is None  # no gpg


def _resolved_parrot(sha):
    return oc.Resolved(image_id="parrot", version="7.3", image_url="https://x", image_type="iso",
                       verify_model="image_sig", checksums_url="https://x/signed-hashes.txt",
                       sha256=sha, gpg_fingerprint=_PARROT_FPR)


def test_flash_parrot_good_clearsign_writes(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc, "verify_gpg_clearsigned", lambda *a, **k: True)
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    rc = oc.flash_os_image(oc.get_image("parrot"), _resolved_parrot(sha), path,
                           r"\\.\PhysicalDrive9", _silent,
                           checksums_path=_sha256sums_beside(path, sha), confirmed=True)
    assert rc == 0


def test_flash_parrot_bad_clearsign_refuses_without_writing(img, monkeypatch):
    path, sha = img
    wrote = {"x": False}
    monkeypatch.setattr(oc, "verify_gpg_clearsigned", lambda *a, **k: False)
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: wrote.__setitem__("x", True) or 0)
    with pytest.raises(ValueError, match="Clearsigned hashes are NOT valid"):
        oc.flash_os_image(oc.get_image("parrot"), _resolved_parrot(sha), path,
                          r"\\.\PhysicalDrive9", _silent, checksums_path=path, confirmed=True)
    assert wrote["x"] is False


def test_flash_parrot_no_gpg_falls_to_sha_with_note(img, monkeypatch):
    path, sha = img
    monkeypatch.setattr(oc, "verify_gpg_clearsigned", lambda *a, **k: None)  # gpg unavailable
    monkeypatch.setattr(oc.sd, "write_image", lambda *a, **k: 0)
    monkeypatch.setattr(oc.sd, "verify_write", lambda *a, **k: True)
    msgs: list[str] = []
    rc = oc.flash_os_image(oc.get_image("parrot"), _resolved_parrot(sha), path,
                           r"\\.\PhysicalDrive9", msgs.append, checksums_path=path, confirmed=True)
    assert rc == 0
    assert any("was not verified" in m for m in msgs), msgs


# A streamed response holds its socket until closed, even when a redirect or HTTP error
# interrupts the download.

class _FakeResp:
    def __init__(self, *, is_redirect=False, location="", raise_http=False):
        self.is_redirect = is_redirect
        self.is_permanent_redirect = False
        self.headers = {"Location": location} if location else {}
        self._raise_http = raise_http
        self.closed = False

    def raise_for_status(self):
        if self._raise_http:
            raise oc.requests.HTTPError("500 Server Error")

    def iter_content(self, chunk_size=1):
        return iter([b"data"])

    def close(self):
        self.closed = True


def test_download_closes_response_on_offallowlist_redirect(tmp_path, monkeypatch):
    resp = _FakeResp(is_redirect=True, location="https://evil.example.com/pwn.iso")
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: resp)
    with pytest.raises(ValueError):
        oc.download("https://cdimage.kali.org/x.iso", str(tmp_path), _silent)
    assert resp.closed is True  # socket released before the allowlist ValueError propagated


def test_download_closes_response_on_http_error(tmp_path, monkeypatch):
    resp = _FakeResp(raise_http=True)
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: resp)
    with pytest.raises(oc.requests.HTTPError):
        oc.download("https://cdimage.kali.org/x.iso", str(tmp_path), _silent)
    assert resp.closed is True


# Check every metadata redirect. An allowed host can redirect to an internal address and supply
# an untrusted checksum or feed.

class _MetaResp:
    def __init__(self, *, location=None, body="", json_body=None):
        self.is_redirect = location is not None
        self.is_permanent_redirect = False
        self.headers = {"Location": location} if location else {}
        self._body = body
        self._json = json_body
        self.closed = False

    def raise_for_status(self):
        pass

    @property
    def text(self):
        return self._body

    def json(self):
        return self._json

    def close(self):
        self.closed = True


def test_http_get_text_refuses_offallowlist_redirect(monkeypatch):
    resp = _MetaResp(location="http://169.254.169.254/latest/meta-data/", body="ATTACKER-SHA256SUMS")
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: resp)
    with pytest.raises(ValueError):
        oc._http_get_text("https://cdimage.kali.org/current/SHA256SUMS")
    assert resp.closed is True  # socket released before the allowlist ValueError propagated


def test_http_get_json_refuses_offallowlist_redirect(monkeypatch):
    resp = _MetaResp(location="http://169.254.169.254/", json_body={"releases": [{"pwned": True}]})
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: resp)
    with pytest.raises(ValueError):
        oc._http_get_json("https://archlinux.org/releng/releases/json/")
    assert resp.closed is True


def test_http_get_text_follows_allowlisted_redirect(monkeypatch):
    seq = [
        _MetaResp(location="https://kali.download/current/SHA256SUMS"),
        _MetaResp(body="a" * 64 + "  kali-linux-2026.2-live-amd64.iso\n"),
    ]
    calls = {"n": 0}

    def fake_get(*a, **k):
        r = seq[calls["n"]]
        calls["n"] += 1
        return r

    monkeypatch.setattr(oc.requests, "get", fake_get)
    out = oc._http_get_text("https://cdimage.kali.org/current/SHA256SUMS")
    assert "kali-linux-2026.2-live-amd64.iso" in out
    assert calls["n"] == 2
