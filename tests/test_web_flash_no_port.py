"""The flash route and a tool that finds its board itself: no serial port is asked for, one that
is named is left alone, and a tool no board has shown is asked for the request's word.

Runs against the real shipped profiles, with the rig of ``test_web_flash_list_api``: the engine is
stood in for at ``flash_outcome``, the ports at the device manager. No tool, port, drive or
network is reached.
"""
from __future__ import annotations

import dataclasses

import pytest

pytest.importorskip("flask")

from src.core import flash_backends
from src.core.flash_engine import FlashEngine
from tests import test_web_flash_list_api as list_api
from tests.test_web_flash_list_api import (  # noqa: F401 - the module's own fixtures
    PORT,
    _all_tools,
    _creds,
    _no_qflipper,
    _post,
    _Rig,
    unlimited,
)

MESHTASTIC = "Meshtastic"
NOT_SHOWN_UF2 = ("No board has shown this firmware flashed with a copy to a UF2 drive yet, so the "
                 "workspace does not offer it. The app can get its file and the command ready.")
ASKED = {"error": NOT_SHOWN_UF2, "why": "not shown", "key": "", "confirm_required": True}


class _Seen(list_api._Engine):
    """Notes the port, the firmware, its chip and its build of every flash."""

    def __init__(self):
        super().__init__()
        self.profiles = []

    def flash_outcome(self, port, profile, progress_callback=None, **_kw):
        self.profiles.append((port, profile.name, profile.chip, profile.variant))
        return super().flash_outcome(port, profile, progress_callback)


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(list_api, "_Engine", _Seen)
    made = _Rig(monkeypatch, _all_tools)
    yield made
    made.close()


def _the_chip_of(name: str) -> str:
    from src.core import flash_badges

    return FlashEngine().load_profile(flash_badges.profiles()[name]).chip


def _without_port(record):
    action, details = record
    return action, {key: value for key, value in details.items() if key != "port"}


# -- a Meshtastic build for a UF2 board --------------------------------------------------------

@pytest.mark.parametrize("port", [None, PORT], ids=["no port", "a port"])
@pytest.mark.parametrize("build", ["rak4631", "meshtastic-pico2w-2.5.0", "nrf52840"])
def test_a_meshtastic_uf2_build_is_asked_for_the_word_with_a_port_and_without(rig, port, build):
    asked = {"profile_id": MESHTASTIC, "variant": build}
    if port is not None:
        asked["port"] = port

    answer = _post(rig, **asked)

    assert (answer.status_code, answer.get_json()) == (409, ASKED)
    assert rig.nothing_left()
    assert rig.events == []


def test_a_meshtastic_uf2_build_with_the_word_is_flashed_with_the_chip_of_its_board(rig):
    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert [seen[1:] for seen in rig.engine.profiles] == [(MESHTASTIC, "nrf52840", "rak4631")]
    assert [_without_port(record) for record in rig.records.made] == [
        ("flash", {"user": "admin", "profile": MESHTASTIC, "unproven": True})]


@pytest.mark.parametrize("build, chip", [("meshtastic-pico-2.5.0", "rp2040"),
                                         ("PICO2W", "rp2350"), ("rp2350", "rp2350")])
def test_each_family_of_uf2_boards_is_flashed_with_its_own_chip(rig, build, chip):
    assert _post(rig, port=PORT, profile_id=MESHTASTIC, variant=build,
                 unproven=True).status_code == 200
    rig.close()

    assert [seen[2:] for seen in rig.engine.profiles] == [(chip, build.strip())]


@pytest.mark.parametrize("build", ["", "tbeam", "meshtastic-heltec-v3-2.5.0", "rak"])
def test_a_meshtastic_build_for_esptool_is_flashed_as_before_with_the_chip_of_its_profile(
        rig, build):
    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant=build)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert rig.engine.profiles == [(PORT, MESHTASTIC, _the_chip_of(MESHTASTIC), build)]
    assert rig.records.made == [("flash", {"user": "admin", "port": PORT,
                                           "profile": MESHTASTIC})]
    assert rig.devices.closed == rig.engine.asked == [PORT]


@pytest.mark.parametrize("word", ["true", "True", 1, "yes", [True], {"unproven": True}, None,
                                  False], ids=repr)
def test_only_a_literal_true_is_the_word_for_a_uf2_build(rig, word):
    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631", unproven=word)

    assert (answer.status_code, answer.get_json()) == (409, ASKED)
    assert rig.nothing_left()


def test_the_word_for_a_uf2_build_is_asked_whatever_the_warnings_setting(rig, monkeypatch):
    from src.config import settings as app_settings
    from src.core import safety

    quiet = {**app_settings.load_settings(), safety.KEY_DISCLAIMER_ACK: True,
             safety.SAFETY_SECTION: {safety.KEY_CONFIRM_DANGEROUS: False,
                                     safety.KEY_SUPPRESS_ALL: True}}
    monkeypatch.setattr(app_settings, "load_settings", lambda *a, **k: quiet)

    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631", confirm=True)

    assert (answer.status_code, answer.get_json()) == (409, ASKED)
    assert rig.nothing_left()


def test_a_uf2_copy_that_is_offered_one_day_asks_no_word(rig, monkeypatch):
    monkeypatch.setitem(flash_backends.BACKENDS, "uf2", dataclasses.replace(
        flash_backends.BACKENDS["uf2"], offered=True))

    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631")
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert [seen[2] for seen in rig.engine.profiles] == ["nrf52840"]
    assert [_without_port(record) for record in rig.records.made] == [
        ("flash", {"user": "admin", "profile": MESHTASTIC})]
