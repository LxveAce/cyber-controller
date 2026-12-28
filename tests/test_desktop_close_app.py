"""The desktop runtime wires its close hold to the live web work tracker."""

import sys
import threading
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from test_web_close_path import desktop as desktop_fixture  # noqa: F401
from test_web_close_path import isolated_auth  # noqa: F401

from src.core import cyd_detect, flash_engine, os_work, tool_process
from src.core.os_work import _Job
from src.ui.web import app as webapp
from src.ui.web import field_wiring, server_lifecycle, tool_lines

SLOW_TOOL = """import time
for block in range(20):
    print("wrote block", block, flush=True)
    time.sleep(0.1)
print("all written", flush=True)
"""


class SlowFlash:
    """Board work whose tool is a real child process, held short of its write until ``write``."""

    def __init__(self, live, port="COM_LATE", kind="flash", tracked=True):
        self.engine, self.port, self.kind = live.engine, port, kind
        self.lines, self.code, self.job = [], None, f"late on {port}"
        self.reserved, self.go, self.writing = (threading.Event() for _ in range(3))
        self.release = live.app.extensions["cc_runtime_work"].reserve(
            kind, must_finish=True, kind=kind, target=port,
            job=self.job) if tracked else lambda: None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        assert self.reserved.wait(5)

    def run(self):
        try:
            with self.engine._port_guard(self.port, self.kind, self.job):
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


@pytest.mark.parametrize("kind, port, reported", [
    ("erase", "COM_LATE", False), ("flash", "COM_LATE", False), ("flash", "COM_LATE", True),
    ("erase", "COM_LATE", True), ("flash", "COM_OTHER", True)])
def test_end_never_cuts_the_job_that_came_after_the_reviewed_one(request, kind, port, reported):
    """A job frees its port before its last event is sent, so another can start in between."""
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    with ExitStack() as first:
        release = live.app.extensions["cc_runtime_work"].reserve(
            "flash", must_finish=True, kind="flash", target="COM_LATE", job="first")
        first.callback(release)
        with live.engine._port_guard("COM_LATE", "flash", "first"):
            assert live.engine._writing()
            assert live.post(path + "request", {}).json["requested"]
            work = live.post(path + "status", {}).json["work"]
            assert [(row["kind"], row["phase"]) for row in work] == [("flash", "writing")]
        if reported:
            release()
        later = SlowFlash(live, port, kind)
        later.write()
        end_reviewed(live, work)
    live.server.close()
    assert later.lines[-1] == "all written" and later.code == 0


def test_end_does_not_take_an_unknown_job_for_a_reviewed_write(request):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    with ExitStack() as reservation:
        reservation.callback(live.app.extensions["cc_runtime_work"].reserve(
            "flash", must_finish=True, kind="flash", target="COM_LATE"))
        assert live.post(path + "request", {}).json["requested"]
        work = live.post(path + "status", {}).json["work"]
        assert [row["phase"] for row in work] == ["unknown"]
        started = SlowFlash(live, tracked=False)
        started.write()
        end_reviewed(live, work)
        started.thread.join(10)
    assert started.lines[-1] == "all written" and started.code == 0


def test_the_exit_waits_for_a_write_that_only_the_engine_knows(request):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    job = SlowFlash(live, tracked=False)
    assert live.post(path + "request", {}).json["requested"]
    work = live.post(path + "status", {}).json["work"]
    job.write()
    end_reviewed(live, work)
    live.server.close()
    assert job.lines[-1] == "all written" and job.code == 0


def test_everything_end_leaves_running_shares_one_fifteen_minute_limit(request, monkeypatch):
    live = request.getfixturevalue("desktop_fixture")()
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    path = "/api/desktop-close/"
    now, waits = [0.0], []
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0],
                            sleep=lambda seconds: now.__setitem__(0, now[0] + 30))
    service, tracker = (live.app.extensions[name] for name in ("cc_os_work", "cc_runtime_work"))
    image = _Job("image", "owner", {"name": "External SSD", "size": 4096, "identity": "disk"},
                 "unused", SimpleNamespace(cleanup=lambda: None))

    def image_ends(timeout):
        waits.append(("image", timeout))
        now[0] += min(850, timeout)
        image.phase, image.terminal = "success", True

    def board_goes_on(timeout):
        waits.append(("board", timeout))
        now[0] += timeout

    image.phase = "writing"
    image.thread = SimpleNamespace(join=image_ends, is_alive=lambda: False)
    service._jobs["image"] = image
    release = tracker.reserve("flash", must_finish=True, kind="flash", target="COM_LATE")
    try:
        with live.engine._port_guard("COM_LATE", "flash"):
            assert live.post(path + "request", {}).json["requested"]
            work = live.post(path + "status", {}).json["work"]
            assert live.engine._writing()
            for module in (webapp, server_lifecycle, os_work, flash_engine):
                monkeypatch.setattr(module, "time", clock)
            monkeypatch.setattr(tracker._condition, "wait", board_goes_on)
            end_reviewed(live, work)
            now[0] += 20
            with pytest.raises(server_lifecycle.DesktopCleanupError, match="still running") as late:
                live.server.close()
            assert waits == [("image", 880), ("board", 30)] and now[0] == 900
            assert not live.engine._busy_ports["COM_LATE"].stop.is_set()
    finally:
        release()
    late.value.retry_cleanup()
    assert live.app.config["cc_runtime_cleanup"].closed


