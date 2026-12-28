"""The flash route and a tool that finds its board itself: no serial port is asked for, one that
is named is left alone, and a tool no board has shown is asked for the request's word.

Runs against the real shipped profiles, with the rig of ``test_web_flash_list_api``: the engine is
stood in for at ``flash_outcome``, the ports at the device manager. No tool, port, drive or
network is reached.
"""
from __future__ import annotations

import dataclasses
import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core import flash_backends, flash_engine
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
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
        self.drives = []
        self.flash_seen = threading.Event()

    def flash_outcome(self, port, profile, progress_callback=None, **_kw):
        self.profiles.append((port, profile.name, profile.chip, profile.variant))
        self.drives.append(profile.raw.get("uf2_selected_drive"))
        self.flash_seen.set()
        return super().flash_outcome(port, profile, progress_callback)

    def is_port_busy(self, port):
        """Notes the port asked about, and answers as the engine does."""
        self.asked.append(port)
        return FlashEngine.is_port_busy(self, port)


def _local_rig(monkeypatch):
    monkeypatch.setattr(list_api, "_Engine", _Seen)
    create = list_api.create_app
    monkeypatch.setattr(list_api, "create_app", lambda *args, **kwargs: create(
        *args, host_shell_loopback=True, **kwargs))
    return _Rig(monkeypatch, _all_tools)


@pytest.fixture
def rig(monkeypatch):
    made = _local_rig(monkeypatch)
    yield made
    made.close()


def _the_chip_of(name: str) -> str:
    from src.core import flash_badges

    return FlashEngine().load_profile(flash_badges.profiles()[name]).chip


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
    answer = _post(rig, profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert rig.engine.profiles == [("", MESHTASTIC, "nrf52840", "rak4631")]
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": MESHTASTIC,
                                           "unproven": True})]
    assert rig.devices.closed == [] and rig.devices.scans == 0


def test_a_close_shows_a_flash_with_no_port_as_the_one_job_that_writes(rig, monkeypatch):
    writing, go = threading.Event(), threading.Event()
    held = flash_backends.held_as("uf2")

    def flash_outcome(port, profile, progress_callback=None, *, work_id, **_kw):
        with rig.engine._port_guard(held, "flash", work_id):
            assert rig.engine._writing()
            writing.set()
            go.wait(10)
        return FlashOutcome(True)

    monkeypatch.setattr(rig.engine, "flash_outcome", flash_outcome)
    try:
        assert _post(rig, profile_id=MESHTASTIC, variant="rak4631", unproven=True).status_code == 200
        assert writing.wait(5)
        job, = rig.engine.close_work()
        row, = rig.app.extensions["cc_close_hold"].status().work
        assert (row.kind, row.relation, row.target, row.phase, row.job) == (
            "flash", "with", "A UF2 bootloader", "writing", job["key"])
    finally:
        go.set()
        rig.close()


