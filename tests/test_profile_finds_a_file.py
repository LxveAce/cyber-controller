"""Whether a profile can find a file of its release at all, said before anything is fetched.

The check reads the profile alone (``profile_loader.why_no_file``). No network, no tool, no board.
"""
from __future__ import annotations

import pytest
from conftest import PROFILES_DIR

from src.core import profile_loader
from src.core.profile_loader import NoFile, why_no_file

NOT_FIXED = ("The firmware is not published as a fixed version yet, so there is nothing to "
             "download.")
WHICH_FILE = "The app cannot tell which file of the release to download for this firmware."
LATEST = "https://api.github.com/repos/someone/firmware/releases/latest"
RAW = "https://raw.githubusercontent.com/someone/firmware/0123abc/build"


def from_github(**params) -> dict:
    return {"id": "fw", "resolver": "github_release",
            "resolver_params": {"api_url": LATEST, "asset_match": {"include_suffixes": [".bin"]},
                                **params}}


def pinned(*assets, sources=None) -> dict:
    return {"id": "fw", "resolver": "pinned_release",
            "resolver_params": {"url_sources": sources or {"repo": RAW},
                                "assets": list(assets) or [{"name": "fw.bin", "source": "repo",
                                                            "chip": "esp32"}]}}


# -- each shape, with its words --------------------------------------------------------------------

@pytest.mark.parametrize("match", ["sniffle_<chip>.hex", None, ["fw.bin"]],
                         ids=["words", "nothing", "a list"])
def test_an_asset_match_that_is_no_object_cannot_tell_which_file(match):
    assert why_no_file(from_github(asset_match=match)) == NoFile("resolver_params.asset_match",
                                                                 WHICH_FILE)


def test_a_list_of_assets_under_a_release_of_github_cannot_tell_which_file():
    profile = from_github(assets=[{"board": "dongle", "asset_match": "fw.zip"}])

    assert why_no_file(profile) == NoFile("resolver_params.assets", WHICH_FILE)


@pytest.mark.parametrize("address", [
    "https://api.github.com/repos/someone/firmware/releases",
    "https://api.github.com/repos/someone/firmware/releases/"], ids=["bare", "with a slash"])
def test_an_address_of_the_list_of_releases_cannot_tell_which_file(address):
    assert why_no_file(from_github(api_url=address)) == NoFile("resolver_params.api_url",
                                                               WHICH_FILE)


@pytest.mark.parametrize("chip_map", [
    {"cc2652p1": "sniffle_cc1352p1_cc2652p1.hex", "cc1352p7": "sniffle_cc1352p7.hex"},
    {"strategy": "fixed"},
    {"strategy": "fixed", "chip": ""},
    {"strategy": "fixed", "chip": ["esp32"]},
    {"chip": None},
    {"strategy": "fragments", "rules": {"s3": "esp32s3"}},
    {"strategy": "fragments"},
    {"strategy": "fragments", "rules": []},
    {"strategy": "fragments", "rules": [["s3", "esp32s3"], ["c3"]]},
    {"strategy": "fragments", "rules": [["s3", "esp32s3", "esp32"]]},
    {"strategy": "fragments", "rules": [["s3", 3]]},
    {"strategy": "fragments", "rules": [[3, "esp32s3"]]},
    {"strategy": "fragments", "rules": ["s3"]},
    "esp32",
    None,
], ids=["a table from chip to file", "fixed with no chip", "fixed with an empty chip",
        "fixed with a list", "no strategy and no chip", "rules as a table", "no rules",
        "an empty list of rules", "a rule of one", "a rule of three", "a rule to a number",
        "a rule from a number", "a rule that is words", "words", "nothing"])
def test_a_chip_map_that_is_neither_a_fixed_chip_nor_rules_cannot_tell_which_file(chip_map):
    assert why_no_file(from_github(chip_map=chip_map)) == NoFile("resolver_params.chip_map",
                                                                 WHICH_FILE)


@pytest.mark.parametrize("match", [
    {"per_board_zip": "rnode_firmware_{board}.zip"}, {"include": "^fw\\.bin$"}, {}],
    ids=["a key of another place", "a key of no place", "no key"])
def test_an_asset_match_with_no_key_the_resolver_reads_cannot_tell_which_file(match):
    """The resolver would take every .bin of the release."""
    assert why_no_file(from_github(asset_match=match)) == NoFile("resolver_params.asset_match",
                                                                 WHICH_FILE)


