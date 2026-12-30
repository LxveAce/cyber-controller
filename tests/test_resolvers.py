"""The builds that a firmware's profile and the listing of its release come to, and the way each is
flashed. Both are held to the old path (``flash_core``, ``flash_backends``) on every listing of the
record (``tests/golden/flash``), and what is meant to differ is named with its count.
"""
from __future__ import annotations

import builtins
import collections
import io
import json
import os
import socket
import subprocess
import sys
from dataclasses import fields, replace
from functools import cache
from pathlib import Path

import pytest

from src.core import flash_backends, flash_core, profile_loader
from src.core.firmware import convert, registry
from src.core.firmware.backend import NoOptions, Program, options_of
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import BoardRead, CopyToVolume, File, Known, Plan, _choose, resolve
from src.core.firmware.request import Confirm, Firmware, OnPort, OnUf2Volume, ask
from src.core.firmware.resolvers import Build, Release, builds, way
from src.core.firmware.schema import (
    AssetMatch,
    Board,
    ChipMap,
    Emit,
    GithubRelease,
    How,
    Images,
    NotAProfile,
    NotFixed,
    Pattern,
    PinnedRelease,
    Profile,
    ProfileId,
)
from tests import recorded_releases
from tests.golden.flash import record
from tests.test_firmware_conclude import loaded_by

ROOT = Path(__file__).parents[1]
FLASH = Path(__file__).parent / "golden" / "flash"


def _shipped(name: str) -> Profile:
    return registry.registry().profiles[ProfileId(name)]


def _made_up(source, *boards: Board, images: Images | None = None,
             backend: str = "esptool") -> Profile:
    return Profile(ProfileId("made_up"), "Made up", How(backend, NoOptions()), source, "bundled",
                   boards=boards, images=images)


def _source(*rules, default=None, **more) -> GithubRelease:
    more.setdefault("chip_map", ChipMap("fragments", rules=rules, default=default))
    return GithubRelease("github_release", "https://api.github.com/x",
                         more.pop("asset_match", AssetMatch()), **more)


def _row(name: str, **more) -> dict:
    return {"name": name, "browser_download_url": f"https://github.com/a/b/{name}", **more}


def _found(source, *names: str) -> dict[str, str]:
    """Each build of a release with the files *names*, and its chip."""
    release = builds(_made_up(source), "v1", [_row(name) for name in names])
    return {build.name: build.chip for build in release.builds}


@cache
def _read(name: str) -> Profile | None:
    """The profile that a case of the record names, or None where it is refused as one."""
    file = record.profile_file(name)
    try:
        return convert.profile_of(convert.read(file), file=file, origin="bundled",
                                  options_of=options_of())
    except NotAProfile:
        return None


def _pairs() -> list[tuple[str, str, str]]:
    """Every folder of the record with each firmware and listing that a case of it has."""
    return sorted({(folder.relative_to(FLASH).as_posix(), case.profile, case.listing)
                   for folder in record.folders(FLASH) for case in record.cases_of(folder)})


@cache
def _served(folder: str, name: str, listing: str) -> tuple[str, list[dict], list[dict]]:
    """The tag, the rows of GitHub's answer, and the builds that the old path made of them."""
    listed = record.listing_of(FLASH / folder, listing)
    release = record._release_of(name, listed)
    address = (release.cfg.get("resolver_params") or {}).get("api_url")
    rows = json.loads(release.answers[address])["assets"] if listed.files else []
    return listed.tag, rows, release._resolved()


