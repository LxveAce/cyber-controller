"""FlashEngine._flash_qflipper — the Flipper (Momentum/Unleashed/RogueMaster) path must download
the real package and hand its firmware to qFlipper-cli, and must NEVER report success without one.
Regression for the bug where the shipped download profiles (local_path="") launched a bare qFlipper
and returned rc 0 (and the later one where qFlipper.exe --install, a non-existent flag, opened the
GUI and flashed nothing).

No hardware / network — the release, the download, qFlipper's place and the start of qFlipper-cli
are stubbed. The package is built by the test from its layout."""

from __future__ import annotations

import os
import tarfile
import zlib

import pytest

from tests.tool_file_vectors import dfuse_file, flipper_package

CLI = "/opt/qflipper/qFlipper-cli"


class FakeCore:
    def latest_release(self):
        return ("v1", [{"name": "fw.tgz", "url": "http://x/fw.tgz", "chip": "flipper"}])

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def default_variant(self, assets, chip):
        return assets[0] if assets else None


def _wire(monkeypatch, tmp_path, rec):
    from src.core import flash_core, qflipper_tool

    package = str(flipper_package(tmp_path / "fw.tgz"))
    monkeypatch.setattr(flash_core, "PROFILES", {"momentum": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: FakeCore())
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda *_a: qflipper_tool.QFlipperTools(cli=CLI, gui=None, source="PATH"))

    def fake_download(build, cache, on_line):
        rec["downloaded"] = (build["url"], build["name"])
        return package

    monkeypatch.setattr(flash_core, "download_variant_image", fake_download)


def test_qflipper_downloads_real_package_and_hands_it_to_the_cli(monkeypatch, tmp_path):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    _wire(monkeypatch, tmp_path, rec)

    def fake_run(argv, on_line, **_kwargs):
        rec["argv"] = list(argv)
        with open(argv[-1], "rb") as dfu:
            rec["dfu"] = dfu.read()
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")
    assert FlashEngine()._flash_qflipper("COM5", prof, None).ok is True
    assert rec.get("downloaded") == ("http://x/fw.tgz", "fw.tgz")   # a real download happened
    assert rec["argv"][:4] == [CLI, "-d", "1", "firmware"]           # the CLI, not bare qFlipper
    assert os.path.basename(rec["argv"][4]) == "firmware.dfu"
    assert rec["dfu"] == dfuse_file()                                # the package's own firmware


def test_qflipper_returns_false_when_cli_flash_fails(monkeypatch, tmp_path):
    """A non-zero qFlipper-cli exit (no device, wrong port) is a failure, never faked."""
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    _wire(monkeypatch, tmp_path, {})
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: 1)

    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")
    assert FlashEngine()._flash_qflipper("COM5", prof, None).ok is False


def test_qflipper_returns_false_when_release_unavailable(monkeypatch, tmp_path):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    class BoomCore:
        def latest_release(self):
            raise RuntimeError("offline")

    _wire(monkeypatch, tmp_path, {})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: BoomCore())
    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")
    outcome = FlashEngine()._flash_qflipper("COM5", prof, None)
    assert outcome.ok is False and outcome.wrote is False  # no false success


def test_qflipper_returns_false_when_no_profile_and_no_local_package(monkeypatch, tmp_path):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    _wire(monkeypatch, tmp_path, {})
    monkeypatch.setattr(flash_core, "PROFILES", {})  # core_id not resolvable
    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")
    outcome = FlashEngine()._flash_qflipper("COM5", prof, None)
    assert outcome.ok is False and outcome.wrote is False


def test_what_was_taken_out_of_the_package_is_not_left_lying(monkeypatch, tmp_path):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    taken = []
    _wire(monkeypatch, tmp_path, {})

    def fake_run(argv, on_line, **_kwargs):
        taken.append(argv[4])
        assert os.path.isfile(argv[4])
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)
    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")

    assert FlashEngine()._flash_qflipper("COM5", prof, None).ok is True
    assert len(taken) == 1 and not os.path.exists(os.path.dirname(taken[0]))


def test_a_package_with_resources_is_said_to_leave_them_out(monkeypatch, tmp_path):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine
    from tests.tool_file_vectors import tar_file

    _wire(monkeypatch, tmp_path, {})
    package = str(tar_file(tmp_path / "res.tgz", "f7-update-x/firmware.dfu",
                           "f7-update-x/resources.ths"))
    monkeypatch.setattr(flash_core, "download_variant_image", lambda build, cache, on_line: package)
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: 0)
    said = []
    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")

    FlashEngine()._flash_qflipper("COM5", prof, lambda pct, msg: said.append(msg))

    assert any(line.startswith("[info] Installing the Core firmware headlessly (qFlipper-cli).")
               for line in said)


@pytest.mark.parametrize("error", [
    OSError("the disk is full"), EOFError("ends too soon"),
    RuntimeError("no firmware.dfu in the update bundle (found: nothing)."),
    tarfile.ReadError("bad header"), zlib.error("bad data")],
    ids=["an OS error", "an end too soon", "no firmware", "no tar", "bad data"])
def test_a_package_that_the_firmware_cannot_be_taken_out_of_wrote_nothing(
        monkeypatch, tmp_path, error):
    from src.core import flash_core, qflipper_tool
    from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome

    _wire(monkeypatch, tmp_path, {})

    def failing(path, dest):
        raise error

    monkeypatch.setattr(qflipper_tool, "extract_firmware_dfu", failing)
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line: pytest.fail("qFlipper-cli was started"))
    prof = FirmwareProfile(backend="qflipper", core_id="momentum", local_path="", flash_mode="full")

    outcome = FlashEngine()._flash_qflipper("COM5", prof, None)

    assert outcome == FlashOutcome(
        False, wrote=False,
        message=f"Nothing was written. The firmware could not be taken out of fw.tgz: {error}")