@pytest.mark.parametrize("chips", [["lpc43xx"], ["esp32", "nrf52840"], ["esp8266"]],
                         ids=["one chip of another family", "one of two", "an ESP8266"])
def test_no_chip_map_where_a_board_is_no_esp32_cannot_tell_which_file(chips):
    """Every build would be stamped esp32, which no such board is."""
    profile = {**from_github(), "boards": [{"name": chip, "chip": chip} for chip in chips]}

    assert why_no_file(profile) == NoFile("resolver_params.chip_map", WHICH_FILE)


@pytest.mark.parametrize("address", [
    "https://api.github.com/repos/someone/firmware/releases/tags/<tag>", "verify:"])
def test_an_address_of_github_that_is_still_to_come_is_not_a_fixed_version(address):
    assert why_no_file(from_github(api_url=address)) == NoFile("resolver_params.api_url",
                                                               NOT_FIXED)


@pytest.mark.parametrize("address", [
    "https://raw.githubusercontent.com/someone/firmware/<pinned-sha>/build",
    "https://raw.githubusercontent.com/someone/firmware/<commit>",
    "verify:", "verify: the commit"])
def test_a_pinned_address_that_is_still_to_come_is_not_a_fixed_version(address):
    profile = pinned({"name": "fw.hex", "source": "raw", "chip": "nrf52840"},
                     sources={"raw": address})

    assert why_no_file(profile) == NoFile("resolver_params.url_sources.raw", NOT_FIXED)


@pytest.mark.parametrize("pin", ["verify:", "<sha256@build — REPLACE before ship>"])
def test_a_pin_that_is_still_to_come_is_not_a_fixed_version(pin):
    good = {"name": "boot.bin", "source": "repo", "chip": "esp32", "sha256": "a" * 64}
    staged = {"name": "fw.bin", "source": "repo", "chip": "esp32", "sha256": pin}

    assert why_no_file(pinned(good, staged)) == NoFile("resolver_params.assets[1].sha256",
                                                       NOT_FIXED)


def test_the_address_is_found_before_the_pin_of_the_same_file():
    staged = {"name": "fw.bin", "source": "raw", "chip": "esp32", "sha256": "verify:"}

    assert why_no_file(pinned(staged, sources={"raw": "verify:"})).key == (
        "resolver_params.url_sources.raw")


def test_a_pinned_address_another_file_names_is_held_to_that_file():
    staged = {"name": "fw.bin", "source": "later", "chip": "esp32"}
    profile = pinned({"name": "boot.bin", "source": "repo", "chip": "esp32"}, staged,
                     sources={"repo": RAW, "later": "https://x/<sha>"})

    assert why_no_file(profile) == NoFile("resolver_params.url_sources.later", NOT_FIXED)


# -- what can look for its file --------------------------------------------------------------------

@pytest.mark.parametrize("profile", [
    from_github(),
    from_github(asset_match={"include_regex": "^fw\\.bin$"}, chip_map={"chip": "esp32s3"}),
    from_github(chip_map={"strategy": "fixed", "chip": "esp32s3"}),
    from_github(chip_map={"strategy": "fragments", "source": "name", "default": "esp32",
                          "rules": [["s3", "esp32s3"], ["c3", "esp32c3"]]}),
    {"resolver": "github_release", "resolver_params": {"api_url": LATEST}},
    from_github(api_url="https://api.github.com/repos/someone/firmware/releases/tags/v1"),
    from_github(api_url="https://api.github.com/repos/someone/releases-of-firmware/releases/1"),
    from_github(api_url=f"{LATEST[:-len('latest')]}tags/prereleases"),
    {"resolver": "local", "resolver_params": {"asset_match": "fw.bin", "assets": [{}],
                                              "chip_map": "esp32"}},
    pinned(),
    pinned({"name": "fw.bin", "source": "repo", "chip": "esp32", "sha256": "a" * 64}),
    pinned({"name": "fw.bin", "source": "repo", "chip": "esp32", "sha256": ""}),
    {"resolver": "local", "resolver_params": {}},
    {"backend": "sd"},
    {},
    {**from_github(), "boards": [{"name": "a", "chip": "esp32"}, {"name": "b", "chip": "esp32s3"},
                                 {"name": "c"}]},
    {**from_github(chip_map={"chip": "lpc43xx"}), "boards": [{"name": "a", "chip": "lpc43xx"}]},
    from_github(asset_match={"exclude_substrings": ["ota"]}),
    {**from_github(asset_match={"expand": "per_board_zip"}),
     "boards": [{"name": "a", "chip": "nrf52840"}]},
], ids=["no chip_map", "a fixed chip without a strategy", "a fixed chip", "rules",
        "no asset_match", "a tag", "a release by its number", "a tag that ends in releases",
        "a local profile with what a release of GitHub would refuse", "pinned",
        "pinned with its SHA-256", "pinned with no SHA-256", "local", "no resolver", "nothing",
        "no chip_map and boards of the ESP32 family", "a chip_map for boards of another family",
        "an asset_match with one key the resolver reads", "an asset_match that expands"])
