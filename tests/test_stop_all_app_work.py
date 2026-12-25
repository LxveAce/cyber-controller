"""STOP ALL stops this app's own work that sends, listens or records, and never makes a board
wait for it. The boards are stand-in ports; the field services are the fakes the services' own
tests use, or fakes of the test's own. Nothing reaches a radio or the network."""
from __future__ import annotations

import base64
import gzip
import json
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("flask")

from src.core.macro_recorder import NO_STOP_KNOWN, Macro, MacroRecorder, MacroStep
from src.ui.web import field_wiring
from src.ui.web.field_wiring import FieldContext
from tests.support.macro_runs import NO_BOARD
from tests.test_drive_service import field  # noqa: F401
from tests.test_lora_send import setup as lora_setup
from tests.test_sdr_listen import STICK, radio  # noqa: F401
from tests.test_uploads_core import CSV, OTHER_CSV, queue_for, survey
from tests.test_web_broadcast_intents import marauder_and_flipper, send, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

WAIT = 5


class Running:
    """A field service with work running until it is told to stop."""

    def __init__(self):
        self.stopped = threading.Event()
        self.told = 0

    def running(self):
        return not self.stopped.is_set()

    def cancel_all(self):
        self.told += 1
        self.stopped.set()


class Blocks(Running):
    """A field service whose stop waits for a worker, here until the test lets it go."""

    def __init__(self):
        super().__init__()
        self.entered, self.go = threading.Event(), threading.Event()

    def cancel_all(self):
        self.told += 1
        self.entered.set()
        self.go.wait(WAIT)
        self.stopped.set()


class Raises(Running):
    def cancel_all(self):
        self.told += 1
        raise RuntimeError("this stop failed")


def context(**services) -> FieldContext:
    ctx = FieldContext(
        requires_auth=Mock(), requires_csrf=Mock(), requires_csrf_header=Mock(),
        audit=Mock(), limited=Mock(), starting=Mock(), local_only=True, behind_proxy=False,
        load_settings=Mock(), patch_settings=Mock(), device_manager=None, event_bus=None,
        ingestor=None, gps_tracker=None, health=Mock(), vault=Mock(), work_dispatch=Mock(),
        app_version="test")
    ctx._services.update(services)
    return ctx


def settle(ctx: FieldContext) -> None:
    """Wait for every stop STOP ALL started on its own thread."""
    for threads in list(ctx._stopping.values()):
        for thread in list(threads):
            thread.join(WAIT)
            assert not thread.is_alive()


def stop_all(client, **fields):
    return send(client, "stop_all", **fields)