def _old(found: dict, raw: dict, tag: str) -> Build:
    """The row *found* of the old path as a build. The record serves files of its own and puts
    their digests in the place of the pins, so a pin is read from the shipped file."""
    params, name = raw["resolver_params"], found["name"]
    if raw["resolver"] == "pinned_release":
        tag = params.get("tag", "pinned")
    pins = {each["name"]: each.get("sha256") for each in params.get("assets", ())}
    ending = found.get("zip_member_ending")
    return Build(
        name, found["chip"], found["label"], found["url"], tag,
        backend=found.get("flash_method", ""),
        offset=int(found["offset"], 16) if found.get("offset") else None,
        size=found.get("size"), digest=found.get("digest", ""),
        updated_at=found.get("updated_at", ""), pin=pins.get(name),
        member=found.get("zip_member") or (ending and name.removesuffix(".zip") + ending) or "",
        support_members=tuple((each["member"], int(each["offset"], 16))
                              for each in found.get("support_members", ())),
        older_builds=found.get("older_builds", 0))


#: Where the builds are meant to differ, by the firmware and its listing: those that only the new
#: list has, those that only the old one has, and a field of one that is in both.
MEANT: dict[tuple[str, str], set[tuple[str, str]]] = {
    # The file of a board that is flashed another way is in the list.
    **dict.fromkeys((("catsniffer", "catsniffer"), ("catsniffer", "bridge only")),
                    {("more", "catsniffer-v3.1.0.1.uf2")}),
    **dict.fromkeys((("whad_butterfly", "butterfly"), ("whad_butterfly", "uf2 only")),
                    {("more", "butterfly-mdk-fwupgrade.uf2")}),
    # "atsamd21" leaves out a name that has it in capitals.
    ("wifi_duck", "duck-other-letters"): {("less", "malduino_w_ATSAMD21_v1.1.0.bin")},
    # The digest that the profile has for the release.
    ("poseidon", "poseidon-0.6.8"): {("pin", "poseidon-factory.bin")},
}


def test_the_builds_are_those_of_the_old_path():
    counts, unlike = collections.Counter(), {}
    for folder, name, listing in _pairs():
        profile, raw = _read(name), record._profile(name)
        if profile is None:
            counts["no profile"] += 1
            continue
        if not isinstance(profile.source, (GithubRelease, PinnedRelease)):
            assert builds(profile, "v1", [_row("one.bin")]) == Release(), name
            counts["no release"] += 1
            continue
        if profile_loader.why_no_file(raw):
            assert builds(profile) == Release(not_asked=profile_loader.NOT_FIXED), name
            counts["not fixed"] += 1
            continue
        if isinstance(profile.source, GithubRelease) and not listing:
            counts["not listed"] += 1
            continue
        tag, rows, found = _served(folder, name, listing)
        old = {each["name"]: _old(each, raw, tag) for each in found}
        # The word of its board is what only the new list has.
        new = {build.name: replace(build, board="") for build in builds(profile, tag, rows).builds}
        assert len(old) == len(found), (name, listing)
        counts["equal" if list(old.items()) == list(new.items()) else "meant to differ"] += 1
        counts["builds"] += len(new)
        found_unlike = {("more", each) for each in new.keys() - old.keys()}
        found_unlike |= {("less", each) for each in old.keys() - new.keys()}
        found_unlike |= {(field.name, each) for each in old.keys() & new.keys()
                         for field in fields(Build)
                         if getattr(old[each], field.name) != getattr(new[each], field.name)}
        if found_unlike:
            unlike[name, listing] = found_unlike
    assert unlike == MEANT
    assert counts == {
        "equal": 84, "meant to differ": 6, "builds": 396, "not fixed": 3, "no release": 13,
        "not listed": 7, "no profile": 8}


def test_the_way_is_that_of_the_old_path():
    listings = collections.defaultdict(set)
    for folder, name, listing in _pairs():
        profile = _read(name)
        if profile and listing and isinstance(profile.source, GithubRelease):
            tag, rows, _found_then = _served(folder, name, listing)
            listings[name] |= {build.name for build in builds(profile, tag, rows).builds}
    by_drive = collections.Counter()
    for profile in registry.registry().profiles.values():
        raw = record._profile(profile.id)
        boards = (raw.get("resolver_params") or {}).get("chip_uf2_boards", {}).get(
            "boards_by_chip", {})
        words = {"", *flash_core.CHIP_IDS, *boards, *(name for names in boards.values()
                                                      for name in names), *listings[profile.id]}
        for word in words | {word.upper() for word in words} | {f" {word} " for word in words}:
            old = flash_backends.backend_of(raw, word)
            assert way(profile, word) == old, (profile.id, word)
            by_drive[profile.id] += old[0] == "uf2"
    assert +by_drive == {"meshtastic": 144}


