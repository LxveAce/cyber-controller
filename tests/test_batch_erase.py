"""Batch jobs pass erase_first to FlashEngine and must report a failed erase as a failed
job. test_flash_engine_erase_first checks the engine's write order.
"""
from __future__ import annotations


def _spy(monkeypatch, ok):
    from src.core.flash_engine import FirmwareProfile, FlashEngine
    prof = FirmwareProfile(id="marauder", core_id="marauder", chip="esp32")
    monkeypatch.setattr(FirmwareProfile, "from_file", classmethod(lambda cls, p: prof))
    seen = []
    monkeypatch.setattr(FlashEngine, "flash",
                        lambda self, port, profile, progress=None: (seen.append(profile) or ok))
    return seen


def test_job_erase_first_rides_onto_the_engine_profile(monkeypatch):
    from src.core import batch
    seen = _spy(monkeypatch, ok=True)
    bf = batch.BatchFlasher(on_line=lambda _s: None)
    bf.flash_sequential([batch.FlashJob(port="COM3", profile_id="marauder", erase_first=True)])
    assert seen and seen[0].erase_first is True


def test_no_erase_requested_leaves_it_off(monkeypatch):
    from src.core import batch
    seen = _spy(monkeypatch, ok=True)
    bf = batch.BatchFlasher(on_line=lambda _s: None)
    bf.flash_sequential([batch.FlashJob(port="COM3", profile_id="marauder")])
    assert seen and seen[0].erase_first is False


def test_a_failed_flash_including_a_failed_erase_fails_the_job(monkeypatch):
    from src.core import batch
    _spy(monkeypatch, ok=False)
    bf = batch.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential(
        [batch.FlashJob(port="COM3", profile_id="marauder", erase_first=True)])
    assert res[0].success is False and res[0].exit_code == 1


def test_a_successful_flash_succeeds(monkeypatch):
    from src.core import batch
    _spy(monkeypatch, ok=True)
    bf = batch.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential(
        [batch.FlashJob(port="COM3", profile_id="marauder", erase_first=True)])
    assert res[0].success is True and res[0].exit_code == 0
