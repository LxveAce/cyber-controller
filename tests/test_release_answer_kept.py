"""GitHub's answer for a firmware's latest release is kept on disk.

A picker takes a kept answer younger than ten minutes and sends nothing. A flash asks first. An
answer that names no release is refused. GitHub is stood in for (``tests/github_stand_in.py``)
and so is the clock: nothing is fetched and nothing waits.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import types
import urllib.error
from pathlib import Path

import conftest
import pytest

from src.core import flash_core, releases
from tests.github_stand_in import asset, serve

API = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
OTHER_API = "https://api.github.com/repos/someone/firmware/releases/latest"


class Clock:
    """The clock ``releases`` reads, moved by the test."""

    def __init__(self, now: float = 1_794_969_000.0):
        self.now = now

    def time(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(releases._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=clock.time))
    return clock


def release(tag: str = "1.86", *names: str) -> bytes:
    return json.dumps({"tag_name": tag, "assets": [asset(name, tag=tag) for name in names]}
                      ).encode()


def a_picker(api: str = API):
    with releases.asking(releases.PICKER_SECONDS):
        return flash_core._github_latest(api)


def kept_file(api: str = API) -> str:
    return releases._path_of(api)


def test_two_pickers_within_ten_minutes_cost_github_one_request(monkeypatch, clock):
    github = serve(monkeypatch, {API: release("1.86", "rnode_firmware_t3s3.zip")})
    first = a_picker()
    clock.now += releases.PICKER_SECONDS - 1
    second = a_picker()
    assert github.asked == [API]
    assert first == second
    assert first[0] == "1.86"
    assert [listed["name"] for listed in first[1]] == ["rnode_firmware_t3s3.zip"]


def test_a_picker_ten_minutes_later_asks_again_and_keeps_the_newer_answer(monkeypatch, clock):
    github = serve(monkeypatch, {API: release("1.86")})
    a_picker()
    clock.now += releases.PICKER_SECONDS
    github.files[API] = release("1.87")
    assert a_picker()[0] == "1.87"
    assert github.asked == [API, API]
    with open(kept_file(), encoding="utf-8") as f:
        assert json.load(f)["tag"] == "1.87"


def test_a_kept_answer_from_a_later_time_than_now_is_not_taken(monkeypatch, clock):
    github = serve(monkeypatch, {API: release("1.86")})
    a_picker()
    clock.now -= 1
    a_picker()
    assert github.asked == [API, API]


def test_every_flash_asks_github_and_a_newer_answer_takes_the_place_of_the_older(monkeypatch,
                                                                                 clock):
    github = serve(monkeypatch, {API: release("1.86")})
    a_picker()
    github.files[API] = release("1.87")
    assert flash_core._github_latest(API)[0] == "1.87"
    assert flash_core._github_latest(API)[0] == "1.87"
    assert github.asked == [API, API, API]
    assert a_picker()[0] == "1.87"
    assert len(github.asked) == 3


def test_what_is_kept_is_the_tag_the_files_as_listed_and_when_github_gave_them(monkeypatch,
                                                                              clock):
    serve(monkeypatch, {API: release("1.86", "rnode_firmware_t3s3.zip")})
    flash_core._github_latest(API)
    with open(kept_file(), encoding="utf-8") as f:
        kept = json.load(f)
    assert kept == {"address": API, "tag": "1.86",
                    "assets": [asset("rnode_firmware_t3s3.zip", tag="1.86")],
                    "given": clock.now}
    assert os.listdir(releases._STORE.folder()) == [os.path.basename(kept_file())]


def test_each_release_address_has_a_file_of_its_own(monkeypatch, clock):
    github = serve(monkeypatch, {API: release("1.86"), OTHER_API: release("v2")})
    assert a_picker(API)[0] == "1.86"
    assert a_picker(OTHER_API)[0] == "v2"
    assert a_picker(API)[0] == "1.86"
    assert github.asked == [API, OTHER_API]


KEPT_NOW = 1_794_969_000.0


@pytest.mark.parametrize("broken", [
    b"", b"{", b"[]", {"tag": "1.80", "assets": [], "given": KEPT_NOW},
    {"address": OTHER_API, "tag": "1.80", "assets": [], "given": KEPT_NOW},
    {"address": API, "tag": "", "assets": [], "given": KEPT_NOW},
    {"address": API, "tag": "  ", "assets": [], "given": KEPT_NOW},
    {"address": API, "tag": 180, "assets": [], "given": KEPT_NOW},
    {"address": API, "tag": "1.80", "assets": {}, "given": KEPT_NOW},
    {"address": API, "tag": "1.80", "assets": [], "given": str(KEPT_NOW)},
], ids=["empty", "cut", "a list", "no address", "another address", "no tag", "a blank tag",
        "a number", "no list", "no time"])
def test_a_kept_file_that_is_no_answer_is_not_taken(monkeypatch, clock, broken):
    """Each kept file is young enough to be taken, if it were an answer."""
    github = serve(monkeypatch, {API: release("1.86")})
    clock.now = KEPT_NOW + 60
    Path(kept_file()).write_bytes(broken if isinstance(broken, bytes) else
                                  json.dumps(broken).encode())
    assert a_picker()[0] == "1.86"
    assert github.asked == [API]


#: A time long before the app could have kept an answer.
LONG_BEFORE = 1_000_000_000.0


@pytest.mark.parametrize("given", [
    "NaN", "Infinity", "-Infinity", "1e30", "-1", "0", str(LONG_BEFORE), str(KEPT_NOW + 3600),
    "true"],
    ids=["no number", "endless", "endless before", "far later", "before the clock began",
         "when the clock began", "before the app could keep it", "later than now", "a yes"])
def test_a_kept_answer_whose_time_is_no_real_time_is_no_answer(monkeypatch, clock, given):
    """GitHub cannot be asked, so a kept answer would stand in, whatever its age."""
    serve(monkeypatch, {API: urllib.error.URLError("the network is down")})
    clock.now = KEPT_NOW + 60
    Path(kept_file()).write_text(
        f'{{"address": "{API}", "tag": "1.80", "assets": [], "given": {given}}}')

    with releases.asking(releases.PICKER_SECONDS) as asked, pytest.raises(releases.NotAsked):
        flash_core._github_latest(API)
    assert asked.answer is None and asked.not_asked.why == releases.NO_NETWORK


def test_a_kept_answer_of_now_stands_in_where_github_cannot_be_asked(monkeypatch, clock):
    serve(monkeypatch, {API: urllib.error.URLError("the network is down")})
    clock.now = KEPT_NOW + releases.PICKER_SECONDS
    Path(kept_file()).write_text(
        f'{{"address": "{API}", "tag": "1.80", "assets": [], "given": {KEPT_NOW}}}')

    assert a_picker()[0] == "1.80"
    clock.now = KEPT_NOW
    assert a_picker()[0] == "1.80", "an answer kept this very second is taken"


@pytest.mark.parametrize("answer", [
    {"assets": []}, {"tag_name": "", "assets": []}, {"tag_name": "  ", "assets": []},
    {"tag_name": None, "assets": []}, {"tag_name": 1.86, "assets": []},
    {"tag_name": "1.86", "assets": {}},
], ids=["no tag", "empty", "blank", "null", "a number", "no list of files"])
def test_an_answer_that_names_no_release_is_refused_and_not_kept(monkeypatch, clock, answer):
    serve(monkeypatch, {API: json.dumps(answer).encode()})
    with pytest.raises(releases.NotAsked) as refused:
        flash_core._github_latest(API)
    assert refused.value.why == releases.REFUSED
    assert refused.value.reason("RNode") == "GitHub's answer for RNode names no release."
    assert not os.path.exists(kept_file())


@pytest.mark.parametrize("body", [b"<html>a portal</html>", b"\xff\xfe\x00"],
                         ids=["not json", "not text"])
def test_an_answer_that_cannot_be_read_names_no_release(monkeypatch, clock, body):
    serve(monkeypatch, {API: body})
    with pytest.raises(releases.NotAsked) as refused:
        flash_core._github_latest(API)
    assert refused.value.why == releases.REFUSED


def test_an_answer_that_cannot_be_kept_is_still_the_answer(monkeypatch, clock, caplog):
    github = serve(monkeypatch, {API: release("1.86")})
    os.makedirs(kept_file())   # a folder where the file would go
    with caplog.at_level(logging.WARNING, logger=releases.__name__):
        assert flash_core._github_latest(API)[0] == "1.86"
    (logged,) = [record for record in caplog.records if record.name == releases.__name__]
    assert logged.getMessage().startswith("GitHub's answer for a release could not be kept: ")
    assert kept_file() not in logged.getMessage(), "the log names no path"
    assert a_picker()[0] == "1.86"
    assert github.asked == [API, API]
    assert [name for name in os.listdir(releases._STORE.folder())] == [
        os.path.basename(kept_file())]


def test_a_picker_takes_an_answer_of_less_than_ten_minutes_and_no_older(monkeypatch, clock):
    github = serve(monkeypatch, {API: release("1.86")})
    flash_core._github_latest(API)
    clock.now += 599
    a_picker()
    assert len(github.asked) == 1
    clock.now += 1
    a_picker()
    assert len(github.asked) == 2


def test_the_answer_is_kept_in_a_file_named_for_its_address(monkeypatch, clock):
    serve(monkeypatch, {API: release("1.86")})
    flash_core._github_latest(API)
    assert os.listdir(releases._STORE.folder()) == [
        "api.github.com_repos_markqvist_RNode_Firmware_releases_latest.json"]


def test_an_answer_that_is_a_list_is_the_profiles_fault(monkeypatch, clock):
    serve(monkeypatch, {API: json.dumps([{"tag_name": "1.86"}]).encode()})
    with pytest.raises(ValueError, match="/releases"):
        flash_core._github_latest(API)


def test_a_picker_takes_what_a_flash_kept_on_disk(monkeypatch, clock):
    serve(monkeypatch, {API: release("1.86")})
    flash_core._github_latest(API)
    github = serve(monkeypatch, {})
    clock.now += 60
    assert a_picker()[0] == "1.86"
    assert github.asked == []


def test_the_pickers_list_of_builds_costs_one_request_in_ten_minutes(monkeypatch, clock):
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    github = serve(monkeypatch, {API: release("1.86", "rnode_firmware_t3s3.zip")})
    rnode = FirmwareProfile(name="RNode", core_id="rnode", chip="esp32s3")
    first = FlashEngine().builds_of(rnode)
    clock.now += 60
    second = FlashEngine().builds_of(rnode)
    assert github.asked == [API]
    assert [build["name"] for build in first[0]] == ["rnode_firmware_t3s3.zip"]
    assert first == second
