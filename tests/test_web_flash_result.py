"""The flash route reports the engine's verdict, and the reason, in its final event."""
from __future__ import annotations

import re
import threading

import pytest

pytest.importorskip("flask")

from src.core import flash_core, flash_engine
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.models.device import Device
from src.ui.web.app import create_app
from tests.job_events import local_events

PORT = "COM-FAKE-RESULT"
#: What the last event of a flash that names no release says of one.
NO_RELEASE = {"release": "", "kept_copy": "", "not_asked": "", "wait_until": ""}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class _SizeCheckOnlyEngine(FlashEngine):
    """Runs the engine's real size check over a scripted esptool result. No tool, no port."""

    def __init__(self, declared_mb, detected_line, rc=0):
        super().__init__()
        self._declared_mb, self._detected_line, self._rc = declared_mb, detected_line, rc

    def _do_flash(self, port, profile, progress):
        def run(capture, mark):
            capture(self._detected_line)
            return self._rc

        image = flash_core.MergedImage(self._declared_mb, False, None)
        return self._flash_with_size_warning(
            image, lambda line: progress(0, line), progress, run)


class _EndsWith(FlashEngine):
    """Ends every flash with the outcome it was given. No tool, no port."""

    def __init__(self, outcome):
        super().__init__()
        self._outcome = outcome

    def _do_flash(self, port, profile, progress):
        if self._outcome.message:
            progress(0, self._outcome.message)
        return self._outcome


def _flash_events(engine, variant=None):
    """Post one flash to the route and give every event it sent, and what the POST answered.

    The app is closed once the engine has answered. Closing asks a flash that has not begun to
    write to stop, so it does not wait for one that is still on its way."""
    dm = DeviceManager()
    dm.add_device(Device(port=PORT, name="fake board"))
    dm.scan_ports = dm.list_devices
    app, sio = create_app(dm, engine, EventBus(), TargetPool())
    events = []
    sio.emit = local_events(events)
    answered, flash_outcome = threading.Event(), engine.flash_outcome

    def outcome(*args, **kwargs):
        try:
            return flash_outcome(*args, **kwargs)
        finally:
            answered.set()

    engine.flash_outcome = outcome
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    try:
        asked = {"port": PORT, "profile_id": "Bruce"}
        if variant is not None:
            asked["variant"] = variant
        response = client.post("/api/flash", json=asked, headers={"X-CSRF-Token": "tok"})
        assert response.status_code == 200, response.get_data(as_text=True)
        assert answered.wait(120), "the flash did not end"
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
    return [payload for name, payload in events if name == "flash_progress"], response.get_json()


def _final_flash_event(engine, variant=None):
    """The one final event of a flash, without the two fields that say which flash it is. They
    are checked here: every event of the flash carries the id the POST answered with."""
    events, answered = _flash_events(engine, variant)
    assert re.fullmatch(r"[0-9a-f]{8}", answered["flash"])
    assert answered == {"status": "flashing", "port": PORT, "profile": "Bruce",
                        "flash": answered["flash"]}
    assert all((event["port"], event["profile"], event["flash"])
               == (PORT, "Bruce", answered["flash"]) for event in events)
    done = [dict(event) for event in events if event.get("done")]
    assert len(done) == 1
    del done[0]["profile"], done[0]["flash"]
    return done[0]


def test_a_flash_predicted_not_to_boot_is_reported_as_failed_with_the_reason():
    done = _final_flash_event(_SizeCheckOnlyEngine(16, "Detected flash size: 4MB"))
    assert done["success"] is False
    assert done["percent"] == 0
    assert done["message"].startswith("Flash failed")
    assert "16MB" in done["message"] and "4MB" in done["message"]
    assert "will not boot" in done["message"]


def test_a_matching_image_is_still_reported_as_complete():
    done = _final_flash_event(_SizeCheckOnlyEngine(4, "Detected flash size: 4MB"))
    assert done == {"port": PORT, "percent": 100, "message": "Flash complete",
                    "masked": "Flash complete",
                    "done": True, "success": True, "wrote": True, "verified": False,
                    "chip": "", "choose_from": [], "not_read": "", "mode": "", "try_mode": "",
                    **NO_RELEASE, "stopped": ""}


def test_a_failed_write_is_reported_as_failed():
    done = _final_flash_event(_SizeCheckOnlyEngine(4, "A fatal error occurred", rc=2))
    assert done["success"] is False and done["message"] == "Flash failed"


BUILDS = ({"name": "fw_a.bin", "label": "Board A"}, {"name": "fw_b.bin", "label": ""})


