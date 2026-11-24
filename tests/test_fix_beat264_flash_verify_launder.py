"""A pinned build whose SHA-256 does not match ends the flash, and takes no kept copy instead.

`_flash_esptool` once ran the pin check inside the try that wrapped the download, and the broad
`except Exception` fell through to the offline copy, which nothing held against the pin. A
tamper signal was taken for a network that did not answer. The pin is now held after the
download, outside it, and a kept copy is taken only where GitHub cannot be asked. A pinned
kept copy is held against its pin too.

The write is stood in for, and so is GitHub (``tests/github_stand_in.py``): nothing is fetched
and no port is opened.
"""
from __future__ import annotations

import hashlib
import urllib.error

import pytest

from src.core import downloads, flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.esp_image_vectors import esp_image_bytes
from tests.github_stand_in import serve

pytestmark = pytest.mark.usefixtures("an_esp32_on_the_port")

_APP = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)
_PIN = hashlib.sha256(_APP).hexdigest()
_ADDRESS = "https://github.com/someone/firmware/releases/download/v1/app.bin"
_VARIANT = {"name": "app.bin", "url": _ADDRESS, "chip": "esp32", "sha256": _PIN,
            "offset": "0x10000"}


class _FakeCore:
    image_model = flash_core.IMAGE_MERGED

    def __init__(self):
        self.written = []

    def has_boot_chain(self, chip):
        return True

    def latest_release(self):
        return ("v1", [_VARIANT])

    def variants_for_chip(self, assets, chip):
        return [_VARIANT]

    def support_files(self, chip, cache, on_line):
        return None

    def app_offset(self, chip):
        return "0x0"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        with open(app_path, "rb") as f:
            self.written.append(f.read())
        return 0


def _a_pinned_copy_is_kept(folder) -> None:
    kept = folder / "app.bin"
    kept.write_bytes(_APP)
    downloads._write_record(str(kept), downloads.Record(
        _ADDRESS, _PIN, len(_APP), "20261120_140300", firmware="bluejammer-esp32",
        release="v0", build="app.bin"))


@pytest.fixture
def core(monkeypatch, tmp_path) -> _FakeCore:
    core = _FakeCore()
    monkeypatch.setattr(flash_core, "get_profile", lambda pid: core)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    _a_pinned_copy_is_kept(tmp_path)
    return core


def _flash():
    # core_id must be a real flash_core.PROFILES key so _flash_esptool doesn't bail early;
    # get_profile is monkeypatched, so which real key we pick doesn't matter.
    return FlashEngine().flash_outcome(
        "COM5", FirmwareProfile(chip="esp32", core_id="bluejammer-esp32"))


def test_pinned_sha_mismatch_hard_fails_and_takes_no_kept_copy(monkeypatch, core):
    serve(monkeypatch, {_ADDRESS: b"downloaded-but-tampered"})

    outcome = _flash()

    assert outcome.ok is False, "a pinned-hash mismatch must HARD-FAIL, not report success"
    assert core.written == [], "a tamper failure must NOT be laundered into a kept copy"


def test_a_download_github_could_not_answer_writes_the_pinned_kept_copy(monkeypatch, core):
    serve(monkeypatch, {_ADDRESS: urllib.error.URLError("network down")})

    outcome = _flash()

    assert outcome.ok is True and core.written == [_APP]
    assert outcome.message.startswith("Flashed the copy of app.bin from release v0")


def test_a_copy_kept_of_an_earlier_pin_is_not_the_build_any_more(monkeypatch, core, tmp_path):
    """The profile pins other bytes now. The copy is whole, and of the build, and not the pin's."""
    other = b"the build as it was pinned before"
    (tmp_path / "app.bin").write_bytes(other)
    downloads._write_record(str(tmp_path / "app.bin"), downloads.Record(
        _ADDRESS, hashlib.sha256(other).hexdigest(), len(other), "20261120_140300",
        firmware="bluejammer-esp32", release="v0", build="app.bin"))
    serve(monkeypatch, {_ADDRESS: urllib.error.URLError("network down")})

    outcome = _flash()

    assert outcome.message.endswith("No copy of app.bin is kept on this computer.")
    assert core.written == []


def test_a_pinned_kept_copy_that_is_not_its_pins_is_not_written(monkeypatch, core, tmp_path):
    (tmp_path / "app.bin").write_bytes(b"another file")
    serve(monkeypatch, {_ADDRESS: urllib.error.URLError("network down")})

    outcome = _flash()

    assert outcome.ok is False and core.written == []
