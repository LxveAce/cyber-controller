"""Tests for ``src.core.flash_core`` — pure-stdlib firmware flash core.

Covered (no network, no esptool, no device):
    * ``_bootloader_offset`` per-chip offsets (incl. the ESP32-C5 0x2000 gotcha);
    * the profile registry size and ``get_profile`` lookups;
    * the ``_safe_cache_name`` path-traversal sink defense;
    * the ``_require_allowed_url`` SSRF allowlist (scheme + host).

``flash_core`` imports only the standard library, so it loads without any of the
heavy optional deps; the ``importorskip`` is belt-and-suspenders.
"""

from __future__ import annotations

import subprocess
import sys

import psutil
import pytest

flash_core = pytest.importorskip("src.core.flash_core")
from src.core import tool_process  # noqa: E402


@pytest.mark.parametrize("code, gone, available", [
    (0, True, True),
    (0, False, False),
    (1, True, False),
    (tool_process.NOT_STARTED, True, False),
    (tool_process.TIMED_OUT, True, False),
    (tool_process.OUTPUT_HELD, True, False),
])
def test_esptool_availability_requires_a_completed_owned_tree(monkeypatch, code, gone, available):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("must use owned capture")))

    def capture(argv, *, whole):
        calls.append((argv, whole))
        return tool_process.CaptureResult(code, "version", "", gone)

    monkeypatch.setattr(tool_process, "capture", capture)

    assert flash_core.esptool_available() is available
    assert calls == [(flash_core.esptool_argv("version"), 20)]


def test_esptool_availability_ends_a_child_holding_version_output(monkeypatch):
    actual_capture = tool_process.capture
    child_pid = []
    child_script = "import threading; threading.Event().wait()"
    script = ("import subprocess, sys\n"
              f"child = subprocess.Popen([sys.executable, '-c', {child_script!r}], "
              "stdout=sys.stdout, stderr=sys.stderr)\n"
              "print('esptool version 5', flush=True)\n"
              "print('child', child.pid, flush=True)\n")

    def capture(argv, *, whole):
        assert argv == flash_core.esptool_argv("version")
        assert whole == 20

        def saw_line(line, is_error):
            if not is_error and line.startswith("child "):
                child_pid.append(int(line.split()[1]))
                monkeypatch.setattr(tool_process, "LEFT_OPEN", 0)

        return actual_capture([sys.executable, "-c", script], whole=whole, on_line=saw_line)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert not flash_core.esptool_available()
    assert child_pid
    try:
        child = psutil.Process(child_pid[0])
        child.wait(timeout=10)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


def test_an_argument_cannot_claim_esptool_wrote_and_verified_a_region() -> None:
    regions = flash_core.WrittenRegions()
    regions.line("$ esptool write_flash Wrote 7 bytes at 0x1000.bin")
    regions.line("$ esptool write_flash Hash of data verified.bin")
    assert (regions.count, regions.verified) == (0, False)


def test_the_apps_own_echo_is_not_an_esptool_region() -> None:
    regions = flash_core.WrittenRegions()
    regions.line(tool_process.CommandEcho("Wrote 7 bytes at 0x1000 in 0.1 seconds."))
    regions.line(tool_process.CommandEcho("Hash of data verified."))
    assert (regions.count, regions.verified) == (0, False)


def test_a_filename_after_a_real_write_cannot_verify_it() -> None:
    regions = flash_core.WrittenRegions()
    regions.line("Wrote 7 bytes at 0x1000 in 0.1 seconds.")
    regions.line("Hash of data verified.bin")
    assert (regions.count, regions.verified) == (1, False)


# ── _bootloader_offset ───────────────────────────────────────────────

@pytest.mark.parametrize(
    "chip, expected",
    [
        # classic ESP32 + S2 -> 0x1000
        ("esp32", "0x1000"),
        ("esp32s2", "0x1000"),
        # S3 + most RISC-V parts -> 0x0
        ("esp32s3", "0x0"),
        ("esp32c3", "0x0"),
        ("esp32c6", "0x0"),
        # the C5 special case -> 0x2000 (flashing at 0x0 yields a board that never boots)
        ("esp32c5", "0x2000"),
    ],
)
def test_bootloader_offset(chip: str, expected: str) -> None:
    assert flash_core._bootloader_offset(chip) == expected


# ── Profile registry ─────────────────────────────────────────────────

def test_profiles_registry_size() -> None:
    assert len(flash_core.PROFILES) >= 15


def test_get_profile_marauder() -> None:
    prof = flash_core.get_profile("marauder")
    assert prof.id == "marauder"
    # marauder is the only profile that drives the suicide bundle flow.
    assert prof.supports_suicide is True


def test_get_profile_bruce() -> None:
    prof = flash_core.get_profile("bruce")
    assert prof.id == "bruce"
    # Bruce ships a merged single .bin flashed at 0x0.
    assert prof.image_model == flash_core.IMAGE_MERGED