def macro_playing(recorder: MacroRecorder):
    """A macro that sends its first line, then waits a minute before its second."""
    sent, ended = [], []
    done = threading.Event()

    def complete(success, message):
        ended.append((success, message))
        done.set()

    macro = Macro("two lines", steps=[MacroStep("help"), MacroStep("info", delay_ms=60_000)])
    assert recorder.play(macro, sent.append, complete_callback=complete, **NO_BOARD)
    deadline = time.monotonic() + WAIT
    while sent != ["help"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return sent, ended, done


@pytest.fixture
def mine(ws):  # noqa: F811
    """The app's field services, with the test's own put in. They are taken out again before
    the app closes, which tells every field service to stop and would wait on them."""
    added = {}

    def put(**services):
        ctx = ws.app.extensions["cc_field"]
        ctx._services.update(services)
        added.update(services)
        return ctx
    yield put
    if added:
        ctx = ws.app.extensions["cc_field"]
        for name, service in added.items():
            getattr(service, "go", threading.Event()).set()
            ctx._services.pop(name, None)
        settle(ctx)


def test_stop_all_with_no_device_layer_stops_the_field_work_and_the_macro(ws, mine):  # noqa: F811
    recorder = MacroRecorder()
    ws.start(hub=False, macro_recorder=recorder)
    survey_ = Running()
    ctx = mine(survey_=survey_)
    sent, ended, done = macro_playing(recorder)

    answer = stop_all(ws)

    assert answer.status_code == 503
    assert answer.get_json() == {"error": "The device layer is not running in this window.",
                                 "macro_stopped": True, "field_stopped": ["survey_"]}
    assert survey_.stopped.wait(WAIT) and done.wait(WAIT)
    assert sent == ["help"] and ended[0][0] is False and "Stopped" in ended[0][1]
    assert [details["work"] for action, details in ws.audit.records
            if action == "stop_all_work"] == ["macro", "survey_"]
    settle(ctx)
    # Nothing was running the second time, so the receipt names nothing.
    assert stop_all(ws).get_json() == {"error": "The device layer is not running in this window."}


def test_the_macro_plays_again_after_stop_all(ws):  # noqa: F811
    recorder = MacroRecorder()
    ws.start(hub=False, macro_recorder=recorder)
    first = macro_playing(recorder)
    stop_all(ws)
    assert first[2].wait(WAIT)

    again, _ended, _done = macro_playing(recorder)

    assert again == ["help"] and recorder.is_playing
    recorder.stop_playback()


def test_a_board_is_sent_stop_all_while_a_field_stop_waits_and_another_fails(
        ws, mine, monkeypatch):  # noqa: F811
    marauder, flipper = marauder_and_flipper(ws)
    blocks, raises, after = Blocks(), Raises(), Running()
    ctx = mine(blocks=blocks, raises=raises, after=after)
    dispatch = ws.hub.broadcast.dispatch

    def once_the_stop_waits(plan, confirmed=False, *, origin):
        # The board send begins only while a field service is still inside its stop.
        assert blocks.entered.wait(WAIT)
        return dispatch(plan, confirmed, origin=origin)
    monkeypatch.setattr(ws.hub.broadcast, "dispatch", once_the_stop_waits)

    answer = stop_all(ws)

    assert answer.status_code == 200
    said = answer.get_json()
    assert (said["sent"], said["field_stopped"]) == (2, ["blocks", "raises", "after"])
    assert (marauder.wire, flipper.wire) == (["stopscan\n"], [b"\x03\x03\x03"])
    assert after.stopped.wait(WAIT) and raises.told == 1
    # The boards were reached while the stop is still waiting.
    assert not blocks.go.is_set() and not blocks.stopped.is_set()
    # A second STOP ALL reaches the boards again. The waiting service and the one whose stop
    # failed still say their work runs, so each is told again and named. The one that stopped
    # is told again too, and not named.
    again = stop_all(ws).get_json()
    assert (again["sent"], again["field_stopped"]) == (2, ["blocks", "raises"])
    assert (blocks.told, raises.told, after.told) == (2, 2, 2)
    blocks.go.set()
    settle(ctx)
    assert blocks.stopped.is_set()


def test_a_stop_of_checked_boards_leaves_the_field_work_and_the_macro(ws, mine):  # noqa: F811
    recorder = Mock(is_playing=True)
    ws.board("COM7", "marauder"), ws.board("COM8", "flipper")
    ws.start(macro_recorder=recorder)
    survey_ = Running()
    mine(survey_=survey_)

    answer = stop_all(ws, ports=["COM7"])

    assert answer.status_code == 200
    assert "field_stopped" not in answer.get_json() and "macro_stopped" not in answer.get_json()
    assert survey_.told == 0 and survey_.running()
    recorder.stop_playback.assert_not_called()
    assert "stop_all_work" not in ws.audit.actions()


def test_what_could_not_be_asked_is_said_as_not_known(ws, monkeypatch):  # noqa: F811
    # It fails for STOP ALL only, not again when the app closes.
    recorder = Mock(is_playing=True,
                    stop_playback=Mock(side_effect=[RuntimeError("no")] + [None] * 4))
    ws.start(hub=False, macro_recorder=recorder)
    monkeypatch.setattr(ws.app.extensions["cc_field"], "ask_to_stop",
                        Mock(side_effect=RuntimeError("no")))

    said = stop_all(ws).get_json()

    assert (said["macro_stopped"], said["field_stopped"]) == (None, None)


def test_a_service_that_could_not_be_told_makes_the_field_not_known(monkeypatch):
    class NoThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")
    monkeypatch.setattr(field_wiring, "threading",
                        SimpleNamespace(Thread=NoThread, Lock=threading.Lock,
                                        RLock=threading.RLock))
    ctx = context(survey_=Running())

    assert ctx.ask_to_stop() is None


def test_a_service_without_running_is_told_and_not_named():
    quiet = SimpleNamespace(told=threading.Event())
    quiet.cancel_all = quiet.told.set
    ctx = context(quiet=quiet, survey_=Running())

    assert ctx.ask_to_stop() == ["survey_"]
    assert quiet.told.wait(WAIT)


def test_the_dragon_link_stays_open_after_stop_all():
    from src.core.alerts.dragon import DragonLink
    manager = Mock()
    link = DragonLink(None, manager, Mock())

    ctx = context(dragon=link)
    ctx.ask_to_stop()
    settle(ctx)

    assert not link._closed
    manager.remove_connection_opened_callback.assert_not_called()


# Each service STOP ALL reaches starts again afterwards, with no restart of the app.

def test_a_new_drive_starts_after_stop_all(field):  # noqa: F811
    drive = field.drive
    first = drive.start({"sources": ["hostradio"]})
    ctx = context(drive=drive)

    assert ctx.ask_to_stop() == ["drive"]
    settle(ctx)

    assert field.service("drive_store").load(first.id).state == "stopped"
    second = drive.start({"sources": ["hostradio"]})
    assert second.id != first.id and drive.running()
    assert drive.state()["state"] == "waiting"


def test_listen_starts_again_after_stop_all(radio):  # noqa: F811
    listen, calls, owner = radio
    listen.start(STICK, 100_000_000, "fm", 0, 12)
    calls.get(timeout=WAIT)
    ctx = context(listen=listen)

    assert ctx.ask_to_stop() == ["listen"]
    settle(ctx)

    assert owner.owner_of(STICK) is None and not listen.running()
    listen.start(STICK, 100_000_000, "am", 0, 12)
    calls.get(timeout=WAIT)
    assert listen.running()


def test_the_upload_queue_sends_again_after_stop_all(tmp_path):
    gate, asked, checks = threading.Event(), [], []

    def network(method, url, headers, body, timeout):
        if not body:
            checks.append(url)
            return 200, '{"success": true}'
        asked.append(body)
        if len(asked) == 1:
            gate.wait(WAIT)
        return 200, '{"success": true, "results": {"transids": [{"transId": "t"}]}}'
    queue = queue_for(tmp_path, network)
    try:
        first, second = survey(tmp_path, "a.wigle.csv", CSV), survey(tmp_path, "b.wigle.csv",
                                                                          OTHER_CSV)
        queue.enqueue([first, second], ["wigle"], user="ace", confirmed=True)
        deadline = time.monotonic() + WAIT
        while not asked:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        ctx = context(uploads=queue)

        assert ctx.ask_to_stop() == ["uploads"]
        settle(ctx)
        gate.set()
        assert queue.wait_idle(WAIT)
        # The file being sent was finished; the one waiting stayed waiting, to be queued again.
        assert len(asked) == 1
        state = queue.state()
        assert state["waiting"] == 1 and state["waiting_files"][0]["ready"] is False

        # A passing key check does not send it.
        assert queue.test("wigle")["wigle"]["ok"] and checks
        assert queue.wait_idle(WAIT) and len(asked) == 1

        # A new file goes, as confirmed for that file alone. The held one stays.
        third = survey(tmp_path, "c.wigle.csv", CSV + b"66:77:88:99:aa:cc,third\n")
        assert queue.enqueue([third], ["wigle"], user="ace", confirmed=False)["reasons"] == [
            "1 files would be sent to WiGLE"]
        queue.enqueue([third], ["wigle"], user="ace", confirmed=True)
        assert queue.wait_idle(WAIT)
        assert len(asked) == 2 and queue.state()["waiting"] == 1
        queue.retry()
        assert queue.wait_idle(WAIT) and len(asked) == 2

        # Queued again and confirmed by the person, it goes.
        queue.enqueue([second], ["wigle"], user="ace", confirmed=True)
        assert queue.wait_idle(WAIT)
        assert len(asked) == 3 and queue.state()["waiting"] == 0
    finally:
        gate.set()
        queue.close()


def test_the_lora_sender_sends_again_after_stop_all(tmp_path, monkeypatch):
    outgoing, service, _, _ = lora_setup(tmp_path, monkeypatch)
    outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    ctx = context(lora_sender=outgoing)

    assert ctx.ask_to_stop() == ["lora_sender"]
    settle(ctx)
    service.offer()

    assert not service.device.frames and outgoing.messages()[0].detail == "stopped"
    outgoing.submit("meshtastic", "again", user="person", confirmed=True)
    service.offer()
    assert outgoing.messages()[1].state == "sent" and service.device.frames


# What review found: the activity log, a stop still at work, and a macro step about to go.

class HeldLog:
    """The app's activity log, whose first record of STOP ALL's app stops waits until the test
    lets it go, as a log whose file another program holds does. It notes what the board had
    been sent when that record began."""

    def __init__(self, log, wire):
        self._log, self._wire = log, wire
        self.entered, self.go = threading.Event(), threading.Event()
        self.wire_then = None

    def record(self, action, details):
        if action == "stop_all_work" and not self.entered.is_set():
            self.wire_then = list(self._wire)
            self.entered.set()
            self.go.wait(WAIT)
        return self._log.record(action, details)

    def __getattr__(self, name):
        return getattr(self._log, name)


def test_the_board_is_sent_stop_all_before_the_activity_log_is_written(ws, mine):  # noqa: F811
    marauder = ws.board("COM7", "marauder")
    ws.audit = held = HeldLog(ws.audit, marauder.wire)
    ws.start()
    mine(survey_=Running())
    answers = []
    request = threading.Thread(target=lambda: answers.append(stop_all(ws)))
    request.start()
    try:
        assert held.entered.wait(WAIT)
        # The record that waits began after the board had its stop line.
        assert held.wire_then == ["stopscan\n"]
    finally:
        held.go.set()
        request.join(WAIT)
    said = answers[0].get_json()
    assert (said["sent"], said["field_stopped"]) == (1, ["survey_"])
    assert [details["work"] for action, details in ws.audit.records
            if action == "stop_all_work"] == ["survey_"]


class ListenLike:
    """Stands in for Listen: its stop tells the sessions there now, then waits for them, here
    until the test lets it go. A new session can start meanwhile."""

    def __init__(self):
        self._lock = threading.Lock()
        self.sessions = {}
        self.go = threading.Event()
        self.told = 0

    def start(self, name):
        with self._lock:
            self.sessions[name] = threading.Event()

    def running(self):
        return bool(self.sessions)

    def cancel_all(self):
        with self._lock:
            self.told += 1
            sessions = list(self.sessions.items())
            for _, cancel in sessions:
                cancel.set()
        self.go.wait(WAIT)
        with self._lock:
            for name, _ in sessions:
                self.sessions.pop(name, None)


def test_work_started_while_an_earlier_stop_waits_is_told_by_the_next_stop_all():
    listen = ListenLike()
    ctx = context(listen=listen)
    listen.start("first")
    assert ctx.ask_to_stop() == ["listen"]
    listen.start("second")
    second = listen.sessions["second"]

    assert ctx.ask_to_stop() == ["listen"]

    assert second.wait(WAIT) and listen.told == 2
    listen.go.set()
    settle(ctx)
    assert not listen.sessions


def test_a_service_with_nothing_running_is_left_to_its_earlier_stop_and_not_named():
    blocks = Blocks()
    ctx = context(blocks=blocks)
    assert ctx.ask_to_stop() == ["blocks"]
    assert blocks.entered.wait(WAIT)
    blocks.stopped.set()  # its work ended; its stop has not returned yet

    assert ctx.ask_to_stop() == []

    assert blocks.told == 1
    blocks.go.set()
    settle(ctx)


def test_a_listen_session_that_does_not_end_does_not_hold_stop_all_for_ever(monkeypatch):
    from src.core.sdr import audio
    monkeypatch.setattr(audio, "_STOP_WAIT", 0.2)
    listen = audio.ListenService(Mock(), None)
    stuck = threading.Event()
    reading = threading.Thread(target=stuck.wait, args=(WAIT,), daemon=True)
    reading.start()
    session = SimpleNamespace(claim=SimpleNamespace(cancel=threading.Event()), thread=reading)
    listen._sessions["job"] = session
    try:
        began = time.monotonic()
        listen.cancel_all()
        assert time.monotonic() - began < WAIT / 2
        assert session.claim.cancel.is_set() and listen.running()
    finally:
        stuck.set()
        reading.join(WAIT)


def test_a_macro_step_is_not_sent_once_stop_all_came_while_it_was_shown():
    recorder, sent, ends = MacroRecorder(), [], []

    def shown(index, total, message):
        if index == 1:
            recorder.stop_playback()  # STOP ALL, while the step is being shown

    recorder.play(Macro("two", steps=[MacroStep("scanap"), MacroStep("scansta")]), sent.append,
                  progress_callback=shown, complete_callback=lambda ok, said: ends.append(said),
                  async_=False, **NO_BOARD)

    assert sent == ["scanap"] and ends == [f"Stopped at step 2/2 {NO_STOP_KNOWN}"]


def test_a_macro_step_shown_when_stop_all_comes_is_not_written_and_the_stop_follows_the_run(
        ws, monkeypatch, tmp_path):  # noqa: F811
    marauder = ws.board("COM7", "marauder")
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.save_macro(Macro("two", steps=[MacroStep("scanap"), MacroStep("scansta")]))
    ws.start(macro_recorder=recorder)
    ended, answers = [], []
    request = threading.Thread(target=lambda: answers.append(stop_all(ws)))
    emit = ws.sio.emit

    def emitted(event, data=None, *args, **kwargs):
        if event == "macro_progress" and data["step"] == 1:
            # The run holds the port: STOP ALL comes while the step is shown, stops the run,
            # and writes its line once the run lets the port go.
            request.start()
            deadline = time.monotonic() + WAIT
            while not recorder.stop_asked:
                assert time.monotonic() < deadline
                time.sleep(0.01)
        if event == "macro_done":
            ended.append(data)
        return emit(event, data, *args, **kwargs)
    monkeypatch.setattr(ws.sio, "emit", emitted)

    assert ws.post("/api/macros/run", {"name": "two", "port": "COM7"}).status_code == 202
    deadline = time.monotonic() + WAIT
    while not ended or marauder.wire[-1:] != ["stopscan\n"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    request.join(WAIT)

    assert answers[0].get_json()["macro_stopped"] is True
    assert marauder.wire == ["scanap\n", "stopscan\n"]
    assert ended[0]["success"] is False and "Stopped at step 2/2" in ended[0]["message"]


# Work asked for before STOP ALL that had not started yet does not start after it.

@pytest.mark.parametrize("calls", [1, 2], ids=["as the route resolves the macro",
                                               "as the recorder resolves the macro"])
def test_a_macro_being_prepared_when_stop_all_comes_is_not_played(
        ws, monkeypatch, tmp_path, calls):  # noqa: F811
    from src.core import macro_recorder as recorder_module
    marauder = ws.board("COM7", "marauder")
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.save_macro(Macro("one", steps=[MacroStep("scanap")]))
    ws.start(macro_recorder=recorder)
    resolve, stops, seen = recorder_module.resolve_macro, [], []

    def resolving(macro, variables):
        # The route resolves the macro first, then the recorder again as it prepares to play.
        seen.append(macro.name)
        if len(seen) == calls:
            stop = threading.Thread(target=lambda: stops.append(stop_all(ws)))
            stop.start()
            stop.join(WAIT)
        return resolve(macro, variables)
    monkeypatch.setattr(recorder_module, "resolve_macro", resolving)

    answer = ws.post("/api/macros/run", {"name": "one", "port": "COM7"})

    assert stops[0].status_code == 200
    assert answer.status_code == 409
    assert answer.get_json() == {"error": recorder_module.STOPPED_BEFORE_START}
    assert marauder.wire == ["stopscan\n"] and not recorder.is_playing
    # The next run, asked for after STOP ALL, plays.
    monkeypatch.setattr(recorder_module, "resolve_macro", resolve)
    assert ws.post("/api/macros/run", {"name": "one", "port": "COM7"}).status_code == 202
    deadline = time.monotonic() + WAIT
    while marauder.wire != ["stopscan\n", "scanap\n"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_a_macro_stopped_as_it_is_prepared_is_not_played_by_any_caller(tmp_path, monkeypatch):
    from src.core import macro_recorder as recorder_module
    recorder, sent, ends = MacroRecorder(macros_dir=tmp_path), [], []
    resolve = recorder_module.resolve_macro

    def resolving(macro, variables):
        recorder.stop_playback()  # STOP ALL, as the recorder resolves the macro's values
        return resolve(macro, variables)
    monkeypatch.setattr(recorder_module, "resolve_macro", resolving)

    started = recorder.play(Macro("one", steps=[MacroStep("scanap")]), sent.append,
                            complete_callback=lambda ok, said: ends.append((ok, said)), **NO_BOARD)

    assert started is False and sent == [] and not recorder.is_playing
    assert ends == [(False, recorder_module.STOPPED_BEFORE_START)]


def test_each_playback_keeps_its_own_stop(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    first = recorder.admit()
    ended = threading.Event()
    assert recorder.play(Macro("waits", steps=[MacroStep("help"), MacroStep("info", delay_ms=60_000)]),
                         lambda _line: None, complete_callback=lambda ok, said: ended.set(),
                         playback=first, **NO_BOARD)
    recorder.stop_playback()
    assert ended.wait(WAIT)
    deadline = time.monotonic() + WAIT
    while recorder.is_playing:
        assert time.monotonic() < deadline
        time.sleep(0.01)

    second, sent = recorder.admit(), []
    assert recorder.play(Macro("next", steps=[MacroStep("scanap"), MacroStep("info", delay_ms=60_000)]),
                         sent.append, playback=second, **NO_BOARD)

    # The run that was stopped stays stopped; the one asked for later is not.
    assert first.stop_asked and not second.stop_asked
    recorder.stop_playback()
    assert second.stop_asked


class Provider:
    """An upload service that answers each file with *answer* and keeps what it was sent. Its
    eligibility check calls *during*, as a STOP ALL that comes while a file is queued."""

    label = "Fake"

    def __init__(self, answer="done", during=None):
        self.answer, self.during, self.sent = answer, during, []
        self.checks = 0
        self.checking = None

    def describe(self):
        return {"label": self.label, "configured": True, "key": ""}

    def eligible(self, file):
        if self.during is not None:
            self.during(file)
        return {"eligible": True, "reason": ""}

    def send(self, file, *, progress=None):
        self.sent.append(file.name)
        return {"state": self.answer, "detail": "", "ref": ""}

    def test_key(self):
        self.checks += 1
        if self.checking is not None:
            self.checking()
        return {"ok": True}


def fake_queue(tmp_path, provider, *, automatic=False):
    from src.core.uploads.ledger import Ledger
    from src.core.uploads.queue import UploadQueue
    load = lambda: {"uploads": {"auto_upload": automatic}}  # noqa: E731
    return UploadQueue(Ledger(tmp_path / "ledger.json"), load, None, {"fake": provider})


def stop_field_once(queue, *, at):
    """STOP ALL through the field services, completed while the file named *at* is checked."""
    told = []

    def during(file):
        if file.name == at and not told:
            ctx = context(uploads=queue)
            told.append(ctx.ask_to_stop())
            settle(ctx)
    return during


@pytest.mark.parametrize("names, at", [
    (["a.wigle.csv"], "a.wigle.csv"),
    (["a.wigle.csv", "b.wigle.csv"], "b.wigle.csv"),
], ids=["as the file is checked", "between two files of a batch"])
@pytest.mark.parametrize("automatic", [False, True], ids=["queued", "offered"])
def test_an_upload_being_queued_when_stop_all_comes_does_not_leave(tmp_path, names, at, automatic):
    provider = Provider()
    queue = fake_queue(tmp_path, provider, automatic=automatic)
    provider.during = stop_field_once(queue, at=at)
    files = [survey(tmp_path, name, CSV + name.encode() + b"\n") for name in names]
    try:
        if automatic:
            answer = queue.offer(files)
        else:
            answer = queue.enqueue(files, ["fake"], user="ace", confirmed=True)
        assert queue.wait_idle(WAIT)

        assert provider.sent == []
        assert answer["queued"] == 0 and answer["stopped"] is True
        assert at in {row["file"] for row in answer["skipped"]}
        assert not queue.state()["running"]
        # A key check after the stop sends nothing either.
        queue.test("fake")
        assert queue.wait_idle(WAIT) and provider.sent == []
        # Queued again and confirmed after STOP ALL, the files go.
        provider.during = None
        queue.enqueue(files, ["fake"], user="ace", confirmed=True)
        assert queue.wait_idle(WAIT)
        assert sorted(provider.sent) == names
    finally:
        queue.close()


def test_a_drive_stopped_as_stop_all_comes_does_not_upload_its_files(field, tmp_path):  # noqa: F811
    """A person's Stop (keep) on a drive, with automatic uploads on, is still finishing the drive
    when STOP ALL comes. The upload it would offer was asked for before the stop: it does not
    leave, and the drive says it was stopped."""
    from src.core.field.geo import Fix
    provider = Provider()
    queue = fake_queue(tmp_path, provider, automatic=True)
    field.services["uploads"] = queue
    field.services["position"] = SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True},
    )
    drive = field.drive
    session = drive.start({"sources": ["boards"]})
    observe, = field.observers
    observe(SimpleNamespace(event_type="ap_found", data={"bssid": "02:00:00:00:00:AB", "rssi": -50}),
            "board")
    ctx = context(uploads=queue, drive=drive)
    active = drive._active
    finish = active.finish

    def finishing(keep):
        # STOP ALL tells each service on its own thread. The queue's stop completes now; the
        # drive's waits for this Stop, which holds the drive, to end.
        ctx.ask_to_stop()
        for thread in list(ctx._stopping.get("uploads", ())):
            thread.join(WAIT)
        return finish(keep)
    active.finish = finishing
    try:
        saved = drive.stop(session.id, keep=True)
        settle(ctx)
        assert queue.wait_idle(WAIT)

        assert saved.state == "stopped"
        assert provider.sent == []
        uploads = drive.state()["uploads"]
        assert uploads["queued"] == 0 and uploads["stopped"] is True
        assert not queue.state()["running"]
        # Queued again and confirmed after STOP ALL, the drive's file goes.
        assert uploads["files"]
        queue.enqueue(store_exports(field, session.id), ["fake"], user="ace", confirmed=True)
        assert queue.wait_idle(WAIT) and provider.sent
    finally:
        queue.close()


def store_exports(field, session_id):  # noqa: F811
    folder = field.service("drive_store").session_dir(session_id) / "exports"
    return [{"path": path, "key": f"{session_id}/{path.name}"} for path in sorted(folder.iterdir())]


@contextmanager
def during_call(function, action, event="call"):
    """Interrupt the request thread once, leaving the real call and its result intact."""
    previous = sys.getprofile()
    fired = False

    def interrupt(frame, what, arg):
        nonlocal fired
        if not fired and what == event and frame.f_code is function.__code__:
            fired = True
            action()

    sys.setprofile(interrupt)
    try:
        yield
    finally:
        sys.setprofile(previous)
    assert fired


def stop_uploads(workspace, ctx):
    responses = []
    stop = threading.Thread(target=lambda: responses.append(stop_all(workspace)))
    stop.start()
    stop.join(WAIT)
    assert responses and responses[0].status_code == 200
    for thread in ctx._stopping["uploads"]:
        thread.join(WAIT)
        assert not thread.is_alive()


@pytest.fixture
def sharing(ws, mine, tmp_path):  # noqa: F811
    from src.core.uploads.ledger import Ledger
    from src.core.uploads.queue import UploadQueue

    ws.board()
    ws.start(host_shell_loopback=True)
    provider = Provider()
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {"wigle": provider})
    ctx = mine(uploads=queue)
    ctx._attempted.add("uploads")
    selection = {"files": [str(survey(tmp_path))], "services": ["wigle"], "confirm": True}
    yield ctx, queue, provider, selection
    queue.close()


@pytest.mark.parametrize("service, kind, size", [
    ("wardrift", "aircraft", 5000), ("wardrift", "mesh", 100), ("wdgwars", "mesh", 1000),
])
@pytest.mark.parametrize("point, completed", [
    ("preparing", 0), ("first", 1), ("between", 1), ("second", 2), ("last", 3), ("reconfirmed", 1),
])
def test_stop_all_allows_only_the_current_upload_batch_to_finish(
        ws, sharing, tmp_path, service, kind, size, point, completed):  # noqa: F811
    from src.core import wardrive_upload
    from src.core.uploads.queue import ServiceProvider
    from tests.test_uploads_core import mesh_file, node, settings
    from tests.test_wardrift import provider

    ctx, queue, _, _ = sharing
    count = 12000 if kind == "aircraft" else 2 * size + 5
    if kind == "aircraft":
        rows = [{"hex": f"{i:06x}", "seen": 1} for i in range(count)]
        data = json.dumps({"now": time.time(), "aircraft": rows}).encode()
        path = survey(tmp_path, "trip.aircraft.json.gz", gzip.compress(data))
    else:
        path = mesh_file(tmp_path, [node(f"{i:08x}", last_seen=1767225600) for i in range(count)])
    batches = []
    paused, resume = threading.Event(), threading.Event()

    def transport(method, url, headers, body, timeout):
        if kind == "aircraft":
            rows = json.loads(gzip.decompress(body))["aircraft"]
            ids = [int(row["hex"], 16) for row in rows]
            answer = {"item_count": len(ids)}
        else:
            envelope = json.loads(body)
            if service == "wardrift":
                rows = envelope["nodes"]
                answer = {"ok": True, "batch_id": envelope["batch_id"], "receipt_id": "receipt"}
            else:
                rows = json.loads(base64.b64decode(envelope["data"]))["meshcore_nodes"]
                answer = {"meshcore_imported": len(rows)}
            ids = [int(row["node_id"], 16) for row in rows]
        batches.append(ids)
        if point in ("first", "second", "last", "reconfirmed") and len(batches) == completed:
            paused.set()
            resume.wait(WAIT)
        return 200, json.dumps(answer)

    if service == "wardrift":
        client, _ = provider(transport)
        target, event = client._post, "call"
    else:
        client = ServiceProvider(service, settings(), transport=transport)
        target, event = wardrive_upload.wdgwars_mesh_body, "return"
    queue._providers[service] = client

    def preparing(frame, what, arg):
        if what == event and frame.f_code is target.__code__ and len(batches) == completed:
            paused.set()
            resume.wait(WAIT)

    url = "/api/uploads/queue"
    data = {"files": [str(path)], "services": [service], "confirm": True}
    previous = threading.getprofile()
    if point in ("preparing", "between"):
        threading.setprofile(preparing)
    try:
        assert ws.post(url, data).json["queued"] == 1
        assert paused.wait(WAIT)
        stop_uploads(ws, ctx)
        if point == "reconfirmed":
            assert ws.post(url, data).json["queued"] == 1
    finally:
        threading.setprofile(previous)
        resume.set()
    assert queue.wait_idle(WAIT)
    if completed < 3 and point != "reconfirmed":
        assert len(batches) == completed
        entry = ws.client.get("/api/uploads/ledger").json["entries"][path.name][service]
        assert entry["state"] == "retry" and entry["sent"] == completed * size
        assert ws.post("/api/uploads/retry", {}).json["reopened"] == 0
        assert ws.post(url, {**data, "confirm": False}).status_code == 409
        assert queue.wait_idle(WAIT) and len(batches) == completed
        assert ws.post(url, data).json["queued"] == 1
        assert queue.wait_idle(WAIT)
    assert len(batches) == 3
    assert [i for batch in batches for i in batch] == list(range(count))
    final = ws.client.get("/api/uploads/ledger").json["entries"][path.name][service]
    assert final["state"] == "done" and final["sent"] == count


@pytest.mark.parametrize("status", [404, 405])
def test_stop_all_prevents_an_upload_to_the_fallback_address(ws, sharing, status):  # noqa: F811
    from src.core.uploads.queue import ServiceProvider
    from tests.test_uploads_core import settings

    ctx, queue, _, selection = sharing
    addresses = []
    started, resume = threading.Event(), threading.Event()

    def transport(method, url, headers, body, timeout):
        addresses.append(url)
        if len(addresses) == 1:
            started.set()
            resume.wait(WAIT)
            return status, "{}"
        return 200, '{"ok":true}'

    queue._providers["wdgwars"] = ServiceProvider("wdgwars", settings(), transport=transport)
    selection["services"] = ["wdgwars"]
    try:
        assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
        assert started.wait(WAIT)
        stop_uploads(ws, ctx)
    finally:
        resume.set()
    assert queue.wait_idle(WAIT) and len(addresses) == 1
    assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
    assert queue.wait_idle(WAIT) and addresses == [addresses[0]] * 2


@pytest.mark.parametrize("point", ["before", "parsed", "handler"])
def test_stop_all_prevents_an_earlier_upload_key_check_from_calling_the_service(
        ws, sharing, point):  # noqa: F811
    ctx, queue, provider, _ = sharing
    url = "/api/uploads/test"
    target = queue.test if point == "handler" else ws.app.request_class.get_json
    with during_call(target, lambda: stop_uploads(ws, ctx), "return" if point == "parsed" else "call"):
        response = ws.post(url, {"service": "wigle"})
    assert provider.checks == 0
    assert response.status_code == 409 and "STOP ALL" in response.json["error"]
    result = response.json["wigle"]
    assert result["stopped"] and not result["ok"]
    assert ws.post(url, {"service": "wigle"}).json["wigle"]["ok"]
    assert provider.checks == 1


def test_stop_all_between_upload_key_checks_skips_remaining_services(ws, sharing):  # noqa: F811
    ctx, queue, first, _ = sharing
    second = Provider()
    queue._providers["wdgwars"] = second
    with during_call(first.test_key, lambda: stop_uploads(ws, ctx), "return"):
        results = queue.test()
    assert (first.checks, second.checks) == (1, 0)
    assert results["wdgwars"]["stopped"] and not results["wdgwars"]["ok"]


@pytest.mark.parametrize("point", ["start", "checking", "reply"])
def test_upload_key_check_overtaken_by_stop_all_reports_no_success(
        ws, sharing, point):  # noqa: F811
    ctx, queue, provider, selection = sharing
    provider.answer = "auth"
    assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
    assert queue.wait_idle(WAIT)
    assert queue.state()["services"]["wigle"]["blocked"]
    url = "/api/uploads/test"
    data = {"service": "wigle"}

    def interrupt():
        stop_uploads(ws, ctx)

    if point == "checking":
        provider.checking = interrupt
        response = ws.post(url, data)
        provider.checking = None
    else:
        with during_call(provider.test_key, interrupt, "call" if point == "start" else "return"):
            response = ws.post(url, data)
    assert provider.checks == 1
    answer = response.json["wigle"]
    assert not answer["ok"] and answer["stopped"]
    assert response.status_code == 409 and "STOP ALL" in response.json["error"]
    state = queue.state()["services"]["wigle"]
    assert state["blocked"] and state["test"] and state["test"]["stopped"]
    assert ws.post(url, data).json["wigle"]["ok"]
    assert not queue.state()["services"]["wigle"]["blocked"]
    assert queue.wait_idle(WAIT) and len(provider.sent) == 1


@pytest.mark.parametrize("point", ["parsing", "checking", "reply"])
def test_stopped_upload_key_check_survives_share_refreshes(ws, sharing, point):  # noqa: F811
    ctx, queue, provider, selection = sharing
    url = "/api/uploads/test"
    data = {"service": "wigle"}

    def refresh():
        return ws.client.get("/api/uploads/state").json["services"]["wigle"]

    assert ws.post(url, data).json["wigle"]["ok"]
    assert queue.wait_idle(WAIT)
    provider.answer = "auth"
    assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
    assert queue.wait_idle(WAIT) and refresh()["blocked"]
    assert "blocked" in refresh()["test"]["detail"]
    target = ws.app.request_class.get_json if point == "parsing" else provider.test_key
    with during_call(target, lambda: stop_uploads(ws, ctx), "return" if point == "reply" else "call"):
        response = ws.post(url, data)
    assert response.status_code == 409
    for _ in range(2):
        state = refresh()
        assert state["blocked"] and not state["test"]["ok"]
        assert state["test"]["stopped"] and response.json["error"] in state["test"]["detail"]
        assert "blocked" in state["test"]["detail"]
    assert ws.post(url, data).json["wigle"]["ok"]
    state = refresh()
    assert not state["blocked"] and state["test"]["ok"]
    assert "blocked" not in state["test"]["detail"] and "STOP ALL" not in state["test"]["detail"]
    assert queue.wait_idle(WAIT) and len(provider.sent) == 1


def test_late_stopped_upload_key_check_keeps_the_newer_answer(ws, sharing):  # noqa: F811
    ctx, queue, provider, _ = sharing
    url = "/api/uploads/test"
    data = {"service": "wigle"}

    def check_again():
        stop_uploads(ws, ctx)
        assert ws.post(url, data).json["wigle"]["ok"]

    with during_call(provider.test_key, check_again, "return"):
        assert ws.post(url, data).status_code == 409
    latest = ws.client.get("/api/uploads/state").json["services"]["wigle"]["test"]
    assert latest["ok"] and not latest.get("stopped")
    assert queue.wait_idle(WAIT)


@pytest.mark.parametrize("point", ["selected", "hashing", "hashed", "prepared", "reselected"])
def test_stop_all_before_the_worker_sends_an_upload(
        ws, sharing, tmp_path, point):  # noqa: F811
    import hashlib
    from dataclasses import replace

    from src.core.uploads.queue import _digest

    ctx, queue, provider, selection = sharing
    paused, resume = threading.Event(), threading.Event()
    target, event = {
        "selected": (queue._send, "call"),
        "hashing": (hashlib.file_digest, "call"),
        "hashed": (_digest, "return"),
        "prepared": (replace, "return"),
        "reselected": (_digest, "return"),
    }[point]

    def pause_worker(frame, what, arg):
        if what != event or frame.f_code is not target.__code__ or paused.is_set():
            return
        if target is replace and frame.f_back.f_code is not queue._send.__code__:
            return
        if threading.current_thread().name == "upload-queue":
            paused.set()
            resume.wait(WAIT)

    url = "/api/uploads/queue"
    previous = threading.getprofile()
    threading.setprofile(pause_worker)
    try:
        assert ws.post(url, selection).json["queued"] == 1
        assert paused.wait(WAIT)
        stop_uploads(ws, ctx)
        if point == "reselected":
            path = survey(tmp_path, "fresh.wigle.csv")
            selection["files"] = [{"path": str(path), "key": "drive1.wigle.csv"}]
            assert ws.post(url, selection).json["queued"] == 1
    finally:
        threading.setprofile(previous)
        resume.set()
    assert queue.wait_idle(WAIT)
    if point == "reselected":
        assert provider.sent == ["fresh.wigle.csv"]
    else:
        assert provider.sent == []
        assert queue.state()["waiting_files"][0]["ready"] is False
        assert ws.post(url, selection).json["queued"] == 1
        assert queue.wait_idle(WAIT) and provider.sent == ["drive1.wigle.csv"]


def test_stop_all_takes_effect_before_upload_cleanup_runs(ws, sharing):  # noqa: F811
    ctx, queue, provider, selection = sharing
    cleanup, release = threading.Event(), threading.Event()

    def delay_cleanup(frame, what, arg):
        if (what == "call" and frame.f_code is ctx._cancel_one.__code__
                and threading.current_thread().name == "stop-uploads"):
            cleanup.set()
            release.wait(WAIT)

    def stop_before_send():
        assert stop_all(ws).status_code == 200
        assert cleanup.wait(WAIT)

    previous = threading.getprofile()
    threading.setprofile(delay_cleanup)
    try:
        with during_call(queue.enqueue, stop_before_send):
            ws.post("/api/uploads/queue", selection)
        assert queue.wait_idle(WAIT) and provider.sent == []
        assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
        assert queue.wait_idle(WAIT) and provider.sent == ["drive1.wigle.csv"]
    finally:
        threading.setprofile(previous)
        release.set()
        settle(ctx)


@pytest.mark.parametrize("point", ["body", "path", "configured", "reading", "prepared", "no_queue"])
def test_direct_wardrive_upload_stays_local_when_stop_all_precedes_contact(
        ws, tmp_path, monkeypatch, point):  # noqa: F811
    import io
    import urllib.request

    from src.config import settings
    from src.core import local_paths, wardrive_upload

    sent = []

    def transport(request, **kwargs):
        sent.append(request.data)
        return io.BytesIO(b'{"success":true,"transid":"receipt"}')

    monkeypatch.setattr(urllib.request, "urlopen", transport)
    ws.board()
    ws.start(host_shell_loopback=True)
    ctx = ws.app.extensions["cc_field"]
    if point != "no_queue":
        assert ctx.service("uploads") is not None
    load = settings.load_settings
    monkeypatch.setattr(settings, "load_settings", lambda: {
        **load(), "uploads": {"wigle_token": "synthetic"},
    })
    target = {
        "body": ws.app.request_class.get_json,
        "path": local_paths.refusal,
        "configured": wardrive_upload.is_configured,
        "reading": wardrive_upload.upload_csv,
        "prepared": urllib.request.Request.__init__,
        "no_queue": wardrive_upload.build_multipart,
    }[point]
    url = "/api/wardrive/upload"
    data = {"path": str(survey(tmp_path)), "donate": True}

    def interrupt():
        assert stop_all(ws).status_code == 200
        settle(ctx)

    with during_call(target, interrupt, "call" if point == "reading" else "return"):
        response = ws.post(url, data)
    assert sent == []
    assert response.status_code == 409 and response.json["stopped"] and not response.json["ok"]
    if point == "no_queue":
        assert "uploads" not in ctx._services
    assert ws.post(url, data).json["transid"] == "receipt"
    assert len(sent) == 1 and b"donate" in sent[0]


@pytest.mark.parametrize("point", ["csrf", "parsed", "selected", "eligible"])
def test_manual_upload_stopped_during_request_stays_local(ws, sharing, point):  # noqa: F811
    ctx, queue, provider, selection = sharing
    parse = ws.app.request_class.get_json
    target = {"csrf": parse, "parsed": parse, "selected": queue.enqueue,
              "eligible": provider.eligible}[point]
    url = "/api/uploads/queue"
    event = "return" if point == "parsed" else "call"
    with during_call(target, lambda: stop_uploads(ws, ctx), event):
        if point == "csrf":
            response = ws.client.post(url, json={**selection, "_csrf": "tok"})
        else:
            response = ws.post(url, selection)
    assert response.status_code == 200
    assert queue.wait_idle(WAIT) and provider.sent == []
    assert response.json["queued"] == 0 and response.json["stopped"]
    assert ws.post(url, {**selection, "confirm": False}).status_code == 409
    assert ws.post(url, selection).json["queued"] == 1
    assert queue.wait_idle(WAIT) and len(provider.sent) == 1


@pytest.mark.parametrize("endpoint, point", [
    ("retry", "before"), ("retry", "parsed"), ("retry", "handler"),
    ("test", "before"), ("test", "parsed"), ("test", "handler"), ("test", "result"),
])
def test_old_upload_request_cannot_restart_a_new_selection(
        ws, sharing, endpoint, point):  # noqa: F811
    ctx, queue, provider, selection = sharing
    provider.answer = "rejected" if endpoint == "retry" else "auth"

    def select_after_stop():
        stop_uploads(ws, ctx)
        result = ws.post("/api/uploads/queue", selection)
        assert result.json["queued"] == (0 if endpoint == "retry" else 1)
        assert queue.wait_idle(WAIT)

    if endpoint == "retry":
        assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
        assert queue.wait_idle(WAIT)
    target = getattr(queue, endpoint) if point == "handler" else ws.app.request_class.get_json
    if point == "result":
        target = provider.test_key
    url = f"/api/uploads/{endpoint}"
    data = {} if endpoint == "retry" else {"service": "wigle"}
    event = "return" if point in ("parsed", "result") else "call"
    with during_call(target, select_after_stop, event):
        response = ws.post(url, data)
    assert queue.wait_idle(WAIT) and len(provider.sent) == 1
    if endpoint == "retry":
        assert response.status_code == 200 and response.json["reopened"] == 0
    else:
        assert response.status_code == 409 and response.json["wigle"]["stopped"]
        assert queue.state()["services"]["wigle"]["blocked"]
    provider.answer = "done"
    assert ws.post(url, data).status_code == 200
    assert queue.wait_idle(WAIT) and len(provider.sent) == 2


def test_stop_all_before_the_first_upload_queue_exists(ws, mine, tmp_path):  # noqa: F811
    from src.core.uploads.ledger import Ledger
    from src.core.uploads.queue import UploadQueue
    from src.ui.web import gate_api

    ws.board()
    ws.start(host_shell_loopback=True)
    provider = Provider()
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {"wigle": provider})
    ctx = ws.app.extensions["cc_field"]

    def first_use():
        assert "uploads" not in ctx._services
        assert stop_all(ws).status_code == 200
        mine(uploads=queue)
        ctx._attempted.add("uploads")

    selection = {"files": [str(survey(tmp_path))], "services": ["wigle"], "confirm": True}
    try:
        with during_call(gate_api.asked_here, first_use):
            response = ws.post("/api/uploads/queue", selection)
        assert queue.wait_idle(WAIT) and provider.sent == []
        assert response.json["stopped"]
        assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
        assert queue.wait_idle(WAIT) and len(provider.sent) == 1
    finally:
        queue.close()


