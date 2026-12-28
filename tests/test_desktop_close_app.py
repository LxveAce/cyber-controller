"""The desktop runtime wires its close hold to the live web work tracker."""

import sys
import threading

import pytest
from test_web_close_path import desktop as desktop_fixture  # noqa: F401
from test_web_close_path import isolated_auth  # noqa: F401

from src.core import tool_process
from src.core.os_work import _Job
from src.ui.web import field_wiring

SLOW_TOOL = """import time
for block in range(20):
    print("wrote block", block, flush=True)
    time.sleep(0.1)
print("all written", flush=True)
"""


class SlowFlash:
    """A flash whose tool is a real child process, held short of its write until ``write``."""

    def __init__(self, live, port="COM_LATE"):
        self.engine, self.port = live.engine, port
        self.lines, self.code = [], None
        self.reserved, self.go, self.writing = (threading.Event() for _ in range(3))
        self.release = live.app.extensions["cc_runtime_work"].reserve(
            "flash", must_finish=True, kind="flash", target=port)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        assert self.reserved.wait(5)

    def run(self):
        try:
            with self.engine._port_guard(self.port, "flash"):
                self.reserved.set()
                self.go.wait(20)
                mark = self.engine._writing()
                if mark is not None:
                    self.code = tool_process.run(
                        tool_process.Command([sys.executable, "-c", SLOW_TOOL], mark), self.said,
                        echo="flash", name="tool", silence=20)
        finally:
            self.release()

    def said(self, line):
        self.lines.append(str(line))
        if "wrote block" in line:
            self.writing.set()

    def write(self):
        self.go.set()
        assert self.writing.wait(10)


def end_reviewed(live, work):
    answer = live.post("/api/desktop-close/end-now", {"confirm": "end-this-work", "work": work})
    assert answer.status_code == 200 and answer.json["may_close"]


@pytest.mark.parametrize("began", ["after the last status", "while the close begins", "new job"])
def test_end_lets_a_write_finish_that_began_after_the_review(request, monkeypatch, began):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    held = live.app.extensions["cc_runtime_work"].reserve(
        "erase", must_finish=True, kind="erase", target="board A")
    try:
        flash = None if began == "new job" else SlowFlash(live)
        assert live.post(path + "request", {}).json["requested"]
        work = live.post(path + "status", {}).json["work"]
        assert [(row["target"], row["phase"]) for row in work] == [
            ("board A", "unknown")] + ([] if flash is None else [("COM_LATE", "reading")])
        if began == "while the close begins":
            stop_all = field_wiring.FieldContext.stop_all

            def slow_stop(context):
                flash.write()
                return stop_all(context)

            monkeypatch.setattr(field_wiring.FieldContext, "stop_all", slow_stop)
        else:
            flash = flash or SlowFlash(live)
            flash.write()
        end_reviewed(live, work)
    finally:
        held()
    live.server.close()
    assert flash.lines[-1] == "all written" and flash.code == 0


def test_end_stops_a_reviewed_write_and_a_job_that_has_not_begun_to_write(request):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    writing, reading = SlowFlash(live), SlowFlash(live, "COM_READING")
    writing.write()
    assert live.post(path + "request", {}).json["requested"]
    end_reviewed(live, live.post(path + "status", {}).json["work"])
    reading.go.set()
    for job in (writing, reading):
        job.thread.join(10)
        assert not job.thread.is_alive()
    assert writing.code == tool_process.CANCELLED and "all written" not in writing.lines
    assert reading.code is None and reading.lines == []


@pytest.mark.parametrize("work", [None, "COM_LATE", [None, "x", {"phase": "writing"},
                                  {"kind": [], "target": {}, "phase": "writing"}]])
def test_end_cuts_no_write_when_the_reviewed_rows_cannot_be_read(request, work):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    with live.engine._port_guard("COM_LATE", "flash"):
        assert live.engine._writing()
        end_reviewed(live, work)
        assert not live.engine._busy_ports["COM_LATE"].stop.is_set()


@pytest.mark.parametrize("action", ["request", "when-safe", "end-now"])
def test_close_cannot_be_started_through_a_relay(request, action):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    hold.on_safe(lambda: None)
    client = live.app.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True, csrf="token", user="local",
                       cred_gen=live.app.extensions["cc_web_credentials"].generation)
    path = "/api/desktop-close/"
    body = {"confirm": "end-this-work"} if action == "end-now" else {}
    assert client.post(path + action, json=body).status_code == 403
    headers = {"X-CSRF-Token": "token", "X-Forwarded-For": "127.0.0.1"}
    assert client.post(path + action, headers=headers, json=body).status_code == 404
    assert not hold.status().requested and not hold.status().may_close
    for verb in ("status", "dismiss"):
        assert client.post(path + verb, headers=headers, json={}).status_code == 200
    # A password sign-in in a second classic tab has no desktop mark.
    del headers["X-Forwarded-For"]
    assert client.post(path + action, headers=headers, json=body).status_code == 200


