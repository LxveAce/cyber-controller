"""The profiles of the tools that are not esptool, each over its release as it was read.

The release is one of ``tests/recorded_releases.py``, served in the place of GitHub. The resolver
and the download are the real ones, into the store of the suite's throwaway home. The tools are
stood in for at ``shutil.which`` and ``flash_core._run_stream``: a stand-in prints no line and
gives 0, since no tool's lines were read. Every file is built by the test. No board, no drive and
no network.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import conftest
import pytest
from conftest import PROFILES_DIR

from src.core import downloads, flash_core, flash_engine, profile_loader
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.github_stand_in import serve
from tests.recorded_releases import served
from tests.tool_file_vectors import INTEL_HEX

PORT = "NO-SUCH-PORT-FOR-A-TEST"
FOUND = {"cc2538-bsl": "/usr/bin/cc2538-bsl", "hackrf_spiflash": "/usr/bin/hackrf_spiflash",
         "adafruit-nrfutil": "/usr/bin/adafruit-nrfutil"}


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder, ignore_errors=True)
    flash_core._downloaded_paths.clear()


class Tools:
    """The tools that are there, and each start of one with the bytes of each file it was
    handed, read while it runs."""

    def __init__(self, monkeypatch):
        self.started: list = []
        monkeypatch.setattr(flash_engine.shutil, "which", FOUND.get)
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def run(self, argv, on_line):
        handed = {word: Path(word).read_bytes() for word in argv[1:] if os.path.isfile(word)}
        self.started.append((list(argv), handed))
        return 0


@pytest.fixture
def tools(monkeypatch):
    return Tools(monkeypatch)


def builds(monkeypatch, pid: str) -> list:
    """The builds the profile's resolver finds in its release."""
    serve(monkeypatch, served(pid, {}))
    _tag, found = flash_core.get_profile(profile_loader.core_id_for(pid)).latest_release()
    return found


def flash(pid: str, variant: str = "") -> FlashOutcome:
    profile = FirmwareProfile.from_file(PROFILES_DIR / f"{pid}.json")
    profile.variant = variant
    return FlashEngine().flash_outcome(PORT, profile, lambda _pct, _msg: None)


def choose_one_of(count: int) -> str:
    return (f"Nothing was written yet. This firmware has {count} builds. Choose the one for your "
            "board and press Flash again.")


# -- Sniffle --------------------------------------------------------------------------------------

#: The eight files of Sniffle's table, each with its chip, and not the three _1M ones.
SNIFFLE = {"sniffle_cc1352p1_cc2652p1.hex": "cc2652p1", "sniffle_cc1352p7.hex": "cc1352p7",
           "sniffle_cc1352r1.hex": "cc1352r1", "sniffle_cc1354p10.hex": "cc1354p10",
           "sniffle_cc2651p3.hex": "cc2651p3", "sniffle_cc2652r1.hex": "cc2652r1",
           "sniffle_cc2652r7.hex": "cc2652r7", "sniffle_cc2652rb.hex": "cc2652rb"}


def test_sniffle_finds_the_eight_builds_of_its_table_each_with_its_chip(monkeypatch):
    assert {build["name"]: build["chip"] for build in builds(monkeypatch, "sniffle")} == SNIFFLE


def test_sniffle_with_no_build_named_asks_for_one_of_the_eight(monkeypatch, tools):
    serve(monkeypatch, served("sniffle", {}))

    outcome = flash("sniffle")

    assert outcome.wrote is False and outcome.message == choose_one_of(8)
    assert sorted(build["name"] for build in outcome.choose_from) == sorted(SNIFFLE)
    assert tools.started == []


def test_a_sniffle_build_that_is_named_reaches_cc2538_bsl_with_its_file(monkeypatch, tools):
    serve(monkeypatch, served("sniffle", {"sniffle_cc1352p7.hex": INTEL_HEX}))

    outcome = flash("sniffle", "sniffle_cc1352p7.hex")

    assert outcome == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert argv[:5] == ["/usr/bin/cc2538-bsl", "-p", PORT, "--bootloader-sonoff-usb", "-ewv"]
    assert os.path.basename(argv[5]) == "sniffle_cc1352p7.hex"
    assert handed == {argv[5]: INTEL_HEX}