@pytest.mark.parametrize("point", ["before", "hashing", "after", "reselect", "settled", "refused_again"])
def test_upload_retry_leaves_a_new_selection_or_result_untouched(
        ws, sharing, point):  # noqa: F811
    import hashlib

    from src.core.uploads.queue import _digest

    ctx, queue, provider, selection = sharing
    provider.answer = "rejected"
    assert ws.post("/api/uploads/queue", selection).json["queued"] == 1
    assert queue.wait_idle(WAIT) and len(provider.sent) == 1
    key = provider.sent[0]
    retry = "/api/uploads/retry"
    if point != "refused_again":
        provider.answer = "done"
    another_retry = point in ("settled", "refused_again")

    def change_job():
        if another_retry:
            assert ws.post(retry, {"file_key": key}).json["reopened"] == 1
            assert queue.wait_idle(WAIT) and len(provider.sent) == 2
            return
        if point != "reselect":
            stop_uploads(ws, ctx)
        selected = ws.post("/api/uploads/queue", selection).json
        assert selected["queued"] == 0 and "retry" in selected["skipped"][0]["reason"]

    target = {"before": queue._ledger.get, "hashing": hashlib.file_digest}.get(point, _digest)
    event = "call" if point == "hashing" else "return"
    with during_call(target, change_job, event):
        response = ws.post(retry, {"file_key": key})
    assert queue.wait_idle(WAIT)
    assert ws.post("/api/uploads/test", {"service": "wigle"}).json["wigle"]["ok"]
    assert queue.wait_idle(WAIT)
    sends = 2 if another_retry else 1
    assert len(provider.sent) == sends
    assert response.json["reopened"] == 0
    entry = ws.client.get("/api/uploads/ledger").json["entries"][key]["wigle"]
    assert entry["state"] == ("done" if point == "settled" else "rejected")
    if point != "settled":
        provider.answer = "done"
        assert ws.post(retry, {"file_key": key}).json["reopened"] == 1
        assert queue.wait_idle(WAIT) and len(provider.sent) == sends + 1