def test_wait_does_not_interrupt_a_write_and_only_confirmed_end_asks_it_to_stop(request, monkeypatch):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    closed, calls = [], []
    hold.on_safe(lambda: closed.append(True))

    def cannot_stop(port, *, meant=False):
        calls.append((port, meant))
        raise RuntimeError("tool is still running")

    monkeypatch.setattr(live.engine, "cancel", cannot_stop)
    with live.engine._port_guard("board A", "flash"):
        assert live.engine._writing()
        path = "/api/desktop-close/"
        assert live.post(path + "request", {}).json["requested"]
        assert not live.post(path + "dismiss", {}).json["requested"]
        assert live.post(path + "when-safe", {}).json["waiting"]
        assert live.post(path + "status", {}).json["work"][0]["phase"] == "writing"
        assert live.post(path + "end-now", {}).status_code == 400
        assert calls == [] and closed == []
        work = live.post(path + "status", {}).json["work"]
        answer = live.post(path + "end-now", {"confirm": "end-this-work", "work": work}).json
        assert answer["may_close"] and "could not be asked to stop" in answer["error"]
        assert answer["work"][0]["phase"] == "writing"
        assert calls == [("board A", True)] and closed == [True]


def test_desktop_close_route_holds_board_work_then_fences_on_choice(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    closed = threading.Event()
    hold.on_safe(closed.set)
    tracker = live.app.extensions["cc_runtime_work"]
    entered = threading.Event()
    original_close = tracker.close

    def close(timeout, must_finish_timeout=None):
        entered.set()
        return original_close(timeout, must_finish_timeout)

    tracker.close = close
    release = tracker.reserve("erase on board A", must_finish=True,
                              kind="erase", target="board A")
    try:
        answer = hold.request()
        assert not answer.may_close
        assert [(work.kind, work.target) for work in answer.work] == [
            ("erase", "board A")]
        assert live.post("/api/backup", {}).status_code != 503
        response = live.post("/api/desktop-close/when-safe", {})
        assert response.status_code == 200
        assert not response.get_json()["may_close"]
        assert live.post("/api/backup", {}).status_code == 503
        assert entered.wait(5)
        assert not closed.is_set()
    finally:
        release()
    assert closed.wait(5)
    assert hold.status().may_close


def test_desktop_close_route_reports_work_after_the_fence(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    hold.on_safe(lambda: None)
    release = live.app.extensions["cc_runtime_work"].reserve(
        "flash on board B", must_finish=True, kind="flash", target="board B")
    try:
        assert not hold.request().may_close
        assert live.post("/api/desktop-close/when-safe", {}).status_code == 200
        status = live.post("/api/desktop-close/status", {})
        assert status.status_code == 200
        assert status.get_json()["work"][0]["target"] == "board B"
    finally:
        release()


def test_one_live_answer_names_board_erase_and_os_write(request):
    live = request.getfixturevalue("desktop_fixture")()
    tracker = live.app.extensions["cc_runtime_work"]
    os_work = live.app.extensions["cc_os_work"]

    class Scratch:
        def cleanup(self):
            pass

    job = _Job("work", "owner", {"name": "External SSD", "size": 4096,
                                  "identity": "disk"}, "unused", Scratch())
    job.phase = "writing"
    os_work._jobs[job.work_id] = job
    release = tracker.reserve("erase on board A", must_finish=True,
                              kind="erase", target="board A")
    try:
        with live.engine._port_guard("board A", "erase"):
            assert live.engine._writing()
            answer = live.app.extensions["cc_close_hold"].request()
            assert not answer.may_close
            assert {(work.kind, work.target, work.phase) for work in answer.work} == {
                ("erase", "board A", "writing"),
                ("OS image", "External SSD", "writing")}
    finally:
        release()
        del os_work._jobs[job.work_id]


def test_untracked_board_write_still_holds_the_chosen_close(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    closed = threading.Event()
    entered = threading.Event()
    original_wait = live.engine.wait_for_close

    def wait(timeout):
        entered.set()
        return original_wait(timeout)

    live.engine.wait_for_close = wait
    hold.on_safe(closed.set)
    with live.engine._port_guard("board C", "restore"):
        assert live.engine._writing()
        assert not hold.request().may_close
        assert live.post("/api/desktop-close/when-safe", {}).status_code == 200
        assert entered.wait(5)
        assert not closed.is_set()
    assert closed.wait(5)


def test_end_now_route_requires_the_explicit_second_yes(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    hold.on_safe(lambda: None)
    release = live.app.extensions["cc_runtime_work"].reserve(
        "erase on board A", must_finish=True, kind="erase", target="board A")
    try:
        assert not hold.request().may_close
        refused = live.post("/api/desktop-close/end-now", {})
        assert refused.status_code == 400
        assert not hold.status().may_close
        accepted = live.post("/api/desktop-close/end-now", {"confirm": "end-this-work"})
        assert accepted.status_code == 200
        assert accepted.get_json()["may_close"]
    finally:
        release()


def test_end_now_asks_a_board_write_to_stop_as_meant(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    hold.on_safe(lambda: None)
    with live.engine._port_guard("board A", "erase"):
        assert live.engine._writing()
        assert not hold.request().may_close
        end_reviewed(live, live.post("/api/desktop-close/status", {}).json["work"])
        assert live.engine._busy_ports["board A"].stop.is_set()


def test_end_now_reaches_the_window_exit_once_when_a_tool_keeps_its_port(request):
    from src.core.flash_engine import _Work

    live = request.getfixturevalue("desktop_fixture")()
    held = _Work("board A", "erase", "work", 0)
    held.over = True
    held.held.append(type("Tool", (), {"gone": lambda self: False})())
    live.engine._busy_ports["board A"] = held
    hold = live.app.extensions["cc_close_hold"]
    exits = []
    hold.on_safe(lambda: exits.append(True))
    assert not hold.request().may_close
    assert live.post("/api/desktop-close/end-now", {"confirm": "end-this-work"}).status_code == 200
    assert hold.request().may_close
    assert exits == [True]
