"""Hardware and network calls are simulated."""

from __future__ import annotations

import hashlib
import os


class _FakePipeProc:
    """If the reader closes early, dd gets SIGPIPE on its next write and exits with 141.
    Draining the pipe allows a clean exit.
    """

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0
        self.returncode = None
        self.stdout = self

    def read(self, n: int = -1) -> bytes:
        chunk = self._data[self._pos:] if n < 0 else self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def close(self) -> None:
        pass

    def wait(self) -> None:
        self.returncode = 0 if self._pos >= len(self._data) else 141


def test_verify_read_via_sudo_dd_drains_tail_so_good_write_is_not_sigpipe_failed(monkeypatch):
    from src.core.backends import sd_backend as sd

    img_size = sd._CHUNK + 512  # The image ends mid-block. Drain the tail to avoid SIGPIPE.
    blocks = (img_size + sd._CHUNK - 1) // sd._CHUNK
    total = blocks * sd._CHUNK
    payload = b"Z" * img_size
    proc = _FakePipeProc(payload + b"\x00" * (total - img_size))
    monkeypatch.setattr(sd.subprocess, "Popen", lambda *a, **k: proc)

    h = hashlib.sha256()
    ok = sd._verify_read_via_sudo_dd("/dev/sdX", img_size, h, None, lambda ln: None)
    assert ok is True
    assert proc.returncode == 0
    assert h.hexdigest() == hashlib.sha256(payload).hexdigest()  # hashes only img_size bytes


def test_nrf_dfu_pkg_from_hex_uses_unique_path_per_call(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    monkeypatch.setattr(FlashEngine, "_tool_and_file", lambda self, *_a, **_k: flash_engine._Ready(
        "/usr/bin/adafruit-nrfutil", str(tmp_path / "fw.hex"), "fw.hex", "intel hex"))
    packages = []

    def fake_run(argv, on_line, *, result=False):
        if "genpkg" in argv:  # out_zip is the last arg for both the adafruit and classic shapes
            packages.append(argv[-1])
            with open(argv[-1], "wb") as f:
                f.write(b"PK\x03\x04")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)
    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="",
                           raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})
    eng = FlashEngine()
    assert eng._flash_nrf_dfu("COM7", prof, None).ok and eng._flash_nrf_dfu("COM7", prof, None).ok

    assert len(packages) == 2 and os.path.dirname(packages[0]) != os.path.dirname(packages[1])


def test_flash_nrf_dfu_cleans_up_generated_pkg_dir(monkeypatch):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    # A raw .hex input requires a temporary package.
    monkeypatch.setattr(FlashEngine, "_tool_and_file", lambda self, *_a, **_k: flash_engine._Ready(
        "/usr/bin/adafruit-nrfutil", "/tmp/fw.hex", "fw.hex", "intel hex"))
    seen: dict = {}

    def fake_run(argv, on_line, *, result=False):
        if "genpkg" in argv:
            out = argv[-1]
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as f:
                f.write(b"PK\x03\x04")
            seen["pkg_dir"] = os.path.dirname(out)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)
    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="",
                           raw={"nrf_dfu_tool": "adafruit-nrfutil",
                                "nrf_dfu_pkg_generate": {"hw_version": 52}})
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is True
    assert "pkg_dir" in seen
    assert not os.path.isdir(seen["pkg_dir"])


def test_install_rayhunter_refuses_when_published_checksum_unverifiable(monkeypatch, tmp_path):
    from src.core.backends import adb_backend as adb

    zip_name = "rayhunter-x86_64.zip"
    assets = [
        {"name": zip_name, "browser_download_url": "https://github.com/x/r.zip"},
        {"name": zip_name + ".sha256", "browser_download_url": "https://github.com/x/r.zip.sha256"},
    ]
    monkeypatch.setattr(adb, "_github_latest", lambda repo: ("v1.0", assets))
    monkeypatch.setattr(adb, "_pick_platform_asset", lambda a: assets[0])
    monkeypatch.setattr(adb, "cache_dir", lambda: str(tmp_path))
    import pytest
    monkeypatch.setattr(adb, "_kept_archive", lambda *a, **k: pytest.fail("it was fetched"))
    # A published but empty/malformed checksum: expected_raw.split()[0] raises IndexError.
    from tests.github_stand_in import GitHub
    monkeypatch.setattr(adb, "_OPENER", GitHub({"https://github.com/x/r.zip.sha256": b""}))
    called = {"extract": False, "run": False}
    monkeypatch.setattr(adb, "_extract_zip", lambda *a, **k: called.__setitem__("extract", True))
    monkeypatch.setattr(adb, "_run_adb",
                        lambda *a, **k: (called.__setitem__("run", True), (0, ""))[1])

    lines: list[str] = []
    rc = adb.install_rayhunter(lines.append)
    assert rc == 1
    assert called == {"extract": False, "run": False}
    assert any("unverified" in ln.lower() for ln in lines)