def test_a_flash_that_has_to_ask_sends_back_the_builds_for_the_chip():
    asks = FlashOutcome(False, message="Nothing was written yet. Choose.", wrote=False,
                        chip="esp32", choose_from=BUILDS)

    done = _final_flash_event(_EndsWith(asks))

    assert done == {"port": PORT, "percent": 0, "message": "Nothing was written yet. Choose.",
                    "masked": "Nothing was written yet. Choose.",
                    "done": True, "success": False, "wrote": False, "verified": False,
                    "chip": "esp32", "choose_from": [{"name": "fw_a.bin", "label": "Board A"},
                                                     {"name": "fw_b.bin", "label": ""}],
                    "not_read": "", "mode": "", "try_mode": "", **NO_RELEASE,
                    "stopped": ""}


def test_a_refusal_gives_its_reason_and_says_that_nothing_was_written():
    done = _final_flash_event(_EndsWith(
        FlashOutcome(False, message=flash_engine.NO_CHIP, wrote=False)))

    assert done["message"] == flash_engine.NO_CHIP and done["success"] is False
    assert done["wrote"] is False and done["choose_from"] == [] and done["chip"] == ""


def test_a_board_that_could_not_be_read_sends_back_the_reason():
    """The words are for the person. The reason is for the page, which can show what helps:
    holding BOOT helps a board that did not answer, and not a port another program holds."""
    words = "Nothing was written. The port could not be opened, so the board was not asked."

    done = _final_flash_event(_EndsWith(
        FlashOutcome(False, message=words, wrote=False, not_read="no port")))

    assert done == {"port": PORT, "percent": 0, "message": words, "masked": words,
                    "done": True, "success": False, "wrote": False, "verified": False, "chip": "",
                    "choose_from": [], "not_read": "no port", "mode": "", "try_mode": "",
                    **NO_RELEASE, "stopped": ""}


def test_a_flash_that_esptool_verified_says_so():
    verified = FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")

    done = _final_flash_event(_EndsWith(verified))

    assert done == {"port": PORT, "percent": 100, "message": "Flash complete",
                    "masked": "Flash complete", "done": True,
                    "success": True, "wrote": True, "verified": True, "chip": "esp32s3",
                    "choose_from": [], "not_read": "", "mode": "", "try_mode": "", **NO_RELEASE,
                    "stopped": ""}


def test_a_backend_that_only_answers_no_does_not_say_that_nothing_was_written():
    """RayHunter's install answers yes or no. A no after the tool was started is not a flash
    that was refused, and the card must not read it as one."""

    class AnswersNo(FlashEngine):
        def _do_flash(self, port, profile, progress):
            progress(0, "Flash failed")
            return flash_engine._as_outcome(False)

    done = _final_flash_event(AnswersNo())

    assert done["success"] is False and done["message"] == "Flash failed"
    assert done["wrote"] is None, "not known is neither written nor not written"


def test_two_flashes_do_not_share_an_id():
    first = _flash_events(_EndsWith(FlashOutcome(True, wrote=True)))[1]["flash"]
    second = _flash_events(_EndsWith(FlashOutcome(True, wrote=True)))[1]["flash"]

    assert first != second


def test_a_flash_refused_for_a_busy_port_does_not_end_the_flash_that_is_running():
    """Two requests can pass the route's own look at the port before either has taken it. The
    engine refuses the second. A final event for it would reach every listener on the port,
    and they would take it for the end of the flash that is still writing."""

    class PortIsTaken(FlashEngine):
        def _do_flash(self, port, profile, progress):
            progress(0, f"Port {port} is busy with another flash/backup/erase")
            return FlashOutcome(False, wrote=False, busy=True)

    events, _answered = _flash_events(PortIsTaken())

    assert [event["message"] for event in events] == [
        f"Port {PORT} is busy with another flash/backup/erase"]
    assert not any(event.get("done") for event in events)


def test_a_failure_with_no_word_of_its_own_reads_flash_failed():
    done = _final_flash_event(_EndsWith(FlashOutcome(False, wrote=True, chip="esp32")))

    assert done["message"] == "Flash failed" and done["wrote"] is True


def test_the_engines_word_goes_before_the_last_line_of_the_log():
    """A refusal's reason is the message, whatever else the log ended with."""

    class SaysMoreAfter(_EndsWith):
        def _do_flash(self, port, profile, progress):
            progress(0, "Nothing was written. A reason.")
            progress(0, "some later line")
            return self._outcome

    done = _final_flash_event(SaysMoreAfter(FlashOutcome(False,
                                                         message="Nothing was written. A reason.")))

    assert done["message"] == "Nothing was written. A reason."


