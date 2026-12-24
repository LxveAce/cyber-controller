"""SD profiles require confirmation before the engine delegates to the backend. A stub
prevents network access and real device writes.
"""

from __future__ import annotations

import pytest

from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashStatus

sd_backend = pytest.importorskip("src.core.backends.sd_backend")


_ASSET = {"name": "pwnagotchi.img.xz",
          "url": "https://github.com/jayofelony/pwnagotchi/releases/download/v2/pwnagotchi.img.xz",
          "size": 10}


_DRIVE = {"device": "/dev/sdb"}


def test_flash_sd_image_delegates_to_backend_with_confirm(monkeypatch):
    rec = {}

    def fake_flash_sd(profile_id, asset, target, on_line, on_progress=None,
                      confirmed=False, verify=True, before_open=None):
        rec.update(profile_id=profile_id, asset=asset, device=target.device,
                   confirmed=confirmed, verify=verify)
        # The engine's mark of the write, made as the drive is about to be opened.
        before_open()
        rec["marked"] = True
        on_line("[sd] downloading...")
        if on_progress:
            on_progress(0.5)
        return 0

    monkeypatch.setattr(sd_backend, "flash_sd", fake_flash_sd)

    lines = []
    eng = FlashEngine()
    ok = eng.flash_sd_image("pwnagotchi", _ASSET, "/dev/sdb",
                            lambda pct, msg: lines.append((pct, msg)), confirmed=True,
                            expected_target=_DRIVE)
    assert ok is True
    assert rec == {"profile_id": "pwnagotchi", "asset": _ASSET, "device": "/dev/sdb",
                   "confirmed": True, "verify": True, "marked": True}
    # on_progress(0.5) -> 50%, and the last log line is bridged onto the (percent, message) cb.
    assert (50, "[sd] downloading...") in lines
    assert eng.status is FlashStatus.DONE


def test_flash_sd_image_requires_confirmation(monkeypatch):
    called = {"flash": False}
    monkeypatch.setattr(sd_backend, "flash_sd",
                        lambda *a, **k: called.__setitem__("flash", True) or 0)

    eng = FlashEngine()
    with pytest.raises(ValueError):
        eng.flash_sd_image("pwnagotchi", _ASSET, "/dev/sdb", confirmed=False,
                           expected_target=_DRIVE)
    # Without confirmation the backend must never attempt a write.
    assert called["flash"] is False


def test_flash_sd_image_returns_false_on_nonzero_rc(monkeypatch):
    monkeypatch.setattr(sd_backend, "flash_sd", lambda *a, **k: 1)
    eng = FlashEngine()
    assert eng.flash_sd_image("raspyjack", _ASSET, "/dev/sdb", confirmed=True,
                              expected_target=_DRIVE) is False
    assert eng.status is FlashStatus.ERROR


def test_flash_sd_image_false_on_backend_exception(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no such device")

    monkeypatch.setattr(sd_backend, "flash_sd", boom)
    eng = FlashEngine()
    # A backend blow-up is caught and reported as failure, never a false success.
    assert eng.flash_sd_image("kali-arm", _ASSET, "/dev/sdb", confirmed=True,
                              expected_target=_DRIVE) is False
    assert eng.status is FlashStatus.ERROR


def test_discover_sd_images_delegates(monkeypatch):
    rec = {}

    def fake_discover(profile_id, on_line):
        rec["profile_id"] = profile_id
        on_line("[sd] querying...")
        return [_ASSET]

    monkeypatch.setattr(sd_backend, "discover_images", fake_discover)

    lines = []
    eng = FlashEngine()
    out = eng.discover_sd_images("pwnagotchi", lambda pct, msg: lines.append(msg))
    assert out == [_ASSET]
    assert rec["profile_id"] == "pwnagotchi"
    assert "[sd] querying..." in lines


def test_the_sd_handler_writes_nothing_and_says_so_in_plain_words(monkeypatch):
    def must_not_write(*a, **k):
        raise AssertionError("the serial SD handler must never attempt a destructive write")

    monkeypatch.setattr(sd_backend, "flash_sd", must_not_write)

    lines = []
    prof = FirmwareProfile(name="Pwnagotchi", id="pwnagotchi", backend="sd")
    outcome = FlashEngine()._flash_sd("COM5", prof, lambda pct, msg: lines.append(msg))
    assert outcome.ok is False and outcome.wrote is False
    assert lines == ["Nothing was written. Writing SD card images is not available in the "
                     "workspace yet."]


def test_sd_backends_registered():
    eng = FlashEngine()
    assert eng._backends["sd"] == eng._flash_sd
    assert eng._backends["sd-image"] == eng._flash_sd
