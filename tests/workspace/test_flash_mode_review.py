"""A flash with the mode left to the profile is reviewed and written in one named mode, whatever
happens to the profile's file between the review and the write."""

import json
from unittest.mock import patch

import pytest
from conftest import PROFILES_DIR

from src.core import flash_core
from src.core.flash_engine import FlashEngine
from tests.workspace.test_wire_firmware_run import (
    MARAUDER,
    Engine,
    ask,
    changed_at_the_route,
    completion,
    desktop,
    finished,
    run,
)

NAMES = {"app": "App only", "full": "Full"}


@pytest.fixture
def desk():
    with desktop() as made:
        yield made


@pytest.fixture
def profile(desk, tmp_path):
    """Writes the app's Marauder profile as a copy of the shipped one with *changes* made."""
    path = tmp_path / "marauder.json"
    shipped = json.loads((PROFILES_DIR / "marauder.json").read_text(encoding="utf-8"))

    def write(**changes):
        path.write_text(json.dumps(shipped | changes), encoding="utf-8")
    desk.app.extensions["cc_flash_profiles"][MARAUDER] = path
    return write


def flash(desk, name=MARAUDER, mode="", backup=False):
    return ask(desk, run.FLASH, port="USB-A", profile=name, variant="", mode=mode,
               preBackup=backup, unproven=False)


def written(mode, backup=False):
    return [("flash", "USB-A", MARAUDER, "", mode, backup)]


def review_of(post):
    review = post()
    assert review.status_code == 428, review.json
    return review.json


def test_a_mode_changed_after_the_review_starts_nothing_and_is_asked_again(desk, profile):
    profile(flash_mode="app")
    post = flash(desk)
    review = review_of(post)

    profile(flash_mode="full")
    refused = post(review["decision"])

    assert refused.status_code in (403, 409), refused.json
    assert refused.json["refused"] is True
    assert desk.engine.asked == []

    again = review_of(post)
    assert "The profile chooses Full. " + run.MODES["full"] in again["consequences"]
    started = post(again["decision"])
    assert started.status_code == 200, started.json
    assert finished(desk) == written("full")


@pytest.mark.parametrize("backup", [False, True], ids=["no backup", "backup first"])
@pytest.mark.parametrize("reviewed, later", [("app", "full"), ("full", "app")])
def test_a_mode_changed_after_the_last_check_is_written_as_reviewed(desk, profile, reviewed,
                                                                    later, backup):
    profile(flash_mode=reviewed)
    post = flash(desk, backup=backup)
    review = review_of(post)

    changed_at_the_route(desk, "api_flash", lambda: profile(flash_mode=later))
    started = post(review["decision"])

    assert started.status_code == 200, started.json
    assert finished(desk) == written(reviewed, backup)


@pytest.mark.parametrize("changes, mode", [({"flash_mode": "app"}, "app"),
                                           ({"flash_mode": "full"}, "full"),
                                           ({}, "full"), ({"flash_mode": "dio"}, "full")])
def test_the_review_names_the_mode_the_profile_chooses(desk, profile, changes, mode):
    profile(**changes)
    post = flash(desk)
    review = review_of(post)

    words = review["consequences"]
    assert f"The profile chooses {NAMES[mode]}. {run.MODES[mode]}" in words
    assert run.MODES[""] not in words
    assert post(review["decision"]).status_code == 200
    assert finished(desk) == written(mode)


def test_the_review_shows_the_mode_its_decision_is_bound_to(desk, profile):
    """The file changes while the review is written: the words are of the mode decided on."""
    profile(flash_mode="app")
    danger = run._danger

    def change_then_answer(row):
        profile(flash_mode="full")
        return danger(row)

    post = flash(desk)
    with patch.object(run, "_danger", change_then_answer):
        review = review_of(post)

    assert "The profile chooses App only." in review["consequences"]
    assert post(review["decision"]).status_code in (403, 409)
    assert finished(desk) == []