def test_a_uf2_drive_choice_is_private_to_one_flash(rig, monkeypatch):
    from src.core import flash_badges

    profile = rig.engine.load_profile(flash_badges.profiles()[MESHTASTIC])
    monkeypatch.setattr(rig.engine, "load_profile", lambda path: profile)
    chosen = _post(rig, profile_id=MESHTASTIC, variant="rak4631", unproven=True,
                   uf2_drive="an-identified-drive")
    assert chosen.status_code == 200
    assert rig.engine.flash_seen.wait(5)
    rig.engine.flash_seen.clear()

    unchosen = _post(rig, profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    assert unchosen.status_code == 200
    assert rig.engine.drives == ["an-identified-drive", None]
    assert "uf2_selected_drive" not in profile.raw


def test_a_named_uf2_drive_requires_a_request_made_here(rig):
    answer = rig.client.post("/api/flash", json={
        "profile_id": MESHTASTIC, "variant": "rak4631", "unproven": True,
        "uf2_drive": "an-identified-drive"}, headers={
            "X-CSRF-Token": "tok", "X-Forwarded-For": "198.51.100.9"})

    assert answer.status_code == 403
    assert rig.nothing_left()


def test_an_implicit_uf2_drive_also_requires_a_request_made_here(rig):
    answer = rig.client.post("/api/flash", json={
        "profile_id": MESHTASTIC, "variant": "rak4631", "unproven": True}, headers={
            "X-CSRF-Token": "tok", "X-Forwarded-For": "198.51.100.9"})

    assert answer.status_code == 403
    assert answer.get_json()["error"] == "not_here"
    assert rig.engine.drives == []
    assert rig.nothing_left()


@pytest.mark.parametrize("build, chip", [("meshtastic-pico-2.5.0", "rp2040"),
                                         ("PICO2W", "rp2350"), ("rp2350", "rp2350"),
                                         (" meshtastic-rak4631-2.5.0 ", "nrf52840")])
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
    assert rig.engine.profiles == [("", MESHTASTIC, "nrf52840", "rak4631")]
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": MESHTASTIC})]
    assert rig.devices.closed == []


#: The events of a Meshtastic UF2 copy that was named COM9. The workspace card's test feeds the
#: same file to a card that follows COM9 (tests/firmware_card.test.cjs).
WITH_NO_PORT = Path(__file__).parent / "fixtures" / "flash_with_no_port.json"


def test_the_events_of_a_flash_with_no_port_name_what_it_is_held_under(rig, monkeypatch):
    copied = flash_engine._copied_to_the_drive("E:\\")

    def copy(port, profile, progress_callback=None, **_kw):
        progress_callback(100, copied)
        return FlashOutcome(True, message=copied, wrote=True)

    monkeypatch.setattr(rig.engine, "flash_outcome", copy)
    answer = _post(rig, port="COM9", profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    flash = answer.get_json()["flash"]
    sent = json.loads(WITH_NO_PORT.read_text(encoding="utf-8"))
    assert _progress(rig) == [{**event, "flash": flash} for event in sent]
    assert answer.get_json() == {"status": "flashing", "port": "", "profile": MESHTASTIC,
                                 "flash": flash}
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": MESHTASTIC,
                                           "unproven": True})]


PORTAPACK = "PortaPack Mayhem (HackRF One / Pro / PortaRF)"
LEFT_ALONE = "hackrf_spiflash finds the board itself, so {} is left alone."


@pytest.fixture
def offered(monkeypatch):
    """Simulate availability of a tool that needs no serial port."""
    monkeypatch.setitem(flash_backends.BACKENDS, "hackrf_spiflash", dataclasses.replace(
        flash_backends.BACKENDS["hackrf_spiflash"], offered=True))


def _progress(rig):
    return [payload for name, payload in rig.events if name == "flash_progress"]


def test_a_tool_that_takes_no_port_flashes_with_none_named(rig, offered):
    answer = _post(rig, profile_id=PORTAPACK)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert answer.get_json() == {"status": "flashing", "port": "", "profile": PORTAPACK,
                                 "flash": answer.get_json()["flash"]}
    assert [seen[0] for seen in rig.engine.profiles] == [""]
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": PORTAPACK})]
    events = _progress(rig)
    assert events and all(event["port"] == HACKRF_HELD for event in events)
    assert [event["message"] for event in events] == ["Flash complete"]
    assert (rig.devices.closed, rig.devices.scans) == ([], 0)
    assert "" not in rig.engine.asked


@pytest.mark.parametrize("named", [PORT, "COM-NOWHERE"], ids=["a port of a board", "no such port"])
def test_a_port_named_for_a_tool_that_takes_none_is_left_alone_and_said_so(rig, offered, named):
    answer = _post(rig, port=named, profile_id=PORTAPACK)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert answer.get_json()["port"] == ""
    assert [seen[0] for seen in rig.engine.profiles] == [""]
    events = _progress(rig)
    assert events[0] == {"port": HACKRF_HELD, "profile": PORTAPACK,
                         "flash": answer.get_json()["flash"], "percent": 0,
                         "message": LEFT_ALONE.format(named), "masked": LEFT_ALONE.format(named)}
    assert all(event["port"] == HACKRF_HELD for event in events) and events[-1]["done"] is True
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": PORTAPACK})]
    assert named not in rig.engine.asked and named not in rig.devices.closed
    assert rig.devices.scans == 0


@pytest.mark.parametrize("named", [None, "", "   ", 5, [PORT]], ids=repr)
def test_no_port_is_said_to_be_left_alone_where_none_was_named(rig, offered, named):
    answer = _post(rig, port=named, profile_id=PORTAPACK)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert [event["message"] for event in _progress(rig)] == ["Flash complete"]
    assert [seen[0] for seen in rig.engine.profiles] == [""]


