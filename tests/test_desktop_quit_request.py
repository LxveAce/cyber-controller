"""Workspace quit requests go through the desktop close hold. Events and barriers coordinate
the fake windows and workers.
"""

import random
import threading
from types import SimpleNamespace

import pytest
from test_desktop_qt_close_hold import BaseWindow
from test_web_close_path import desktop as desktop_fixture  # noqa: F401
from test_web_close_path import isolated_auth  # noqa: F401
from webview_double import fake_webview, run_selected

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.os_work import _Job
from src.ui.web import desktop_qt, server_lifecycle
from src.ui.web.app import create_app
from src.ui.web.server_lifecycle import CloseWork, DesktopCloseHold

# A failure guard only: every wait below ends by an event long before it.
GUARD = 5.0


def erase(target="board A"):
    return CloseWork("erase", target, "writing", "The erase may still be running on the chip.",
                     False)


def os_write(target="External SSD"):
    return CloseWork("OS image", target, "writing",
                     "The drive may be incomplete and need another write.", False)


class QtEvent:
    def __init__(self):
        self.accepted = False

    def accept(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


def test_an_idle_quit_closes_the_window_once_and_fences_the_runtime(request):
    live = request.getfixturevalue("desktop_fixture")()
    closes = []
    live.app.extensions["cc_close_hold"].on_safe(lambda: closes.append(True))
    response = live.post("/api/desktop-close/request", {})
    assert response.status_code == 200
    assert response.get_json() == {"may_close": True, "work": [], "error": "",
                                   "requested": False, "waiting": False}
    assert closes == [True]
    assert live.post("/api/backup", {}).status_code == 503


def test_a_quit_held_by_a_board_erase_and_an_os_write_leaves_the_app_open(request):
    live = request.getfixturevalue("desktop_fixture")()
    hold = live.app.extensions["cc_close_hold"]
    closes = []
    hold.on_safe(lambda: closes.append(True))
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
            response = live.post("/api/desktop-close/request", {})
            assert response.status_code == 200
            answer = response.get_json()
            assert answer["may_close"] is False
            assert answer["requested"] is True
            assert sorted((row["kind"], row["target"], row["phase"])
                          for row in answer["work"]) == [
                ("OS image", "External SSD", "writing"), ("erase", "board A", "writing")]
            assert closes == []
            assert live.post("/api/backup", {}).status_code != 503
            status = live.post("/api/desktop-close/status", {})
            assert status.get_json()["requested"] is True
    finally:
        release()
        del os_work._jobs[job.work_id]


def test_a_second_accepted_quit_does_not_close_the_window_again():
    begun, closes = [], []
    hold = DesktopCloseHold(lambda: (), lambda: begun.append(True))
    hold.on_safe(lambda: closes.append(True))
    assert hold.quit().may_close
    assert hold.quit().may_close
    assert begun == [True]
    assert closes == [True]


def test_the_window_is_closed_after_the_hold_lets_go_of_its_lock():
    hold = DesktopCloseHold(lambda: (), lambda: None)
    seen = []
    hold.on_safe(lambda: seen.append(hold._lock.locked()))
    assert hold.quit().may_close
    assert seen == [False]


def test_a_quit_leaves_close_when_safe_able_to_close_the_window_later():
    active = []
    release, second = threading.Event(), threading.Event()
    closes = []

    def wait():
        release.wait()
        active.clear()

    def close():
        closes.append(True)
        if len(closes) == 2:
            second.set()

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    hold.on_safe(close)
    assert hold.quit().may_close
    assert closes == [True]
    # Work a request admitted before the fence began, seen when the window asks for itself.
    active.append(erase())
    held = hold.request()
    assert not held.may_close and held.requested
    hold.close_when_safe()
    release.set()
    assert second.wait(GUARD)
    assert closes == [True, True]


def test_a_quit_after_end_now_does_not_tell_the_window_again():
    told = []
    hold = DesktopCloseHold(lambda: (erase(),), lambda: None)
    # The window asks the hold again as its close begins, as both shells do.
    hold.on_safe(lambda: told.append(hold.request().may_close))
    assert hold.end_now().may_close
    assert hold.quit().may_close
    assert told == [True]


def test_close_when_safe_after_an_accepted_quit_does_not_tell_the_window_again():
    told, reported = [], threading.Event()
    hold = DesktopCloseHold(lambda: (), lambda: None, wait=lambda: None)
    report = hold._wait_and_report

    def wait_and_report():
        try:
            report()
        finally:
            reported.set()

    hold._wait_and_report = wait_and_report
    hold.on_safe(lambda: told.append(True))
    assert hold.quit().may_close
    hold.close_when_safe()
    assert reported.wait(GUARD)
    assert told == [True]


def test_a_quit_after_the_window_was_let_close_does_not_tell_it_again():
    told = []
    hold = DesktopCloseHold(lambda: (), lambda: None)
    hold.on_safe(lambda: told.append(True))
    assert hold.request().may_close
    assert hold.quit().may_close
    assert told == []


def test_a_wait_that_failed_does_not_make_a_later_quit_tell_the_window_again():
    active, told, failed = [], [], threading.Event()

    def wait():
        raise TimeoutError("the erase did not end")

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    hold.on_safe(lambda: told.append(True))
    hold.on_error(failed.set)
    assert hold.quit().may_close
    # Work a request admitted before the fence starts before the window's own close has run.
    active.append(erase())
    hold.close_when_safe()
    assert failed.wait(GUARD)
    active.clear()
    assert hold.quit().may_close
    assert told == [True]


def test_a_second_close_when_safe_closes_a_window_that_late_work_held():
    world = World()
    # Work admitted before the fence can start after the first wait, forcing another close
    # decision.
    for op in ("start", "admit", "title_bar", "when_safe", "end", "release_wait", "late", "gui",
               "end", "when_safe", "release_wait", "gui"):
        world.do(op)
    assert world.closes == 1
    world.check("a second wait")


def test_the_qt_window_closes_once_on_an_idle_quit_and_not_on_a_held_one():
    for active, closes in (((), 1), ((erase(),), 0)):
        saved = []
        settings = SimpleNamespace(setValue=lambda name, value: saved.append((name, value)))
        hold = DesktopCloseHold(lambda active=active: active, lambda: None)
        window = desktop_qt.close_window_class(BaseWindow, settings, hold)()
        hold.on_safe(lambda window=window: window.closeEvent(QtEvent()))
        assert hold.quit().may_close is (not active)
        assert window.accepted == closes
        assert saved == [("window/geometry", b"geometry")] * closes


def test_the_pywebview_window_is_destroyed_once_on_an_idle_quit():
    class Closing:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    destroyed = []
    closing = Closing()
    window = SimpleNamespace(events=SimpleNamespace(closing=closing),
                             destroy=lambda: destroyed.append(True))
    view = fake_webview()
    view.create_window = lambda *_args, **_kwargs: window
    hold = DesktopCloseHold(lambda: (), lambda: None)
    assert run_selected(view, 45678, "token", close_hold=hold) == 0
    assert hold.quit().may_close
    assert destroyed == [True]
    assert closing.handlers[0]() is True
    hold.quit()
    assert destroyed == [True]


@pytest.fixture
def browser_launch():
    """The browser launch on this computer: a desktop token, a signed-in tab and no window."""
    apps = []

    def open_launch():
        bus = EventBus()
        app, _socketio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                    desktop_token="synthetic-token")
        apps.append(app)
        client = app.test_client()
        assert client.get("/desktop-auth?token=synthetic-token").status_code == 302
        with client.session_transaction() as session:
            csrf = session["csrf"]
        return SimpleNamespace(
            app=app, client=client,
            post=lambda path, body=None: client.post(path, json=body or {},
                                                      headers={"X-CSRF-Token": csrf}))

    yield open_launch
    for app in apps:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