def test_a_profile_that_erases_the_flash_is_still_reviewed_and_started(desk, profile):
    profile(erase_first=True)
    post = flash(desk)
    review = review_of(post)

    assert "The profile chooses Full." in review["consequences"]
    assert "erase settings and user data" in review["consequences"]
    assert post(review["decision"]).status_code == 200
    assert finished(desk) == written("full")


@pytest.mark.parametrize("asked, of_file", [("app", "full"), ("full", "app")])
def test_a_mode_the_person_names_goes_before_the_profiles(desk, profile, asked, of_file):
    profile(flash_mode=of_file)
    post = flash(desk, mode=asked)
    review = review_of(post)

    assert run.MODES[asked] in review["consequences"]
    assert "The profile chooses" not in review["consequences"]
    assert post(review["decision"]).status_code == 200
    assert finished(desk) == written(asked)


def test_a_firmware_whose_tool_takes_no_mode_is_reviewed_and_sent_without_one(desk):
    listed = ask(desk, run.LOOK)().json["result"]["firmware"]
    name = next(row["name"] for row in listed if row["id"] == "flipper_momentum")
    post = flash(desk, name)
    review = review_of(post)

    assert run.MODES[""] in review["consequences"]
    assert "The profile chooses App only" not in review["consequences"]
    assert "The profile chooses Full" not in review["consequences"]
    with patch.object(run, "_post", return_value={"port": "USB-A", "flash": "ab123456"}) as sent:
        assert post(review["decision"]).status_code == 200
    assert "mode" not in sent.call_args.args[2]
    assert finished(desk) == []


@pytest.fixture
def writes(desk):
    """The engine's own flash of a file on this computer, with the board's answer and the write
    stood in for. Holds the esptool options of each write."""
    made = []

    def write(_self, _port, _chip, _path, _on_line, **how):
        made.append(how["extra_args"])
        return 0
    with patch.object(Engine, "flash_outcome", FlashEngine.flash_outcome), \
            patch.object(flash_core, "read_board", lambda *_: flash_core.Board("esp32", 4)), \
            patch.object(flash_core.CustomLocalProfile, "flash_local", write):
        yield made


def ending(desk):
    (last,) = [payload for name, payload in desk.events
               if name == "flash_progress" and payload.get("done")]
    return last


ERASES = [{}, {"erase_first": True}, {"extra_args": ["--erase-all"]}]


@pytest.mark.parametrize("erase", ERASES, ids=["no erase", "erase_first", "erase option"])
@pytest.mark.parametrize("asked, of_file", [("", "app"), ("app", "full")])
def test_a_file_of_ones_own_reviewed_as_app_only_never_replaces_the_boot_files(
        desk, profile, writes, tmp_path, erase, asked, of_file):
    """The file a profile names is written whole from the start of the flash, over the boot files
    App only says it leaves."""
    image = tmp_path / "mine.bin"
    image.write_bytes(b"\xe9" + bytes(63))
    profile(local_path=str(image), flash_mode=of_file, **erase)
    post = flash(desk, mode=asked)
    review = review_of(post)
    assert run.MODES["app"] in review["consequences"]

    with completion(desk):
        assert post(review["decision"]).status_code == 200

    assert writes == []
    last = ending(desk)
    assert (last["success"], last["wrote"], last["try_mode"]) == (False, False, "full")
    assert last["message"].startswith("Nothing was written.")
    assert ("erased first" if erase else "Flash it in full.") in last["message"]


def test_a_file_named_after_the_last_check_is_not_written_for_a_review_of_app_only(
        desk, profile, writes, tmp_path):
    image = tmp_path / "mine.bin"
    image.write_bytes(b"\xe9" + bytes(63))
    profile(flash_mode="app")
    post = flash(desk)
    review = review_of(post)

    changed_at_the_route(desk, "api_flash", lambda: profile(
        flash_mode="app", local_path=str(image), erase_first=True))
    with completion(desk):
        assert post(review["decision"]).status_code == 200

    assert writes == [] and ending(desk)["wrote"] is False


