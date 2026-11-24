"""A flash with no network writes a kept copy only by its record, and never a file put in its place.

Before, the offline copy was any file at a path the Qt window handed in, written at 0x0 as one
whole image whatever it was: sixteen bytes that are no image were flashed and reported as
flashed. Now a profile has no such path. Where GitHub cannot be asked, the copy is the kept
download whose record names the firmware and the build, with the SHA-256 of its record.
GitHub is stood in for (``tests/github_stand_in.py``): nothing is fetched, no tool is started
and no port is opened.
"""

from __future__ import annotations

import dataclasses
import hashlib
import urllib.error

import pytest

from src.core import downloads, flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.github_stand_in import serve

pytestmark = pytest.mark.usefixtures("an_esp32_on_the_port")

ADDRESS = "https://github.com/justcallmekoko/ESP32Marauder/releases/download/v1/esp32_marauder.bin"
NOT_AN_IMAGE = b"0123456789abcdef"


class _Core:
    """A release whose build cannot be downloaded: GitHub cannot be reached for it."""

    image_model = flash_core.IMAGE_MERGED

    def __init__(self):
        self.written = []

    def has_boot_chain(self, chip):
        return True

    def latest_release(self):
        return ("v1", [{"name": "esp32_marauder.bin", "url": ADDRESS, "chip": "esp32"}])

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def app_offset(self, chip):
        return "0x0"

    def support_files(self, chip, cache, on_line):
        return None

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.written.append(app_path)
        return 0


@pytest.fixture
def core(monkeypatch, tmp_path) -> _Core:
    core = _Core()
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: core)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    serve(monkeypatch, {ADDRESS: urllib.error.URLError("getaddrinfo failed")})
    return core


def _flash():
    return FlashEngine().flash_outcome(
        "COM5", FirmwareProfile(name="Marauder", chip="esp32", core_id="marauder"))


def _kept(tmp_path, content: bytes, **noted) -> None:
    path = tmp_path / "esp32_marauder.bin"
    path.write_bytes(content)
    downloads._write_record(str(path), downloads.Record(
        ADDRESS, hashlib.sha256(content).hexdigest(), len(content), "20261120_140300", **noted))


def test_a_profile_has_no_path_of_an_offline_copy_any_more():
    assert "offline_fallback_path" not in {f.name for f in dataclasses.fields(FirmwareProfile)}


def test_a_file_put_where_the_build_is_kept_is_not_flashed_offline(core, tmp_path):
    (tmp_path / "esp32_marauder.bin").write_bytes(NOT_AN_IMAGE)

    outcome = _flash()

    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message.endswith("No copy of esp32_marauder.bin is kept on this computer.")
    assert core.written == []


def test_an_empty_kept_copy_is_not_handed_to_esptool(core, tmp_path):
    _kept(tmp_path, b"", firmware="marauder", release="v0", build="esp32_marauder.bin")

    outcome = _flash()

    assert core.written == []
    assert outcome.message == ("Nothing was written. esp32_marauder.bin is empty or cannot be "
                               "read, so there is nothing in it to write.")


def test_a_kept_copy_of_another_firmware_is_not_flashed(core, tmp_path):
    _kept(tmp_path, NOT_AN_IMAGE, firmware="ghost_esp", release="v0", build="esp32_marauder.bin")

    outcome = _flash()

    assert outcome.wrote is False and core.written == []