@pytest.fixture
def unasked(monkeypatch):
    """Every close hold an app makes fails the test when it is asked anything."""
    asked = []

    class Unasked(server_lifecycle.DesktopCloseHold):
        def asked(self, *_args):
            asked.append(True)
            raise AssertionError("the close hold was asked with no window to close")

        quit = request = status = close_when_safe = dismiss = end_now = asked

    monkeypatch.setattr(server_lifecycle, "DesktopCloseHold", Unasked)
    return asked


def test_a_quit_with_no_window_to_close_is_not_found_and_fences_nothing(browser_launch):
    launch = browser_launch()
    response = launch.post("/api/desktop-close/request")
    assert response.status_code == 404
    assert launch.app.extensions["cc_close_hold"].status().requested is False
    assert launch.post("/api/backup").status_code != 503


def test_a_quit_with_no_window_never_asks_the_hold(browser_launch, unasked):
    launch = browser_launch()
    assert launch.post("/api/desktop-close/request").status_code == 404
    signed_out = launch.app.test_client().post("/api/desktop-close/request", json={})
    assert signed_out.status_code == 401
    assert unasked == []
    assert launch.post("/api/backup").status_code != 503


@pytest.mark.parametrize("route, body", (("when-safe", {}),
                                         ("end-now", {"confirm": "end-this-work"})))
