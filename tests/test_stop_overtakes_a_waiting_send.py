"""A stop for a board goes ahead of what still waits for that board's port."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from src.core import safety
from src.core.broadcast import BroadcastVerb, broadcast_capability
from src.core.device_manager import Origin
from src.core.serial_handler import WriteDisposition
from src.ui.web import arm_api
from tests.test_stop_before_a_start import COMMAND, PORT, REFUSED, typed
from tests.test_stop_before_the_body import INTENT, WAIT, Sender, second_client, soon
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_wire_terminal import LAB, desk  # noqa: F401

ARM = "/api/arm"
_BEFORE, _LAST = broadcast_capability("lxveos", BroadcastVerb.STOP_ALL)[1]
STOP_ALL = [line + "\n" for line in (*_BEFORE, _LAST)]
OVERTAKEN = safety.STOPPED_BOARD.format(PORT, "command")
STARTS = [{"step": "request"}, {"step": "confirm", "code": "123456"}]


@pytest.fixture(autouse=True)
def quiet_board(monkeypatch):
    monkeypatch.setattr(arm_api, "answered_within", lambda *args: False)


class Queue:
    """Requests that wait, each on a client of its own, while a run holds the port."""

    def __init__(self, desk, pool, monkeypatch):  # noqa: F811
        self.desk, self.pool, self.at_port = desk, pool, 0
        admitted = desk.dm._admitted

        def counted(*args, **kwargs):
            self.at_port += 1
            return admitted(*args, **kwargs)
        monkeypatch.setattr(desk.dm, "_admitted", counted)

    def ask(self, path, **fields):
        client, headers = second_client(self.desk.app, self.desk.client)
        return self.pool.submit(client.post, path, json=dict(fields, port=PORT), headers=headers)

    def waits(self, path, **fields):
        before = self.at_port
        reply = self.ask(path, **fields)
        soon(lambda: self.at_port > before or reply.done())
        assert not reply.done(), reply.result().json
        return reply

    def stop_board(self):
        client, headers = second_client(self.desk.app, self.desk.client)
        reply = self.pool.submit(client.post, INTENT, headers=headers,
                                 json={"verb": "stop_all", "ports": [PORT]})
        soon(lambda: self.desk.dm._stopping.get(PORT) or reply.done())
        assert not reply.done(), reply.result().json
        return reply


@contextmanager
def held_port(desk, monkeypatch):  # noqa: F811
    """A run holds the port until the block ends. Every request then has its answer."""
    held, release = Event(), Event()

    def run():
        with desk.dm.hold(PORT, desk.dm.bind(PORT)):
            held.set()
            assert release.wait(WAIT)

    with ThreadPoolExecutor(8) as pool:
        running = pool.submit(run)
        assert held.wait(WAIT)
        try:
            yield Queue(desk, pool, monkeypatch)
        finally:
            release.set()
        running.result(WAIT)


def refused(reply):
    answer = reply.result(WAIT)
    assert (answer.status_code, answer.json["error"]) == (409, OVERTAKEN)


@pytest.fixture
def board(desk):  # noqa: F811
    found = desk.board(PORT, "lxveos")
    desk.start()
    return found


@pytest.mark.parametrize("step", STARTS)
@pytest.mark.parametrize("token", ["header", "body"])
def test_an_arm_step_whose_body_arrives_during_stop_all_is_not_sent(
        desk, board, step, token):  # noqa: F811
    post = Sender(desk.app, desk.client)
    answer = post(ARM, dict(step, port=PORT), stopped=True, token=token)
    assert post.answers[0].status_code == 200
    assert board.wire == STOP_ALL
    assert (answer.status_code, answer.json["error"]) == (409, REFUSED.format("command"))
    again = post.client.post(ARM, json=dict(step, port=PORT), headers=post.headers)
    assert again.status_code == 200
    assert len(board.wire) == len(STOP_ALL) + 1


def test_a_stop_clears_the_arms_that_wait_and_keeps_every_stop(
        desk, board, monkeypatch):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        first = queue.waits(COMMAND, command="disarm")
        arms = [queue.waits(ARM, **step) for step in STARTS]
        second = queue.waits(ARM, step="disarm")
    assert board.wire == ["disarm\n"] * 2
    assert [reply.result(WAIT).status_code for reply in (first, second)] == [200, 200]
    for reply in arms:
        refused(reply)


def test_an_arm_asked_for_after_the_stop_still_goes(desk, board, monkeypatch):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        early = queue.waits(ARM, step="request")
        stop = queue.waits(ARM, step="disarm")
        late = queue.waits(ARM, step="request")
    refused(early)
    assert stop.result(WAIT).status_code == late.result(WAIT).status_code == 200
    assert sorted(board.wire) == ["arm\n", "disarm\n"]


@pytest.mark.parametrize("stop", ["typed", "disarm", "checked"])
@pytest.mark.parametrize("start", ["arm", "attack"])
def test_every_stop_for_one_board_clears_what_waits_there(
        desk, board, monkeypatch, start, stop):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        waiting = (queue.waits(ARM, step="request") if start == "arm" else
                   queue.waits(COMMAND, command=LAB, confirm=True))
        stopping = (queue.stop_board() if stop == "checked" else
                    queue.waits(ARM, step="disarm") if stop == "disarm" else
                    queue.waits(COMMAND, command="disarm"))
    refused(waiting)
    if start == "attack":
        assert waiting.result().json["disposition"] == WriteDisposition.DEFINITELY_NOT_WRITTEN
    assert stopping.result(WAIT).status_code == 200
    assert board.wire == (STOP_ALL if stop == "checked" else ["disarm\n"])


def test_a_stop_for_another_board_clears_nothing_here(desk, monkeypatch):  # noqa: F811
    board, other = desk.board(PORT, "lxveos"), desk.board("COM8", "lxveos")
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        waiting = queue.waits(ARM, step="request")
        reply = desk.client.post(ARM, json={"step": "disarm", "port": "COM8"},
                                 headers=desk.headers)
        assert reply.status_code == 200
    assert waiting.result(WAIT).status_code == 200
    assert (board.wire, other.wire) == (["arm\n"], ["disarm\n"])


@pytest.mark.parametrize("door", ["socket", "terminal"])
def test_the_other_doors_for_a_line_are_cleared_too(desk, monkeypatch, door):  # noqa: F811
    board = desk.board(PORT)
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        before = queue.at_port
        waiting = queue.pool.submit(typed, desk, door, "help")
        soon(lambda: queue.at_port > before or waiting.done())
        assert not waiting.done()
        queue.waits(COMMAND, command="stopscan")
    answer = waiting.result(WAIT)
    assert board.wire == ["stopscan\n"]
    if door == "socket":
        assert f"[{OVERTAKEN}]" in answer
    else:
        assert (answer.status_code, answer.json["error"]) == (409, OVERTAKEN)


@pytest.mark.parametrize("line, sent", [("scan -t ap", False), ("disarm", True)])
def test_a_rules_line_that_waits_is_cleared_unless_it_stops(
        desk, board, monkeypatch, line, sent):  # noqa: F811
    desk.dm.get_device(PORT).firmware_forced = True
    with held_port(desk, monkeypatch) as queue:
        before = queue.at_port
        routed = queue.pool.submit(desk.hub._route, PORT, line)
        soon(lambda: queue.at_port > before or routed.done())
        assert not routed.done(), routed.result()
        stop = queue.waits(ARM, step="disarm")
    assert stop.result(WAIT).status_code == 200
    assert routed.result(WAIT) == ("" if sent else OVERTAKEN)
    assert board.wire == ["disarm\n"] * (1 + sent)
    assert desk.hub._route(PORT, line) == ""


def test_the_apps_own_line_clears_nothing(desk, board, monkeypatch):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        waiting = queue.waits(ARM, step="request")
        before = queue.at_port
        own = queue.pool.submit(desk.dm.send_text, PORT, "disarm", origin=Origin.STEP)
        soon(lambda: queue.at_port > before)
    own.result(WAIT)
    assert waiting.result(WAIT).status_code == 200
    assert sorted(board.wire) == ["arm\n", "disarm\n"]
