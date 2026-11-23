"""A build named by a piece of its name is taken only where the piece fits that build alone.

"cyd_2432S028" stands in BOTH "..._cyd_2432S028.bin" (ILI9341) and "..._cyd_2432S028_2usb.bin"
(ST7789). The loose substring matcher returned whichever GitHub happened to list first, so an
unlucky order flashed the wrong display driver (white/garbled screen). Such a name is now
refused with the builds it fits, and the person chooses one.
"""

from __future__ import annotations

import pytest

flash_engine = pytest.importorskip("src.core.flash_engine")


_BOTH_2USB_FIRST = [
    "esp32_marauder_v1_cyd_2432S028_2usb.bin",  # superset listed FIRST — the failure ordering
    "esp32_marauder_v1_cyd_2432S028.bin",
]
_Z_STACK = ["CC2652R7_coordinator_20250321.zip", "CC2652R_coordinator_20250321.zip",
            "CC2652RB_coordinator_20250321.zip"]


def _resolve(names, requested, chips=None):
    builds = [{"name": n, "label": n, "chip": (chips or {}).get(n, "esp32")} for n in names]
    return flash_engine.FlashEngine._named_build(builds, requested, lambda *_: None, None, "")


def _fits_more_than_one(requested):
    return (f"Nothing was written. {requested} fits more than one build of this firmware. "
            "Choose one.")


def test_a_fragment_of_two_builds_is_refused_with_both():
    picked = _resolve(_BOTH_2USB_FIRST, "cyd_2432S028")

    assert isinstance(picked, flash_engine.FlashOutcome) and picked.wrote is False
    assert picked.message == _fits_more_than_one("cyd_2432S028")
    assert [build["name"] for build in picked.choose_from] == _BOTH_2USB_FIRST


def test_2usb_fragment_picks_2usb_asset():
    picked = _resolve(_BOTH_2USB_FIRST, "cyd_2432S028_2usb")
    assert picked["name"] == "esp32_marauder_v1_cyd_2432S028_2usb.bin"


def test_exact_name_still_wins():
    picked = _resolve(_BOTH_2USB_FIRST, "esp32_marauder_v1_cyd_2432S028.bin")
    assert picked["name"] == "esp32_marauder_v1_cyd_2432S028.bin"


def test_the_whole_name_is_found_whatever_its_case():
    picked = _resolve(_BOTH_2USB_FIRST, " ESP32_marauder_v1_CYD_2432S028.BIN ")
    assert picked["name"] == "esp32_marauder_v1_cyd_2432S028.bin"


def test_a_piece_that_runs_on_into_a_longer_piece_fits_nothing():
    """"CC2652R" begins "CC2652R7_..." and "CC2652RB_...", but no piece of them is it."""
    assert _resolve(["CC2652R7_coordinator_20250321.zip"], "CC2652R") is None
    assert _resolve(["CC2652R7_coordinator_20250321.zip"], "2652R7") is None


def test_a_name_that_is_a_chip_takes_the_build_of_that_chip():
    chips = {"CC2652R7_coordinator_20250321.zip": "cc2652r7",
             "CC2652R_coordinator_20250321.zip": "cc2652r",
             "CC2652RB_coordinator_20250321.zip": "cc2652rb"}

    assert _resolve(_Z_STACK, "CC2652R", chips)["name"] == "CC2652R_coordinator_20250321.zip"


def test_a_piece_ends_at_a_dash_a_dot_an_underscore_or_the_end_of_the_name():
    names = ["fw-hackrf", "fw.portarf.bin", "fw_hpro_v2.bin", "fwhackrf2"]

    assert _resolve(names, "hackrf")["name"] == "fw-hackrf"
    assert _resolve(names, "portarf")["name"] == "fw.portarf.bin"
    assert _resolve(names, "hpro")["name"] == "fw_hpro_v2.bin"
    assert _resolve(names, "hackrf2") is None


def test_a_piece_ends_at_a_dash_inside_a_name():
    assert _resolve(["fw-hackrf-one.bin", "fw-hackrfx.bin"], "hackrf")["name"] == (
        "fw-hackrf-one.bin")


def test_a_dot_in_the_name_asked_is_a_dot():
    assert _resolve(["fw_v2x4.bin", "fw_v2.4.bin"], "v2.4")["name"] == "fw_v2.4.bin"


def test_the_whole_name_is_taken_before_the_names_it_is_a_piece_of():
    names = ["x_FW.bin", "FW.bin"]

    assert _resolve(names, "fw.bin")["name"] == "FW.bin"


def test_the_whole_name_is_taken_before_a_chip_of_that_name():
    chips = {"cc2652r": "x", "b.zip": "cc2652r"}

    assert _resolve(["b.zip", "cc2652r"], "cc2652r", chips)["name"] == "cc2652r"


def test_a_chip_that_is_no_piece_of_a_name_names_the_builds_of_that_chip():
    chips = {"fw-one.zip": "lpc43xx", "fw-two.zip": "lpc43xx", "fw-three.zip": "nrf52840"}

    picked = _resolve(list(chips), "lpc43xx", chips)

    assert [build["name"] for build in picked.choose_from] == ["fw-one.zip", "fw-two.zip"]


def test_a_chip_is_found_whatever_its_case():
    assert _resolve(["a.zip", "b.zip"], "cc2652r", {"b.zip": "CC2652R"})["name"] == "b.zip"


def test_the_label_names_no_build():
    builds = [{"name": "fw-a.bin", "label": "CYD 2.8 inch", "chip": "esp32"}]

    assert flash_engine.FlashEngine._named_build(
        builds, "2.8 inch", lambda *_: None, None, "") is None


def test_the_build_taken_and_the_builds_refused_are_said_in_the_log():
    lines = []
    builds = [{"name": n, "label": n, "chip": "esp32"} for n in _BOTH_2USB_FIRST]

    flash_engine.FlashEngine._named_build(builds, "cyd_2432S028_2usb", lines.append, None, "")
    flash_engine.FlashEngine._named_build(builds, "cyd_2432S028", lines.append, None, "")

    assert lines == [
        "[variant] esp32_marauder_v1_cyd_2432S028_2usb.bin (matched 'cyd_2432S028_2usb')",
        "[variant] cyd_2432S028 fits 2 builds"]