def test_the_name_of_a_board_is_not_found_in_a_longer_one():
    mesh = _shipped("meshtastic")
    assert way(mesh, "pico") == way(mesh, "meshtastic-PICO-2.7") == ("uf2", "rp2040")
    assert way(mesh, "pico2") == way(mesh, "meshtastic-pico2-2.7") == ("uf2", "rp2350")
    assert way(mesh, "picos") == way(mesh, "") == way(mesh, "heltec-v3") == ("esptool", "")


def test_each_build_is_found_by_its_names_under_its_own_way():
    """One word that named a board of one table and a build of the other would send that build
    to a drive of another board."""
    asked = 0
    for profile in registry.registry().profiles.values():
        source = profile.source
        if not isinstance(source, GithubRelease) or not source.chip_uf2_boards:
            continue
        archives = [rule.zip_name_template.format(chip=chip, version="2.7")
                    for rule in (source.chip_zip_boards, source.chip_uf2_boards) if rule
                    for chip in rule.boards_by_chip]
        for build in builds(profile, "2.7", [_row(name) for name in archives]).builds:
            own = (build.backend, build.chip) if build.backend == "uf2" else (
                profile.flash.with_, "")
            for word in (build.name, build.board, build.name.upper()):
                assert way(profile, word) == own, (profile.id, word)
                asked += 1
    assert asked == 129


def _real(name: str) -> Release:
    """The builds of the release of *name* as GitHub listed it."""
    real = recorded_releases.RELEASES[name]
    answer = json.loads(recorded_releases.served(name, {})[real.api_url])
    return builds(_shipped(name), real.tag, answer["assets"])


@pytest.mark.parametrize("name, board, file, chip, others", [
    ("whad_butterfly", "Makerdiary nRF52840 MDK USB Dongle", "butterfly-mdk-fwupgrade.uf2",
     "nrf52840", {"butterfly-fwupgrade.zip": "nrf52840"}),
    ("catsniffer", "CatSniffer V3 (RP2040 USB bridge)", "catsniffer-v3.1.0.1.uf2", "rp2040",
     {"sniffer_fw_Catsniffer_v3.x.hex": "cc1352p7"})])
def test_a_board_that_is_flashed_another_way_has_its_file_in_the_list(
        name, board, file, chip, others):
    release, real = _real(name), recorded_releases.RELEASES[name]
    assert {build.name: build.chip for build in release.builds} == {**others, file: chip}
    its = next(build for build in release.builds if build.name == file)
    assert (its.url, its.backend, its.release) == (real.address(file), "", real.tag)

    request = ask(Firmware(name, board=board), OnUf2Volume(), work_id="w1",
                  consent=[Confirm.UNPROVEN_TOOL])
    plan = resolve(request, Known(registry.registry(), release=release, volumes={"E:\\": "E:\\"}))
    assert isinstance(plan, Plan) and (plan.backend, plan.chip) == ("uf2", chip)
    assert plan.write == CopyToVolume(File("firmware"), "E:\\")
    assert [each.url for each in plan.files] == [real.address(file)]


def test_only_a_board_with_another_way_brings_a_file_the_rule_leaves_out():
    boards = [Board("Same way", "esp32", takes=Pattern(r"same\.uf2")),
              Board("Same way, said", "esp32", takes=Pattern(r"said\.uf2"),
                    flash=How("esptool", NoOptions())),
              Board("Drive", "rp2040", takes=Pattern(r"drive\.uf2"),
                    flash=How("uf2", NoOptions())),
              Board("Any file", "rp2350", flash=How("uf2", NoOptions()))]
    listed = [_row(name) for name in ("same.uf2", "said.uf2", "drive.uf2", "drive.uf2.bin",
                                      "a.bin", "my-drive.uf2")]
    release = builds(_made_up(_source(), *boards), "v1", listed)
    assert {build.name: build.chip for build in release.builds} == {
        "drive.uf2.bin": "esp32", "a.bin": "esp32", "drive.uf2": "rp2040"}