def test_closing_with_no_window_is_not_found_and_never_asks_the_hold(browser_launch, unasked,
                                                                     route, body):
    launch = browser_launch()
    assert launch.post("/api/desktop-close/" + route, body).status_code == 404
    signed_out = launch.app.test_client().post("/api/desktop-close/" + route, json=body)
    assert signed_out.status_code == 401
    assert unasked == []
    assert launch.post("/api/backup").status_code != 503


@pytest.mark.parametrize("route", ("status", "dismiss"))
def test_status_and_dismiss_still_answer_with_no_window(browser_launch, route):
    launch = browser_launch()
    response = launch.post("/api/desktop-close/" + route)
    assert response.status_code == 200
    assert response.get_json() == {"may_close": False, "work": [], "error": "",
                                   "requested": False, "waiting": False}
    assert launch.post("/api/backup").status_code != 503


class World:
    """Both shells ask the hold again when the window closes. Qt queues the check on the GUI
    thread, while pywebview can run it synchronously.
    """

    def __init__(self, deferred=True):
        self.active = []
        self.lock = threading.Lock()
        self.fenced = False
        self.fence_fails = 0
        self.begun = 0
        self.checks = []
        self.asked_before = 0
        self.tickets = 0
        self.ended_now = False
        self.deferred = deferred
        self.window_lock = threading.Lock()
        self.pending = 0
        self.closes = 0
        self.closed_over = []
        # The window may be told to close again only after it asked and was told no.
        self.may_be_told = True
        self.told_again = []
        self.quit_asks = 0
        self.in_quit = threading.local()
        self.gate = threading.Event()
        self.wait_done = threading.Event()
        self.hold = DesktopCloseHold(self.work, self.begin, self.before_request,
                                     wait=self.wait, stop_now=lambda reviewed: None)
        original = self.hold._wait_and_report

        def wait_and_report():
            try:
                original()
            finally:
                self.wait_done.set()

        self.hold._wait_and_report = wait_and_report
        self.hold.on_safe(self.asked_to_close)

    def work(self):
        with self.lock:
            return tuple(self.active)

    def begin(self):
        with self.lock:
            self.begun += 1
            if self.fence_fails:
                self.fence_fails -= 1
                raise RuntimeError("the fence did not stand")
            self.fenced = True

    def before_request(self):
        self.asked_before += 1
        stopped, self.checks = self.checks, []
        return stopped

    def wait(self):
        self.gate.wait()
        if self.work():
            raise TimeoutError("work is still running")

    def asked_to_close(self):
        if getattr(self.in_quit, "on", False):
            self.quit_asks += 1
        with self.window_lock:
            if not self.may_be_told:
                self.told_again.append(self.work())
            self.may_be_told = False
            self.pending += self.deferred
        if not self.deferred:
            self.window_close()

    def window_close(self):
        with self.window_lock:
            if self.closes:
                return
            if self.hold.request().may_close:
                self.closed_over.append((self.work(), self.ended_now))
                self.closes += 1
            else:
                self.may_be_told = True

    def quit(self):
        self.in_quit.on = True
        try:
            return self.hold.quit()
        finally:
            self.in_quit.on = False

    def do(self, op, rng=None):
        """One call of the generator. Returns quit's answer, and None for every other call."""
        if op == "quit":
            return self.quit()
        if op == "title_bar":
            self.window_close()
        elif op == "when_safe":
            self.hold.close_when_safe()
        elif op == "dismiss":
            self.hold.dismiss()
        elif op == "end_now":
            self.ended_now = True
            self.hold.end_now()
        elif op == "start":
            with self.lock:
                if not self.fenced:
                    self.active.append(erase(f"board {len(self.active)}"))
        elif op == "start_os":
            with self.lock:
                if not self.fenced:
                    self.active.append(os_write(f"drive {len(self.active)}"))
        elif op == "admit":
            with self.lock:
                if not self.fenced:
                    self.tickets += 1
        elif op == "late":
            # Work a request admitted before the fence began: it may start after the fence.
            with self.lock:
                if self.tickets:
                    self.tickets -= 1
                    self.active.append(erase("board late"))
        elif op == "end":
            with self.lock:
                if self.active:
                    self.active.pop(0)
        elif op == "check_os":
            with self.lock:
                if not self.fenced:
                    self.checks = ["External SSD"]
        elif op == "fail_fence":
            with self.lock:
                self.fence_fails += 1
        elif op == "release_wait":
            self.release_wait()
        elif op == "gui":
            with self.window_lock:
                run = self.pending > 0
                self.pending -= run
            if run:
                self.window_close()
        return None

    def release_wait(self):
        if not self.hold.status().waiting:
            return
        self.gate.set()
        assert self.wait_done.wait(GUARD), "the close's wait did not end"
        self.gate.clear()
        self.wait_done.clear()

    def finish(self):
        self.release_wait()
        while self.pending:
            self.do("gui")

    def check(self, where):
        assert self.closes <= 1, where
        for work, ended_now in self.closed_over:
            assert not work or ended_now, f"{where}: the window closed over {work}"
        assert self.told_again == [], f"{where}: the window was told to close again"


