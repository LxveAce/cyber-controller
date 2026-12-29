from types import SimpleNamespace

import pytest

from src.core import safety
from src.core.mesh_messages import MessageRefused, ReviewedNode
from src.ui.web import mesh_api
from tests.support.sim_gate import PROMPT
from tests.test_mesh_status_api import _burst
from tests.test_meshtastic_hub_wireup import _plug
from tests.test_stop_before_the_body import INTENT, Sender, second_client, soon
from tests.test_stop_overtakes_a_waiting_send import OTHER, PORT, held_port
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace import test_wire_terminal
from tests.workspace.bench import Bench
from tests.workspace.test_meshradio import inbox

desk = test_wire_terminal.desk
MESSAGES = "/api/mesh/messages"
MESSAGE = {"port": PORT, "text": "Meet at the bridge", "channel": 0}
STOPPED = safety.STOPPED_FIRST.format("message")


@pytest.fixture
def node(desk, monkeypatch):
    # The mesh node has no stop line. A second board gives STOP ALL a line to send.
    desk.board(OTHER)
    desk.start()
    conn = _plug(desk.hub, PORT)
    _burst(conn)
    conn.written.clear()
    events = []
    monkeypatch.setattr(desk.sio, "emit", lambda name, *args, **kw: events.append(name))
    return SimpleNamespace(conn=conn, events=events, store=desk.app.extensions["cc_mesh"].store)


def nothing_sent(node):
    assert node.conn.written == []
    assert node.store.messages(PORT)["messages"] == []
    assert "mesh_message" not in node.events


def send(desk, door="view"):
    if door == "mesh.send":
        page = Bench(desk.client, "messages")
        pick = inbox(page)["targets"][0]["pick"]
        return page.send(pick, channel=0, text=MESSAGE["text"])
    return desk.client.post(MESSAGES, json=MESSAGE, headers=desk.headers)


@pytest.mark.parametrize("door", ["view", "mesh.send"])
@pytest.mark.parametrize("stop", ["all", PORT, OTHER])
def test_stop_while_waiting_for_the_port(desk, node, monkeypatch, door, stop):
    other, headers = second_client(desk.app, desk.client)
    fields = {"verb": "stop_all"}
    if stop != "all":
        fields["ports"] = [stop]
    before = desk.dm.stop_order.admit()
    with held_port(desk, monkeypatch) as queue:
        waiting = queue.pool.submit(send, desk, door)
        soon(lambda: queue.at_port or waiting.done())
        assert not waiting.done(), waiting.result()
        press = queue.pool.submit(other.post, INTENT, json=fields, headers=headers)
        soon(press.done)
        response = press.result()
        assert (before() if stop == "all" else before.on(stop)), response.json
        assert not waiting.done()
    answer = waiting.result()
    if stop == OTHER:
        assert len(node.conn.written) == 1
        assert (answer.result if door == "mesh.send" else answer.json)["state"] == "sent"
        return
    nothing_sent(node)
    reason = STOPPED if stop == "all" else safety.STOPPED_BOARD.format(PORT, "message")
    if door == "mesh.send":
        assert (answer.state, answer.reason) == ("refused", reason)
    else:
        assert (answer.status_code, answer.json) == (409, {"error": reason})


@pytest.mark.parametrize("token", ["header", "body"])
def test_stop_while_the_message_is_arriving(desk, node, token):
    post = Sender(desk.app, desk.client)
    answer = post(MESSAGES, MESSAGE, stopped=True, token=token)
    assert post.answers[0].status_code == 200
    nothing_sent(node)
    assert (answer.status_code, answer.json) == (409, {"error": STOPPED})


def test_stop_between_workspace_review_and_handoff(desk, node, monkeypatch):
    original = mesh_api.send

    def interrupted(*args, **kwargs):
        desk.field.ask_to_stop()
        return original(*args, **kwargs)

    monkeypatch.setattr(mesh_api, "send", interrupted)
    answer = send(desk, "mesh.send")
    assert answer.review and (answer.state, answer.reason) == ("refused", STOPPED)
    nothing_sent(node)


def test_the_same_message_asked_for_after_stop_all_goes(desk, node):
    post = Sender(desk.app, desk.client)
    post(MESSAGES, MESSAGE, stopped=True)
    assert post.answers[0].status_code == 200
    before = len(node.conn.written)
    answer = send(desk)
    assert answer.status_code == 200 and answer.json["state"] == "sent"
    assert len(node.conn.written) == before + 1


def test_a_write_that_breaks_off_is_kept_as_uncertain(desk, node, monkeypatch):
    write = node.conn.write_bytes

    def interrupted(frame):
        write(frame[:1])
        raise OSError("connection lost")

    monkeypatch.setattr(node.conn, "write_bytes", interrupted)
    answer = send(desk)
    assert node.conn.written and answer.json["state"] == "uncertain"
    kept, = node.store.messages(PORT)["messages"]
    assert kept["state"] == "uncertain" and "mesh_message" in node.events


def test_a_gate_still_answers_gated(desk, node):
    desk.dm.bind(PORT).wire.watch.feed(PROMPT)
    answer = send(desk)
    assert answer.status_code == 409 and answer.json["gated"] is True
    nothing_sent(node)


def test_a_changed_review_is_refused(desk, node):
    backend = desk.hub.mesh_backend(PORT)
    reviewed = ReviewedNode.capture(desk.dm.generation(PORT) - 1, backend, backend.snapshot())
    with pytest.raises(MessageRefused, match="The board or channel changed"):
        desk.app.extensions["cc_mesh"].transmit(**MESSAGE, to=None, reviewed=reviewed,
                                                stopped=desk.field.admit())
    nothing_sent(node)