NICKNAMES = (("paper", "esp32s3"), ("cores3", "esp32s3"), ("flipper", "esp32s2"),
             ("esp32-div", "esp32s3"))


@pytest.mark.parametrize("name, chip", [
    ("x-esp32-s31-y.bin", "esp32s31"), ("x-esp32s31-y.bin", "esp32s31"),
    ("X_ESP32-C6.bin", "esp32c6"), ("m5stack-paper-p4.bin", "esp32p4"),
    ("paper-s3-esp32s3.bin", "esp32s3"),
    ("a-s3-b-c5.bin", ""),
    # A chip word inside a longer piece is none.
    ("m5-cores3.bin", "esp32s3"), ("esp32c5devkitc1.bin", "esp32c2"),
    ("multiboardS3.bin", "esp32c2"),
    # "esp32" is in the name of the project.
    ("esp32_marauder_v1_21_1_20261206_flipper.bin", "esp32s2"),
    ("ESP32-DIV-v2-1.7.2.bin", "esp32s3"), ("esp32-plain.bin", "esp32c2")])
def test_a_chip_in_the_name_comes_before_the_rules_of_the_profile(name, chip):
    assert _found(_source(*NICKNAMES, default="esp32c2"), name) == {name: chip}


@pytest.mark.parametrize("word, chip", [
    ("s2", "esp32s2"), ("s3", "esp32s3"), ("s31", "esp32s31"), ("c2", "esp32c2"),
    ("c3", "esp32c3"), ("c5", "esp32c5"), ("c6", "esp32c6"), ("c61", "esp32c61"),
    ("h2", "esp32h2"), ("p4", "esp32p4")])
def test_each_chip_is_known_by_its_word_in_a_name(word, chip):
    names = [f"x-{word}.bin", f"x_{word.upper()}_y.bin", f"x-esp32-{word}.bin",
             f"x.esp32{word}.y.bin"]
    assert _found(_source(("x", "none")), *names) == dict.fromkeys(names, chip)


def test_a_file_nothing_is_said_of_is_for_an_esp32():
    name = "esp32_marauder_v1_21_1_20261206_cyd_2432S024_guition.bin"
    spec = {"strategy": "fragments", "rules": [["s3", "esp32s3"]]}
    assert flash_core._chip_from_spec(spec, name, None) == "esp32"
    for source in (_source(chip_map=None), _source(("s3", "esp32s3"))):
        assert _found(source, name) == {name: "esp32"}
    assert _found(_source(default="esp32s2"), name) == {name: "esp32s2"}


def test_the_chip_is_looked_for_where_the_profile_says():
    source = _source(("one", "esp32c3"), chip_map=ChipMap(
        "fragments", source="regex_group:1", rules=(("one", "esp32c3"),)),
        asset_match=AssetMatch(include_regex=Pattern(r"s3-(.+)\.bin")))
    assert _found(source, "s3-one.bin", "s3-c6.bin", "s3-else.bin") == {
        "s3-one.bin": "esp32c3", "s3-c6.bin": "esp32c6", "s3-else.bin": "esp32"}


def test_a_fixed_chip_is_that_of_every_file():
    assert _found(_source(chip_map=ChipMap(chip="cc1352p7")), "a-s3.bin") == {
        "a-s3.bin": "cc1352p7"}


