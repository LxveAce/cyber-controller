"""The desktop runtime wires its close hold to the live web work tracker."""

import threading

from test_web_close_path import desktop as desktop_fixture  # noqa: F401
from test_web_close_path import isolated_auth  # noqa: F401

from src.core.os_work import _Job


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
        response = live.post("/api/desktop-close/end-now", {"confirm": "end-this-work"})
        assert response.status_code == 200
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
