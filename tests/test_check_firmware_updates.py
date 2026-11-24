"""``--check-firmware-updates`` asks GitHub of each firmware a download is kept of.

It goes through the release lookup of the flash, with what it keeps and its limit, and prints the
firmwares whose kept builds are of an earlier release than GitHub's latest. One GitHub was not
asked for gets the words of why, and is never called up to date. The exit is 0. GitHub is stood
in for (``tests/github_stand_in.py``): nothing is fetched.
"""
from __future__ import annotations

import email.message
import json
import shutil
import urllib.error
from pathlib import Path

import conftest
import pytest

from src.core import downloads, firmware_vault, flash_core, releases
from tests.github_stand_in import serve

RNODE_API = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
MARAUDER_API = "https://api.github.com/repos/justcallmekoko/ESP32Marauder/releases/latest"


@pytest.fixture(autouse=True)
def empty_stores(monkeypatch):
    for folder in (downloads.folder(), releases._STORE.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)
    monkeypatch.setattr(releases, "_held_until", 0.0)


def kept(name: str, firmware: str, release: str) -> None:
    path = Path(downloads.folder(), name)
    path.write_bytes(b"a build")
    Path(f"{path}.meta").write_text("".join(f"{line}\n" for line in (
        "address=https://github.com/x/y/releases/download/v/" + name, "sha256=0", "size=7",
        "fetched=20261120_140300", f"firmware={firmware}", f"release={release}",
        f"build={name}")))


def listed(tag: str) -> bytes:
    return json.dumps({"tag_name": tag, "assets": []}).encode()


def check(capsys) -> list:
    assert firmware_vault.check_updates_cli() == 0
    return capsys.readouterr().out.splitlines()


def test_nothing_kept_asks_github_nothing(monkeypatch, capsys):
    github = serve(monkeypatch, {})

    assert check(capsys) == ["[firmware] No firmware is kept on this computer."]
    assert github.asked == []


def test_a_firmware_behind_githubs_latest_is_named(monkeypatch, capsys):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    kept("esp32_marauder_v1_13_0_old_hardware.bin", "marauder", "v1.13.0")
    github = serve(monkeypatch, {RNODE_API: listed("1.87"), MARAUDER_API: listed("v1.13.0")})

    assert check(capsys) == ["[firmware] rnode: kept 1.86, latest 1.87."]
    assert sorted(github.asked) == sorted([RNODE_API, MARAUDER_API])


def test_every_firmware_at_its_latest_is_said_to_be(monkeypatch, capsys):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    kept("rnode_firmware_t3s3_rnode_firmware_t3s3.bin", "rnode", "1.86")
    serve(monkeypatch, {RNODE_API: listed("1.86")})

    assert check(capsys) == ["[firmware] Every kept firmware is at GitHub's latest release."]


def test_a_firmware_kept_of_two_releases_is_behind_while_one_is(monkeypatch, capsys):
    kept("a.bin", "rnode", "1.86")
    kept("b.bin", "rnode", "1.85")
    serve(monkeypatch, {RNODE_API: listed("1.86")})

    assert check(capsys) == ["[firmware] rnode: kept 1.85, 1.86, latest 1.86."]


def test_under_a_limit_a_firmware_is_never_called_up_to_date(monkeypatch, capsys):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    kept("esp32_marauder_v1_13_0_old_hardware.bin", "marauder", "v1.13.0")
    headers = email.message.Message()
    headers["Retry-After"] = "120"
    github = serve(monkeypatch, {
        MARAUDER_API: urllib.error.HTTPError(MARAUDER_API, 429, "limit", headers, None),
        RNODE_API: listed("1.86")})

    said = check(capsys)

    assert len(said) == 2
    assert said[0].startswith("[firmware] marauder: GitHub takes no more requests from this "
                              "computer until")
    assert said[0].endswith("Without a GitHub token it allows 60 an hour.")
    assert said[1].startswith("[firmware] rnode: GitHub takes no more requests")
    assert not any("up to date" in line or "latest release" in line for line in said)
    assert github.asked == [MARAUDER_API], "nothing was sent while the limit held"


def test_a_firmware_github_cannot_be_reached_for_says_so(monkeypatch, capsys):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    serve(monkeypatch, {RNODE_API: urllib.error.URLError("the network is down")})

    assert check(capsys) == [
        "[firmware] rnode: GitHub could not be reached. The system said: the network is down. "
        "Check the connection and flash again."]


def test_a_firmware_the_app_has_no_profile_of_any_more_is_said(monkeypatch, capsys):
    kept("x.bin", "no-such-firmware", "1")
    github = serve(monkeypatch, {})

    assert check(capsys) == [
        "[firmware] no-such-firmware: the app has no profile of it any more."]
    assert github.asked == []


def a_download_that_names_no_firmware(name: str) -> None:
    path = Path(downloads.folder(), name)
    path.write_bytes(b"x")
    Path(f"{path}.meta").write_text("address=a\nsha256=0\nsize=1\nfetched=20261120_140300\n")


def test_a_download_whose_record_names_no_firmware_is_said_to_be_kept_and_not_known(
        monkeypatch, capsys):
    a_download_that_names_no_firmware("fw.bin")
    github = serve(monkeypatch, {})

    assert check(capsys) == [
        "[firmware] fw.bin is kept, and the firmware it is of is not known."]
    assert github.asked == []


def test_a_download_of_no_firmware_known_is_never_called_up_to_date(monkeypatch, capsys):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    a_download_that_names_no_firmware("fw.bin")
    serve(monkeypatch, {RNODE_API: listed("1.86")})

    assert check(capsys) == [
        "[firmware] fw.bin is kept, and the firmware it is of is not known."]


WARDRIVER = "esp32_wardriver"


def test_a_firmware_whose_release_the_app_pins_is_said_so_and_github_is_not_asked(monkeypatch,
                                                                                 capsys):
    tag = flash_core.get_profile(WARDRIVER).cfg["resolver_params"]["tag"]
    kept("esp32_wardriver.bin", WARDRIVER, tag)
    github = serve(monkeypatch, {})

    assert check(capsys) == [
        f"[firmware] {WARDRIVER}: the app pins its release ({tag}), so GitHub was not asked."]
    assert github.asked == []


def test_a_firmware_github_cannot_be_asked_for_with_an_answer_kept_is_never_up_to_date(
        monkeypatch, capsys):
    """An answer GitHub gave before is kept, and names the release that is kept."""
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    serve(monkeypatch, {RNODE_API: listed("1.86")})
    with releases.asking(releases.PICKER_SECONDS):
        flash_core._github_latest(RNODE_API)
    serve(monkeypatch, {RNODE_API: urllib.error.URLError("the network is down")})

    assert check(capsys) == [
        "[firmware] rnode: GitHub could not be reached. The system said: the network is down. "
        "Check the connection and flash again."]
