"""SD safety checks use temporary files and never write to a card."""

import os

import pytest

sd = pytest.importorskip("src.core.backends.sd_backend")


@pytest.mark.parametrize("host", [
    "github.com", "api.github.com", "raw.githubusercontent.com", "kali.download",
    "x.githubusercontent.com", "foo.kali.download", "GitHub.com", "github.com:443",
])
def test_host_allowed_true(host):
    assert sd._host_allowed(host) is True


@pytest.mark.parametrize("host", [
    None, "", "evil.com", "github.com.evil.com", "github.com@evil.com", "notgithub.com",
])
def test_host_allowed_false(host):
    # In github.com@evil.com the host is evil.com. The first part is userinfo.
    assert sd._host_allowed(host) is False


def test_require_allowed_url_ok():
    url = "https://github.com/x/y.img"
    assert sd._require_allowed_url(url) == url


@pytest.mark.parametrize("url", ["", "http://github.com/x", "https://evil.com/x"])
def test_require_allowed_url_rejects(url):
    with pytest.raises(ValueError):
        sd._require_allowed_url(url)


@pytest.mark.parametrize("name", ["fw.bin", "kali-linux-2024.1-arm64.img.xz"])
def test_safe_filename_accepts_basename(name):
    assert sd._safe_filename(name) == name


@pytest.mark.parametrize("bad", [
    "", ".", "..", "../evil.img", "..\\evil.img", "/abs/evil.img", "a/b", "a\\b", "C:\\x.img",
])
def test_safe_filename_rejects(bad):
    with pytest.raises(ValueError):
        sd._safe_filename(bad)


def _noline(_l):
    pass


def _card(device="/dev/sdb", **changed):
    return {"device": device, "name": "TestCard", "removable": True, "size": 16 * 10**9,
            "identity": "SERIAL", "system": False, "boot": False, **changed}


def _check(card, cards=None):
    return sd._validate_write_target(sd.DriveTarget.from_card(card),
                                     [card] if cards is None else cards)


def test_validate_write_target_returns_matching_removable_card():
    card = _card()
    assert _check(card) is card


def test_validate_write_target_refuses_non_removable():
    with pytest.raises(ValueError, match="non-removable"):
        _check(_card("/dev/sda", removable=False, size=500 * 10**9))


def test_validate_write_target_refuses_at_or_over_cap():
    with pytest.raises(ValueError, match="256 GB"):
        _check(_card(size=sd._MAX_SD_BYTES))


def test_validate_write_target_allows_just_under_cap():
    card = _card(size=sd._MAX_SD_BYTES - 1)
    assert _check(card) is card


def test_validate_write_target_zero_size_skips_cap_check():
    card = _card(size=0)
    assert _check(card) is card


def test_validate_write_target_device_not_found():
    with pytest.raises(ValueError, match="not found"):
        _check(_card("/dev/sdz"), [_card()])


@pytest.mark.parametrize("flag", ["system", "boot"])
def test_validate_write_target_refuses_a_system_or_boot_drive(flag):
    with pytest.raises(ValueError, match="system or boot"):
        _check(_card(**{flag: True}))


def test_write_image_refuses_image_larger_than_card(tmp_path, monkeypatch):
    img = tmp_path / "big.img"
    img.write_bytes(b"\x00" * 4096)
    card = _card(r"\\.\PhysicalDrive9", size=1024)
    monkeypatch.setattr(sd, "detect_sd_cards", lambda on_line: [card])
    monkeypatch.setattr(sd, "raw_write_permission_reason", lambda: None)
    with pytest.raises(ValueError, match="will not fit"):
        sd.write_image(str(img), sd.DriveTarget.from_card(card), _noline, confirmed=True)


def test_write_image_allows_image_that_fits(tmp_path, monkeypatch):
    img = tmp_path / "ok.img"
    img.write_bytes(b"\x00" * 512)
    card = _card("/dev/sdX", size=4096)
    monkeypatch.setattr(sd, "detect_sd_cards", lambda on_line: [card])
    monkeypatch.setattr(sd, "raw_write_permission_reason", lambda: None)
    monkeypatch.setattr(sd.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sd, "_write_posix", lambda *a, **k: 0)
    assert sd.write_image(str(img), sd.DriveTarget.from_card(card), _noline, confirmed=True) == 0