#: What a request can send as a port that is no name: a line end inside (a second line of a
#: person's flash log, one of them a made-up result), a tab or another control character, a text
#: past the length of a label. Each starts with the marker the test looks for.
NO_NAME = {
    "a line end": "MARKED\nFlash complete",
    "a carriage return": "MARKED\r\n✔ Flashed and verified",
    "a line separator": "MARKED Flash complete",
    "a tab": "MARKED\tFlash complete",
    "a control character": "MARKED\x1b[31m",
    "a null": "MARKED\x00",
    "65 characters": "MARKED" + "P" * 59,
    "100000 characters": "MARKED" + "P" * 99_994,
}


@pytest.mark.parametrize("named", NO_NAME.values(), ids=NO_NAME)
def test_a_port_that_is_no_name_starts_the_flash_and_is_written_nowhere(
        rig, offered, caplog, named):
    caplog.set_level(0)
    answer = _post(rig, port=named, profile_id=PORTAPACK)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert [seen[0] for seen in rig.engine.profiles] == [""]
    assert [event["message"] for event in _progress(rig)] == ["Flash complete"]
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": PORTAPACK})]
    assert (rig.devices.closed, rig.devices.scans) == ([], 0)
    everything = repr((answer.get_json(), rig.events, rig.records.made, rig.engine.asked,
                       rig.devices.closed)) + caplog.text
    assert "MARKED" not in everything


@pytest.mark.parametrize("named", ["P" * 64, f"  {'P' * 64}  ", "COM5\n", "/dev/ttyUSB0"],
                         ids=["64 characters", "64 with blanks round it", "a line end at its end",
                              "a path"])
def test_a_plain_name_of_up_to_64_characters_is_left_alone_and_said_so_as_before(
        rig, offered, named):
    answer = _post(rig, port=named, profile_id=PORTAPACK)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert _progress(rig)[0]["message"] == LEFT_ALONE.format(named.strip())


def test_a_port_named_for_a_uf2_copy_is_left_alone_in_the_words_of_the_copy(rig):
    answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert _progress(rig)[0]["message"] == (
        f"The app looks for the board's UF2 drive itself, so {PORT} is left alone.")


def test_a_firmware_no_board_has_shown_with_a_tool_that_takes_no_port_needs_none(rig):
    answer = _post(rig, profile_id=PORTAPACK, unproven=True)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert [seen[:2] for seen in rig.engine.profiles] == [("", PORTAPACK)]
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "profile": PORTAPACK,
                                           "unproven": True})]


#: A firmware of each tool that is handed the port or has it freed, and is offered.
WITH_A_PORT = pytest.mark.parametrize(
    "name", ["Bruce", "Flipper Zero \u2014 Momentum", "BW16 Deauther (RTL8720DN)"],
    ids=["esptool", "qflipper", "rtl8720"])


@WITH_A_PORT
def test_a_tool_that_is_handed_the_port_or_has_it_freed_is_asked_for_one_as_before(rig, name):
    answer = _post(rig, profile_id=name)

    assert (answer.status_code, answer.get_json()) == (400, {"error": "port is required"})
    assert rig.nothing_left()


@WITH_A_PORT
def test_a_tool_that_is_handed_the_port_or_has_it_freed_flashes_on_it_as_before(rig, name):
    answer = _post(rig, port=PORT, profile_id=name)
    rig.close()

    assert answer.status_code == 200, answer.get_json()
    assert answer.get_json()["port"] == PORT
    assert [seen[0] for seen in rig.engine.profiles] == [PORT]
    assert rig.devices.closed == rig.engine.asked == [PORT]
    assert all(event["port"] == PORT for event in _progress(rig))
    assert "is left alone" not in str(rig.events)


HACKRF_HELD = "hackrf_spiflash (no port)"
ANOTHER_HACKRF = ("Another flash with hackrf_spiflash is running. Wait for it to end and flash "
                  "again.")


def test_the_route_asks_the_engine_about_the_tool_before_a_flash_with_no_port(rig, offered):
    assert _post(rig, port=PORT, profile_id=PORTAPACK).status_code == 200
    rig.close()

    assert rig.engine.asked == [HACKRF_HELD]


