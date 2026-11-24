"""Multi-chip profiles need automatic chip detection. Using the first board's chip would hide valid
builds and make esptool reject other boards in the same profile.
"""

from __future__ import annotations

import types

import pytest

profile_loader = pytest.importorskip("src.core.profile_loader")
flash_engine = pytest.importorskip("src.core.flash_engine")
from src.core.flash_engine import FirmwareProfile  # noqa: E402
from src.core.resources import resource_path  # noqa: E402

_MULTI = {"boards": [{"name": "A", "chip": "esp32"}, {"name": "B", "chip": "esp32s3"}]}
_SINGLE = {"boards": [{"name": "A", "chip": "esp32s3"}, {"name": "B", "chip": "esp32s3"}]}


def test_select_chip_multichip_returns_auto():
    assert profile_loader.select_chip(_MULTI) == "auto"


def test_select_chip_singlechip_returns_that_chip():
    assert profile_loader.select_chip(_SINGLE) == "esp32s3"


def test_select_chip_requested_overrides_multichip():
    assert profile_loader.select_chip(_MULTI, requested_chip="esp32c3") == "esp32c3"


def test_select_chip_named_board_returns_its_chip():
    assert profile_loader.select_chip(_MULTI, board_name="B") == "esp32s3"


def test_m5stick_nemo_profile_autodetects():
    prof = FirmwareProfile.from_file(resource_path("src", "config", "profiles", "m5stick_nemo.json"))
    assert prof.chip == "auto", "m5stick_nemo must auto-detect (esp32 StickCPlus2 + esp32s3 Cardputer/S3)"


def test_multichip_profiles_autodetect():
    for stem in ("marauder", "ghost_esp", "airtag_scanner"):
        prof = FirmwareProfile.from_file(resource_path("src", "config", "profiles", stem + ".json"))
        assert prof.chip == "auto", f"{stem} spans multiple chips and must auto-detect"


def test_esp32div_is_multichip_not_forced_s3():
    # Upstream flash_div.py lists cyd and v1 as ESP32 and only v2 as ESP32-S3. Forcing S3 can
    # brick a classic board by writing the wrong boot chain.
    prof = FirmwareProfile.from_file(resource_path("src", "config", "profiles", "esp32_div.json"))
    assert prof.chip == "auto"
    board_chips = {(b.get("chip") if isinstance(b, dict) else getattr(b, "chip", None)) for b in prof.boards}
    assert "esp32" in board_chips and "esp32s3" in board_chips


def test_singlechip_profile_stays_pinned():
    prof = FirmwareProfile.from_file(resource_path("src", "config", "profiles", "m5gotchi.json"))
    assert prof.chip == "esp32s3", "single-chip profile must keep its chip (no needless detection)"


def test_list_variants_multichip_unions_all_board_chips(monkeypatch):
    fe = flash_engine.FlashEngine()

    class FakeCore:
        def latest_release(self):
            return ("v1", ["assets"])

        def variants_for_chip(self, assets, chip):
            return {
                "esp32": [{"name": "img_esp32"}],
                "esp32s3": [{"name": "img_s3"}],
            }.get(chip, [])

    monkeypatch.setattr(flash_engine.flash_core, "get_profile", lambda cid: FakeCore())
    prof = types.SimpleNamespace(
        name="Marauder",
        core_id="marauder",
        chip="auto",
        boards=[{"chip": "esp32"}, {"chip": "esp32s3"}],
    )
    listed = {(v["name"], v["kept"]) for v in fe.list_variants(prof)}
    assert listed == {("img_esp32", ""), ("img_s3", "")}, "a build with no address is listed too"


def test_a_build_whose_name_no_file_is_kept_under_is_listed_with_no_kept_copy(monkeypatch):
    class FakeCore:
        def latest_release(self):
            return ("v1", ["assets"])

        def variants_for_chip(self, assets, chip):
            return [{"name": "../img.bin", "url": "u1"}, {"name": "C:img.bin", "url": "u2"}]

    monkeypatch.setattr(flash_engine.flash_core, "get_profile", lambda cid: FakeCore())
    prof = types.SimpleNamespace(name="Marauder", core_id="marauder", chip="esp32", boards=[])

    listed = flash_engine.FlashEngine().builds_of(prof)

    assert [(v["name"], v["kept"]) for v in listed.builds] == [("../img.bin", ""),
                                                                ("C:img.bin", "")]