def test_configure_kernel32_marshals_handle_without_overflow():
    import platform
    if platform.system() != "Windows":
        pytest.skip("kernel32 raw-disk marshalling is Windows-only")
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    names = ("CreateFileW", "DeviceIoControl", "WriteFile", "ReadFile",
             "FlushFileBuffers", "CloseHandle")
    k = SimpleNamespace(**{name: Mock() for name in names})
    sd._configure_kernel32(k)
    assert k.CreateFileW.restype is wintypes.HANDLE
    assert k.CreateFileW.argtypes[0] is wintypes.LPCWSTR
    assert k.WriteFile.argtypes[0] is wintypes.HANDLE
    assert k.ReadFile.argtypes[0] is wintypes.HANDLE
    assert ctypes.sizeof(wintypes.HANDLE) == ctypes.sizeof(ctypes.c_void_p)


def test_decompress_img_passthrough(tmp_path):
    src = str(tmp_path / "already.img")
    out = sd.decompress(src, str(tmp_path / "out"), lambda _l: None)
    assert out == src


def test_decompress_unsupported_format_raises(tmp_path):
    with pytest.raises(ValueError):
        sd.decompress(str(tmp_path / "archive.tar"), str(tmp_path / "out"), lambda _l: None)


def test_decompress_xz_dispatch_and_name(tmp_path, monkeypatch):
    calls = {}

    def fake_xz(src, dest, on_line, on_progress):
        calls["dest"] = dest
        return dest

    monkeypatch.setattr(sd, "_decompress_xz", fake_xz)
    (tmp_path / "kali.img.xz").write_bytes(b"archive")
    out = sd.decompress(str(tmp_path / "kali.img.xz"), str(tmp_path / "out"), lambda _l: None)
    assert out.endswith("kali.img")
    # The image is unpacked beside its final name and moved there whole.
    assert calls["dest"] != out
    assert os.path.dirname(calls["dest"]) == os.path.dirname(out)


def test_decompress_matches_extension_case_insensitively(tmp_path, monkeypatch):
    # Discovery ignores case and keeps the asset name, so decompression must accept uppercase
    # extensions.
    routed = {}

    def fake_xz(src, dest, on_line, on_progress):
        routed["dest"] = dest
        return dest

    monkeypatch.setattr(sd, "_decompress_xz", fake_xz)
    (tmp_path / "Raspyjack-v2.0.IMG.XZ").write_bytes(b"archive")
    out = sd.decompress(str(tmp_path / "Raspyjack-v2.0.IMG.XZ"), str(tmp_path / "out"), lambda _l: None)
    assert out.endswith("Raspyjack-v2.0.IMG")
    assert "dest" in routed


def test_decompress_uppercase_img_passthrough(tmp_path):
    src = str(tmp_path / "Already.IMG")
    out = sd.decompress(src, str(tmp_path / "out"), lambda _l: None)
    assert out == src


def test_get_pi_profile_known_and_unknown():
    assert sd.get_pi_profile("pwnagotchi")["repo"] == "jayofelony/pwnagotchi"
    with pytest.raises(KeyError):
        sd.get_pi_profile("nope")


def test_max_sd_bytes_is_256_gib():
    assert sd._MAX_SD_BYTES == 256 * (1 << 30)


def test_download_image_streams_to_temp_not_the_shared_dest(tmp_path, monkeypatch):
    """Concurrent downloads share a cache path. Publishing only the complete file keeps readers
    from seeing partial or interleaved writes.
    """
    url = "https://github.com/o/r/releases/download/v1/pi.img"
    dest = tmp_path / "pi.img"
    seen = {"dest_existed_mid_stream": None}

    class FakeResp:
        is_redirect = False
        is_permanent_redirect = False
        headers = {"content-length": "6"}

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=1):
            for c in (b"abc", b"def"):
                seen["dest_existed_mid_stream"] = dest.exists()
                yield c

    monkeypatch.setattr(sd.requests, "get", lambda *a, **k: FakeResp())

    out = sd.download_image(url, str(tmp_path), _noline)

    assert out == str(dest)
    assert dest.read_bytes() == b"abcdef"
    assert seen["dest_existed_mid_stream"] is False