class _TwoBoards:
    """A firmware with two builds for one chip. Counts what was written."""

    image_model = flash_core.IMAGE_MULTI
    builds = [{"name": "fw_a.bin", "label": "Board A", "chip": "esp32", "url": "a"},
              {"name": "fw_b.bin", "label": "Board B", "chip": "esp32", "url": "b"}]

    def __init__(self):
        self.written = []

    def latest_release(self):
        return ("v1", self.builds)

    def variants_for_chip(self, assets, chip):
        return [build for build in assets if build["chip"] == chip]

    def support_files(self, chip, cache, on_line):
        return None

    def has_boot_chain(self, chip):
        return True

    def app_offset(self, chip):
        return "0x10000"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.written.append((port, chip, app_path))
        on_line("Wrote 4096 bytes at 0x00010000 in 0.1 seconds (327.7 kbit/s).")
        on_line("Hash of data verified.")
        return 0


def test_through_the_route_the_app_asks_and_then_writes_the_build_that_was_chosen(
        monkeypatch, tmp_path):
    """The real engine behind the real route. The board, the release and esptool are stood in
    for: the first flash names no build, the second names one of those that came back."""
    firmware = _TwoBoards()
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", 4))
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: firmware)

    def download(variant, cache, on_line):
        path = tmp_path / variant["name"]
        path.write_bytes(b"\xE9" + bytes(63))
        return str(path)

    monkeypatch.setattr(flash_core, "download_variant_image", download)

    asked = _final_flash_event(FlashEngine())

    assert asked["success"] is False and asked["wrote"] is False and asked["chip"] == "esp32"
    assert asked["message"].startswith("Nothing was written yet. This firmware has 2 builds for")
    assert asked["choose_from"] == [{"name": "fw_a.bin", "label": "Board A"},
                                    {"name": "fw_b.bin", "label": "Board B"}]
    assert firmware.written == []

    done = _final_flash_event(FlashEngine(), variant=asked["choose_from"][1]["name"])

    assert done["success"] is True and done["verified"] is True and done["choose_from"] == []
    assert firmware.written == [(PORT, "esp32", str(tmp_path / "fw_b.bin"))]


def test_a_flash_that_ended_well_gives_the_engines_last_word_where_it_has_one():
    """A UF2 copy cannot be verified, and its last word says so. A flash with nothing more to
    say still ends with "Flash complete"."""
    words = "Copied to E:\\. The app cannot see whether the board took the file."

    done = _final_flash_event(_EndsWith(FlashOutcome(True, message=words, wrote=True)))

    assert done == {"port": PORT, "percent": 100, "message": words, "done": True,
                    "masked": words.replace("E:\\.", "<path>"),
                    "success": True, "wrote": True, "verified": False, "chip": "",
                    "choose_from": [], "not_read": "", "mode": "", "try_mode": "", **NO_RELEASE,
                    "stopped": ""}


class _Records:
    """Stands in for the activity log, and keeps what was recorded."""

    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class _NotesTheMode(_EndsWith):
    """Ends every flash with the outcome it was given, and notes the mode of the profile it was
    handed."""

    def __init__(self, outcome=FlashOutcome(True, wrote=True, verified=True)):
        super().__init__(outcome)
        self.modes = []

    def _do_flash(self, port, profile, progress):
        self.modes.append(profile.flash_mode)
        return super()._do_flash(port, profile, progress)


def _post_a_flash(engine, **asked):
    """Post one flash with *asked* in its body. Gives what the POST answered, every event of the
    flash and what was recorded in the activity log."""
    dm = DeviceManager()
    dm.add_device(Device(port=PORT, name="fake board"))
    dm.scan_ports = dm.list_devices
    records = _Records()
    app, sio = create_app(dm, engine, EventBus(), TargetPool(), audit=records)
    events = []
    sio.emit = local_events(events)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
        sess["user"] = "admin"
    try:
        response = client.post("/api/flash", json={"port": PORT, "profile_id": "Bruce", **asked},
                               headers={"X-CSRF-Token": "tok"})
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
    flashes = [payload for name, payload in events if name == "flash_progress"]
    return response, flashes, [made for made in records.made if made[0] == "flash"]


@pytest.mark.parametrize("mode", ["app", "full"])
def test_a_flash_can_be_asked_for_as_the_app_alone_or_in_full(mode):
    engine = _NotesTheMode()

    response, events, records = _post_a_flash(engine, mode=mode)

    assert response.status_code == 200 and engine.modes == [mode]
    assert records == [("flash", {"user": "admin", "port": PORT, "profile": "Bruce",
                                  "mode": mode})]
    assert events[-1]["done"] is True and events[-1]["success"] is True


@pytest.mark.parametrize("profile, its_own", [("Bruce", "full"), ("ESP32 BLE Collector", "app")])
@pytest.mark.parametrize("asked", [{}, {"mode": None}, {"mode": ""}],
                         ids=["no mode", "a mode of null", "an empty mode"])
