"""STOP ALL against a Drive that is asked for, or is starting, at each place that starts one.

The app's own Drive and its services run over a board that does not exist, with the recordings
in a temporary folder.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import safety
from src.core.drive.recorder import DriveRecorder
from src.core.drive.service import (
    CUT_SHORT,
    OVERTAKEN,
    DriveService,
    StartKept,
    StartStopped,
    StartUncertain,
)
from tests.test_drive_service import field  # noqa: F401
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import Sender
from tests.test_stop_gate import Press
from tests.workspace import test_parity_receiver_handoff as receivers
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import PAGE, observe, opened

SESSIONS = "/api/drive/sessions"
LIBRARY = "/work/capture/library"
BOARD = {"sources": ["boards"], "boards": {"ports": ["USB-A"]}}
#: The most a test waits for another thread. No test is paced by it.
WAIT = 20


class Page:
    """One page of the signed-in person."""

    def __init__(self, rig, path):
        self.rig, self.boot = rig, bootstrap(rig.client, path)[1]

    def event(self, command, request):
        known = self.rig.client.get(
            COMMANDS, headers={"X-Workspace-Document": self.boot["documentId"]}).json
        return dict(id=command, documentId=self.boot["documentId"], request=request,
                    revision=self.boot["revision"], registryRevision=known["revision"])

    def send(self, command, request):
        return self.rig.client.post(INVOKE, headers=self.rig.headers,
                                    json=self.event(command, request))

    def confirmed(self, command, request):
        event = self.event(command, request)
        asked = self.rig.client.post(INVOKE, headers=self.rig.headers, json=event)
        assert asked.status_code == 428, asked.json
        return INVOKE, event, {"X-Workspace-Decision": asked.json["decision"],
                               "X-Workspace-Confirm": "true"}


def older_start(rig):
    return SESSIONS, BOARD, {}


def older_resume(rig):
    return f"{SESSIONS}/{rig.saved}/resume?boards=1", {}, {}


def drive_page(rig):
    page = Page(rig, PAGE)
    check = page.send("drive.preflight", {"board": "USB-A"}).json["result"]["check"]
    return page.confirmed("drive.begin", {"board": "USB-A", "check": check})


def inventory(rig):
    page = Page(rig, HOME)
    check = page.send("inventory.driveCheck", {"board": "USB-A"}).json["result"]["check"]
    return page.confirmed("inventory.driveStart", {"board": "USB-A", "check": check})


def library(rig):
    return Page(rig, LIBRARY).confirmed("library.resume", {"session": rig.saved})


def receiver(rig):
    page = Page(rig, receivers.PAGE)
    found = page.send(receivers.CHECK, receivers.MESH).json["result"]
    assert not found["reason"], found
    return page.confirmed(receivers.START, dict(
        receivers.MESH, generation=found["generation"], scope=found["scope"]))


class Rig:
    """The app with one ended recording, and what each source was asked."""

    def __init__(self, client, headers, field):  # noqa: F811
        self.client, self.headers, self.field = client, headers, field
        self.drive, self.store = field.service("drive"), field.service("drive_store")
        self.boards, self.watch = field.service("boards"), field.service("alert_watch")
        self.ingestor = self.boards._ingestor
        self.saved = self.drive.start(BOARD).id
        observe(self.ingestor)
        self.drive.stop(self.saved, keep=True)
        self.sent = Sender(client.application, client)
        self.starts = {}
        for name in ("boards", "alert_watch", "lora"):
            source = field._services.get(name)
            if source is not None:
                self.starts[name] = source.start = Mock(wraps=source.start)
        self.before = self.folders()
        self.heard_by = self.subscribers()

    def folders(self):
        return sorted(path.name for path in (self.store.root / "sessions").iterdir())

    def subscribers(self):
        return {name: len(found) for name, found in self.field.hub._listeners.items() if found}

    def press(self):
        answer = self.sent.other.post("/api/broadcast/intent", json={"verb": "stop_all"},
                                      headers=self.sent.headers)
        return answer.json

    def post(self, asks):
        path, fields, headers = asks
        return self.client.post(path, json=fields, headers=self.headers | headers)

    def assert_nothing_runs(self):
        settle(self.field)
        assert not self.drive.running() and not self.drive.state()["active"]
        assert not self.boards.running() and not self.ingestor.feed.handlers()
        assert self.subscribers() == self.heard_by
        with self.store.claim(self.saved):
            assert self.store.load(self.saved).state == "stopped"
        assert len(self.store.read(self.saved, "observations", 0, 10).rows) == 1


@pytest.fixture
def rig(tmp_path):
    with opened(tmp_path) as (client, headers, app_field, _):
        yield Rig(client, headers, app_field)


@pytest.fixture
def place(request, tmp_path):
    """The app as the page of *request.param* needs it, and what that page sends."""
    if request.param is receiver:
        with receivers.desktop(tmp_path) as desk:
            made = Rig(desk.client, desk.headers, desk.field)
            made.asks = receiver
            yield made
            return
    with opened(tmp_path) as (client, headers, app_field, _):
        made = Rig(client, headers, app_field)
        made.asks = request.param
        yield made


def named(*places):
    return pytest.mark.parametrize("place", places, indirect=True,
                                   ids=[place.__name__ for place in places])


EVERY = older_start, older_resume, drive_page, inventory, library, receiver


# The request is still arriving.

@pytest.mark.parametrize("place, token", [
    *((place, "header") for place in EVERY if place is not older_resume),
    # Resume on the older page reads its body for the token alone.
    (older_start, "body"), (older_resume, "body"),
], indirect=["place"], ids=lambda given: getattr(given, "__name__", given))
def test_a_drive_whose_request_arrives_during_stop_all_is_not_started(place, token):
    path, fields, headers = place.asks(place)

    answer = place.sent(path, fields, stopped=True, token=token, headers=headers)

    assert (answer.status_code, answer.json["error"]) == (409, OVERTAKEN)
    assert OVERTAKEN == safety.STOPPED_FIRST.format("Drive")
    for start in place.starts.values():
        start.assert_not_called()
    assert place.folders() == place.before
    place.assert_nothing_runs()


ENDS = {
    older_start: lambda rig, id: rig.post((f"{SESSIONS}/{id}/stop", {"keep": True}, {})),
    older_resume: lambda rig, id: rig.post((f"{SESSIONS}/{id}/stop", {"keep": True}, {})),
    drive_page: lambda rig, id: Page(rig, PAGE).send("drive.finish", {"record": id}),
    inventory: lambda rig, id: Page(rig, HOME).send("inventory.driveStop", {"record": id}),
    library: lambda rig, id: Page(rig, PAGE).send("drive.halt", {}),
    receiver: lambda rig, id: Page(rig, PAGE).send("drive.halt", {}),
}


@named(*EVERY)
def test_a_drive_asked_for_after_stop_all_starts_and_can_be_ended(place):
    place.press()

    answer = place.post(place.asks(place))

    assert answer.status_code == 200, answer.json
    assert place.drive.running()
    record = place.drive.state()["session"]["id"]
    ended = ENDS[place.asks](place, record)
    assert ended.status_code == 200, ended.json
    assert not place.drive.running()
    assert place.store.load(record).state == "stopped"


def test_a_drive_that_stop_all_ended_is_kept_and_resumes(rig):
    record = rig.post(older_start(rig)).json["id"]
    observe(rig.ingestor)
    assert "drive" in rig.press()["field_stopped"]
    settle(rig.field)
    assert not rig.drive.running() and rig.store.load(record).state == "stopped"
    rig.saved = record
    assert rig.post(older_resume(rig)).json["id"] == record


# The Drive is starting.

def held(rig, *, records):
    """Keep the first source from coming back out of its start, once it has begun."""
    begin, begun, let_go = rig.boards.start, Event(), Event()

    def start(*args):
        said = begin(*args)
        if records:
            observe(rig.ingestor)
        begun.set()
        assert let_go.wait(WAIT)
        return said

    rig.boards.start = start
    return SimpleNamespace(begun=begun, let_go=let_go)


def pressed_while_starting(rig, *, records=False):
    asks, first = rig.asks(rig), held(rig, records=records)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            asking = pool.submit(rig.post, asks)
            assert first.begun.wait(WAIT)
            receipt = pool.submit(rig.press).result(timeout=WAIT)
            assert "drive" in receipt["field_stopped"]
            assert not asking.done() and rig.drive.running()
            # STOP ALL tells each service on a thread of its own.
            assert rig.drive._starting.wait(WAIT)
        finally:
            first.let_go.set()
        return asking.result(timeout=WAIT)


def assert_cut_short(rig):
    rig.starts["boards"].assert_called_once()
    rig.starts["alert_watch"].assert_not_called()
    rig.assert_nothing_runs()


@pytest.mark.parametrize("earlier", [False, True], ids=["", "an earlier stop at work"])
@named(older_start, older_resume, drive_page, inventory, library)
def test_stop_all_cuts_a_starting_drive_short(place, earlier):
    over = Event()
    working = Thread(target=over.wait, daemon=True)
    if earlier:
        working.start()
        place.field._stopping["drive"] = [working]

    answer = pressed_while_starting(place)

    over.set()
    assert (answer.status_code, answer.json["error"]) == (409, CUT_SHORT)
    assert place.folders() == place.before
    assert_cut_short(place)


@named(older_start, drive_page, inventory)
def test_what_a_drive_that_was_cut_short_had_recorded_is_kept(place):
    answer = pressed_while_starting(place, records=True)

    assert answer.json["error"] == StartKept.said
    assert answer.status_code == (400 if place.asks is older_start else 409)
    kept, = set(place.folders()) - set(place.before)
    assert place.store.load(kept).state == "stopped"
    assert len(place.store.read(kept, "observations", 0, 10).rows) == 1
    assert_cut_short(place)


@named(older_start, drive_page, inventory)
def test_an_input_that_does_not_say_it_stopped_leaves_the_start_uncertain(place):
    stop = place.boards.stop
    place.boards.stop = lambda: dict(stop(), ok=False)

    answer = pressed_while_starting(place)

    assert (answer.status_code, answer.json["error"]) == (503, StartUncertain.said)
    assert_cut_short(place)


@named(older_start, library)
def test_a_drive_that_was_cut_short_starts_when_it_is_asked_for_again(place):
    pressed_while_starting(place)
    settle(place.field)
    place.boards.start = place.starts["boards"]

    answer = place.post(place.asks(place))

    assert answer.status_code == 200, answer.json
    place.starts["alert_watch"].assert_called_once()
    assert place.drive.running()


def pressed_inside(rig, monkeypatch, owner, name, *, told):
    """Send the start and press STOP ALL as *owner.name* comes to its end. Unless *told*, the
    thread that tells the Drive to stop gets there only after the start has answered."""
    begin, cancel, answered, receipts = getattr(owner, name), rig.drive.cancel_all, Event(), []

    def pressing(*args):
        said = begin(*args)
        with ThreadPoolExecutor(max_workers=1) as pool:
            receipts.append(pool.submit(rig.press).result(timeout=WAIT))
        if told:
            assert rig.drive._starting.wait(WAIT)
        return said

    def late():
        assert answered.wait(WAIT)
        cancel()

    asks = rig.asks(rig)
    monkeypatch.setattr(owner, name, pressing)
    if not told:
        monkeypatch.setattr(rig.drive, "cancel_all", late)
    try:
        answer = rig.post(asks)
    finally:
        answered.set()
    receipt, = receipts
    return receipt["field_stopped"], answer


@pytest.mark.parametrize("told", [True, False], ids=["told", "told late"])
@named(older_start, drive_page, inventory)
def test_a_stop_all_while_the_new_recording_is_saved_refuses_the_start(place, told, monkeypatch):
    stopped, answer = pressed_inside(place, monkeypatch, DriveRecorder, "publish", told=told)

    assert "drive" in stopped
    assert answer.json.get("error") == StartKept.said
    assert answer.status_code == (400 if place.asks is older_start else 409)
    kept, = set(place.folders()) - set(place.before)
    place.assert_nothing_runs()
    assert place.store.load(kept).state == "stopped"


@named(*EVERY)
def test_a_start_that_stop_all_overtook_is_refused_before_the_drive_was_told(place, monkeypatch):
    stopped, answer = pressed_inside(place, monkeypatch, place.watch, "start", told=False)

    # Receivers sets its Drive up apart from the one that STOP ALL asks.
    assert ("drive" in stopped) is (place.asks is not receiver)
    assert (answer.status_code, answer.json.get("error")) == (409, CUT_SHORT)
    assert place.folders() == place.before
    place.assert_nothing_runs()


# The Drive service by itself.

def pressed_after_the_ask(field):  # noqa: F811
    """A press that lands right after the ask, and is through before the last input starts."""
    press, watch = Press(field.drive.running), field.services["alert_watch"]
    begin = watch.start
    watch.start = lambda *args: press.thread.join(WAIT) or begin(*args)
    return press


def test_a_press_right_after_the_ask_finds_the_drive_it_came_after(field):  # noqa: F811
    press = pressed_after_the_ask(field)
    with pytest.raises(StartStopped, match="while this Drive was starting"):
        field.drive.start({"sources": ["boards"]}, stopped=press)
    assert press.found_it_begun()
    assert not field.drive.running()


def test_a_press_right_after_the_ask_finds_the_drive_that_resumes(field):  # noqa: F811
    record = field.drive.start({"sources": ["boards"]}).id
    field.drive.stop(record, keep=True)
    press = pressed_after_the_ask(field)
    with pytest.raises(StartStopped, match="while this Drive was starting"):
        field.drive.resume(record, stopped=press)
    assert press.found_it_begun()
    assert not field.drive.running()


def test_a_drive_that_goes_from_starting_to_recording_as_it_is_asked_is_running(field):  # noqa: F811
    class Turning(DriveService):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            if name in ("_starting", "_active"):
                self._active, self._starting = object(), None
            return value

    drive = Turning(field)
    drive._starting = Event()
    assert drive.running()


def test_a_start_that_was_refused_is_no_longer_starting(field):  # noqa: F811
    with pytest.raises(ValueError):
        field.drive.start({"sources": []})
    assert not field.drive.running()
