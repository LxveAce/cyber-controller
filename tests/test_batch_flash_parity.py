"""Batch and single flashes must use the same engine profile. Changes to extra_args or
core_id can alter what gets written to the board. A fake FlashEngine.flash captures the
profile without running esptool or accessing the network.
"""
from __future__ import annotations


def test_download_variant_image_zip_and_raw(monkeypatch):
    from src.core import flash_core
    calls: dict = {}

    def _raw(url, _cache, name, _on):
        calls["raw"] = (url, name)
        return "/raw.bin"

    def _zip(url, _cache, an, mem, _on):
        calls["zip"] = (url, an, mem)
        return "/x.bin"

    monkeypatch.setattr(flash_core, "download_to", _raw)
    monkeypatch.setattr(flash_core, "download_and_extract", _zip)

    raw = flash_core.download_variant_image({"url": "u", "name": "app.bin"}, "/c", lambda _s: None)
    assert raw == "/raw.bin" and calls["raw"] == ("u", "app.bin") and "zip" not in calls

    calls.clear()
    zp = flash_core.download_variant_image(
        {"url": "z", "name": "board.bin", "zip_member": "merged.bin", "zip_name": "bundle.zip"},
        "/c", lambda _s: None)
    assert zp == "/x.bin" and calls["zip"] == ("z", "bundle.zip", "merged.bin")


def _spy_engine(monkeypatch, ok=True):
    """Capture (port, profile) calls against a fixed profile with extra_args and return
    *ok* from the fake flash.
    """
    from src.core.flash_engine import FirmwareProfile, FlashEngine
    prof = FirmwareProfile(id="marauder", core_id="marauder", chip="esp32",
                           extra_args=["--after", "no_reset"], flash_mode="app")
    monkeypatch.setattr(FirmwareProfile, "from_file", classmethod(lambda cls, path: prof))
    calls = []

    def fake_flash(self, port, profile, progress=None):
        calls.append((port, profile))
        if progress:
            progress(100, "flash complete")
        return ok

    monkeypatch.setattr(FlashEngine, "flash", fake_flash)
    return calls, prof


def test_batch_delegates_to_the_one_flash_path(monkeypatch):
    from src.core import batch as batch_mod
    calls, prof = _spy_engine(monkeypatch, ok=True)
    bf = batch_mod.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential([batch_mod.FlashJob(port="COM3", profile_id="marauder")])
    assert len(calls) == 1
    port, passed = calls[0]
    assert port == "COM3" and passed is prof
    assert res[0].success is True and res[0].exit_code == 0


def test_job_options_and_extra_args_flow_through(monkeypatch):
    from src.core import batch as batch_mod
    calls, _prof = _spy_engine(monkeypatch, ok=True)
    bf = batch_mod.BatchFlasher(on_line=lambda _s: None)
    bf.flash_sequential([batch_mod.FlashJob(port="COM3", profile_id="marauder",
                                            erase_first=True, mode="full", variant_name="cyd")])
    _, passed = calls[0]
    assert passed.erase_first is True and passed.flash_mode == "full" and passed.variant == "cyd"
    assert passed.extra_args == ["--after", "no_reset"]
    assert passed.core_id == "marauder"


def test_a_flashengine_failure_fails_the_job(monkeypatch):
    from src.core import batch as batch_mod
    _spy_engine(monkeypatch, ok=False)
    bf = batch_mod.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential([batch_mod.FlashJob(port="COM3", profile_id="marauder")])
    assert res[0].success is False and res[0].exit_code == 1


def test_a_load_error_fails_only_that_job(monkeypatch):
    from src.core import batch as batch_mod
    from src.core.flash_engine import FirmwareProfile
    def boom(cls, p):
        raise FileNotFoundError("nope")
    monkeypatch.setattr(FirmwareProfile, "from_file", classmethod(boom))
    bf = batch_mod.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential([batch_mod.FlashJob(port="COM3", profile_id="does-not-exist")])
    assert len(res) == 1 and res[0].success is False and res[0].error
