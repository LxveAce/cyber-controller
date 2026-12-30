"""A STOP ALL overtakes a start that is still on its way to the scanner boards, the aircraft
receiver, the packet capture, the board feed or the Finder.

Each start goes through the app's own door with a body that asks for STOP ALL as it is first
read. The services are the app's own over stand-in ports, receivers and folders.
"""
from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

import pytest

pytest.importorskip("flask")


from src.core import safety, stop_gate
from src.core.qmnode.run import ScannerRun
from src.ui.web.workspace.kit import envelope
from tests.test_qm_link import BOARD
from tests.test_qm_run import Links, Ticket, real_registry
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import WAIT, Sender
from tests.test_web_locked_gate import gate, wrong, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_scanner_nodes import opened, rig  # noqa: F401


class Known(Sender):
    """Sends a request during whose body STOP ALL is made known, and nothing is told of it yet."""

    def _stop_all(self):
        with stop_gate.pressing():
            self.client.application.extensions["cc_field"]._order.ask()
        self.answers.append(None)


@dataclass
class Door:
    """One way a person starts a kind of work, on an app with everything the work needs."""
    client: Any
    noun: str
    #: The path, the body and the confirming headers of a fresh request for it.
    ask: Callable[[], tuple[str, dict, dict]]
    running: Callable[[], bool]
    #: What a start leaves behind: lines at a board, files, claims.
    left: Callable[[], object]
    #: Its name in STOP ALL's receipt.
    service: str
    #: The request that ends it, where a page has one.
    end: Callable[[], tuple[str, dict, dict]] | None = None
    #: Returns once work that was told to stop has ended.
    over: Callable[[], object] = lambda: None
    #: *Known* where STOP ALL also ends what the start needs, which refuses it sooner.
    sender: type[Sender] = Sender

    def request(self, asked, *, stopped=False):
        path, fields, headers = asked
        send = self.sender(self.client.application, self.client)
        return send(path, fields, stopped=stopped, headers=headers)

    def start(self, *, stopped):
        return self.request(self.ask(), stopped=stopped)

    def press(self):
        """STOP ALL from another window. Gives the names in its receipt."""
        send = Sender(self.client.application, self.client)
        send._stop_all()
        settle(self.client.application.extensions["cc_field"])
        self.over()
        return send.answers[0].get_json().get("field_stopped", [])

    def ended(self):
        """End the work as its page does, or by STOP ALL where no page has a way."""
        if self.end is None:
            return self.press()
        answer = self.request(self.end())
        self.over()
        return answer.status_code


def older(path, **fields):
    """The request an older page sends."""
    return lambda: (path, fields, {})


def pressed(desk: Bench, what, *, reviewed=True, **fields):
    """The request a page of the workspace sends for a command or an offer, its review
    confirmed when it has one."""
    name, fixed = (what, {}) if isinstance(what, str) else (what["$offer"], what["fixed"])
    snapshot = desk.snapshot()
    schema = next(row for row in snapshot["commands"] if row["id"] == name)["requestSchema"]
    event = dict(id=name, registryRevision=snapshot["revision"], documentId=desk.document,
                 revision=desk.boot["revision"], request=dict.fromkeys(schema) | fixed | fields)
    headers = {envelope.REQUEST_HEADER: secrets.token_hex(8)}
    if reviewed:
        asked = desk.client.post(INVOKE, json=event, headers=headers | {"X-CSRF-Token": desk.csrf})
        assert asked.status_code == 428, asked.json
        headers |= {"X-Workspace-Decision": asked.json["decision"], "X-Workspace-Confirm": "true"}
    return INVOKE, event, headers


def refused(answer, words):
    assert answer.status_code == 409, answer.json
    assert words in answer.json.values(), answer.json


DOORS = {}


def way(name):
    return lambda opener: DOORS.setdefault(name, contextmanager(opener))


# A scanner run.

FIRST, SECOND = "001122334455", "aabbccddeeff"


def sent(boards, *names):
    """The lines written to the boards that carry one of these commands."""
    return [line for line in boards.written if line[1:].partition("*")[0].split(",")[0] in names]