def _words_and_rules() -> collections.Counter:
    """How the chip of each name of the record under a list of rules is decided, each held to the
    chip the old path gives it."""
    counts, seen = collections.Counter(), set()
    for folder, name, listing in _pairs():
        profile = _read(name)
        source = profile and profile.source
        if not listing or not isinstance(source, GithubRelease) or not source.chip_map \
                or source.chip_map.strategy != "fragments" or source.asset_match.expand:
            continue
        tag, rows, found = _served(folder, name, listing)
        # With no rules but the words of a name, one that has none falls to a chip of no name.
        bare = replace(profile, source=replace(source, chip_map=replace(
            source.chip_map, rules=(), default="none")))
        by_word = {each.name: each.chip for each in builds(bare, tag, rows).builds}
        chips = {each.name: each.chip for each in builds(profile, tag, rows).builds}
        for each in found:
            if each["name"] in chips and (name, each["name"]) not in seen:
                seen.add((name, each["name"]))
                assert chips[each["name"]] == each["chip"], (name, each["name"])
                counts["the name" if by_word[each["name"]] != "none" else "the profile"] += 1
    return counts


def test_the_chips_of_the_record_are_those_of_the_old_path():
    assert _words_and_rules() == {"the name": 42, "the profile": 113}


def test_what_is_left_out_is_so_in_any_case():
    source = _source(asset_match=AssetMatch(exclude_substrings=("atsamd21", "Launcher")))
    assert list(_found(source, "a_ATSAMD21.bin", "a-launcher.bin", "a.bin", "a.zip")) == ["a.bin"]


def test_the_rule_for_a_name_begins_at_its_start_and_need_not_reach_its_end():
    source = _source(asset_match=AssetMatch(
        include_regex=Pattern("one"), regex_flags=("IGNORECASE",)))
    assert list(_found(source, "one.bin", "ONE.bin.sig", "a-one.bin")) == ["one.bin", "ONE.bin.sig"]


DIGEST = "ab" * 32


def test_the_digest_of_a_release_is_the_pin_of_its_one_build():
    profile = _shipped("poseidon")
    (tag, digest), = profile.images.firmware_sha256.items()
    one = [_row("poseidon-factory.bin"), _row("poseidon-launcher.bin")]
    assert [build.pin for build in builds(profile, tag, one).builds] == [digest]
    assert [build.pin for build in builds(profile, "v0", one).builds] == [None]

    made_up = _made_up(_source(), images=Images("merged-single-bin", firmware_sha256={
        "v1": DIGEST}))
    several = builds(made_up, "v1", [_row("a.bin"), _row("b.bin")]).builds
    assert [build.pin for build in several] == [None, None]


def test_a_pin_that_is_not_fixed_yet_gives_no_build():
    pinned = _shipped("drone_mesh_mapper").source
    name, = pinned.url_sources
    no_address = replace(pinned, url_sources={name: NotFixed("https://x/<commit>")})
    no_digest = replace(pinned, assets=(*pinned.assets[:-1], replace(
        pinned.assets[-1], sha256=NotFixed("verify:"))))
    for source in (no_address, no_digest):
        assert builds(_made_up(source)) == Release(not_asked=profile_loader.NOT_FIXED)
    # An address that no asset is fetched from holds nothing up.
    spare = replace(pinned, url_sources={**pinned.url_sources, "spare": NotFixed("<x>")})
    assert builds(_made_up(spare)) == builds(_made_up(pinned))
    assert len(builds(_made_up(pinned)).builds) == len(pinned.assets)


def test_a_release_at_an_address_that_is_not_fixed_is_not_asked_for():
    source = replace(_source(), api_url=NotFixed("verify:"))
    assert builds(_made_up(source), "v1", [_row("a.bin")]) == Release(
        not_asked=profile_loader.NOT_FIXED)


def test_a_pinned_release_goes_by_nothing_that_is_listed():
    profile = _shipped("ble_collector")
    assert builds(profile, "another", [_row("a.bin")]) == builds(profile)
    assert {build.release for build in builds(profile).builds} == {profile.source.tag}


def _dated(date: str, board: str, updated_at: str = "") -> dict:
    return _row(f"esp32_marauder_v1_21_1_{date}_{board}.bin", updated_at=updated_at)


