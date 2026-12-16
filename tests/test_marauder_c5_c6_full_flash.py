"""A full flash of Marauder to an ESP32-C5 or an ESP32-C6 writes the board's own boot files.

The files are those of upstream's installer archive of v1.21.1. Its firmware-manifest.json, as
it stands in marauder-installer-assets.zip (sha256 f512b02f...), is the fixture for the ten C5
and C6 boards, cut to them. The bytes written here are stand-ins: no archive, tool or board is
touched.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest

from src.core import flash_core
from src.core.flash_engine import FlashOutcome
from tests.esp_image_vectors import esp_image_bytes
from tests.test_flash_app_alone import C5, C6, DEFAULT_8MB, MIN_SPIFFS, Bench, build

HERE = Path(__file__).parent
MANIFEST = json.loads((HERE / "fixtures/marauder/installer_manifest_v1_21_1_c5_c6.json")
                      .read_text(encoding="utf-8"))
TARGETS = {target["assetSuffix"]: target for target in MANIFEST["targets"]}
with (HERE / "fixtures/marauder/v1_21_1.csv").open(encoding="utf-8") as source:
    RELEASE_FILES = list(csv.DictReader(source))
ARCHIVE = ("https://github.com/justcallmekoko/ESP32Marauder/releases/download/v1.21.1/"
           "marauder-installer-assets.zip")
CHIP_NUMBER = {"esp32c5": C5, "esp32c6": C6}
#: The size code of a bootloader header (esptool ``FLASH_SIZES``) by megabytes.
SIZE_CODE = {4: 2, 8: 3, 16: 4}
MB = 1024 * 1024
#: The check of a file against its pin, before any test stands in for it.
REAL_VERIFY = flash_core.verify_sha256
NO_SIZE = (
    "Nothing was written. The board did not say how much flash it has, so the app cannot tell "
    "whether the partition table of a full flash fits it, and a table that reaches past the end "
    "of the flash leaves a board that does not start. Reconnect the board and try again, or "
    "flash the app alone to a board already running this firmware.")


def boot_segments(target: dict) -> list:
    return [s for s in target["flash"]["factory"]["segments"] if s["role"] != "application"]


def megabytes(size: str) -> int:
    return int(size.removesuffix("MB"))


def test_the_ten_c5_and_c6_boards_are_upstreams_ten():
    boards = {b["asset"]: b["chip"] for b in flash_core.get_profile("marauder").cfg["boards"]
              if b["chip"] in ("esp32c5", "esp32c6")}

    assert boards == {suffix: t["esptoolChip"] for suffix, t in TARGETS.items()}
    assert sorted(boards.values()).count("esp32c5") == 9 and len(boards) == 10
    assert MANIFEST["version"] == "v1.21.1"
    assert MANIFEST["sourceCommit"] == "d693a13f6ebb4b1e9b9c1b90303364154fa55885"


@pytest.fixture
def builds(monkeypatch):
    assets = [{"name": row["name"], "updated_at": row["updated_at"],
               "browser_download_url": f"https://github.com/x/y/releases/download/v1.21.1/"
                                       f"{row['name']}"} for row in RELEASE_FILES]
    monkeypatch.setattr(flash_core, "_github_latest", lambda url: ("v1.21.1", assets))
    _tag, found = flash_core.get_profile("marauder").latest_release()
    return {flash_core._DATED_BUILD.fullmatch(b["name"]).group(2): b for b in found}


@pytest.mark.parametrize("suffix", sorted(TARGETS))
def test_each_c5_and_c6_build_carries_the_boot_files_upstream_built_for_its_board(builds, suffix):
    target, boot = TARGETS[suffix], builds[suffix]["boot_files"]
    chip, flash = target["esptoolChip"], target["flash"]

    assert boot["board"] == suffix and boot["release"] == "v1.21.1"
    assert boot["archive"]["url"] == ARCHIVE
    assert (boot["flash_mode"], boot["flash_freq"]) == (flash["mode"], flash["frequency"])
    assert megabytes(boot["flash_size"]) * MB == flash["sizeBytes"]
    assert [(f["member"], int(f["offset"], 16), f["size"], f["sha256"]) for f in boot["files"]] == [
        (s["fileName"], s["offset"], s["size"], s["sha256"]) for s in boot_segments(target)]
    assert [f["part"] for f in boot["files"]] == ["bootloader", "partition-table", "ota-data"]
    assert boot["files"][0]["offset"] == flash_core._bootloader_offset(chip)
    assert [f["offset"] for f in boot["files"][1:]] == ["0x8000", "0xe000"]


def test_the_profiles_board_geometry_is_the_manifests():
    boards = {b["asset"]: b for b in flash_core.get_profile("marauder").cfg["boards"]}

    for suffix, target in TARGETS.items():
        flash = target["flash"]
        assert boards[suffix]["flash_mode"] == flash["mode"]
        assert boards[suffix]["flash_freq"] == flash["frequency"]
        assert megabytes(boards[suffix]["flash_size"]) * MB == flash["sizeBytes"]


def test_the_esp32_s2_and_s3_builds_carry_no_pinned_boot_files(builds):
    others = [b for b in builds.values() if b["chip"] not in ("esp32c5", "esp32c6")]

    assert len(others) == 20 and not any("boot_files" in b for b in others)


#: The release the boot files are pinned for, and how its builds are named before the board.
V1_21_1 = ("v1.21.1", "esp32_marauder_v1_21_1_20261203_")


@pytest.fixture
def bench(monkeypatch, tmp_path):
    def make(board, builds, release=V1_21_1):
        return Bench(monkeypatch, tmp_path, board, builds, DEFAULT_8MB, release)

    return make


class Archive:
    """The installer archive, stood in for: each member a stand-in with the chip's number in its
    header, and what was taken out of it."""

    def __init__(self, monkeypatch, tmp_path, chip: str, size_mb: int, wrong: str = ""):
        self.taken, self.pinned = [], []
        self.bytes = {
            "bootloader": esp_image_bytes(kind="bootloader", chip_id=CHIP_NUMBER[chip],
                                          flash_size_code=SIZE_CODE[size_mb]),
            "partition-table": DEFAULT_8MB if size_mb >= 8 else MIN_SPIFFS,
            "ota-data": b"\x01\x00\x00\x00" + b"\xff" * 0x1FFC,
        }

        def extract(url, cache, asset_name, member, on_line, by_ending=False):
            self.taken.append((str(url), asset_name, member, flash_core.downloads.said_at(url)))
            part = member.rsplit(".", 2)[-2]
            path = tmp_path / member
            path.write_bytes(b"not the pinned bytes" if part == wrong else self.bytes[part])
            return str(path)

        def verify(path, sha256, on_line):
            """The part made wrong is held against its pin, and the others pass for theirs."""
            if wrong and Path(path).name.endswith(f".{wrong}.bin"):
                REAL_VERIFY(path, sha256, on_line)
            self.pinned.append((Path(path).name, sha256))

        monkeypatch.setattr(flash_core, "download_and_extract", extract)
        monkeypatch.setattr(flash_core, "verify_sha256", verify)


@pytest.mark.parametrize("suffix", sorted(TARGETS))
def test_a_full_flash_of_each_c5_and_c6_board_writes_its_boot_chain_and_build_in_one_write(
        bench, monkeypatch, tmp_path, suffix):
    target = TARGETS[suffix]
    chip, size_mb = target["esptoolChip"], target["flash"]["sizeBytes"] // MB
    b = bench(board=(chip, size_mb), builds={suffix: build(CHIP_NUMBER[chip], 0x1000)})
    archive = Archive(monkeypatch, tmp_path, chip, size_mb)

    outcome = b.flash(flash_mode="full", variant=suffix)

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip=chip, mode="full")
    assert len(b.writes) == 1
    segments = boot_segments(target)
    places = [hex(s["offset"]) for s in segments] + ["0x10000"]
    assert b.writes[0][-8::2] == places
    assert b.written[places[0]] == archive.bytes["bootloader"]
    assert b.written["0x8000"] == archive.bytes["partition-table"]
    assert b.written["0xe000"] == archive.bytes["ota-data"]
    assert b.written["0x10000"] == build(CHIP_NUMBER[chip], 0x1000)
    assert [(url, name, member) for url, name, member, _ in archive.taken] == [
        (ARCHIVE, "marauder-installer-assets.zip", s["fileName"]) for s in segments]
    assert archive.taken[0][3].digest == (
        "sha256:f512b02f5d566d354cd7118aa700c74207d946a67da054dfaffe409570dffc75")
    assert archive.pinned == [(s["fileName"], s["sha256"]) for s in segments]
    assert b.boot_files == [], "nothing is fetched from the firmware's tree for it"
    flash = target["flash"]
    assert (f"[boot] {suffix}: {flash['mode']}, {flash['frequency']}, {size_mb}MB, from "
            "marauder-installer-assets.zip of v1.21.1") in b.lines


@pytest.mark.parametrize("wrong", ["bootloader", "partition-table", "ota-data"])
def test_a_boot_file_that_is_not_the_pinned_one_ends_the_flash_before_anything_is_written(
        bench, monkeypatch, tmp_path, wrong):
    b = bench(board=("esp32c5", 8), builds={"xiao_esp32c5": build(C5, 0x1000)})
    Archive(monkeypatch, tmp_path, "esp32c5", 8, wrong=wrong)

    outcome = b.flash(flash_mode="full", variant="xiao_esp32c5")

    member = f"esp32_marauder_installer_v1_21_1_20261203_xiao_esp32c5.{wrong}.bin"
    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", message=(
        f"Nothing was written. {member} does not match the SHA-256 this firmware pins, so it is "
        "not the file that was meant."))
    assert b.writes == [] and b.written == {}
    assert b.said[-1] == (0, outcome.message)


def test_the_pins_of_the_profile_refuse_a_stand_in_bootloader(bench, monkeypatch, tmp_path):
    """The SHA-256 held against each file is the profile's own pin."""
    b = bench(board=("esp32c6", 4), builds={"m5nanoc6": build(C6, 0x1000)})
    archive = Archive(monkeypatch, tmp_path, "esp32c6", 4)
    monkeypatch.setattr(flash_core, "verify_sha256", REAL_VERIFY)

    outcome = b.flash(flash_mode="full", variant="m5nanoc6")

    stand_in = hashlib.sha256(archive.bytes["bootloader"]).hexdigest()
    assert stand_in != boot_segments(TARGETS["m5nanoc6"])[0]["sha256"]
    assert outcome.ok is False and outcome.wrote is False
    assert outcome.message == (
        "Nothing was written. esp32_marauder_installer_v1_21_1_20261203_m5nanoc6.bootloader.bin "
        "does not match the SHA-256 this firmware pins, so it is not the file that was meant.")
    assert b.writes == []