@pytest.mark.parametrize("point", ["body", "admission", "finish", "offer"])
def test_drive_stop_request_keeps_its_export_after_stop_all(
        ws, mine, field, tmp_path, point):  # noqa: F811
    from src.core.field.geo import Fix
    from src.ui.web import drive_api

    ws.board()
    ws.start(host_shell_loopback=True)
    provider = Provider()
    queue = fake_queue(tmp_path, provider, automatic=True)
    field.services.update(uploads=queue, position=SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True},
    ))
    drive = field.drive
    ctx = mine(uploads=queue, drive=drive, drive_store=field.service("drive_store"))
    ctx._attempted.update(("uploads", "drive", "drive_store"))

    try:
        session = ws.post("/api/drive/sessions", {"sources": ["boards"]}).json
        observe, = field.observers
        observe(SimpleNamespace(event_type="ap_found", data={"bssid": "02:00:00:00:00:AB",
                                                            "rssi": -50}), "board")
        target = {"body": drive_api._body, "admission": drive._uploads.admit,
                  "finish": drive._active.finish, "offer": queue.offer}[point]
        # The queue stop can finish while the drive stop waits for the person saving it.
        with drive._lock, during_call(target, lambda: stop_uploads(ws, ctx)):
            saved = ws.post(f"/api/drive/sessions/{session['id']}/stop", {"keep": True})
        settle(ctx)
        assert saved.status_code == 200 and saved.json["state"] == "stopped"
        assert queue.wait_idle(WAIT)
        assert store_exports(field, session["id"])
        assert provider.sent == []
        uploads = drive.state()["uploads"]
        assert uploads["stopped"] and uploads["queued"] == 0
    finally:
        queue.close()


