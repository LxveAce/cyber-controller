"""SD safety checks use temporary files and never write to a card."""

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


def test_validate_write_target_returns_matching_removable_card():
    card = {"device": "/dev/sdb", "removable": True, "size": 16 * 10**9}
    assert sd._validate_write_target("/dev/sdb", [card], _noline) is card


def test_validate_write_target_refuses_non_removable():
    card = {"device": "/dev/sda", "removable": False, "size": 500 * 10**9}
    with pytest.raises(ValueError):
        sd._validate_write_target("/dev/sda", [card], _noline)


def test_validate_write_target_refuses_at_or_over_cap():
    card = {"device": "/dev/sdb", "removable": True, "size": sd._MAX_SD_BYTES}
    with pytest.raises(ValueError):
        sd._validate_write_target("/dev/sdb", [card], _noline)


def test_validate_write_target_allows_just_under_cap():
    card = {"device": "/dev/sdb", "removable": True, "size": sd._MAX_SD_BYTES - 1}
    assert sd._validate_write_target("/dev/sdb", [card], _noline) is card


def test_validate_write_target_zero_size_skips_cap_check():
    card = {"device": "/dev/sdb", "removable": True, "size": 0}
    assert sd._validate_write_target("/dev/sdb", [card], _noline) is card


def test_validate_write_target_device_not_found():
    cards = [{"device": "/dev/sdb", "removable": True, "size": 0}]
    with pytest.raises(ValueError):
        sd._validate_write_target("/dev/sdz", cards, _noline)


# ── decompress format dispatch ────────────────────────────────────────────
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
    out = sd.decompress(str(tmp_path / "kali.img.xz"), str(tmp_path / "out"), lambda _l: None)
    assert out.endswith("kali.img")
    assert calls["dest"].endswith("kali.img")


def test_get_pi_profile_known_and_unknown():
    assert sd.get_pi_profile("pwnagotchi")["repo"] == "jayofelony/pwnagotchi"
    with pytest.raises(KeyError):
        sd.get_pi_profile("nope")


def test_max_sd_bytes_is_256_gib():
    assert sd._MAX_SD_BYTES == 256 * (1 << 30)