def test_a_board_with_less_flash_than_its_boot_files_are_made_for_is_refused_before_a_fetch(
        bench, monkeypatch, tmp_path):
    b = bench(board=("esp32c5", 4), builds={"t_dongle_c5": build(C5, 0x1000)})
    archive = Archive(monkeypatch, tmp_path, "esp32c5", 16)

    outcome = b.flash(flash_mode="full", variant="t_dongle_c5")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", message=(
        "Nothing was written. The boot files of t_dongle_c5 are made for 16MB of flash, and this "
        "board has 4MB, so it would not start. Choose the build for this board, or flash the app "
        "alone to a board already running this firmware."))
    assert archive.taken == [] and b.writes == []


@pytest.mark.parametrize("chip, suffix", [("esp32c5", "v8"), ("esp32c6", "m5nanoc6")])
def test_a_full_flash_to_a_board_that_did_not_say_its_flash_size_is_refused_before_a_fetch(
        bench, monkeypatch, tmp_path, chip, suffix):
    """esptool can name the chip and not the size. The boot files' table may not fit then."""
    b = bench(board=(chip, None), builds={suffix: build(CHIP_NUMBER[chip], 0x1000)})
    archive = Archive(monkeypatch, tmp_path, chip, 8 if chip == "esp32c5" else 4)

    outcome = b.flash(flash_mode="full", variant=suffix)

    assert outcome == FlashOutcome(False, wrote=False, chip=chip, mode="full", try_mode="app",
                                   message=NO_SIZE)
    assert b.fetched == 0 and b.downloaded == [] and archive.taken == [] and b.ran == []
    assert b.said[-1] == (0, NO_SIZE)