def test_the_newest_build_of_each_board_is_the_one_and_the_others_are_counted():
    rows = [_dated("20261206", "flipper", "2026-12-06T01"), _dated("20261201", "flipper"),
            _dated("20261206", "flipper", "2026-12-06T09"),
            _dated("20261202", "flipper", "2026-12-09"), _dated("20261206", "no_such_board"),
            _dated("20261130", "mini")]
    for listed in (rows, rows[::-1]):
        found = {build.board: build for build in builds(
            _shipped("marauder"), "v1.21.1", listed).builds}
        assert set(found) == {"flipper", "mini"}
        assert (found["flipper"].updated_at, found["flipper"].older_builds) == (
            "2026-12-06T09", 3)
        assert found["flipper"].chip == "esp32s2"
        assert found["mini"].older_builds == 0


def test_the_chip_of_a_dated_build_is_that_of_its_board():
    marauder = _shipped("marauder")
    boards = (Board("A", "esp32c6", asset="paper_s3"),)
    source = replace(marauder.source, chip_map=ChipMap("fragments", rules=(("paper", "esp32"),)))
    release = builds(replace(marauder, boards=boards, source=source), "v1",
                     [_dated("20261206", "paper_s3")])
    assert [(build.chip, build.board) for build in release.builds] == [("esp32c6", "paper_s3")]


def test_an_archive_with_a_build_for_each_word_is_that_many_builds():
    emit = Emit(zip_member_map={"one": "a/one.bin", "two": "b/two.bin"}, label_strategy=
                "longest_substring", label_map={"one": "One", "x-one": "Of x, one"})
    source = _source(emit=emit, asset_match=AssetMatch(include_suffixes=(".zip",)))
    release = builds(_made_up(source), "v1", [_row("x.zip", size=9)])
    assert [(each.name, each.member, each.label, each.size) for each in release.builds] == [
        ("x-one", "a/one.bin", "Of x, one", 9), ("x-two", "b/two.bin", "x-two", 9)]
    assert {each.url for each in release.builds} == {"https://github.com/a/b/x.zip"}


def test_the_boot_files_of_an_archive_go_where_its_chip_starts():
    profile = _shipped("rnode")
    rule = profile.source.per_board_zip
    rows = [_row(rule.zip_template.format(board=board.board)) for board in rule.boards]
    release = builds(profile, "v1", rows)
    assert len(release.builds) == len(rule.boards)
    places = {build.chip: build.support_members[0][1] for build in release.builds}
    assert places == {chip: int(flash_core._bootloader_offset(chip), 16) for chip in places}
    assert len(set(places.values())) > 1
    for build in release.builds:
        assert [at for _member, at in build.support_members[1:]] == [
            0x8000, 0xE000, rule.console_image.offset]
        assert build.support_members[-1][0] == rule.console_image.member
        assert build.board and build.offset == 0x10000


MDK = "Makerdiary nRF52840 MDK USB Dongle"
BRIDGE = "CatSniffer V3 (RP2040 USB bridge)"


@pytest.mark.parametrize("name, file, other, board", [
    ("whad_butterfly", "butterfly-mdk-fwupgrade.uf2", "butterfly-fwupgrade.zip", MDK),
    ("catsniffer", "catsniffer-v3.1.0.1.uf2", "sniffer_fw_Catsniffer_v3.x.hex", BRIDGE)])
def test_the_file_of_a_board_that_is_flashed_another_way_sends_to_that_board(
        name, file, other, board):
    """The choice is asked by itself, since the tools of the two firmwares have no plan yet."""
    profile, both = _shipped(name), _real(name)
    its = next(build for build in both.builds if build.name == file)

    def told(answer) -> tuple:
        return answer.reason, answer.why, answer.choose_from
    for_the_board = (f"Nothing was written. {file} is for {board}. Choose that board to flash it.",
                     "no board", ())
    for asked_for in ("", file, "no_such"):
        assert told(_choose(asked_for, "", profile, Release((its,)), None)) == for_the_board
    assert told(_choose(file, "", profile, both, None)) == for_the_board
    unasked = _choose("", "", profile, both, None)
    taken = unasked if isinstance(unasked, Build) else unasked.choose_from[0]
    assert taken.name == other and its not in getattr(unasked, "choose_from", ())
    assert isinstance(unasked, Build) == (name == "catsniffer")
    assert _choose(other, "", profile, both, None).name == other