@pytest.mark.parametrize("erase, options", zip(ERASES, [None, ["--erase-all"], ["--erase-all"]]),
                         ids=["no erase", "erase_first", "erase option"])
@pytest.mark.parametrize("asked, of_file", [("", "full"), ("full", "app")])
def test_a_file_of_ones_own_is_written_and_erases_when_reviewed_as_full(
        desk, profile, writes, tmp_path, erase, options, asked, of_file):
    image = tmp_path / "mine.bin"
    image.write_bytes(b"\xe9" + bytes(63))
    profile(local_path=str(image), flash_mode=of_file, **erase)
    post = flash(desk, mode=asked)
    review = review_of(post)
    assert "may replace boot files and erase settings and user data" in review["consequences"]

    with completion(desk):
        assert post(review["decision"]).status_code == 200

    assert writes == [options]
    assert ending(desk)["success"] is True


@pytest.fixture
def no_image_model():
    """The app's own profile of a file on this computer, with its kind of image left out."""
    shipped = json.loads((PROFILES_DIR / "custom.json").read_text(encoding="utf-8"))
    del shipped["image_model"]
    with patch.dict(flash_core.PROFILES, custom=flash_core.build_generic_profile(shipped)):
        yield


#: The head of an image made for 16 MB of flash, as a classic ESP32 reads it.
FOR_16_MB = b"\xff" * 0x1000 + b"\xe9\x02\x02\x4f" + bytes(64)


@pytest.mark.parametrize("mode, erase, content, options, said", [
    ("app", {}, b"\xe9" + bytes(63), [], "Flash it in full."),
    ("app", {"erase_first": True}, b"\xe9" + bytes(63), [], "erased first"),
    ("full", {}, b"\xe9" + bytes(63), [None], ""),
    ("full", {"erase_first": True}, b"\xe9" + bytes(63), [["--erase-all"]], ""),
    ("full", {}, FOR_16_MB, [], "needs 16MB of flash"),
], ids=["app", "app and erase", "full", "full and erase", "too large"])
def test_a_file_of_ones_own_is_written_whole_whatever_the_apps_profile_of_it_leaves_out(
        desk, profile, writes, no_image_model, tmp_path, mode, erase, content, options, said):
    image = tmp_path / "mine.bin"
    image.write_bytes(content)
    profile(local_path=str(image), **erase)
    post = flash(desk, mode=mode)
    review = review_of(post)

    with completion(desk):
        assert post(review["decision"]).status_code == 200

    assert writes == options
    last = ending(desk)
    assert last["success"] is bool(options) and said in last["message"]
    if mode == "app":
        assert (last["wrote"], last["mode"], last["try_mode"]) == (False, "", "full")


@pytest.mark.parametrize("asked", ["app", "full"])
@pytest.mark.parametrize("pid, tool", [("flipper_momentum", "qFlipper"),
                                       ("rtl8720", "Realtek ImageTool"),
                                       ("sniffle", "cc2538-bsl"), ("rnode_nrf", "nrfutil")])
def test_a_mode_its_tool_does_not_take_is_not_promised(desk, pid, tool, asked):
    listed = ask(desk, run.LOOK)().json["result"]["firmware"]
    post = flash(desk, next(row["name"] for row in listed if row["id"] == pid), asked)
    review = review_of(post)

    words = review["consequences"]
    assert run.MODES[asked] not in words
    assert (f"{NAMES[asked]} does not apply. {tool} writes this firmware the same way whatever "
            "the mode, and may erase the whole flash. Settings and user data are not guaranteed "
            "to remain.") in words
    with patch.object(run, "_post", return_value={"port": "USB-A", "flash": "ab123456"}) as sent:
        assert post(review["decision"]).status_code == 200
    assert sent.call_args.args[2]["mode"] == asked
    assert finished(desk) == []