#: A release after the one the boot files are pinned for, its builds named the same way.
V1_22_0 = ("v1.22.0", "esp32_marauder_v1_22_0_20270115_")


@pytest.mark.parametrize("suffix", ["v8", "t_dongle_c5", "m5nanoc6"])
def test_a_build_of_another_release_is_not_written_with_the_pinned_boot_files(
        bench, monkeypatch, tmp_path, suffix):
    """The boot files are v1.21.1's. A later release can move or resize a partition, so its app
    goes over no layout but its own, and nothing is fetched for it."""
    chip = TARGETS[suffix]["esptoolChip"]
    size_mb = TARGETS[suffix]["flash"]["sizeBytes"] // MB
    b = bench(board=(chip, size_mb), builds={suffix: build(CHIP_NUMBER[chip], 0x1000)},
              release=V1_22_0)
    archive = Archive(monkeypatch, tmp_path, chip, size_mb)

    outcome = b.flash(flash_mode="full", variant=suffix)

    assert outcome == FlashOutcome(False, wrote=False, chip=chip, message=(
        f"Nothing was written. The boot files the app pins for {suffix} are those of v1.21.1, and "
        "this build is of v1.22.0. A partition layout of one release is not written with the app "
        "of another. Flash the app alone to a board already running this firmware."))
    assert archive.taken == [] and b.writes == [] and b.written == {}
    assert b.said[-1] == (0, outcome.message)