def test_get_profile_unknown_raises_keyerror() -> None:
    with pytest.raises(KeyError):
        flash_core.get_profile("does-not-exist")


# ── _safe_cache_name (path-traversal sink defense) ───────────────────

@pytest.mark.parametrize(
    "bad_name",
    [
        "..",                 # parent-dir token
        "../evil.bin",        # posix traversal
        "..\\evil.bin",       # windows traversal
        "/abs/evil.bin",      # absolute posix
        "a/b",                # nested (separator)
        "a\\b",               # nested (windows separator)
        "C:\\x",              # drive prefix
        "",                   # empty
        ".",                  # current-dir token
    ],
)
def test_safe_cache_name_rejects(bad_name: str) -> None:
    with pytest.raises(ValueError):
        flash_core._safe_cache_name(bad_name)


def test_safe_cache_name_accepts_plain_basename() -> None:
    assert flash_core._safe_cache_name("fw.bin") == "fw.bin"


# ── _require_allowed_url (SSRF allowlist) ────────────────────────────

def test_require_allowed_url_accepts_https_github() -> None:
    url = "https://github.com/justcallmekoko/ESP32Marauder/releases/latest"
    assert flash_core._require_allowed_url(url) == url


def test_require_allowed_url_accepts_objects_githubusercontent() -> None:
    # GitHub release downloads 302 to objects.githubusercontent.com — must be allowed.
    url = "https://objects.githubusercontent.com/some/asset.bin"
    assert flash_core._require_allowed_url(url) == url


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://github.com/foo/bar",                 # non-https scheme
        "https://evil.com/payload.bin",              # off-allowlist host
        "https://169.254.169.254/latest/meta-data",  # cloud metadata SSRF target
        "ftp://github.com/x",                         # non-https scheme
        "https://github.com.evil.com/x",              # suffix-spoof host
        "",                                           # empty
    ],
)
def test_require_allowed_url_rejects(bad_url: str) -> None:
    with pytest.raises(ValueError):
        flash_core._require_allowed_url(bad_url)


# ── download_and_extract: a corrupt cached zip is re-downloaded, not blindly reused ──
def test_download_and_extract_redownloads_corrupt_cached_zip(monkeypatch, tmp_path) -> None:
    import io
    import zipfile

    from tests.github_stand_in import serve

    # A prior truncated download: nonzero size but NOT a valid zip.
    (tmp_path / "bundle.zip").write_bytes(b"partial download, not a real zip archive")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("merged.bin", b"FIRMWARE")
    serve(monkeypatch, {"https://github.com/x/y/bundle.zip": buf.getvalue()})

    out = flash_core.download_and_extract(
        "https://github.com/x/y/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin", lambda _s: None)
    with open(out, "rb") as f:
        assert f.read() == b"FIRMWARE"  # re-downloaded the valid zip and extracted from it


# ── the name a download is kept under: no device's, and none with a colon ──

DEVICES = ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
           *(port + digit for port in ("COM", "LPT") for digit in "0123456789\u00b9\u00b2\u00b3")]


def _not_a_name(name) -> str:
    return f"Nothing was written. {name!r} is not a name the app keeps a file under."


@pytest.mark.parametrize("name", [*(device + ".bin" for device in DEVICES),
                                  "COM3", "com3.zip", "Nul.bin", "AUX.tar.bin", "NUL .bin"])
def test_a_name_that_windows_takes_for_a_device_names_no_download(name) -> None:
    from src.core import downloads

    with pytest.raises(downloads.Refused) as refused:
        flash_core._safe_cache_name(name)

    assert str(refused.value) == _not_a_name(name)


@pytest.mark.parametrize("at", range(len("fw.bin") + 1))
def test_a_name_with_a_colon_at_any_place_names_no_download(at: int) -> None:
    from src.core import downloads

    name = "fw.bin"[:at] + ":" + "fw.bin"[at:]

    with pytest.raises(downloads.Refused) as refused:
        flash_core._safe_cache_name(name)

    assert str(refused.value) == _not_a_name(name)


@pytest.mark.parametrize("name", ["..", "../evil.bin", "..\\evil.bin", "/abs/evil.bin", "a/b",
                                  "a\\b", "C:\\x", "", ".", 5, None])
def test_every_name_that_is_refused_is_refused_in_the_same_words(name) -> None:
    from src.core import downloads

    with pytest.raises(downloads.Refused) as refused:
        flash_core._safe_cache_name(name)

    assert str(refused.value) == _not_a_name(name)
    assert isinstance(refused.value, ValueError), "the callers that catch a ValueError still do"


@pytest.mark.parametrize("name", ["fw.bin", "COM10.bin", "COMX.bin", "NULL.bin", "my.COM3.bin",
                                  "_NUL.bin", "esp32-generic.zip", "..bin", "a..b", "x.y.z"])
def test_a_plain_name_is_kept_as_it_is(name) -> None:
    assert flash_core._safe_cache_name(name) == name