def test_a_profile_its_resolver_can_go_by_can_look_for_its_file(profile):
    assert why_no_file(profile) is None


@pytest.mark.parametrize("profile", [
    {"resolver": "github_release"},
    {"resolver": "pinned_release", "resolver_params": None},
    {"resolver": "pinned_release",
     "resolver_params": {"assets": [{"name": "fw.bin", "source": "repo", "chip": "esp32"}]}},
    {"resolver": "pinned_release", "resolver_params": {"url_sources": {"repo": RAW},
                                                       "assets": None}},
], ids=["a release of GitHub with no resolver_params", "a pinned one with none",
        "a pinned one with no sources", "a pinned one with no files"])
def test_a_profile_with_a_part_missing_is_read_and_left_to_its_resolver(profile):
    """The check is asked of every profile when the list is drawn, so it must not fail on one.
    What is missing is no shape it knows, and the resolver says its own word on it."""
    assert why_no_file(profile) is None


@pytest.mark.parametrize("profile, key", [
    ({"resolver": "github_release", "resolver_params": "text"}, "resolver_params"),
    ({"resolver": "pinned_release", "resolver_params": ["x"]}, "resolver_params"),
    (pinned(sources=["x"]), "resolver_params.url_sources"),
    ({"resolver": "pinned_release", "resolver_params": {"url_sources": {"repo": RAW},
                                                        "assets": {"fw.bin": "repo"}}},
     "resolver_params.assets"),
    (pinned({"name": "fw.bin", "source": "repo", "chip": "esp32"}, "x"),
     "resolver_params.assets[1]"),
    (from_github(emit=["x"]), "resolver_params.emit"),
    (from_github(emit={"zip_member_map": ["firmware/a.bin"]}),
     "resolver_params.emit.zip_member_map"),
    (from_github(emit={"zip_member_ending": [".hex"]}), "resolver_params.emit.zip_member_ending"),
], ids=["github params as text", "pinned params as a list", "sources as a list",
        "assets as a table", "an asset as text", "emit as a list", "a map of members as a list",
        "an ending as a list"])
def test_a_part_of_the_wrong_type_cannot_tell_which_file(profile, key):
    """The check is asked of every profile when the list is drawn, so it must not fail on one,
    and the resolver would fail on such a part."""
    assert why_no_file(profile) == NoFile(key, WHICH_FILE)


@pytest.mark.parametrize("boards", ["esp32", [["lpc43xx"]], ["nrf52840"], 3, None],
                         ids=["text", "a board as a list", "a board as text", "a number", "none"])
def test_boards_of_the_wrong_type_are_left_to_their_own_check(boards):
    assert why_no_file({**from_github(), "boards": boards}) is None


def test_a_list_of_assets_is_the_pinned_resolver_own():
    assert why_no_file(pinned({"name": "fw.bin", "source": "repo", "chip": "esp32"},
                              {"name": "app.bin", "source": "repo", "chip": "esp32s3"})) is None


@pytest.mark.parametrize("value, still_to_come", [
    ("https://x/<sha>/build", True), ("<", False), (">", False), (">x<", True),
    ("verify:", True), ("verify:abc", True), ("verify", False), ("https://x/verify:", False),
    ("0" * 64, False), ("", False), (None, False), (True, False)])
def test_a_value_still_to_come_has_a_placeholder_or_begins_with_verify(value, still_to_come):
    assert profile_loader.not_fixed(value) is still_to_come


# -- the shipped profiles --------------------------------------------------------------------------

def test_of_the_shipped_profiles_only_these_can_find_no_file():
    found = {path.stem: why_no_file(profile_loader.load_rich(path))
             for path in sorted(PROFILES_DIR.glob("*.json"))}

    assert {pid: why for pid, why in found.items() if why} == {
        "bluestress": NoFile("resolver_params.url_sources.repo", NOT_FIXED),
        "nrf802154_sniffer": NoFile("resolver_params.url_sources.raw", NOT_FIXED),
    }