# Linux verification must bypass cached data and read with the same privileges as the write. A
# cached read can hide corruption. An unprivileged read can fail after a successful write. These
# tests cover the helpers only. Media verification needs a Linux bench.
import hashlib  # noqa: E402
import io  # noqa: E402


def test_hash_reader_reads_exactly_img_size_and_ignores_trailing():
    payload = b"A" * 2500
    reader = io.BytesIO(payload + b"JUNK-BEYOND-THE-IMAGE")
    h = hashlib.sha256()
    seen: list[float] = []
    sd._hash_reader(reader, len(payload), h, seen.append)
    assert h.hexdigest() == hashlib.sha256(payload).hexdigest()  # stops at img_size, ignores trailing
    assert seen and seen[-1] == 1.0


def test_hash_reader_stops_on_short_read():
    reader = io.BytesIO(b"AB")  # device returns fewer bytes than img_size
    h = hashlib.sha256()
    sd._hash_reader(reader, 100, h, None)
    assert h.hexdigest() == hashlib.sha256(b"AB").hexdigest()


def test_drop_block_cache_calls_fadvise_dontneed(monkeypatch):
    calls: list = []
    monkeypatch.setattr(sd.os, "posix_fadvise",
                        lambda fd, off, ln, adv: calls.append((fd, off, ln, adv)), raising=False)
    monkeypatch.setattr(sd.os, "POSIX_FADV_DONTNEED", 4, raising=False)
    sd._drop_block_cache(7, 4096)
    assert calls == [(7, 0, 4096, 4)]  # Force a read from the media.


def test_drop_block_cache_noop_without_fadvise(monkeypatch):
    monkeypatch.delattr(sd.os, "posix_fadvise", raising=False)
    sd._drop_block_cache(7, 4096)  # Windows and macOS lack this call.


def test_drop_block_cache_swallows_oserror(monkeypatch):
    def boom(*a):
        raise OSError("fadvise not supported here")
    monkeypatch.setattr(sd.os, "posix_fadvise", boom, raising=False)
    monkeypatch.setattr(sd.os, "POSIX_FADV_DONTNEED", 4, raising=False)
    sd._drop_block_cache(7, 4096)


class _FakeProc:
    def __init__(self, data: bytes, rc: int = 0):
        self.stdout = io.BytesIO(data)
        self.returncode = rc
        self.waited = False

    def wait(self):
        self.waited = True


def test_verify_read_via_sudo_dd_hashes_privileged_stream(monkeypatch):
    payload = b"Z" * 5000
    captured: dict = {}

    def fake_popen(argv, stdout=None, stderr=None):
        captured["argv"] = argv
        return _FakeProc(payload)

    monkeypatch.setattr(sd.subprocess, "Popen", fake_popen)
    h = hashlib.sha256()
    ok = sd._verify_read_via_sudo_dd("/dev/sdX", len(payload), h, None, lambda ln: None)
    assert ok is True
    assert h.hexdigest() == hashlib.sha256(payload).hexdigest()
    argv = captured["argv"]
    assert argv[0] == "sudo" and argv[1] == "dd"
    assert "iflag=direct" in argv
    assert "if=/dev/sdX" in argv


def test_verify_read_via_sudo_dd_fails_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(sd.subprocess, "Popen", lambda *a, **k: _FakeProc(b"", rc=1))
    assert sd._verify_read_via_sudo_dd("/dev/sdX", 0, hashlib.sha256(), None, lambda ln: None) is False


def test_verify_read_via_sudo_dd_fails_when_popen_raises(monkeypatch):
    def boom(*a, **k):
        raise OSError("sudo not found")
    monkeypatch.setattr(sd.subprocess, "Popen", boom)
    lines: list[str] = []
    assert sd._verify_read_via_sudo_dd("/dev/sdX", 0, hashlib.sha256(), None, lines.append) is False
    assert any("failed to start" in ln for ln in lines)