def test_an_upload_whose_bytes_are_hashed_as_stop_all_comes_does_not_leave(tmp_path, monkeypatch):
    from src.core.uploads import queue as Q
    provider = Provider()
    queue = fake_queue(tmp_path, provider)
    digest = Q._digest

    def hashing(path):
        queue.cancel_all()  # STOP ALL, as the file's bytes are hashed
        return digest(path)
    monkeypatch.setattr(Q, "_digest", hashing)
    try:
        answer = queue.enqueue([survey(tmp_path, "a.wigle.csv", CSV)], ["fake"], user="ace",
                               confirmed=True)
        assert queue.wait_idle(WAIT)
        assert answer["queued"] == 0 and provider.sent == []
    finally:
        queue.close()


def refused_then_stopped(tmp_path, automatic=False):
    """A queue whose service refused a file, then STOP ALL: the file is no longer held."""
    provider = Provider(answer="rejected")
    queue = fake_queue(tmp_path, provider, automatic=automatic)
    file = survey(tmp_path, "a.wigle.csv", CSV)
    queue.enqueue([file], ["fake"], user="ace", confirmed=True)
    assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"]
    ctx = context(uploads=queue)
    ctx.ask_to_stop()
    settle(ctx)
    return provider, queue, file


def test_a_refused_upload_chosen_again_after_stop_all_can_be_retried(tmp_path):
    provider, queue, file = refused_then_stopped(tmp_path)
    try:
        # A retry of everything and a key check leave the file STOP ALL let go of alone.
        assert queue.retry()["reopened"] == 0
        queue.test("fake")
        assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"]

        # Chosen again and confirmed, the same bytes are held for a retry; nothing goes yet.
        provider.answer = "done"
        answer = queue.enqueue([file], ["fake"], user="ace", confirmed=True)
        assert answer == {"queued": 0, "skipped": [
            {"file": "a.wigle.csv", "service": "fake",
             "reason": "Refused before. Use retry to send it again"}]}
        assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"]

        assert queue.retry()["reopened"] == 1
        assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"] * 2
    finally:
        queue.close()


def test_a_refused_upload_chosen_again_is_retried_only_with_the_same_bytes(tmp_path):
    provider, queue, file = refused_then_stopped(tmp_path)
    try:
        queue.enqueue([file], ["fake"], user="ace", confirmed=True)
        file.write_bytes(OTHER_CSV)  # changed after it was chosen again

        assert queue.retry()["reopened"] == 0
        assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"]
    finally:
        queue.close()


def test_an_automatic_offer_does_not_take_back_a_refused_upload(tmp_path):
    provider, queue, file = refused_then_stopped(tmp_path, automatic=True)
    try:
        assert queue.offer([file])["queued"] == 0
        assert queue.retry()["reopened"] == 0
        assert queue.wait_idle(WAIT) and provider.sent == ["a.wigle.csv"]
    finally:
        queue.close()