@pytest.mark.parametrize("named", [None, PORT], ids=["no port", "a port"])
def test_a_flash_through_a_tool_with_no_port_while_another_runs_is_refused(rig, offered, named):
    asked = {"profile_id": PORTAPACK} if named is None else {"profile_id": PORTAPACK,
                                                              "port": named}
    with rig.engine._port_guard(HACKRF_HELD):
        answer = _post(rig, **asked)

    assert (answer.status_code, answer.get_json()) == (409, {"error": ANOTHER_HACKRF})
    assert rig.engine.asked == [HACKRF_HELD]
    assert (rig.devices.closed, rig.records.made, rig.dispatched, rig.engine.profiles,
            rig.devices.scans, rig.events) == ([], [], [], [], 0, [])


def test_a_uf2_copy_while_another_runs_is_refused_in_the_words_of_the_copy(rig):
    with rig.engine._port_guard("uf2 (no port)"):
        answer = _post(rig, port=PORT, profile_id=MESHTASTIC, variant="rak4631", unproven=True)

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "Another copy to a UF2 drive is running. Wait for it to end and flash again."})
    assert (rig.records.made, rig.dispatched, rig.events) == ([], [], [])


def test_health_lists_a_flash_with_no_port_among_the_busy_ports_while_it_runs(rig):
    health = []
    rig.engine._backends["dfu"] = lambda port, profile, progress: health.append(
        rig.client.get("/api/health").get_json()) or FlashOutcome(True)

    FlashEngine.flash_outcome(rig.engine, "", FirmwareProfile(backend="dfu", core_id="fw"))

    assert [(seen["busy_ports"], seen["flash_status"]) for seen in health] == [
        (["dfu (no port)"], "flashing")]
    assert rig.client.get("/api/health").get_json()["busy_ports"] == []


def test_a_flash_through_another_tool_runs_while_one_with_no_port_runs(rig, offered):
    with rig.engine._port_guard(HACKRF_HELD):
        on_the_port = _post(rig, port=PORT, profile_id="Bruce")
        uf2 = _post(rig, profile_id=MESHTASTIC, variant="rak4631", unproven=True)
    rig.close()

    assert (on_the_port.status_code, uf2.status_code) == (200, 200)
    assert rig.engine.asked == [PORT, "uf2 (no port)"]
    assert [seen[:2] for seen in rig.engine.profiles] == [(PORT, "Bruce"), ("", MESHTASTIC)]


@pytest.mark.parametrize("backend", sorted(flash_backends.BACKENDS))
def test_every_tool_offered_one_day_is_handed_the_port_or_leaves_it_alone_by_its_record(
        monkeypatch, tmp_path, backend):
    from src.core import flash_badges

    monkeypatch.setitem(flash_backends.BACKENDS, backend, dataclasses.replace(
        flash_backends.BACKENDS[backend], offered=True))
    monkeypatch.delitem(flash_badges._NOT_IN_WORKSPACE, backend, raising=False)
    (tmp_path / "fw.json").write_text(
        f'{{"id": "fw", "name": "A Firmware", "backend": "{backend}"}}', encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    made = _local_rig(monkeypatch)
    try:
        answer = _post(made, port=PORT, profile_id="A Firmware")
    finally:
        made.close()

    assert answer.status_code == 200, answer.get_json()
    takes_none = flash_backends.BACKENDS[backend].port == "none"
    on = "" if takes_none else PORT
    assert answer.get_json()["port"] == on
    assert [seen[0] for seen in made.engine.profiles] == [on]
    assert made.records.made == [("flash", {"user": "admin", "port": on,
                                            "profile": "A Firmware"})]
    assert made.devices.closed == ([] if takes_none else [PORT])
    assert made.engine.asked == [flash_backends.held_as(backend) if takes_none else PORT]
    assert made.devices.scans == 0
    assert {event["port"] for event in _progress(made)} == {
        flash_backends.held_as(backend) if takes_none else PORT}
    said = [event["message"] for event in _progress(made)]
    assert (said[0] == flash_backends.left_alone(backend, PORT)) is takes_none
    assert ("is left alone" in str(said)) is takes_none


def test_a_port_that_is_busy_is_refused_in_its_own_words_as_before(rig):
    with rig.engine._port_guard(PORT):
        answer = _post(rig, port=PORT, profile_id="Bruce")

    assert (answer.status_code, answer.get_json()) == (
        409, {"error": f"Port {PORT} is busy with another operation"})
    assert rig.records.made == rig.devices.closed == rig.dispatched == []