# Each state: the calls that make it, whether the answer lets the window close, and whether the
# quit tells the window. A window already told by end now, or already let close, is not told again.
STATES = {
    "idle": ((), True, True),
    "board work running": (("start",), False, False),
    "an OS image being written": (("start_os",), False, False),
    "an OS image check the close stops": (("check_os",), False, False),
    "a close already asked and held": (("start", "title_bar"), False, False),
    "a close asked, then its work ended": (("start", "title_bar", "end"), True, True),
    "a close dismissed": (("start", "title_bar", "dismiss"), False, False),
    "end now asked": (("start", "title_bar", "end_now"), True, False),
    "the runtime fenced, work still running": (("start", "title_bar", "when_safe"), False, False),
    "the runtime fenced, work ended": (("start", "title_bar", "when_safe", "end"), True, True),
    "an idle close already accepted": (("title_bar",), True, False),
    "the fence fails": (("fail_fence",), False, False),
    "the fence failed once before": (("fail_fence", "title_bar"), True, True),
}


@pytest.mark.parametrize("state", list(STATES))
def test_quit_answers_what_request_answers(state):
    setup, may_close, tells = STATES[state]
    asked, quitted = World(), World()
    for world in (asked, quitted):
        for op in setup:
            world.do(op)
    before = quitted.pending
    by_request = asked.hold.request()
    by_quit = quitted.quit()
    assert by_quit == by_request
    assert by_quit.may_close is may_close
    assert (quitted.begun, quitted.asked_before) == (asked.begun, asked.asked_before)
    assert quitted.pending - before == int(tells)
    assert asked.pending == before
    for world in (asked, quitted):
        world.finish()
        world.check(state)


OPS = ("quit", "title_bar", "when_safe", "dismiss", "end_now", "start", "start_os", "admit",
       "late", "end", "check_os", "fail_fence", "release_wait", "gui")
# end_now is the person's explicit second yes: rarer, so that most orders run without it.
WEIGHTS = (6, 3, 3, 2, 1, 4, 2, 2, 2, 4, 1, 1, 3, 5)