DRIVES = {"E:\\": "E:\\ (Board-ID: PICO)"}


def _mesh(build: str, read: BoardRead | None, board: str = "", target=None):
    profile = _shipped("meshtastic")
    names = ("firmware-esp32s3-2.7.zip", "firmware-rp2040-2.7.zip", "firmware-rp2350-2.7.zip")
    request = ask(Firmware("meshtastic", build, board=board), target or OnUf2Volume(),
                  work_id="w1", consent=[Confirm.UNPROVEN_TOOL])
    return resolve(request, Known(
        registry.registry(), read, builds(profile, "2.7", [_row(name) for name in names]),
        programs={"esptool": Program(("python", "-m", "esptool"), "bundled", "5.3.0")},
        volumes=DRIVES))


@pytest.mark.parametrize("read", [
    None, BoardRead("", why=flash_core.NO_ANSWER), BoardRead("esp32s3", 8)],
    ids=["not asked", "did not answer", "another board on a port"])
@pytest.mark.parametrize("word", ["pico", "PICO", " meshtastic-pico-2.7 "])
def test_a_build_for_a_uf2_drive_goes_by_no_read_of_a_board(read, word):
    plan = _mesh(word.strip(), read)
    assert isinstance(plan, Plan), plan
    assert (plan.backend, plan.chip, plan.build.name) == ("uf2", "rp2040", "meshtastic-pico-2.7")
    assert plan.write == CopyToVolume(File("firmware"), "E:\\") and not plan.reads


def test_the_chip_of_a_uf2_board_is_asked_for_as_that_chip():
    answer = _mesh("rp2350", BoardRead("", why=flash_core.NO_ANSWER))
    assert (answer.why, answer.chip) == ("choose a build", "rp2350")
    assert [build.board for build in answer.choose_from] == ["pico2", "pico2w"]


def test_a_board_that_did_not_answer_is_told_where_the_tool_asks_it():
    unread = BoardRead("", why=flash_core.NO_ANSWER)
    for word in ("heltec-v3", "", "no_such"):
        answer = _mesh(word, unread, target=OnPort("COM7"))
        assert answer.why == "not read" and "did not answer" in answer.reason


def test_a_named_board_of_another_chip_is_not_sent_to_a_drive():
    answer = _mesh("pico", None, board="Heltec LoRa V3")
    assert isinstance(answer, Refused) and answer.chip == "esp32s3"
    assert "pico is not a build for an ESP32-S3" in answer.reason


def test_a_build_whose_name_says_two_chips_is_given_none():
    listed = [_row("esp32_marauder-s3-c5.bin")]
    marauder = _shipped("marauder")
    source = replace(marauder.source, asset_match=AssetMatch())
    profile = replace(marauder, source=source)
    release = builds(profile, "v1", listed)
    assert [build.chip for build in release.builds] == [""]
    shelf = registry.Registry({profile.id: profile}, (), frozenset())
    answer = resolve(ask(Firmware("marauder"), OnPort("COM7"), work_id="w1"),
                     Known(shelf, BoardRead("esp32", 4), release, programs={
                         "esptool": Program(("python", "-m", "esptool"), "bundled", "5.3.0")}))
    assert isinstance(answer, Refused) and "no build for an ESP32," in answer.reason


@pytest.mark.parametrize("chip", ["esp32", "esp32s3", "esp32c5"])
@pytest.mark.parametrize("name, rule", [
    ("marauder", "by_chip"), ("esp32_div", "by_chip_else_all"), ("hydra32", "all")])
