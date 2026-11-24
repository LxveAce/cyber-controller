"""The Marauder profile places every build of the release by upstream's own table of targets.

``tests/fixtures/marauder/targets.json`` is a copy of that table, with the address it was read
from and the day it was read. Each of its thirty targets is named the way the release names its
build, and the shipped profile has to give the build upstream's chip and a label of its own.
The release is stood in for, and nothing is fetched.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.core import flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine

HERE = Path(__file__).resolve().parent
UPSTREAM = json.loads((HERE / "fixtures" / "marauder" / "targets.json").read_text(encoding="utf-8"))
TARGETS = UPSTREAM["targets"]
PROFILE = HERE.parent / "src" / "config" / "profiles" / "marauder.json"
#: The builds this profile names in upstream's own words, by their part of the name.
IN_UPSTREAMS_WORDS = {"poom", "ws_c5_35", "xiao_esp32c5", "m5stack_core2_aws"}


def asset(target: dict) -> str:
    return f"esp32_marauder_v1_20_0_20261028_{target['assetSuffix']}.bin"


@pytest.fixture
def builds(monkeypatch):
    """Every build of the release, as the shipped profile reads it, by its name."""
    release = [{"name": asset(target), "browser_download_url": (
        f"https://github.com/justcallmekoko/ESP32Marauder/releases/download/v1.20.0/"
        f"{asset(target)}")} for target in TARGETS]
    monkeypatch.setattr(flash_core, "_github_latest", lambda url: ("v1.20.0", release))
    _tag, found = flash_core.get_profile("marauder").latest_release()
    return {build["name"]: build for build in found}


def test_the_copy_of_upstreams_table_says_where_it_is_from():
    assert UPSTREAM["address"] == ("https://raw.githubusercontent.com/justcallmekoko/"
                                   "ESP32Marauder/v1.20.0/installer/targets.json")
    assert UPSTREAM["read"] == "2026-11-23" and len(TARGETS) == 30
    assert len({target["assetSuffix"] for target in TARGETS}) == 30


@pytest.mark.parametrize("target", TARGETS, ids=[target["assetSuffix"] for target in TARGETS])
def test_each_build_is_for_upstreams_chip_and_has_a_label(builds, target):
    build = builds[asset(target)]

    assert build["chip"] == target["esptoolChip"]
    assert build["label"] != build["name"], "a build with no label is offered by its file name"


@pytest.mark.parametrize("target", [target for target in TARGETS
                                    if target["assetSuffix"] in IN_UPSTREAMS_WORDS],
                         ids=lambda target: target["assetSuffix"])
def test_the_builds_the_profile_had_no_word_for_are_named_as_upstream_names_them(
        builds, target):
    assert builds[asset(target)]["label"] == target["displayName"]


def test_both_bffbs_are_labelled_so_that_each_finds_its_own_build(builds):
    """Upstream has two: the Marauder Dev Board Pro, an ESP32, whose other name is BFFB, and
    the BFFB v2, which takes the build of the ESP32-C5-DevKitC-1."""
    by_suffix = {target["assetSuffix"]: target for target in TARGETS}
    pro, v2 = by_suffix["marauder_dev_board_pro"], by_suffix["esp32c5devkitc1"]
    assert "BFFB" in pro["aliases"] and "BFFB V2" in v2["aliases"]

    assert builds[asset(pro)]["label"] == "Marauder Dev Board Pro (BFFB)"
    assert builds[asset(v2)]["label"] == "ESP32-C5-DevKitC-1 (BFFB v2)"
    assert (builds[asset(pro)]["chip"], builds[asset(v2)]["chip"]) == ("esp32", "esp32c5")


def test_the_boards_of_the_profile_have_upstreams_chips():
    boards = {board["name"]: board["chip"]
              for board in json.loads(PROFILE.read_text(encoding="utf-8"))["boards"]}

    assert boards["Marauder v8"] == "esp32c5"
    assert boards["Marauder Dev Board Pro (BFFB)"] == "esp32"
    assert boards["BFFB v2 (ESP32-C5-DevKitC-1)"] == "esp32c5"
    assert boards["M5 Nano C6"] == "esp32c6"
    assert not any(name.startswith("BFFB (") for name in boards), "the one BFFB of before"


def test_the_list_of_builds_offers_the_build_for_the_esp32_c6(builds, monkeypatch):
    """The list goes by the chips of the profile's boards. With no board an ESP32-C6, the
    M5 Nano C6 was left out of it."""
    found = FlashEngine().builds_of(FirmwareProfile.from_file(PROFILE))
    listed, problem = found.builds, found.problem

    assert problem == ""
    assert "esp32_marauder_v1_20_0_20261028_m5nanoc6.bin" in {build["name"] for build in listed}
    assert len(listed) == 30


@pytest.mark.parametrize("suffix", ["marauder_dev_board_pro", "esp32c5devkitc1"])
def test_the_older_class_of_the_firmware_labels_a_bffb_as_the_profile_does(builds, suffix):
    """tests/test_generic_equiv.py holds the two to each other for the builds of its own canned
    release, which has the build of the BFFB v2 and not the one of the Marauder Dev Board Pro."""
    name = asset({"assetSuffix": suffix})

    _tag, older = flash_core.MarauderProfile().latest_release()

    assert {build["name"]: build["label"] for build in older}[name] == builds[name]["label"]


#: The builds whose label is the profile's own words and not upstream's, each with the label and
#: why the two differ. Every other label is upstream's name for the build, with "Official " in
#: front or a bracket after it.
OWN_WORDS = {
    "old_hardware": ("Generic ESP32 / original v4 hardware (ILI9341)",
                     "upstream's OG Marauder is the original v4 hardware, and the label says so"),
    "multiboardS3": ("Flipper MultiBoard / ESP32-S3",
                     "the profile's name for the Flipper Zero Multi Board S3"),
    "esp32_lddb": ("Generic ESP32 dev board, no display (LDDB/NodeMCU/Wemos)",
                   "the profile says what boards the LDDB build serves"),
    "rev_feather": ("Rev Feather (ESP32-S2)", "the profile's short name for the Reverse Feather"),
    "cyd_2432S028": ('CYD 2.8"', "the board is known by the size of its screen"),
    "cyd_2432S028_2usb": ('CYD 2.8" (2-USB)', "the board is known by the size of its screen"),
    "cyd_2432S024_guition": ('CYD 2.4" Guition', "the board is known by the size of its screen"),
    "cyd_3_5_inch": ('CYD 3.5"', "the board is known by the size of its screen"),
    "m5cardputer": ("M5Cardputer (ESP32-S3)", "the profile writes the maker's name as one word"),
    "m5cardputer_adv": ("M5Cardputer Adv (ESP32-S3)",
                        "the profile writes the maker's name as one word"),
    "m5nanoc6": ("M5NanoC6 (ESP32-C6)", "the profile writes the maker's name as one word"),
    "dual_mini_c5": ("Marauder Dual Mini (ESP32-C5, dual-band)",
                     "the profile's name for the Dual Mini C5"),
}


def upstreams_name_in(label: str) -> str:
    """The label without the "Official " before it and the bracket after it."""
    return re.sub(r" \([^)]*\)$", "", label.removeprefix("Official "))


@pytest.mark.parametrize("target", TARGETS, ids=[target["assetSuffix"] for target in TARGETS])
def test_each_label_is_upstreams_name_for_its_own_build(builds, target):
    """A label on another build's name, or one that only holds a name, is no match."""
    label = builds[asset(target)]["label"]

    if target["assetSuffix"] in OWN_WORDS:
        assert label == OWN_WORDS[target["assetSuffix"]][0]
        assert label != target["displayName"]
    else:
        assert upstreams_name_in(label) == target["displayName"]


def test_every_build_with_words_of_its_own_says_why():
    assert all(why for _label, why in OWN_WORDS.values())
    assert set(OWN_WORDS) <= {target["assetSuffix"] for target in TARGETS}