def test_with_no_mode_named_a_flash_is_what_the_profile_says(profile, its_own, asked):
    engine = _NotesTheMode()

    response, _events, records = _post_a_flash(engine, profile_id=profile, **asked)

    assert response.status_code == 200 and engine.modes == [its_own]
    assert records == [("flash", {"user": "admin", "port": PORT, "profile": profile})], (
        "the record names no mode that was not asked for")


@pytest.mark.parametrize("mode", ["both", "App", " app", "FULL", "app ", 1, 0, True, ["app"],
                                  {"mode": "app"}], ids=repr)
def test_a_mode_that_is_neither_app_nor_full_is_refused_before_anything_starts(mode):
    engine = _NotesTheMode()

    response, events, records = _post_a_flash(engine, mode=mode)

    assert response.status_code == 400
    assert response.get_json() == {"error": "mode must be 'app' or 'full'"}
    assert engine.modes == [] and events == [] and records == []


def test_the_last_event_says_the_mode_of_the_flash_and_the_one_to_try_instead():
    refused = FlashOutcome(False, message="Nothing was written. A reason.", wrote=False,
                           chip="esp32c5", mode="full", try_mode="app")

    done = _final_flash_event(_EndsWith(refused))

    assert (done["mode"], done["try_mode"]) == ("full", "app")
    assert done["message"] == "Nothing was written. A reason." and done["wrote"] is False


def test_a_flash_with_no_mode_to_say_sends_empty_words_for_both():
    done = _final_flash_event(_EndsWith(FlashOutcome(True, wrote=True)))

    assert (done["mode"], done["try_mode"]) == ("", "")


def test_a_profile_that_asks_for_the_app_alone_is_flashed_in_full_when_that_is_asked_for():
    engine = _NotesTheMode()

    response, _events, records = _post_a_flash(
        engine, profile_id="ESP32 BLE Collector", mode="full")

    assert response.status_code == 200 and engine.modes == ["full"]
    assert records == [("flash", {"user": "admin", "port": PORT,
                                  "profile": "ESP32 BLE Collector", "mode": "full"})]


def test_a_mode_that_is_wrong_is_refused_also_when_the_port_is_busy():
    class _Busy(_NotesTheMode):
        def is_port_busy(self, port):
            return True

    wrong, _events, records = _post_a_flash(_Busy(), mode="both")
    right, _events, _records = _post_a_flash(_Busy(), mode="app")

    assert wrong.status_code == 400 and records == []
    assert right.status_code == 409, "the busy port is what ends a right mode"


def test_the_last_event_names_the_release_the_kept_copy_and_why_github_was_not_asked():
    said = ("Flashed the copy of rnode_firmware_t3s3.zip from release 1.86, kept on this "
            "computer on 2026-11-20 at 14:03. GitHub takes no more requests from this computer "
            "until 14:05. Without a GitHub token it allows 60 an hour.")
    engine = _EndsWith(FlashOutcome(True, message=said, wrote=True, verified=True,
                                    chip="esp32s3", release="1.86",
                                    kept_copy="2026-11-20T13:03:00+00:00", not_asked="limit",
                                    wait_until="2026-11-23T13:05:00+00:00"))

    events, _answer = _flash_events(engine)

    last = events[-1]
    assert last["done"] and last["success"] and last["message"] == said
    assert (last["release"], last["kept_copy"], last["not_asked"], last["wait_until"]) == (
        "1.86", "2026-11-20T13:03:00+00:00", "limit", "2026-11-23T13:05:00+00:00")


def test_the_last_event_of_a_flash_with_no_release_says_so_with_nothing_in_the_fields():
    events, _answer = _flash_events(_EndsWith(FlashOutcome(True, wrote=True)))

    last = events[-1]
    assert (last["release"], last["kept_copy"], last["not_asked"], last["wait_until"]) == (
        "", "", "", "")


def test_a_flash_that_was_cancelled_says_so_in_its_last_event():
    cancelled = FlashOutcome(False, message="Cancelled. Nothing was written.", wrote=False,
                             chip="esp32", stopped="cancelled")

    done = _final_flash_event(_EndsWith(cancelled))

    assert (done["stopped"], done["message"], done["wrote"], done["success"]) == (
        "cancelled", "Cancelled. Nothing was written.", False, False)


class _NotesItsId(_EndsWith):
    """Notes the id each flash reaches the engine with."""

    def flash_outcome(self, port, profile, progress_callback=None, *, work_id="",
                      same_board=None):
        self.work_id = work_id
        return super().flash_outcome(port, profile, progress_callback, work_id=work_id,
                                     same_board=same_board)


def test_a_flash_reaches_the_engine_with_the_id_its_events_carry():
    """Cancellation needs the same flash ID in the engine and its events."""
    engine = _NotesItsId(FlashOutcome(True, wrote=True))

    _events, answered = _flash_events(engine)

    assert engine.work_id == answered["flash"]