@way("scanner run")
def scanner_run(request):
    boards = request.getfixturevalue("rig")
    opened(boards)
    run = boards.field.service("scanners")
    yield Door(boards.client, "scanner run",
               older("/api/scanners/run", action="start", country="US"),
               run.running, lambda: sent(boards, "PLAN", "START"), "scanners",
               older("/api/scanners/run", action="stop"))


class Silent(Ticket):
    """The answer of a board that says nothing. The wait for it ends when the test lets it."""

    def __init__(self):
        super().__init__("unanswered")
        self.asked, self.over = threading.Event(), threading.Event()

    def wait(self, timeout):
        self.asked.set()
        assert self.over.wait(WAIT)
        return self.state


def test_a_stop_does_not_wait_for_the_boards_after_the_one_that_is_silent():
    silent = Silent()
    links = Links({(FIRST, "START"): silent})
    run = ScannerRun(links, real_registry(FIRST, SECOND, "0a0b0c0d0e0f", "0a0b0c0d0e10"), None)
    starting = threading.Thread(target=run.start, args=(None, {"country": "US"}))
    starting.start()
    assert silent.asked.wait(WAIT)
    stopping = threading.Thread(target=run.stop)
    stopping.start()
    told = run._halt.wait(5)
    silent.over.set()
    stopping.join(WAIT)
    starting.join(WAIT)

    assert told, "the stop waited for the round"
    assert [(name, command) for name, command, _, _ in links.calls] == [
        (FIRST, "PLAN"), (FIRST, "START"), (FIRST, "STOP")]
    assert not run.running() and run._worker is None


def test_a_run_stopped_before_its_worker_says_that_it_did_not_start():
    links = Links()
    run = ScannerRun(links, real_registry(FIRST), None)
    first_round = run._reconcile

    def round_then_stop():
        first_round()
        run.stop()
    run._reconcile = round_then_stop

    said = run.start(None, {"country": "US"})

    assert (said["ok"], said["reason"]) == (False, "Stopped while the boards were being started.")
    assert not said["running"] and run._worker is None
    assert [command for _, command, _, _ in links.calls] == ["PLAN", "START", "STOP"]


# Every door above.

@pytest.fixture(params=DOORS)
def door(request):
    with DOORS[request.param](request) as made:
        yield made


def test_a_start_whose_body_arrives_during_stop_all_does_not_begin(door):
    before = door.left()

    answer = door.start(stopped=True)

    refused(answer, safety.STOPPED_FIRST.format(door.noun))
    door.over()
    assert not door.running() and door.left() == before


def test_a_start_let_in_first_is_named_by_stop_all_and_ends(door):
    assert door.start(stopped=False).status_code == 200
    assert door.running()

    assert door.service in door.press()

    assert not door.running()


def test_after_the_press_its_end_answers_and_the_same_start_begins(door):
    door.start(stopped=False)
    without = door.ended()
    door.press()

    answer = door.start(stopped=False)

    assert answer.status_code == 200, answer.json
    assert door.running()
    assert door.ended() == without
    assert not door.running()


def test_only_the_ask_at_the_start_holds_it_back(door):
    with patch.object(stop_gate, "beginning", lambda stopped: nullcontext(False)):
        answer = door.start(stopped=True)

    assert answer.status_code == 200, answer.json


@pytest.mark.parametrize(("path", "starts", "stops"), [
    ("/api/scanners/run", {"action": "start"}, {"action": "stop"}),
    (f"/api/scanners/nodes/{BOARD}/control", {"action": "identify"}, {"action": "stop"}),
    ("/api/scanners/hub", {"action": "pair", "confirm": True}, None),
    ("/api/aircraft/viewer", {"source": "auto"}, None),
    ("/api/aircraft/capture", {"on": True}, {"on": False}),
    ("/api/alerts/finder", {"action": "start", "key": BOARD}, {"action": "stop"}),
])
def test_a_locked_gate_still_answers_first(ws, path, starts, stops):  # noqa: F811
    wrong()

    assert ws.post(path, starts).status_code == 423
    if stops is not None:
        assert ws.post(path, stops).status_code != 423