@pytest.mark.parametrize("release", ["v1.21.0", "", None])
def test_boot_files_are_given_only_for_a_build_of_their_own_release(monkeypatch, tmp_path,
                                                                    release):
    """A build of another release gets none, and so does one whose release is not known, as a
    kept copy from before releases were noted would be."""
    taken = []
    monkeypatch.setattr(flash_core, "download_and_extract", lambda *args, **kw: taken.append(args))
    by_board = flash_core.get_profile("marauder").cfg["support_files"]["by_board"]
    build_ = {"boot_files": flash_core._pinned_boot_files_of(by_board, "v8", "esp32c5")}
    if release is not None:
        build_["release"] = release

    with pytest.raises(flash_core.downloads.Refused, match="are those of v1.21.1, and this build "
                       + ("is of v1.21.0" if release else "is of a release the app does not know")):
        flash_core.pinned_boot_files(build_, str(tmp_path), lambda line: None, 8)

    assert taken == []


def test_no_mode_named_on_a_c5_is_a_full_flash_with_its_boot_files(bench, monkeypatch, tmp_path):
    """The profile's default is a full flash, which a C5 has now."""
    b = bench(board=("esp32c5", 8), builds={"v8": build(C5, 0x1000)})
    Archive(monkeypatch, tmp_path, "esp32c5", 8)

    outcome = b.flash(variant="v8")

    assert outcome.ok and outcome.mode == "full"
    assert b.writes[0][-8::2] == ["0x2000", "0x8000", "0xe000", "0x10000"]


def test_the_boot_files_are_taken_from_what_is_kept_where_nothing_may_be_fetched(
        monkeypatch, tmp_path):
    """A flash of a kept copy fetches nothing: the members come through the archive's reader
    while only kept files are handed out."""
    asked = []

    def extract(url, cache, asset_name, member, on_line, by_ending=False):
        asked.append(flash_core._ONLY_KEPT.get() is not None)
        path = tmp_path / member
        path.write_bytes(b"kept")
        return str(path)

    monkeypatch.setattr(flash_core, "download_and_extract", extract)
    monkeypatch.setattr(flash_core, "verify_sha256", lambda *args: None)
    by_board = flash_core.get_profile("marauder").cfg["support_files"]["by_board"]
    build_ = {"boot_files": flash_core._pinned_boot_files_of(by_board, "v8", "esp32c5"),
              "release": "v1.21.1"}

    with flash_core.only_what_is_kept():
        support = flash_core.pinned_boot_files(build_, str(tmp_path), lambda line: None)

    assert asked == [True, True, True]
    assert sorted(support) == ["0x2000", "0x8000", "0xe000"]