def orders(seed, length=24):
    rng = random.Random(seed)
    return rng.choices(OPS, WEIGHTS, k=length)


def test_every_order_of_calls_keeps_the_window_open_while_work_must_finish():
    for seed in range(300):
        ops = orders(seed)
        world = World()
        for at, op in enumerate(ops):
            if op == "quit":
                twin = World()
                for earlier in ops[:at]:
                    twin.do(earlier)
                by_request = twin.hold.request()
                asked = (twin.begun, twin.asked_before)
                twin.finish()
                asks = world.quit_asks
                by_quit = world.do(op)
                where = f"seed {seed}, call {at} of {ops}"
                assert by_quit == by_request, where
                assert (world.begun, world.asked_before) == asked, where
                assert world.quit_asks - asks <= int(by_quit.may_close), where
            else:
                world.do(op)
            world.check(f"seed {seed}, call {at} of {ops}")
        world.finish()
        world.check(f"seed {seed}, after {ops}")


PAIRS = (("quit", "title_bar"), ("quit", "quit"), ("quit", "end_now"), ("quit", "release_wait"),
         ("quit", "start"), ("quit", "end"), ("quit", "dismiss"), ("quit", "when_safe"))
PREFIXES = ((), ("start",), ("start", "title_bar"), ("start", "title_bar", "when_safe"),
            ("start", "title_bar", "when_safe", "end"), ("title_bar",), ("check_os",))


@pytest.mark.parametrize("pair", PAIRS, ids="+".join)
def test_a_quit_that_meets_another_call_keeps_the_window_open_while_work_must_finish(pair):
    rng = random.Random("+".join(pair))
    for run in range(40):
        prefix = rng.choice(PREFIXES)
        world = World(deferred=rng.random() < 0.5)
        for op in prefix:
            world.do(op)
        barrier = threading.Barrier(2)
        answers = {}

        def call(op, slot, world=world, barrier=barrier, answers=answers):
            barrier.wait(GUARD)
            answers[slot] = world.do(op)

        threads = [threading.Thread(target=call, args=(op, slot), daemon=True)
                   for slot, op in enumerate(pair)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(GUARD)
            assert not thread.is_alive(), f"{pair} after {prefix}: a call never returned"
        where = f"{pair} after {prefix}, run {run}"
        world.check(where)
        quit_answers = [answer for answer in answers.values() if answer is not None]
        if not any(answer.may_close for answer in quit_answers):
            assert world.quit_asks == 0, where
        world.finish()
        world.check(where)


WITH_A_WINDOW = {
    "idle": (),
    "board work running": ("start",),
    "an OS image being written": ("start_os",),
    "a close asked and held": ("start", "title_bar"),
    "a close dismissed": ("start", "title_bar", "dismiss"),
    "end now asked": ("start", "title_bar", "end_now"),
    "the runtime fenced, work still running": ("start", "title_bar", "when_safe"),
    "an idle close already accepted": ("title_bar",),
}
ROUTES = {"status": "status", "request": "quit", "when-safe": "close_when_safe",
          "dismiss": "dismiss", "end-now": "end_now"}


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("state", list(WITH_A_WINDOW))
def test_with_a_window_each_close_route_answers_what_its_hold_answers(browser_launch, monkeypatch,
                                                                      state, route):
    served, twin = World(), World()
    for world in (served, twin):
        for op in WITH_A_WINDOW[state]:
            world.do(op)
    monkeypatch.setattr(server_lifecycle, "DesktopCloseHold", lambda *_args, **_kw: served.hold)
    launch = browser_launch()
    body = {"confirm": "end-this-work"} if route == "end-now" else {}
    for world in (served, twin):
        world.ended_now |= route == "end-now"
    try:
        response = launch.post("/api/desktop-close/" + route, body)
        expected = getattr(twin.hold, ROUTES[route])()
        assert response.status_code == 200
        assert response.get_json() == {
            "may_close": expected.may_close, "work": [vars(item) for item in expected.work],
            "error": expected.error, "requested": expected.requested,
            "waiting": expected.waiting}
        assert served.pending == twin.pending
    finally:
        for world in (served, twin):
            world.finish()
            world.check(state)