@pytest.mark.parametrize("work", [None, "COM_LATE", [None, "x", {"phase": "writing"},
                                  {"job": [], "phase": "writing"}, {"job": "", "phase": "writing"}]])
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

    def cannot_stop(reviewed):
        calls.append(reviewed)
        raise RuntimeError("tool is still running")

    monkeypatch.setattr(live.engine, "stop_for_close", cannot_stop)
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
        assert calls == [{live.engine.close_work()[0]["key"]}] and closed == [True]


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
                              kind="erase", target="board A", job="first")
    try:
        with live.engine._port_guard("board A", "erase", "first"):
            assert live.engine._writing()
            answer = live.app.extensions["cc_close_hold"].request()
            assert not answer.may_close
            assert {(work.kind, work.target, work.phase) for work in answer.work} == {
                ("erase", "board A", "writing"),
                ("OS image", "External SSD", "writing")}
    finally:
        release()
        del os_work._jobs[job.work_id]


def test_a_job_started_from_a_board_page_is_one_row_with_the_engine_s_key(request, monkeypatch):
    live = request.getfixturevalue("desktop_fixture")()
    holding, go = threading.Event(), threading.Event()

    def backup_outcome(port, _progress, *, work_id, **_kw):
        with live.engine._port_guard(port, "backup", work_id):
            holding.set()
            go.wait(10)
        return flash_engine.BackupOutcome(False)

    monkeypatch.setattr(live.engine, "backup_outcome", backup_outcome)
    try:
        assert live.post("/api/backup", {"port": live.conn.port}).status_code == 200
        assert holding.wait(5)
        job, = live.engine.close_work()
        row, = live.post("/api/desktop-close/status", {}).json["work"]
        assert job["id"] and (row["kind"], row["phase"], row["job"]) == (
            "backup", "reading", job["key"])
        tracked, = live.app.extensions["cc_runtime_work"].snapshot()
        assert tracked.job == job["id"]
    finally:
        go.set()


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


class BoardJobs:
    """The erase and the panel probe of the board pages, with nothing sent to a board. A job
    stands at its last event, or at its write when ``at_write`` is set, until ``go``."""

    PATHS = {"erase": "/api/erase", "cyd-detect": "/api/board/cyd"}

    def __init__(self, open_desktop, monkeypatch, at_write=False):
        self.at_write = at_write
        self.ending, self.writing, self.go = (threading.Event() for _ in range(3))
        tell = tool_lines.ToolLines.tell

        def told(lines, io, event, data):
            if event in ("erase_progress", "cyd_progress") and data.get("done"):
                self.stand(self.ending, not self.at_write)
            return tell(lines, io, event, data)

        def erase(*_args, **_kw):
            assert self.live.engine._writing()
            self.stand(self.writing, self.at_write)
            return flash_engine.EraseOutcome(True, started=True)

        def probe(*_args, mark, **_kw):
            assert mark is not None
            self.stand(self.writing, self.at_write)
            return cyd_detect.CydResult()

        monkeypatch.setattr(tool_lines.ToolLines, "tell", told)
        monkeypatch.setattr(cyd_detect, "detect_cyd", probe)
        self.live = open_desktop()
        self.port = self.live.conn.port
        monkeypatch.setattr(self.live.engine, "_erase_the_board", erase)

    def stand(self, reached, here):
        if here:
            reached.set()
            self.go.wait(30)

    def start(self, kind):
        answer = self.live.post(self.PATHS[kind], {"port": self.port, "confirm": True})
        assert answer.status_code == 200, answer.json
        return answer.json["work"]

    def finish(self):
        self.go.set()
        tracker = self.live.app.extensions["cc_runtime_work"]
        with tracker._condition:
            assert tracker._condition.wait_for(lambda: not tracker.snapshot(), 10)


@pytest.mark.parametrize("first, second", [("erase", "cyd-detect"), ("cyd-detect", "erase")])
def test_a_job_sending_its_last_event_does_not_name_the_write_that_follows_it(
        request, monkeypatch, first, second):
    jobs = BoardJobs(request.getfixturevalue("desktop_fixture"), monkeypatch)
    live, path = jobs.live, "/api/desktop-close/"
    live.app.extensions["cc_close_hold"].on_safe(lambda: None)
    try:
        jobs.start(first)
        assert jobs.ending.wait(5) and not live.engine.is_port_busy(jobs.port)
        jobs.at_write = True
        jobs.start(second)
        assert jobs.writing.wait(5)
        hold = live.engine._busy_ports[jobs.port]
        assert live.post(path + "request", {}).json["requested"]
        work = live.post(path + "status", {}).json["work"]
        assert live.post(path + "status", {}).json["work"] == work
        assert [(row["kind"], row["phase"], row["job"]) for row in work] == [
            (first, "unknown", ""), (second, "writing", hold.key)]
        assert not hold.stop.is_set()
        end_reviewed(live, work)
        assert hold.stop.is_set()
    finally:
        jobs.finish()


def test_a_panel_probe_has_one_id_from_its_answer_to_the_port_it_holds(request, monkeypatch):
    jobs = BoardJobs(request.getfixturevalue("desktop_fixture"), monkeypatch, at_write=True)
    live = jobs.live
    try:
        work = jobs.start("cyd-detect")
        assert jobs.writing.wait(5)
        reserved, = live.app.extensions["cc_runtime_work"].snapshot()
        hold = live.engine._busy_ports[jobs.port]
        row, = live.post("/api/desktop-close/status", {}).json["work"]
        assert (row["kind"], row["phase"], row["job"]) == ("cyd-detect", "writing", hold.key)
        assert work and work == reserved.job == hold.id
    finally:
        jobs.finish()
