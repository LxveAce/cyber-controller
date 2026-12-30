"""A release can keep the files of several chips in one archive, in a folder for each and under
one name. The file taken out is the one that was asked for, or nothing is.
"""
from __future__ import annotations

import io
import os
import shutil
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine
from tests.github_stand_in import serve

RELEASE = "https://github.com/someone/firmware/releases/download/v1/"
TWO_CHIPS = {"esp32/bootloader.bin": b"FOR THE ESP32", "esp32s3/bootloader.bin": b"FOR THE S3"}


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


def serve_archive(monkeypatch, name: str, members: dict) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for member, content in members.items():
            z.writestr(member, content)
    serve(monkeypatch, {RELEASE + name: buffer.getvalue()})


def taken_out(name: str, member: str, lines=None) -> str:
    said = [] if lines is None else lines
    return flash_core.download_and_extract(RELEASE + name, flash_core.cache_dir(), name, member,
                                           said.append)


def kept() -> list:
    return sorted(name for name in os.listdir(downloads.folder()) if name.endswith(".bin"))


@pytest.mark.parametrize("member", ["esp32s3/bootloader.bin", "bootloader.bin"])
def test_an_archive_with_two_files_of_the_name_is_refused(monkeypatch, member):
    serve_archive(monkeypatch, "fw.zip", TWO_CHIPS)
    with pytest.raises(downloads.Refused) as refused:
        taken_out("fw.zip", member)
    assert str(refused.value) == ("Nothing was written. fw.zip holds 2 files named "
                                  "bootloader.bin, and the app takes one.")
    assert kept() == []


def test_the_file_of_another_folder_is_not_handed(monkeypatch):
    serve_archive(monkeypatch, "other.zip", {"esp32/bootloader.bin": b"FOR THE ESP32"})
    with pytest.raises(flash_core.NotInTheArchive) as missing:
        taken_out("other.zip", "esp32s3/bootloader.bin")
    assert str(missing.value) == ("zip 'other.zip' has no member named 'esp32s3/bootloader.bin' "
                                  "(has: esp32/bootloader.bin)")
    assert kept() == []


@pytest.mark.parametrize("member", ["Boot.bin", "boot.bin"])
def test_two_names_that_differ_in_the_case_of_letters_are_refused(monkeypatch, member):
    serve_archive(monkeypatch, "fw.zip", {"Boot.bin": b"UPPER", "boot.bin": b"LOWER"})
    with pytest.raises(downloads.Refused, match=f"fw.zip holds 2 files named {member}"):
        taken_out("fw.zip", member)
    assert not [name for name in os.listdir(downloads.folder()) if name.startswith("fw_")]


def test_a_name_in_other_letters_is_not_the_file_asked_for(monkeypatch):
    serve_archive(monkeypatch, "fw.zip", {"Boot.bin": b"UPPER"})
    with pytest.raises(flash_core.NotInTheArchive, match="has no member named 'boot.bin'"):
        taken_out("fw.zip", "boot.bin")
    assert kept() == []


def test_a_file_kept_before_is_not_handed_for_the_one_of_another_folder(monkeypatch):
    serve_archive(monkeypatch, "fw.zip", {"esp32/bootloader.bin": b"FOR THE ESP32"})
    assert Path(taken_out("fw.zip", "esp32/bootloader.bin")).read_bytes() == b"FOR THE ESP32"

    lines: list = []
    with pytest.raises(flash_core.NotInTheArchive, match="esp32s3/bootloader.bin"):
        taken_out("fw.zip", "esp32s3/bootloader.bin", lines)
    assert not [line for line in lines if line.startswith("[cache] reusing fw_bootloader.bin")]


def test_an_optional_file_that_is_there_twice_is_not_skipped(monkeypatch):
    serve_archive(monkeypatch, "board.zip", {"a/console_image.bin": b"ONE",
                                             "b/console_image.bin": b"OTHER"})
    build = {"name": "board.zip", "url": RELEASE + "board.zip", "support_members": [
        {"offset": "0x210000", "member": "console_image.bin", "optional": True}]}
    lines: list = []
    with pytest.raises(downloads.Refused, match="board.zip holds 2 files named console_image.bin"):
        flash_engine._support_from_zip_members(build, flash_core.cache_dir(), lines.append)
    assert not [line for line in lines if "skipping" in line]


def test_an_ending_alone_does_not_prove_a_unique_basename(monkeypatch):
    serve_archive(monkeypatch, "fw.zip", {"board/app.hex": b"APP", "other/APP.HEX": b"OTHER"})
    args = (RELEASE + "fw.zip", flash_core.cache_dir(), "fw.zip", ".hex", lambda line: None)
    path = flash_core.download_and_extract(*args, by_ending=True)
    with flash_core.only_what_is_kept() as taken:
        with pytest.raises(downloads.Refused, match="2 files named app.hex"):
            flash_core.download_and_extract(*args, by_ending=True)
        with pytest.raises(downloads.Refused, match="2 files named app.hex"):
            taken_out("fw.zip", "app.hex")
    assert not taken and Path(path).read_bytes() == b"APP"


def test_a_folder_of_the_archive_is_not_a_file(monkeypatch):
    serve_archive(monkeypatch, "fw.zip", {"firmware/": b"", "firmware/app.bin": b"APP"})
    with pytest.raises(flash_core.NotInTheArchive, match="has no member named 'firmware/'"):
        taken_out("fw.zip", "firmware/")
    assert not [name for name in os.listdir(downloads.folder()) if name.startswith("fw_")]


def test_a_file_asked_for_with_its_folder_is_taken_out_once(monkeypatch):
    serve_archive(monkeypatch, "fw.zip", {"firmware/": b"", "utils/tool.exe": b"TOOL",
                                          "firmware/firmware_hackrf.bin": b"HACKRF"})
    first: list = []
    again: list = []
    path = taken_out("fw.zip", "firmware/firmware_hackrf.bin", first)
    assert Path(path).read_bytes() == b"HACKRF"
    assert first[-1] == "[extract] firmware_hackrf.bin (6 bytes) -> fw_firmware_hackrf.bin"

    assert taken_out("fw.zip", "firmware/firmware_hackrf.bin", again) == path
    assert again[-1] == "[cache] reusing fw_firmware_hackrf.bin (6 bytes)"
    assert not [line for line in again if line.startswith("[extract]")]
