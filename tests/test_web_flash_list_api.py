"""The firmware list as a route, and the flash route that asks it before anything starts.

Runs against the real shipped profiles. The tool check is stood in for at
``flash_badges.tool_installed``, the engine at ``flash_outcome``, and the ports at the device
manager, so no tool, port, drive or network is reached.
"""
from __future__ import annotations

import html
import json
import re
import socket
import subprocess
from dataclasses import fields
from pathlib import Path

import pytest

pytest.importorskip("flask")

from conftest import PROFILES_DIR

from src.core import flash_badges, flash_inventory, qflipper_tool
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.models.device import Device
from src.ui.web import server_lifecycle
from src.ui.web.app import create_app
from tests.job_events import local_events

PORT = "COM-FAKE-LIST"


def _no_tools(_backend):
    return False


def _all_tools(_backend):
    return True


MACHINES = pytest.mark.parametrize("tools", [_no_tools, _all_tools], ids=["no tools", "every tool"])


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def _no_qflipper(monkeypatch):
    """No qFlipper of any kind, whatever the machine has."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda directory=None: qflipper_tool.QFlipperTools(None, None, ""))


class _Records:
    """Stands in for the activity log, and keeps what was recorded."""

    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class _Devices(DeviceManager):
    """One board registered on PORT. Notes every connection closed and every scan for ports."""

    def __init__(self):
        super().__init__()
        self.add_device(Device(port=PORT, name="fake board"))
        self.closed = []
        self.scans = 0

    def close_connection(self, port, owner=None, **options):
        self.closed.append(port)
        return super().close_connection(port, owner, **options)

    def scan_ports(self):
        self.scans += 1
        return []


class _Engine(FlashEngine):
    """Notes every port asked about and every flash, and ends each flash at once."""

    def __init__(self):
        super().__init__()
        self.asked = []
        self.flashed = []

    def is_port_busy(self, port):
        self.asked.append(port)
        return False

    def flash_outcome(self, port, profile, progress_callback=None, **_kw):
        self.flashed.append((port, profile.name))
        return FlashOutcome(True, wrote=True, verified=True)


class _Rig:
    """The real app with every stand-in, signed in."""

    def __init__(self, monkeypatch, tools):
        monkeypatch.setattr(flash_badges, "tool_installed", tools)
        self.dispatched = []
        real_dispatch = server_lifecycle.WorkTracker.dispatch

        def dispatch(tracker, start, work, label="", **kw):
            self.dispatched.append(label)
            return real_dispatch(tracker, start, work, label, **kw)

        monkeypatch.setattr(server_lifecycle.WorkTracker, "dispatch", dispatch)
        self.devices, self.engine, self.records = _Devices(), _Engine(), _Records()
        self.app, sio = create_app(self.devices, self.engine, EventBus(), TargetPool(),
                                   audit=self.records)
        self.events = []
        sio.emit = local_events(self.events)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()

    def nothing_left(self):
        """Nothing closed, held, recorded, dispatched or scanned for."""
        return (self.devices.closed, self.engine.asked, self.records.made, self.dispatched,
                self.engine.flashed, self.devices.scans) == ([], [], [], [], [], 0)


@pytest.fixture
def rig(monkeypatch):
    """A rig on a machine with every tool."""
    made = _Rig(monkeypatch, _all_tools)
    yield made
    made.close()


def _shipped_names():
    return sorted(flash_badges.profiles())


def test_requirement_check_is_a_separate_authenticated_request(rig, monkeypatch):
    checked = []
    original = flash_inventory.for_profile

    def inspect(raw, build="", *, check_versions=False):
        checked.append(check_versions)
        return original(raw, build, check_versions=check_versions)

    monkeypatch.setattr(flash_inventory, "for_profile", inspect)
    signed_out = rig.app.test_client()
    assert signed_out.get("/api/firmware-requirements?profile_id=catsniffer").status_code == 401
    answer = rig.client.get("/api/firmware-requirements?profile_id=catsniffer")
    assert answer.status_code == 200
    assert answer.get_json()["backend"] == "cc2538_bsl"
    assert checked == [False]
    answer = rig.client.get("/api/firmware-requirements?profile_id=catsniffer&check_versions=1")
    assert answer.status_code == 200
    assert checked[-1] is True
    assert rig.client.get("/api/firmware-requirements?profile_id=absent").status_code == 404

def test_signed_out_the_list_is_answered_as_every_route_is(rig):
    signed_out = rig.app.test_client()

    listed = signed_out.get("/api/firmware-list")
    other = signed_out.get("/api/variants?profile=Bruce")

    assert listed.status_code == other.status_code == 401
    assert listed.get_data() == other.get_data()
    assert listed.headers["WWW-Authenticate"] == other.headers["WWW-Authenticate"]


def test_the_list_gives_every_shipped_profile_once_with_the_fields_of_a_row(rig):
    answer = rig.client.get("/api/firmware-list")

    assert answer.status_code == 200
    listed = answer.get_json()
    assert set(listed) == {"rows", "cats"}
    names = [row["name"] for row in listed["rows"]]
    assert sorted(names) == _shipped_names()
    assert len(names) == len(list(PROFILES_DIR.glob("*.json")))
    assert all(set(row) == {field.name for field in fields(flash_badges.Row)}
               for row in listed["rows"])


def test_the_firmware_list_answer_keeps_its_current_key_order(rig):
    answer = rig.client.get("/api/firmware-list")

    assert answer.status_code == 200
    listed = json.loads(answer.get_data(as_text=True))
    assert list(listed) == ["cats", "rows"]
    assert list(listed["rows"][0]) == sorted(listed["rows"][0])


@MACHINES
def test_the_list_is_the_rows_of_the_core_in_their_order_with_the_groups_in_order(monkeypatch,
                                                                                 tools):
    made = _Rig(monkeypatch, tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()
    finally:
        made.close()
    listing = flash_badges.rows(tools)

    assert listed["rows"] == json.loads(json.dumps([row.as_dict() for row in listing]))
    assert listed["cats"] == flash_badges.categories(listing)
    assert listed["cats"] == [cat for cat in flash_badges.CATEGORIES if cat in listed["cats"]]


def test_the_list_gives_only_the_groups_its_rows_are_in(monkeypatch, tmp_path):
    (tmp_path / "a.json").write_text('{"id": "a", "name": "Meshtastic"}', encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    made = _Rig(monkeypatch, _all_tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()
    finally:
        made.close()

    assert [row["name"] for row in listed["rows"]] == ["Meshtastic"]
    assert listed["cats"] == ["Mesh / LoRa"]


@pytest.mark.parametrize("tools, flashable, unavailable", [(_no_tools, 27, 26),
                                                           (_all_tools, 32, 21)],
                         ids=["no tools", "every tool"])
def test_the_list_counts_what_this_machine_can_flash(monkeypatch, tools, flashable, unavailable):
    made = _Rig(monkeypatch, tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
    finally:
        made.close()

    can = [row for row in listed if not row["reason"]]
    cannot = [row for row in listed if row["reason"]]
    assert (len(can), len(cannot)) == (flashable, unavailable)
    assert all(row["why"] == "" for row in can) and all(row["why"] for row in cannot)


def test_the_list_asks_the_tools_of_this_machine(monkeypatch):
    made = _Rig(monkeypatch, lambda backend: backend == "rtl8720")
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
    finally:
        made.close()

    found = {row["backend"]: row["tool_found"] for row in listed if row["tool"]}
    assert found["rtl8720"] is True and found["qflipper"] is False


@pytest.mark.parametrize("allowed", ["1", ""], ids=["set to fetch qFlipper", "not set to"])
def test_a_flipper_firmware_flashes_where_the_app_is_set_to_fetch_qflipper(monkeypatch, allowed):
    from src.ui.web import app as webapp

    monkeypatch.setattr(webapp.RateLimiter, "allow", lambda self, key: True)
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", allowed)
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: True)
    made = _Rig(monkeypatch, _no_tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
        flippers = [row for row in listed if row["backend"] == "qflipper"]
        answers = [_post(made, port=PORT, profile_id=row["name"]) for row in flippers]
    finally:
        made.close()

    assert len(flippers) == 3
    if allowed:
        assert all((row["reason"], row["why"], row["tool_found"]) == ("", "", "fetch")
                   for row in flippers)
        assert [answer.status_code for answer in answers] == [200] * 3
        assert sorted(made.engine.flashed) == sorted((PORT, row["name"]) for row in flippers)
        # The setting fetches qFlipper and nothing else: every other row is as it is without it.
        monkeypatch.delenv("CC_QFLIPPER_AUTOFETCH")
        assert [row for row in listed if row["backend"] != "qflipper"] == json.loads(json.dumps(
            [row.as_dict() for row in flash_badges.rows(_no_tools) if row.backend != "qflipper"]))
    else:
        assert all((row["why"], row["tool_found"]) == ("no tool", False) for row in flippers)
        assert [answer.get_json()["why"] for answer in answers] == ["no tool"] * 3
        assert made.nothing_left()


@pytest.mark.parametrize("word", [{}, {"unproven": True}], ids=["without the word", "with it"])
def test_a_flipper_firmware_is_refused_where_qflipper_cannot_be_fetched(monkeypatch, unlimited,
                                                                       word):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    # A computer that is not Windows, where the app cannot fetch qFlipper.
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: False)
    made = _Rig(monkeypatch, _no_tools)
    try:
        flippers = [row for row in made.client.get("/api/firmware-list").get_json()["rows"]
                    if row["backend"] == "qflipper"]
        answers = [_post(made, port=PORT, profile_id=row["name"], **word) for row in flippers]
        can_fetch = made.client.get("/api/qflipper").get_json()["can_provision"]
    finally:
        made.close()

    assert len(flippers) == 3
    guidance = ("Needs qFlipper-cli, which was not found on this computer. Install qFlipper "
                "for this system and put qFlipper-cli on PATH, then try again.")
    assert can_fetch is False
    assert all((row["reason"], row["why"], row["tool_found"]) == (
        guidance, "no tool", False) for row in flippers)
    assert [(answer.status_code, answer.get_json()) for answer in answers] == [
        (409, {"error": guidance, "why": "no tool", "key": ""})] * 3
    assert made.nothing_left()


def test_reading_the_list_starts_nothing_and_records_nothing(rig, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("reading the list must not start a process or open a socket")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    assert rig.client.get("/api/firmware-list").status_code == 200
    assert rig.nothing_left()
    assert rig.events == []


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_the_list_takes_only_a_read(rig, method):
    answer = getattr(rig.client, method)("/api/firmware-list", headers={"X-CSRF-Token": "tok"})

    assert answer.status_code == 405
    assert rig.nothing_left()


def test_the_list_takes_no_request_token(rig):
    with rig.client.session_transaction() as sess:
        del sess["csrf"]

    assert rig.client.get("/api/firmware-list").status_code == 200


def test_the_list_gives_no_path_of_the_computer(rig):
    text = rig.client.get("/api/firmware-list").get_data(as_text=True)

    for place in (PROFILES_DIR, Path.home(), Path(flash_badges.__file__).parent):
        for spelled in (str(place), place.as_posix(), json.dumps(str(place))[1:-1]):
            assert spelled not in text
    assert ".json" not in text


def _post(rig, **asked):
    return rig.client.post("/api/flash", json=asked, headers={"X-CSRF-Token": "tok"})


def _refused(row):
    """The answer to a request without the word, for a row with a reason."""
    answer = {"error": row.reason, "why": row.why, "key": row.key}
    return {**answer, "confirm_required": True} if row.why == "not shown" else answer


def _one_of_each_why(tools):
    chosen = {}
    for row in flash_badges.rows(tools):
        if row.reason:
            chosen.setdefault(row.why, row)
    return chosen


def _only_tools_no_board_has_shown(backend):
    return backend in ("cc2538_bsl", "hackrf_spiflash", "nrf_dfu")


def test_a_row_of_each_kind_of_reason_is_refused_with_the_words_of_the_list(monkeypatch):
    made = _Rig(monkeypatch, _only_tools_no_board_has_shown)
    try:
        chosen = _one_of_each_why(_only_tools_no_board_has_shown)
        assert set(chosen) == {"not published", "source only", "no image", "sd card", "own flow",
                               "not shown", "your file", "no tool"}
        for row in chosen.values():
            answer = _post(made, port=PORT, profile_id=row.name)

            assert answer.status_code == 409, row.name
            assert answer.get_json() == _refused(row)
        assert made.nothing_left()
        assert made.events == []
    finally:
        made.close()


def test_a_refusal_carries_the_key_of_the_profile_where_it_finds_no_file(rig):
    row = next(row for row in flash_badges.rows(_all_tools) if row.why == "not published")

    answer = _post(rig, port=PORT, profile_id=row.name)

    assert answer.get_json()["key"] == row.key == "resolver_params.url_sources.raw"
    assert answer.get_json()["error"] == (
        "The firmware is not published as a fixed version yet, so there is nothing to download.")


def test_a_refused_flash_is_refused_with_its_mode_and_build_named_too(rig):
    answer = _post(rig, port=PORT, profile_id="RayHunter", mode="full", variant="orbic")

    assert answer.status_code == 409 and answer.get_json()["why"] == "own flow"
    assert rig.nothing_left()


def test_a_flashable_row_goes_through_as_before(rig):
    answer = _post(rig, port=PORT, profile_id="Bruce")
    rig.close()

    assert answer.status_code == 200
    assert answer.get_json() == {"status": "flashing", "port": PORT, "profile": "Bruce",
                                 "flash": answer.get_json()["flash"]}
    assert rig.engine.flashed == [(PORT, "Bruce")]
    assert rig.devices.closed == [PORT] and rig.engine.asked == [PORT]
    assert rig.records.made == [("flash", {"user": "admin", "port": PORT, "profile": "Bruce"})]
    assert rig.dispatched == [f"flash on {PORT}"]
    done = [payload for name, payload in rig.events if payload.get("done")]
    assert len(done) == 1 and done[0]["success"] is True and done[0]["message"] == "Flash complete"


def test_the_limit_on_requests_is_still_asked_first(rig, monkeypatch):
    from src.ui.web import app as webapp

    monkeypatch.setattr(webapp.RateLimiter, "allow", lambda self, key: False)

    answer = _post(rig, port=PORT, profile_id="RayHunter")

    assert answer.status_code == 429 and answer.get_json() == {"error": "rate limited"}
    assert rig.nothing_left()


def test_a_profile_whose_file_went_after_the_start_cannot_be_read(monkeypatch, tmp_path):
    (tmp_path / "bruce.json").write_bytes((PROFILES_DIR / "bruce.json").read_bytes())
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    made = _Rig(monkeypatch, _all_tools)
    try:
        (tmp_path / "bruce.json").unlink()

        answer = _post(made, port=PORT, profile_id="Bruce", unproven=True)
    finally:
        made.close()

    assert answer.status_code == 409
    assert answer.get_json() == {"error": flash_badges.UNREADABLE, "why": "unreadable", "key": ""}
    assert made.nothing_left()


def test_a_name_that_is_no_profile_is_still_unknown(rig):
    answer = _post(rig, port=PORT, profile_id="No Such Firmware")

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "Unknown profile: No Such Firmware"}
    assert rig.nothing_left()


def _other_spellings(row):
    return {"lower case": row.name.lower(), "upper case": row.name.upper(),
            "spaces around": f" {row.name} ", "the id": row.id}


@MACHINES
def test_another_spelling_of_a_refused_firmware_is_no_profile(monkeypatch, unlimited, tools):
    made = _Rig(monkeypatch, tools)
    try:
        chosen = _one_of_each_why(tools)
        assert len(chosen) == 7
        for row in chosen.values():
            for how, spelled in _other_spellings(row).items():
                assert spelled not in flash_badges.profiles(), (row.name, how)
                answer = _post(made, port=PORT, profile_id=spelled, unproven=True)

                assert answer.status_code == 404, (row.name, how)
                assert answer.get_json() == {"error": f"Unknown profile: {spelled}"}
        assert made.nothing_left()
    finally:
        made.close()


def test_a_refused_firmware_without_a_port_keeps_the_lists_reason(rig):
    row = next(row for row in flash_badges.rows(_all_tools) if row.name == "HaleHound")

    answer = _post(rig, profile_id=row.name)

    assert answer.status_code == 409
    assert answer.get_json() == _refused(row)
    assert rig.nothing_left()


@pytest.mark.parametrize("port", [None, "", "COM-NOWHERE"], ids=["no port", "empty", "unknown"])
def test_a_row_that_cannot_be_flashed_never_answers_about_a_port(rig, port):
    row = next(row for row in flash_badges.rows(_all_tools) if row.name == "RayHunter")
    asked = {"profile_id": row.name} if port is None else {"profile_id": row.name, "port": port}

    answer = _post(rig, **asked)

    assert answer.status_code == 409 and answer.get_json() == _refused(row)
    assert rig.nothing_left()


def test_a_flashable_row_with_no_port_is_asked_for_one(rig):
    answer = _post(rig, profile_id="Bruce")

    assert answer.status_code == 400 and answer.get_json() == {"error": "port is required"}
    assert rig.nothing_left()


def test_a_flashable_row_on_an_unknown_port_is_answered_as_before(rig):
    answer = _post(rig, port="COM-NOWHERE", profile_id="Bruce")

    assert answer.status_code == 400
    assert answer.get_json() == {"error": "Unknown/unregistered port: COM-NOWHERE"}
    assert rig.devices.scans == 1
    assert (rig.devices.closed, rig.engine.asked, rig.records.made, rig.dispatched) == (
        [], [], [], [])


def test_a_request_that_names_no_firmware_is_asked_for_one_before_a_port(rig):
    answer = _post(rig)

    assert answer.status_code == 400 and answer.get_json() == {"error": "profile_id is required"}
    assert rig.nothing_left()


def test_a_mode_that_is_neither_is_refused_before_the_row(rig):
    answer = _post(rig, profile_id="RayHunter", mode="both")

    assert answer.status_code == 400
    assert answer.get_json() == {"error": "mode must be 'app' or 'full'"}
    assert rig.nothing_left()


def test_a_name_that_is_no_profile_is_unknown_before_a_port(rig):
    answer = _post(rig, profile_id="No Such Firmware")

    assert answer.status_code == 404
    assert rig.nothing_left()


PORTAPACK = "PortaPack Mayhem (HackRF One / Pro / PortaRF)"
NOT_SHOWN = {"CatSniffer V3 (multiprotocol sniffer)", PORTAPACK, "RNode Firmware (nRF52)",
             "Sniffle — BLE 4.x/5.x Sniffer (NCC Group)", "WHAD ButteRFly",
             "Z-Stack 3.x Coordinator (CC2652/CC1352)"}


def _not_shown(tools=_all_tools):
    return [row for row in flash_badges.rows(tools) if row.why == "not shown"]


@pytest.fixture
def unlimited(monkeypatch):
    """No limit on requests: a test posts one request a firmware."""
    from src.ui.web import app as webapp

    monkeypatch.setattr(webapp.RateLimiter, "allow", lambda self, key: True)


def test_a_firmware_no_board_has_shown_is_refused_without_the_word(monkeypatch, unlimited):
    made = _Rig(monkeypatch, _all_tools)
    try:
        assert {row.name for row in _not_shown()} == NOT_SHOWN
        for row in _not_shown():
            answer = _post(made, port=PORT, profile_id=row.name)

            assert answer.status_code == 409, row.name
            assert answer.get_json() == {"error": row.reason, "why": "not shown", "key": "",
                                         "confirm_required": True}
        assert made.nothing_left()
        assert made.events == []
    finally:
        made.close()


def test_a_firmware_no_board_has_shown_flashes_with_the_word_as_it_did(monkeypatch, unlimited):
    made = _Rig(monkeypatch, _all_tools)
    try:
        names = [row.name for row in _not_shown()]
        answers = [_post(made, port=PORT, profile_id=name, unproven=True) for name in names]
    finally:
        made.close()

    assert sorted(names) == sorted(NOT_SHOWN)
    # HackRF uses USB. Leave any serial port in the request alone.
    on = {name: "" if name == PORTAPACK else PORT for name in names}
    for name, answer in zip(names, answers):
        assert answer.status_code == 200, (name, answer.get_json())
        assert answer.get_json() == {"status": "flashing", "port": on[name], "profile": name,
                                     "flash": answer.get_json()["flash"]}
    assert sorted(made.engine.flashed) == sorted((on[name], name) for name in names)
    assert made.records.made == [("flash", {"user": "admin", "port": on[name], "profile": name,
                                            "unproven": True}) for name in names]
    assert made.dispatched == [f"flash on {PORT}" if on[name] else "flash with hackrf_spiflash"
                               for name in names]
    assert made.devices.closed == [PORT] * 5
    assert made.engine.asked == [PORT if on[name] else "hackrf_spiflash (no port)"
                                 for name in names]
    done = [payload for _name, payload in made.events if payload.get("done")]
    assert sorted(payload["profile"] for payload in done) == sorted(names)
    assert all(payload["success"] is True and payload["message"] == "Flash complete"
               for payload in done)


TOOL_OF = {"CatSniffer V3 (multiprotocol sniffer)": "cc2538-bsl",
           "Sniffle — BLE 4.x/5.x Sniffer (NCC Group)": "cc2538-bsl",
           "Z-Stack 3.x Coordinator (CC2652/CC1352)": "cc2538-bsl",
           PORTAPACK: "the hackrf tools",
           "RNode Firmware (nRF52)": "adafruit-nrfutil", "WHAD ButteRFly": "adafruit-nrfutil"}


@pytest.mark.parametrize("word", [{}, {"unproven": True}], ids=["without the word", "with it"])
def test_a_firmware_no_board_has_shown_whose_tool_is_not_here_is_refused(monkeypatch, unlimited,
                                                                         word):
    made = _Rig(monkeypatch, _no_tools)
    try:
        answers = {name: _post(made, port=PORT, profile_id=name, **word) for name in TOOL_OF}
    finally:
        made.close()

    assert set(TOOL_OF) == NOT_SHOWN
    for name, answer in answers.items():
        assert answer.status_code == 409, (name, answer.get_json())
        assert answer.get_json() == {
            "error": f"Needs {TOOL_OF[name]}, which was not found on this computer.",
            "why": "no tool", "key": ""}
    assert made.nothing_left()
    assert made.events == []


def test_a_firmware_no_board_has_shown_is_flashed_with_its_mode_and_build(rig):
    answer = _post(rig, port=PORT, profile_id=PORTAPACK, unproven=True, mode="full",
                   variant="one")
    rig.close()

    assert answer.status_code == 200
    assert rig.records.made == [("flash", {"user": "admin", "port": "", "mode": "full",
                                           "profile": PORTAPACK, "unproven": True})]


@pytest.mark.parametrize("word", ["true", "True", 1, "yes", [True], {"unproven": True}, None,
                                  False], ids=repr)
def test_only_a_literal_true_is_the_word(rig, word):
    answer = _post(rig, port=PORT, profile_id=PORTAPACK, unproven=word)

    assert answer.status_code == 409 and answer.get_json()["confirm_required"] is True
    assert rig.nothing_left()


def test_another_word_does_not_stand_for_it(rig):
    answer = _post(rig, port=PORT, profile_id=PORTAPACK, confirm=True, consent=True,
                   confirmed=True)

    assert answer.status_code == 409 and answer.get_json()["confirm_required"] is True
    assert rig.nothing_left()


def test_the_word_is_asked_whatever_the_warnings_setting(rig, monkeypatch):
    from src.config import settings as app_settings
    from src.core import safety

    quiet = {**app_settings.load_settings(), safety.KEY_DISCLAIMER_ACK: True,
             safety.SAFETY_SECTION: {safety.KEY_CONFIRM_DANGEROUS: False,
                                     safety.KEY_SUPPRESS_ALL: True}}
    monkeypatch.setattr(app_settings, "load_settings", lambda *a, **k: quiet)

    answer = _post(rig, port=PORT, profile_id=PORTAPACK)

    assert answer.status_code == 409 and answer.get_json()["confirm_required"] is True
    assert rig.nothing_left()


@MACHINES
def test_no_other_reason_is_passed_by_any_word(monkeypatch, unlimited, tools):
    every_word = {"unproven": True, "confirm": True, "consent": True, "confirmed": True}
    made = _Rig(monkeypatch, tools)
    try:
        others = [row for row in flash_badges.rows(tools) if row.reason and row.why != "not shown"]
        assert {row.why for row in others} == ({"not published", "source only", "no image",
                                                "sd card", "own flow", "your file"}
                                               | ({"no tool"} if tools is _no_tools else set()))
        for row in others:
            answer = _post(made, port=PORT, profile_id=row.name, **every_word)

            assert answer.status_code == 409, row.name
            assert answer.get_json() == {"error": row.reason, "why": row.why, "key": row.key}
        assert made.nothing_left()
        assert made.events == []
    finally:
        made.close()


def test_a_refused_firmware_keeps_its_reason_on_an_unknown_port(monkeypatch, unlimited):
    made = _Rig(monkeypatch, _all_tools)
    try:
        row = next(row for row in flash_badges.rows(_all_tools)
                   if row.reason and row.why != "not shown" and row.port != "none")
        answer = _post(made, port="COM-NOT-REGISTERED", profile_id=row.name)

        assert answer.status_code == 409
        assert answer.get_json() == {"error": row.reason, "why": row.why, "key": row.key}
        assert made.nothing_left()
    finally:
        made.close()


def test_the_word_on_a_firmware_the_list_offers_changes_nothing(rig):
    answer = _post(rig, port=PORT, profile_id="Bruce", unproven=True)
    rig.close()

    assert answer.status_code == 200
    assert rig.records.made == [("flash", {"user": "admin", "port": PORT, "profile": "Bruce"})]


@pytest.mark.parametrize("why", ["not shown", "own flow", "unreadable", "unknown tool", "no tool"])
def test_what_decides_whether_the_word_is_needed(why):
    from src.ui.web import flash_list_api

    row = flash_badges.Row(id="fw", name="Fw", cat="Other", backend="", label="", danger="",
                           reason="It cannot.", why=why, key="k", tool="", tool_found=None,
                           port="", file="none", boards=())
    refused = {"error": "It cannot.", "why": why, "key": "k"}
    if why == "not shown":
        refused["confirm_required"] = True

    assert flash_list_api.refusal(row, None) == refused
    assert flash_list_api.refusal(row, "true") == refused
    assert flash_list_api.refusal(row, True) == (None if why == "not shown" else refused)
    offered = flash_badges.Row(**{**row.as_dict(), "reason": "", "why": "", "key": ""})
    assert flash_list_api.refusal(offered, None) is None
    assert flash_list_api.refusal(offered, True) is None


@MACHINES
def test_the_route_goes_past_the_row_exactly_where_the_list_says_it_can_be_flashed(monkeypatch,
                                                                                  tools):
    from src.ui.web import app as webapp

    # One request a shipped profile, more than the limit on requests lets through in its window.
    monkeypatch.setattr(webapp.RateLimiter, "allow", lambda self, key: True)
    made = _Rig(monkeypatch, tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
        answers = {row["name"]: _post(made, port=PORT, profile_id=row["name"]) for row in listed}
    finally:
        made.close()

    assert sorted(answers) == _shipped_names()
    can = [row["name"] for row in listed if not row["reason"]]
    for row in listed:
        answer = answers[row["name"]]
        if row["reason"]:
            assert answer.status_code == 409, row["name"]
            assert answer.get_json() == _refused(flash_badges.Row(**row))
        else:
            assert answer.status_code == 200, (row["name"], answer.get_json())
            assert answer.get_json()["status"] == "flashing"
    assert [made_["profile"] for _action, made_ in made.records.made] == can
    assert len(made.engine.flashed) == len(made.dispatched) == len(can)
    assert made.devices.closed == made.engine.asked == [PORT] * len(can)
    assert len(can) == (27 if tools is _no_tools else 32)


def test_the_list_the_older_page_and_the_flash_route_know_the_firmwares_of_the_start(monkeypatch,
                                                                                    tmp_path):
    for name in ("bruce.json", "ghost_esp.json"):
        (tmp_path / name).write_bytes((PROFILES_DIR / name).read_bytes())
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    made = _Rig(monkeypatch, _all_tools)
    try:
        (tmp_path / "ghost_esp.json").unlink()
        (tmp_path / "marauder.json").write_bytes((PROFILES_DIR / "marauder.json").read_bytes())

        listed = made.client.get("/api/firmware-list").get_json()
        page = made.client.get("/flash").get_data(as_text=True)
        posted = _post(made, port=PORT, profile_id="ESP32 Marauder")
    finally:
        made.close()

    assert [(row["name"], row["why"]) for row in listed["rows"]] == [
        ("Bruce", ""), ("GhostESP", "unreadable")]
    assert _offered_on_the_older_page(page) == ["Bruce"]
    assert posted.status_code == 404


def test_every_list_and_lookup_keep_the_profiles_loaded_at_start(monkeypatch, tmp_path):
    for name in ("bruce.json", "ghost_esp.json"):
        (tmp_path / name).write_bytes((PROFILES_DIR / name).read_bytes())
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    made = _Rig(monkeypatch, _all_tools)
    try:
        (tmp_path / "marauder.json").write_bytes((PROFILES_DIR / "marauder.json").read_bytes())
        (tmp_path / "ghost_esp.json").unlink()

        listed = made.client.get("/api/firmware-list")
        reform = made.client.get("/reform")
        older = made.client.get("/flash")
        accepted = _post(made, port=PORT, profile_id="Bruce")
        new_flash = _post(made, port=PORT, profile_id="ESP32 Marauder")
        removed_flash = _post(made, port=PORT, profile_id="GhostESP")
        new_variants = made.client.get("/api/variants?profile=ESP32%20Marauder")
        removed_variants = made.client.get("/api/variants?profile=GhostESP")
    finally:
        made.close()

    assert (listed.status_code, reform.status_code, older.status_code) == (200, 200, 200)
    assert [(row["name"], row["why"]) for row in listed.get_json()["rows"]] == [
        ("Bruce", ""), ("GhostESP", "unreadable")]
    reform_names = re.findall(r'<div class="fwrow(?: [^"]*)?"[^>]*data-name="([^"]*)"',
                              reform.get_data(as_text=True))
    assert reform_names == ["bruce", "ghostesp"]
    assert _offered_on_the_older_page(older.get_data(as_text=True)) == ["Bruce"]
    assert accepted.status_code == 200
    assert made.engine.flashed == [(PORT, "Bruce")]
    assert new_flash.status_code == new_variants.status_code == 404
    assert removed_flash.status_code == 409
    assert removed_flash.get_json() == {"error": flash_badges.UNREADABLE,
                                        "why": "unreadable", "key": ""}
    assert removed_variants.status_code == 400


def _offered_on_the_older_page(page):
    choice = page.split('id="profile-select"', 1)[1].split("</select>", 1)[0]
    return [html.unescape(name) for name in re.findall(r'<option value="([^"]+)" data-mode="[^"]*">', choice)]


@MACHINES
def test_the_older_page_offers_only_what_can_be_flashed(monkeypatch, tools):
    made = _Rig(monkeypatch, tools)
    try:
        answer = made.client.get("/flash")
    finally:
        made.close()

    assert answer.status_code == 200
    offered = _offered_on_the_older_page(answer.get_data(as_text=True))
    assert offered == [row.name for row in flash_badges.rows(tools) if not row.reason]
    assert len(offered) == (27 if tools is _no_tools else 32)
    assert "RayHunter" not in offered and "Bruce" in offered


def test_the_older_page_carries_the_mode_each_profile_is_written_in(rig):
    page = rig.client.get("/flash").get_data(as_text=True)

    choice = page.split('id="profile-select"', 1)[1].split("</select>", 1)[0]
    shown = {html.unescape(name): mode for name, mode in
             re.findall(r'<option value="([^"]+)" data-mode="([^"]*)">', choice)}
    offered = [row for row in flash_badges.rows(_all_tools) if not row.reason]
    assert shown == {row.name: row.mode for row in offered}
    assert (shown["ESP32 BLE Collector"], shown["ESP32 Marauder"]) == ("app", "full")
    assert any(row.backend != "esptool" and shown[row.name] == "" for row in offered)


def test_each_mode_control_of_the_firmware_tab_carries_its_profiles_own_mode(rig):
    page = rig.client.get("/reform").get_data(as_text=True)

    shown = {}
    for tag in re.findall(r'<select class="field fw-mode"[^>]*>', page):
        fields = dict(re.findall(r'(data-[a-z]+)="([^"]*)"', tag))
        shown[html.unescape(fields["data-profile"])] = fields.get("data-mode")
    assert shown == {row.name: row.mode for row in flash_badges.rows(_all_tools)
                     if row.backend == "esptool" and not row.reason}
    assert (shown["ESP32 BLE Collector"], shown["ESP32 Marauder"]) == ("app", "full")


@pytest.mark.parametrize("saved, asks", [
    ({}, True),
    ({"safety": {"confirm_dangerous": False}}, False),
    ({"safety": {"suppress_all_warnings": True}, "_disclaimer_ack": True}, False),
    ({"safety": {"suppress_all_warnings": True}}, True),
    (None, True),
], ids=["defaults", "confirming off", "all warnings off", "all warnings off, notice not accepted",
        "unreadable"])
def test_the_older_page_asks_exactly_when_the_app_asks(rig, data_root, saved, asks):
    data_root.mkdir(exist_ok=True)
    kept = b'{"safety": {"confirm_dangerous": false}, \xff' if saved is None else json.dumps(saved).encode()
    (data_root / "settings.json").write_bytes(kept)

    page = rig.client.get("/flash").get_data(as_text=True)

    button = re.search(r'<button id="btn-flash"[^>]*>', page).group()
    assert ("data-asks" in button) is asks
