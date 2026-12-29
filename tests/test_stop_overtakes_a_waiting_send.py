"""A stop for a board goes ahead of what still waits for that board's port."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, get_ident

import pytest

from src.core import action_resolver, broadcast, safety
from src.core.broadcast import BroadcastVerb, broadcast_capability
from src.core.device_manager import Origin, PortRunning, Presses, SendRefused, Stop
from src.core.serial_handler import WriteDisposition, WriteErrorCode, WriteReceipt
from src.core.stop_order import DISARM, StopOrder
from src.core.stop_order import STOP_ALL as EVERYTHING
from src.protocols import flipper
from src.ui.web import arm_api
from tests.test_ctrl_c_press import managed, real_connection
from tests.test_stop_before_a_start import COMMAND, PORT, REFUSED, typed
from tests.test_stop_before_the_body import INTENT, WAIT, Sender, second_client, soon
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_wire_terminal import LAB, desk  # noqa: F401

ARM, BATCH, OTHER = "/api/arm", "/api/broadcast", "COM8"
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

    def stop_board(self, **every):
        client, headers = second_client(self.desk.app, self.desk.client)
        reply = self.pool.submit(client.post, INTENT, headers=headers,
                                 json=every or {"verb": "stop_all", "ports": [PORT]})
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


STOPS = {"checked": (INTENT, {"verb": "stop_all", "ports": [PORT]}),
         "typed": (COMMAND, {"port": PORT, "command": "disarm"}),
         "disarm": (ARM, {"port": PORT, "step": "disarm"}),
         "batch": (BATCH, {"ports": [PORT], "command": "disarm"})}


def while_the_body_arrives(desk, stop):  # noqa: F811
    """A sender whose body is read only once the *stop* for one board has its answer."""
    sender = Sender(desk.app, desk.client)
    path, fields = STOPS[stop]

    def ask():
        with ThreadPoolExecutor(1) as pool:
            sender.answers.append(pool.submit(
                sender.other.post, path, json=fields, headers=sender.headers).result(WAIT))
    sender._stop_all = ask
    return sender


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("path, fields", [
    (ARM, {"port": PORT, "step": "request"}), (COMMAND, {"port": PORT, "command": "help"})])
def test_a_request_whose_body_arrives_during_a_stop_for_its_board_is_not_sent(
        desk, board, path, fields, stop):  # noqa: F811
    post = while_the_body_arrives(desk, stop)
    answer = post(path, fields, stopped=True)
    assert post.answers[0].status_code == 200
    assert board.wire == (STOP_ALL if stop == "checked" else ["disarm\n"])
    refused_now = (answer.status_code, answer.json["error"])
    assert refused_now == (409, OVERTAKEN)
    assert post.client.post(path, json=fields, headers=post.headers).status_code == 200


@pytest.mark.parametrize("stop", ["checked", "all"])
def test_a_line_for_several_boards_whose_body_arrives_during_a_stop_is_not_sent(
        desk, board, stop):  # noqa: F811
    post = Sender(desk.app, desk.client) if stop == "all" else while_the_body_arrives(desk, stop)
    answer = post(BATCH, {"ports": [PORT], "command": "help"}, stopped=True)
    said = REFUSED.format("command") if stop == "all" else OVERTAKEN
    assert board.wire == STOP_ALL
    assert answer.json["results"] == [{"port": PORT, "error": said}]


def ready_action(desk, verb):  # noqa: F811
    plans = desk.client.get("/api/broadcast/intents?ports=" + PORT).json
    return next(plan for plan in plans if plan["verb"] == verb)["signature"]


@pytest.mark.parametrize("stop", ["checked", "all"])
def test_a_ready_action_whose_body_arrives_during_a_stop_is_not_sent(desk, stop):  # noqa: F811
    board = desk.board(PORT)
    desk.start()
    fields = {"verb": "ble_scan", "ports": [PORT], "signature": ready_action(desk, "ble_scan"),
              "confirm": True}
    post = Sender(desk.app, desk.client) if stop == "all" else while_the_body_arrives(desk, stop)
    answer = post(INTENT, fields, stopped=True)
    assert board.wire == ["stopscan\n"]
    said = REFUSED.format("command") if stop == "all" else OVERTAKEN
    assert [row["detail"] for row in answer.json["results"]] == [said]
    again = post.client.post(INTENT, json=fields, headers=post.headers)
    assert again.json["sent"] == 1 and len(board.wire) > 1


def test_what_is_asked_after_stop_all_goes_while_its_boards_are_still_waited_for(
        desk, board, monkeypatch):  # noqa: F811
    planned, resume, plan = Event(), Event(), desk.hub.broadcast.plan

    def slow(*args, **kwargs):
        planned.set()
        assert resume.wait(WAIT)
        return plan(*args, **kwargs)
    monkeypatch.setattr(desk.hub.broadcast, "plan", slow)
    client, headers = second_client(desk.app, desk.client)
    with held_port(desk, monkeypatch) as queue:
        early = queue.waits(ARM, step="request")
        stop = queue.pool.submit(client.post, INTENT, json={"verb": "stop_all"}, headers=headers)
        try:
            assert planned.wait(WAIT)
            late = [queue.waits(COMMAND, command="help"), queue.waits(ARM, step="request")]
        finally:
            resume.set()
        soon(lambda: desk.dm._stopping.get(PORT) or stop.done())
    assert stop.result(WAIT).json["sent"] == 1
    assert [reply.result(WAIT).status_code for reply in late] == [200, 200]
    answer = early.result(WAIT)
    assert (answer.status_code, answer.json["error"]) == (409, REFUSED.format("command"))


def test_a_rules_line_does_not_go_once_stop_all_was_pressed(
        desk, board, monkeypatch):  # noqa: F811
    desk.dm.get_device(PORT).firmware_forced = True
    planned, resume, plan = Event(), Event(), desk.hub.broadcast.plan

    def slow(*args, **kwargs):
        planned.set()
        assert resume.wait(WAIT)
        return plan(*args, **kwargs)
    monkeypatch.setattr(desk.hub.broadcast, "plan", slow)
    with ThreadPoolExecutor(1) as pool:
        try:
            with held_port(desk, monkeypatch) as queue:
                routed = queue.pool.submit(desk.hub._route, PORT, "help")
                soon(lambda: queue.at_port or routed.done())
                assert not routed.done()
                client, headers = second_client(desk.app, desk.client)
                stop = pool.submit(client.post, INTENT, json={"verb": "stop_all"}, headers=headers)
                assert planned.wait(WAIT)
        finally:
            resume.set()
        assert stop.result(WAIT).json["sent"] == 1
    assert routed.result(WAIT) == REFUSED.format("command")
    assert board.wire == STOP_ALL


@pytest.mark.parametrize("owed", [False, True])
def test_a_second_checked_stop_clears_what_waits_though_the_first_still_does(
        desk, board, monkeypatch, owed):  # noqa: F811
    if owed:
        chosen = action_resolver.send_chosen_stop
        monkeypatch.setattr(action_resolver, "send_chosen_stop",
                            lambda *args, **given: chosen(*args, **{**given, "wait": 0.0}))
    path, fields = STOPS["checked"]
    with held_port(desk, monkeypatch) as queue:
        if owed:
            first = desk.client.post(path, json=fields, headers=desk.headers)
            assert first.json["owed"] == 1
        else:
            first = queue.stop_board()
        waiting = queue.waits(ARM, step="request")
        again = press(desk, queue.pool)
        if owed:
            assert outcome(again) == "owed"
        else:
            at_the_port(desk, [first, again], 2)
    if not owed:
        assert outcomes(first, again) == ["already_stopping", "sent"]
    refused(waiting)
    assert board.wire == STOP_ALL


def test_a_second_stop_goes_when_a_line_went_after_the_first(
        desk, board, monkeypatch):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, "checked")
    with ThreadPoolExecutor(2) as pool:
        pressed = press(desk, pool)
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool)) == "sent"
            reply = desk.client.post(ARM, json={"port": PORT, "step": "request"},
                                     headers=desk.headers)
            assert reply.status_code == 200
        finally:
            go.set()
        assert outcome(pressed) == "sent"
    assert board.wire == [*STOP_ALL, "arm\n", *STOP_ALL]


def test_a_later_board_of_a_batch_stopped_meanwhile_gets_nothing(
        desk, monkeypatch):  # noqa: F811
    board, other = desk.board(PORT, "lxveos"), desk.board(OTHER, "lxveos")
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        batch = queue.waits(BATCH, ports=[PORT, OTHER], command="help")
        stop = desk.client.post(INTENT, json={"verb": "stop_all", "ports": [OTHER]},
                                headers=desk.headers)
        assert stop.json["sent"] == 1
    assert batch.result(WAIT).json["sent"] == 1
    assert (board.wire, other.wire) == (["help\n"], STOP_ALL)


def test_a_stop_typed_to_several_boards_clears_what_waits_on_each(
        desk, monkeypatch):  # noqa: F811
    board, other = desk.board(PORT, "lxveos"), desk.board(OTHER, "lxveos")
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        waiting = queue.waits(ARM, step="request")
        batch = queue.waits(BATCH, ports=[PORT, OTHER], command="disarm")
    refused(waiting)
    assert batch.result(WAIT).json["sent"] == 2
    assert board.wire == other.wire == ["disarm\n"]


def test_a_disarm_after_a_stop_all_does_not_stand_in_for_the_next_one(
        desk, board, monkeypatch):  # noqa: F811
    dispatch, done, resume = desk.hub.broadcast.dispatch, Event(), Event()

    def slow(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        if not done.is_set():
            done.set()
            assert resume.wait(WAIT)
        return result
    monkeypatch.setattr(desk.hub.broadcast, "dispatch", slow)
    client, headers = second_client(desk.app, desk.client)
    path, fields = STOPS["checked"]
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.post, path, json=fields, headers=headers)
        try:
            assert done.wait(WAIT) and board.wire == STOP_ALL
            for step, sent in ((COMMAND, {"command": "help"}), (ARM, {"step": "disarm"})):
                reply = desk.client.post(step, json=dict(sent, port=PORT), headers=desk.headers)
                assert reply.status_code == 200
            again = desk.client.post(path, json=fields, headers=desk.headers).json
        finally:
            resume.set()
        assert first.result(WAIT).json["sent"] == 1
    assert again["sent"] == 1
    assert board.wire == [*STOP_ALL, "help\n", "disarm\n", *STOP_ALL]


@pytest.mark.parametrize("ports", [None, [PORT]])
def test_a_stop_all_sent_straight_through_the_engine_clears_what_waits(
        desk, board, monkeypatch, ports):  # noqa: F811
    desk.dm.get_device(PORT).firmware_forced = True
    engine = desk.hub.broadcast
    with held_port(desk, monkeypatch) as queue:
        routed = queue.pool.submit(desk.hub._route, PORT, "help")
        soon(lambda: queue.at_port or routed.done())
        assert not routed.done()
        waiting = queue.waits(ARM, step="request")
        stop = queue.pool.submit(engine.dispatch, engine.plan(BroadcastVerb.STOP_ALL, ports),
                                 confirmed=True, origin=Origin.PERSON)
        soon(lambda: desk.dm._stopping.get(PORT) or stop.done())
        assert not stop.done()
    assert [result.status for result in stop.result(WAIT)] == ["sent"]
    assert routed.result(WAIT) == OVERTAKEN
    refused(waiting)
    assert board.wire == STOP_ALL
    assert desk.hub._route(PORT, "help") == ""


@pytest.fixture
def first_stop(desk, monkeypatch):  # noqa: F811
    """Presses STOP ALL for the board on another page and keeps that request open once its
    lines were sent, or failed, until the test ends."""
    dispatch, done, resume = desk.hub.broadcast.dispatch, Event(), Event()

    def slow(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        if not done.is_set():
            done.set()
            assert resume.wait(WAIT)
        return result
    monkeypatch.setattr(desk.hub.broadcast, "dispatch", slow)
    path, fields = STOPS["checked"]
    with ThreadPoolExecutor(1) as pool:
        def press():
            client, headers = second_client(desk.app, desk.client)
            reply = pool.submit(client.post, path, json=fields, headers=headers)
            assert done.wait(WAIT)
            return reply
        try:
            yield press
        finally:
            resume.set()


def zero_bytes(_line):
    failure = OSError("no byte went")
    failure.receipt = WriteReceipt(
        WriteDisposition.DEFINITELY_NOT_WRITTEN, 1, 0, WriteErrorCode.ZERO_WRITE)
    raise failure


def may_have_gone(_line):
    raise OSError("the port went away")


@pytest.mark.parametrize("fails", ["zero bytes", "not known", "last line", "before the port"])
def test_a_stop_that_was_not_delivered_does_not_stand_in_for_the_next(
        desk, board, first_stop, monkeypatch, fails):  # noqa: F811
    write = board.write
    with monkeypatch.context() as broken:
        if fails == "before the port":
            def no_run(*args, **given):
                raise RuntimeError("the run failed")
            broken.setattr(action_resolver, "send_chosen_stop", no_run)
        else:
            fail = may_have_gone if fails == "not known" else zero_bytes
            broken.setattr(board, "write", lambda line: (
                write(line) if fails == "last line" and not line.startswith(_LAST)
                else fail(line)))
        first_stop()
    before = [line + "\n" for line in _BEFORE] if fails == "last line" else []
    assert board.wire == before
    path, fields = STOPS["checked"]
    again = desk.client.post(path, json=fields, headers=desk.headers).json
    assert (again["sent"], again["already_stopping"]) == (1, 0)
    assert board.wire == before + STOP_ALL


def test_a_stop_on_a_connection_that_ended_does_not_stand_in_for_the_next(
        desk, board, first_stop):  # noqa: F811
    first_stop()
    assert board.wire == STOP_ALL
    path, fields = STOPS["checked"]
    replaced = desk.relink(PORT)
    again = desk.client.post(path, json=fields, headers=desk.headers).json
    assert (again["sent"], again["already_stopping"]) == (1, 0)
    assert replaced.wire == STOP_ALL


def test_a_stop_still_to_go_on_a_connection_that_ended_does_not_stand_in_either(
        desk, board, monkeypatch):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, "checked")
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool)
        try:
            assert placed.wait(WAIT)
            replaced = desk.relink(PORT)
            assert outcome(press(desk, pool)) == "sent"
        finally:
            go.set()
        assert outcome(first) == "failed"
    assert (board.wire, replaced.wire) == ([], STOP_ALL)


def test_a_disarm_on_a_connection_that_ended_does_not_stand_in_for_the_next(
        desk, board, monkeypatch):  # noqa: F811
    sent, resume = Event(), Event()

    def held(*args):
        if not sent.is_set():
            sent.set()
            assert resume.wait(WAIT)
        return False
    monkeypatch.setattr(arm_api, "answered_within", held)
    client, headers = second_client(desk.app, desk.client)
    path, fields = STOPS["disarm"]
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.post, path, json=fields, headers=headers)
        try:
            assert sent.wait(WAIT) and board.wire == ["disarm\n"]
            replaced = desk.relink(PORT)
            again = desk.client.post(path, json=fields, headers=desk.headers).json
        finally:
            resume.set()
        assert first.result(WAIT).status_code == 200
    assert again["status"] != "already_disarming"
    assert replaced.wire == ["disarm\n"]


def press(desk, pool, stop="checked"):  # noqa: F811
    """A person presses *stop* for the board on a page of their own."""
    client, headers = second_client(desk.app, desk.client)
    path, fields = STOPS[stop]
    return pool.submit(client.post, path, json=fields, headers=headers)


def outcome(reply):
    said = (reply.result(WAIT) if hasattr(reply, "result") else reply).json
    if "results" in said:
        return said["results"][0]["status"]
    return {"already_disarming": "already_stopping"}.get(said.get("status"), said.get(
        "status", "failed"))


def outcomes(*replies):
    return sorted(map(outcome, replies))


def at_the_port(desk, replies, many):  # noqa: F811
    """Wait until *many* STOP ALL presses wait for the port, none of them answered."""
    soon(lambda: desk.dm._stopping.get(PORT) == many or any(reply.done() for reply in replies))
    assert not any(reply.done() for reply in replies)


def first_press_waits(desk, monkeypatch, stop):  # noqa: F811
    """The first press that has taken its place waits before the port until it is let go."""
    placed, go = Event(), Event()
    where, name = ((action_resolver, "send_chosen_stop") if stop == "checked"
                   else (desk.dm, "send_text"))
    real = getattr(where, name)

    def late(*args, **given):
        if not placed.is_set():
            placed.set()
            assert go.wait(WAIT)
        return real(*args, **given)
    monkeypatch.setattr(where, name, late)
    return placed, go


WIRE = {"checked": STOP_ALL, "disarm": ["disarm\n"]}


@pytest.mark.parametrize("stop", WIRE)
def test_a_press_that_waited_for_a_stop_that_failed_is_sent(
        desk, board, monkeypatch, stop):  # noqa: F811
    write, writing, fail = board.write, Event(), Event()

    def first_fails(line):
        if writing.is_set():
            return write(line)
        writing.set()
        assert fail.wait(WAIT)
        return zero_bytes(line)
    monkeypatch.setattr(board, "write", first_fails)
    with ThreadPoolExecutor(2) as pool:
        queue = Queue(desk, pool, monkeypatch)
        first = press(desk, pool, stop)
        try:
            assert writing.wait(WAIT)
            second = press(desk, pool, stop)
            soon(lambda: queue.at_port > 1 or desk.dm._stopping.get(PORT) == 2 or second.done())
        finally:
            fail.set()
        assert (outcome(first), outcome(second)) == ("failed", "sent")
    assert board.wire == WIRE[stop]


@pytest.mark.parametrize("stop", WIRE)
def test_a_press_is_left_out_once_a_stop_was_written_after_it(
        desk, board, monkeypatch, stop):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, stop)
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool, stop)
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool, stop)) == "sent"
            assert board.wire == WIRE[stop]
        finally:
            go.set()
        assert outcome(first) == "already_stopping"
    assert board.wire == WIRE[stop]


ANEW = {"checked": "stopscan\n", "disarm": "disarm\n"}


@pytest.mark.parametrize("forced", [True, False])
@pytest.mark.parametrize("stop", WIRE)
def test_a_press_that_waited_is_sent_once_the_board_has_another_name(
        desk, board, monkeypatch, stop, forced):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, stop)
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool, stop)
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool, stop)) == "sent"
            assert board.wire == WIRE[stop]
            assert desk.dm.set_firmware(PORT, "marauder", forced=forced)
        finally:
            go.set()
        assert outcome(first) == "sent"
    assert board.wire == WIRE[stop] + [ANEW[stop]]


@pytest.mark.parametrize("stop", WIRE)
def test_a_name_given_and_given_back_ends_the_cover_too(
        desk, board, monkeypatch, stop):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, stop)
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool, stop)
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool, stop)) == "sent"
            assert desk.dm.set_firmware(PORT, "marauder", forced=True)
            assert desk.dm.set_firmware(PORT, "lxveos", forced=True)
        finally:
            go.set()
        assert outcome(first) == "sent"
    assert board.wire == WIRE[stop] * 2


def test_a_name_that_lands_before_a_waiting_disarm_is_decided_sends_it(
        desk, board, monkeypatch):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, "disarm")
    dm, landed, naming = desk.dm, [], []
    before, covered = dm.generation(PORT), dm.stop_order.covered
    lock, events = dm._lock, []

    class ManagerLock:
        def __enter__(self):
            lock.acquire()
            events.append((get_ident(), "acquire"))

        def __exit__(self, *exc):
            events.append((get_ident(), "release"))
            lock.release()

    class Generations(dict):
        def get(self, port, default=None):
            if port == PORT:
                events.append((get_ident(), "generation"))
            return super().get(port, default)

    def as_a_name_arrives(*asked):
        monkeypatch.setattr(dm.stop_order, "covered", covered)
        # A name needs this lock: it lands now, or not before the cover is decided.
        landed.append(lock.acquire(blocking=False))
        if landed[0]:
            lock.release()
        naming.append(pool.submit(dm.set_firmware, PORT, "marauder", forced=True))
        if landed[0]:
            soon(lambda: dm.generation(PORT) != before)
        result = covered(*asked)
        events.append((get_ident(), "covered"))
        return result

    with ThreadPoolExecutor(3) as pool:
        first = press(desk, pool, "disarm")
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool, "disarm")) == "sent"
            monkeypatch.setattr(dm, "_lock", ManagerLock())
            monkeypatch.setattr(dm, "_firmware_generation", Generations(dm._firmware_generation))
            monkeypatch.setattr(dm.stop_order, "covered", as_a_name_arrives)
        finally:
            go.set()
        assert outcome(first) == ("sent" if landed[0] else "already_stopping")
        assert naming[0].result(WAIT)
    (deciding,) = (thread for thread, event in events if event == "covered")
    sequence = [event for thread, event in events if thread == deciding]
    decision = sequence.index("covered")
    assert sequence[decision - 2:decision + 2] == ["acquire", "generation", "covered", "release"]
    assert board.wire == ["disarm\n"] * (1 + landed[0])
    assert dm.get_device(PORT).firmware == "marauder"


def test_a_name_given_as_a_disarm_goes_out_ends_its_cover(desk, board, monkeypatch):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, "disarm")
    write = board.write

    def and_the_board_is_named(line):
        went = write(line)
        monkeypatch.setattr(board, "write", write)
        assert desk.dm.set_firmware(PORT, "marauder", forced=True)
        return went
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool, "disarm")
        try:
            assert placed.wait(WAIT)
            monkeypatch.setattr(board, "write", and_the_board_is_named)
            assert outcome(press(desk, pool, "disarm")) == "sent"
            assert desk.dm.get_device(PORT).firmware == "marauder"
        finally:
            go.set()
        assert outcome(first) == "sent"
    assert board.wire == ["disarm\n"] * 2


def test_presses_that_wait_while_a_board_is_named_still_write_one_stop(
        desk, board, monkeypatch):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        replies = [press(desk, queue.pool) for _ in range(2)]
        at_the_port(desk, replies, 2)
        assert desk.dm.set_firmware(PORT, "marauder", forced=True)
    assert outcomes(*replies) == ["already_stopping", "sent"]
    assert board.wire == ["stopscan\n"]


def test_of_two_presses_that_wait_the_second_goes_when_the_first_fails(
        desk, board, monkeypatch):  # noqa: F811
    write, failed = board.write, Event()

    def first_fails(line):
        if failed.is_set():
            return write(line)
        failed.set()
        return zero_bytes(line)
    with held_port(desk, monkeypatch) as queue:
        replies = [press(desk, queue.pool) for _ in range(2)]
        at_the_port(desk, replies, 2)
        monkeypatch.setattr(board, "write", first_fails)
    assert outcomes(*replies) == ["failed", "sent"]
    assert board.wire == STOP_ALL


@pytest.mark.parametrize("stop", WIRE)
def test_a_press_made_after_a_stop_was_written_is_sent_again(
        desk, board, first_stop, monkeypatch, stop):  # noqa: F811
    if stop == "checked":
        first_stop()
        assert outcome(desk.client.post(STOPS[stop][0], json=STOPS[stop][1],
                                        headers=desk.headers)) == "sent"
    else:
        sent, resume = Event(), Event()

        def held(*args):
            if not sent.is_set():
                sent.set()
                assert resume.wait(WAIT)
            return False
        monkeypatch.setattr(arm_api, "answered_within", held)
        with ThreadPoolExecutor(2) as pool:
            first = press(desk, pool, stop)
            try:
                assert sent.wait(WAIT)
                assert outcome(press(desk, pool, stop)) == "sent"
            finally:
                resume.set()
            assert outcome(first) == "sent"
    assert board.wire == WIRE[stop] * 2


def test_three_presses_that_wait_write_one_stop_and_clear_an_arm(
        desk, board, monkeypatch):  # noqa: F811
    with held_port(desk, monkeypatch) as queue:
        waiting = queue.waits(ARM, step="request")
        replies = [press(desk, queue.pool) for _ in range(3)]
        at_the_port(desk, replies, 3)
    assert outcomes(*replies) == ["already_stopping", "already_stopping", "sent"]
    refused(waiting)
    assert board.wire == STOP_ALL


def test_two_presses_that_give_up_waiting_together_owe_one_stop(
        desk, board, monkeypatch):  # noqa: F811
    released, waiting = desk.dm._released, []
    wait_for = released.wait_for

    def together(ready, wait=None):
        """Both have looked for a stop owed already before either gives up."""
        waiting.append(ready)
        released.notify_all()
        assert wait_for(lambda: len(waiting) >= 2, WAIT)
        return wait_for(ready, 0)
    with held_port(desk, monkeypatch) as queue:
        monkeypatch.setattr(released, "wait_for", together)
        replies = [press(desk, queue.pool) for _ in range(2)]
        assert outcomes(*replies) == ["owed", "owed"]
        monkeypatch.setattr(released, "wait_for", wait_for)
        assert len({reply.result().json["results"][0]["owed_id"] for reply in replies}) == 1
        assert board.wire == []
    assert board.wire == STOP_ALL


HERE, THERE = object(), object()


@pytest.mark.parametrize("change, covered", [
    ({}, True), ({"since": None}, False), ({"kind": ""}, False), ({"kind": DISARM}, False),
    ({"on": THERE}, False), ({"on": None}, False), ({"port": OTHER}, False),
    ({"named": 2}, False)])
def test_a_written_stop_covers_only_an_earlier_press_of_its_kind_and_connection(change, covered):
    order = StopOrder()
    order.ask([PORT])
    asked = dict(port=PORT, kind=EVERYTHING, on=HERE, since=order.admit().place, named=1)
    assert order.covered(**asked) is False
    order.reached(PORT, EVERYTHING, HERE, 1)
    assert order.covered(**{**asked, **change}) is covered


def test_a_written_stop_covers_no_later_press_and_none_once_a_line_came():
    order = StopOrder()
    early = order.admit().place
    order.reached(PORT, EVERYTHING, HERE, 1)
    assert order.covered(PORT, EVERYTHING, HERE, order.admit().place, 1) is False
    order.writing(OTHER)
    assert order.covered(PORT, EVERYTHING, HERE, early, 1) is True
    order.writing(PORT)
    assert order.covered(PORT, EVERYTHING, HERE, early, 1) is False


def test_a_stop_whose_last_line_failed_covers_no_press(desk, board, monkeypatch):  # noqa: F811
    write, failed = board.write, Event()

    def last_fails_once(line):
        if line.startswith(_LAST) and not failed.is_set():
            failed.set()
            return zero_bytes(line)
        return write(line)
    monkeypatch.setattr(board, "write", last_fails_once)
    with held_port(desk, monkeypatch) as queue:
        replies = [press(desk, queue.pool) for _ in range(2)]
        at_the_port(desk, replies, 2)
    assert outcomes(*replies) == ["failed", "sent"]
    assert board.wire == [*STOP_ALL[:-1], *STOP_ALL]


def test_a_stop_a_flipper_may_not_have_read_covers_no_press(desk, monkeypatch):  # noqa: F811
    board = desk.board(PORT, "flipper")
    monkeypatch.setattr(type(board), "dtr_taken", property(lambda self: False))
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        replies = [press(desk, queue.pool) for _ in range(2)]
        at_the_port(desk, replies, 2)
    assert outcomes(*replies) == ["sent", "sent"]
    for reply in replies:
        assert reply.result().json["results"][0]["detail"] == flipper.STOP_ALL_LINE_LOW.format(
            port=PORT)
    assert len(board.wire) == 2


def test_a_flipper_s_line_that_opens_after_a_stop_makes_no_cover_of_it(
        desk, monkeypatch):  # noqa: F811
    board = desk.board(PORT, "flipper")
    now, write = [False], board.write_bytes
    monkeypatch.setattr(type(board), "dtr_taken", property(lambda self: now[0]))

    def and_the_line_opens(payload):
        write(payload)
        now[0] = True
    monkeypatch.setattr(board, "write_bytes", and_the_line_opens)
    desk.start()
    with held_port(desk, monkeypatch) as queue:
        replies = [press(desk, queue.pool) for _ in range(2)]
        at_the_port(desk, replies, 2)
    assert outcomes(*replies) == ["sent", "sent"]
    low = flipper.STOP_ALL_LINE_LOW.format(port=PORT)
    assert sorted(reply.result().json["results"][0]["detail"] == low for reply in replies) == [
        False, True]
    assert len(board.wire) == 2


@pytest.mark.parametrize("during", [False, True])
def test_only_the_line_while_a_stop_goes_out_says_whether_a_flipper_could_read_it(during):
    conn = real_connection(PORT)
    dm, port = managed(conn), conn._serial
    conn.set_dtr(during)
    write = port.write

    def and_the_line_moves(payload):
        size = write(payload)
        conn.set_dtr(not during)
        return size
    port.write = and_the_line_moves
    since = dm.stop_order.admit().place

    def stop_all():
        stop = Stop(EVERYTHING, since=since)
        return dm.send(PORT, Presses(3), origin=Origin.PERSON, stop=stop).delivered, stop.covered

    assert stop_all() == (True, False)
    assert dm.stop_order.covered(
        PORT, EVERYTHING, dm.bind(PORT), since, dm.generation(PORT)) is during
    port.write = write
    if not during:
        assert stop_all() == (True, False)
    assert stop_all() == (False, True)
    assert port.written == [b"\x03\x03\x03"] * (1 if during else 2)


@pytest.mark.parametrize("during", [False, True], ids=["high, low, high", "low, high, low"])
def test_a_line_that_moves_for_one_stop_alone_says_whether_that_stop_was_read(during):
    conn = real_connection(PORT)
    dm, port = managed(conn), conn._serial
    conn.set_dtr(not during)
    write = port.write

    def and_the_line_moves_back(payload):
        size = write(payload)
        conn.set_dtr(not during)
        return size
    port.write = and_the_line_moves_back
    since = dm.stop_order.admit().place

    sent = dm.send(PORT, Presses(3), origin=Origin.PERSON, stop=Stop(EVERYTHING, since=since),
                   before_write=lambda: conn.set_dtr(during))

    assert (sent.delivered, sent.line_open) == (True, during)
    assert dm.stop_order.covered(
        PORT, EVERYTHING, dm.bind(PORT), since, dm.generation(PORT)) is during


@pytest.mark.parametrize("during, after, then, covered", [
    (True, False, Presses(3), True), (False, True, "subghz rx", False),
    (True, True, "subghz rx", False)],
    ids=["a stop on a low line leaves the cover", "a start on a high line makes none",
         "a start undoes the cover"])
def test_what_the_confirmation_of_a_stop_sends_comes_after_that_stop(during, after, then, covered):
    conn = real_connection(PORT)
    dm = managed(conn)
    conn.set_dtr(during)
    since = dm.stop_order.admit().place

    def confirm():
        conn.set_dtr(after)
        stop = Stop(EVERYTHING) if isinstance(then, Presses) else False
        assert dm.send(PORT, then, origin=Origin.PERSON, stop=stop).delivered

    sent = dm.send(PORT, Presses(3), origin=Origin.PERSON, stop=Stop(EVERYTHING, since=since),
                   before_write=lambda: confirm)

    assert (sent.delivered, sent.line_open) == (True, during)
    assert len(conn._serial.written) == 2
    assert dm.stop_order.covered(
        PORT, EVERYTHING, dm.bind(PORT), since, dm.generation(PORT)) is covered


def test_a_line_that_was_refused_does_not_undo_the_stop_before_it(
        desk, board, monkeypatch):  # noqa: F811
    placed, go = first_press_waits(desk, monkeypatch, "checked")
    with ThreadPoolExecutor(2) as pool:
        first = press(desk, pool)
        try:
            assert placed.wait(WAIT)
            assert outcome(press(desk, pool)) == "sent"
            with pytest.raises(SendRefused):
                desk.dm.send_text(PORT, "arm", origin=Origin.PERSON, unless=lambda: True)
        finally:
            go.set()
        assert outcome(first) == "already_stopping"
    assert board.wire == STOP_ALL


@contextmanager
def held_until(desk):  # noqa: F811
    """A run holds the port until the event is set. Gives it and the run, which may still be
    going when the block ends."""
    held, release = Event(), Event()

    def run():
        with desk.dm.hold(PORT, desk.dm.bind(PORT)):
            held.set()
            assert release.wait(WAIT)
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(run)
        assert held.wait(WAIT)
        try:
            yield release, running
        finally:
            release.set()


def test_a_stop_owed_as_the_port_is_let_go_is_still_sent(
        desk, board, monkeypatch):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    path, fields = STOPS["checked"]
    write, send_owed, tried, go = board.write, desk.dm._send_owed_stop, Event(), Event()

    def and_wait(port):
        send_owed(port)
        tried.set()
        assert go.wait(WAIT)
    monkeypatch.setattr(desk.dm, "_send_owed_stop", and_wait)
    monkeypatch.setattr(board, "write", zero_bytes)
    with held_until(desk) as (release, running):
        try:
            first = desk.client.post(path, json=fields, headers=desk.headers)
            assert outcome(first) == "owed"
            release.set()
            assert tried.wait(WAIT) and board.wire == []
            monkeypatch.setattr(board, "write", write)
            second = desk.client.post(path, json=fields, headers=desk.headers)
            assert outcome(second) == "owed"
        finally:
            go.set()
        running.result(WAIT)
    assert board.wire == STOP_ALL
    [stop] = desk.dm.owed_stops()
    assert (stop["state"], stop["owed_id"]) == ("sent", second.json["results"][0]["owed_id"])


@pytest.mark.parametrize("slow", ["owed", "sent"])
def test_a_slow_record_of_an_owed_stop_holds_up_neither_the_stop_nor_the_port(
        desk, board, monkeypatch, slow):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    recording, go, told = Event(), Event(), []

    def record(stop):
        if stop["state"] == slow:
            recording.set()
            assert go.wait(WAIT)
        told.append(stop["state"])
    # The app gives the manager its own recorder with the first press.
    given = desk.dm.set_owed_stop_changed
    monkeypatch.setattr(desk.dm, "set_owed_stop_changed", lambda _app: given(record))
    with ThreadPoolExecutor(1) as pool, held_until(desk) as (release, running):
        try:
            pressed = press(desk, pool)
            if slow == "owed":
                assert recording.wait(WAIT)
            else:
                assert outcome(pressed) == "owed"
            release.set()
            soon(lambda: board.wire == STOP_ALL)
            line = desk.client.post(COMMAND, json={"port": PORT, "command": "help"},
                                    headers=desk.headers)
            assert line.status_code == 200
            assert board.wire == [*STOP_ALL, "help\n"]
            soon(lambda: recording.is_set())
            assert told == ([] if slow == "owed" else ["owed"])
        finally:
            go.set()
        pressed.result(WAIT)
        running.result(WAIT)
    assert told == ["owed", "sent"]


def test_a_run_that_lets_go_leaves_the_next_hold_alone(desk, board, monkeypatch):  # noqa: F811
    dm, let_go, first = desk.dm, desk.dm._let_go, []

    def and_the_next_takes_it(port, on_stop):
        let_go(port, on_stop)
        if not first:
            first.append(port)
            assert dm._released.wait_for(lambda: port in dm._held, WAIT)
    monkeypatch.setattr(dm, "_let_go", and_the_next_takes_it)
    with held_until(desk) as (release, running):
        release.set()
        with dm.hold(PORT, dm.bind(PORT), wait=WAIT):
            running.result(WAIT)
            with pytest.raises(PortRunning), dm.hold(PORT, dm.bind(PORT)):
                pass
    assert PORT not in dm._held