def test_a_build_whose_name_says_two_chips_is_offered_to_no_board(name, rule, chip):
    shipped = _shipped(name)
    assert shipped.images.variants_for_chip == rule
    profile = replace(shipped, source=_source())
    shelf = registry.Registry({profile.id: profile}, (), frozenset())

    def told(build: str, *names: str):
        release = builds(profile, "v1", [_row(each) for each in names])
        # The app alone, which needs no boot files: not every chip here has them.
        job = Firmware(name, build=build, mode="app")
        return resolve(ask(job, OnPort("COM7"), work_id="w1"),
                       Known(shelf, BoardRead(chip, 4), release, programs={
                           "esptool": Program(("python", "-m", "esptool"), "bundled", "5.3.0")}))

    two, its = "esp32-s3-c5.bin", "a.bin" if chip == "esp32" else f"a-{chip}.bin"
    for asked_for in ("", two):
        alone, beside = told(asked_for, two), told(asked_for, two, its)
        assert isinstance(alone, Refused) and alone.why == "no build", alone
        assert not isinstance(beside, Plan) or beside.build.name == its
        assert two not in [build.name for build in getattr(beside, "choose_from", ())]


class _Opened(AssertionError):
    pass


NOTHING_OPENED = ("marauder", "meshtastic", "rnode", "ble_collector")


def _rows_for(name: str) -> list[dict]:
    names = {"marauder": ["esp32_marauder_v1_21_1_20261206_flipper.bin"],
             "meshtastic": ["firmware-esp32s3-2.7.zip", "firmware-rp2040-2.7.zip"],
             "rnode": ["rnode_firmware_lora32v21.zip"]}
    return [_row(each) for each in names.get(name, ())]


@pytest.mark.parametrize("name", NOTHING_OPENED)
def test_nothing_is_opened(monkeypatch, name):
    profile = _shipped(name)

    def opened(*_args, **_kwargs):
        raise _Opened

    for owner, names in {
            builtins: ("open",), io: ("open", "open_code"),
            os: ("open", "stat", "listdir", "scandir", "system", "startfile", "popen"),
            socket: ("socket", "create_connection", "getaddrinfo"),
            subprocess: ("Popen", "run")}.items():
        for each in names:
            monkeypatch.setattr(owner, each, opened, raising=False)
    try:
        with pytest.raises(_Opened):
            open("a file")
        release, its = builds(profile, "v1", _rows_for(name)), way(profile, "pico")
    finally:
        monkeypatch.undo()
    assert release.builds and its[0] in ("esptool", "uf2")


#: The same in a process that has just started, by what Python tells its audit hooks.
FIRST_BUILDS = """
import json, sys
from src.core.firmware import registry, resolvers
from src.core.resources import resource_path

firmwares = registry.load(resource_path("src", "config", "profiles")).profiles
rows = json.loads(sys.argv[1])
seen, watch = [], True
sys.addaudithook(lambda event, args: watch and seen.append(event))
found = [resolvers.builds(firmwares[name], "v1", rows[name]).builds for name in rows]
ways = [resolvers.way(firmwares[name], "pico") for name in rows]
watch = False
assert all(found) and ways[1] == ("uf2", "rp2040"), (found, ways)
looked = ("open", "import", "os.", "socket.", "subprocess.", "winreg.", "ctypes.", "glob.")
print(json.dumps([event for event in seen if event.startswith(looked)]))
"""


def test_the_first_builds_of_a_process_open_nothing():
    rows = json.dumps({name: _rows_for(name) for name in NOTHING_OPENED})
    done = subprocess.run([sys.executable, "-c", FIRST_BUILDS, rows], cwd=ROOT,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == []


def test_the_module_does_not_load_the_engine_or_the_plan():
    loaded = loaded_by("src.core.firmware.resolvers")
    assert not {"src.core.flash_engine", "src.core.firmware.plan"} & loaded
