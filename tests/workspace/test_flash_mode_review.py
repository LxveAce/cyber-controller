"""A flash with the mode left to the profile is reviewed and written in one named mode, whatever
happens to the profile's file between the review and the write."""

import json
from unittest.mock import patch

import pytest
from conftest import PROFILES_DIR

from tests.workspace.test_wire_firmware_run import (
    MARAUDER,
    ask,
    changed_at_the_route,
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


def flash(desk, name=MARAUDER, mode=""):
    return ask(desk, run.FLASH, port="USB-A", profile=name, variant="", mode=mode,
               preBackup=False, unproven=False)


def written(mode):
    return [("flash", "USB-A", MARAUDER, "", mode, False)]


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


@pytest.mark.parametrize("reviewed, later", [("app", "full"), ("full", "app")])
def test_a_mode_changed_after_the_last_check_is_written_as_reviewed(desk, profile, reviewed,
                                                                    later):
    profile(flash_mode=reviewed)
    post = flash(desk)
    review = review_of(post)

    changed_at_the_route(desk, "api_flash", lambda: profile(flash_mode=later))
    started = post(review["decision"])

    assert started.status_code == 200, started.json
    assert finished(desk) == written(reviewed)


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
