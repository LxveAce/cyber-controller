"""Boards at a password prompt, from the page's request to the bytes the board is sent.

The boards are the model of the firmware's own gate behind a simulated port. A name that is
not one of them fails the test, so no real port is ever opened.
"""

import functools
import json
import logging
import re
import threading
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from src.core import arm_gate, device_manager, diagnostics
from src.core.broadcast import BroadcastVerb
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import Origin
from src.core.node_link import NodeLink
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.workspace.handlers import board_gate
from src.ui.web.workspace.kit import persistence, routes
from tests.support.sim_devices import SimConnection
from tests.support.sim_gate import CONFIRM, PROMPT, Gate, Printed, Silent, wrong_line
from tests.test_gate_unlock_form import Booted
from tests.workspace import test_dispatch
from tests.workspace.bench import Bench, signed_in, workspace_app
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_persistence import STATE

READ = "boardGate.read"
RESET = ("Press the board's reset button: its prompt comes back and no try is used. If it has an "
         "arming switch, leave that armed, or the board erases itself as it starts.")
STALE = ("Decision expired or changed.", "The selection changed.", board_gate.CHANGED)


class Desk:
    def __init__(self, app):
        self.app = app
        self.field = app.extensions["cc_field"]
        self.manager = self.field.device_manager
        self.manager.port_arbiter = PortArbiter()
        self.manager._devices.clear()
        self.ports = {}
        self.audited = []
        audit = self.field.audit

        def heard(action, **facts):
            self.audited.append((action, facts))
            audit(action, **facts)
        self.field.audit = heard
        self.manager.unlock_gate = functools.partial(self.manager.unlock_gate, timeout=0.2, settle=0)
        self.manager.identify = functools.partial(self.manager.identify, timeout=0.2, settle=0)

    def connection(self, port, *args, **kwargs):
        return self.ports[port]     # a KeyError is a real port asked for

    def plug(self, port="COM7", board=None, *, firmware="", start=True, **gate):
        board = board or Gate("hunter2", **{"max_attempts": 3, "behind": Booted(), **gate})
        self.ports[port] = conn = SimConnection(port, board)
        self.manager.add_device(Device(port=port, firmware=firmware))
        self.manager.open_connection(port)
        if start:
            conn.power_on()
        else:
            board.power_on(0.0)
        return conn

    def replug(self, port="COM7"):
        """The board is pulled out and put back: a new connection, and a new start."""
        self.manager.close_connection(port)
        conn = self.ports[port] = SimConnection(port, self.ports[port].board)
        self.manager.open_connection(port)
        conn.power_on()
        return conn

    def page(self, path=None):
        bench = signed_in(self.app, "inventory") if not hasattr(self, "client") else None
        if bench is None:
            return Bench(self.client, "inventory")
        self.client = bench.client
        return bench

    def between_confirm_and_act(self, change):
        """Run *change* once the confirmation was accepted and before the command starts."""
        audit = self.field.audit

        def hooked(action, **facts):
            audit(action, **facts)
            if action == "workspace_started":
                self.field.audit = audit
                change()
        self.field.audit = hooked


@contextmanager
def station():
    real = AssertionError("a real port, process or address")
    engine = Mock(**{"is_port_busy.return_value": False, "stoppable_jobs.return_value": []})
    create = test_dispatch.create_app
    with (patch.object(test_dispatch, "create_app", lambda manager, _engine, *args, **kwargs: create(
            manager, engine, *args, **kwargs)), workspace_app() as app, patch("serial.Serial.open", side_effect=real),
          patch("serial.tools.list_ports.comports", side_effect=real),
          patch("socket.socket.connect", side_effect=real),
          patch("subprocess.Popen", side_effect=real)):
        desk = Desk(app)
        with patch.object(device_manager, "SerialConnection", desk.connection):
            hub = app.config["cc_hub"] = CrossCommHub(desk.manager)
            try:
                yield desk
            finally:
                hub.close()


@pytest.fixture
def desk():
    with station() as found:
        yield found


def rows(page, name="waiting"):
    reply = page.send(READ)
    assert reply.state == "done" and reply.again == 2, reply
    return reply.result[name]


def row(page, port="COM7", name="waiting"):
    return next(item for item in rows(page, name) if item["board"] == port)


def test_nothing_waits(desk):
    result = desk.page().send(READ).result
    assert result == {"waiting": [], "said": [], "open": [], "openSaid": [], "notes": [],
                      "noteWords": []}


def feed(conn, line):
    for heard in list(conn._line_callbacks):
        heard(line)


def test_each_kind_of_gate_and_whether_it_takes_an_unlock(desk):
    sure, erase, unseen, link, doubt = (desk.plug(f"COM{n}", start=n != 9) for n in (7, 8, 9, 10, 11))
    node = desk.plug("COM12", firmware="lxvenode")
    erase.typed(b"wipe\n")
    unseen.typed(b"help\n")
    desk.manager._wires["COM10"].watch.link_changed()
    desk.manager._wires["COM11"].watch.doubt = ("a beacon scan",)
    page = desk.page()
    found = {item["board"]: item for item in rows(page)}

    assert {port: item["shows"] for port, item in found.items()} == {
        "COM7": "Password prompt", "COM8": "Asks for the password to erase itself",
        "COM9": "Refused a line, its prompt was not seen", "COM10": "Not clear",
        "COM11": "Perhaps a password prompt", "COM12": "A gate line behind an LxveNode"}
    assert {port for port, item in found.items() if item["unlock"]} == {"COM7", "COM11", "COM12"}
    assert found["COM7"]["unlock"]["label"] == "Unlock COM7"
    assert found["COM7"]["tries"] is None and found["COM9"]["tries"] == 2

    said = page.send(READ).result["said"]
    assert f"COM7 printed “{PROMPT}”." in said
    assert next(line for line in said if line.startswith("COM8")).endswith(
        f"COM8 asks for its password to erase itself. Nothing is sent. {RESET}")
    assert next(line for line in said if line.startswith("COM9")) == (
        f"COM9 printed “{wrong_line(2)}”. COM9 refused a line as a wrong password, and the app did "
        f"not see its prompt. {RESET}")
    assert not any(conn.written for conn in (sure, erase, unseen, link, doubt, node))


def test_the_review_warns_of_a_doubt_and_of_a_node(desk):
    desk.plug("COM11")
    desk.manager._wires["COM11"].watch.doubt = ("a beacon scan",)
    desk.plug("COM12", firmware="lxvenode")
    page = desk.page()
    for port, words in (("COM11", "a beacon scan"), ("COM12", "LxveNode's port")):
        review = page.send(row(page, port)["unlock"], confirm=False, password="hunter2").review
        assert words in review
        assert review.endswith("If this is not the board's own prompt, whatever runs there gets the "
                               "password.")


def test_the_right_password_is_one_line_and_starts_the_board(desk):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    unread = page.send(offer, confirm=False, password=" hunter2 ")
    assert conn.written == [] and unread.review.split("\n\n")[-1].split("\n") == [
        "Send this password once to COM7.",
        "The board has not said how many tries are left. It may be the last: it counts wrong "
        "passwords across restarts, allows 2 unless its owner chose another number, and erases "
        "itself after the last.",
        "It says nothing when it starts to erase."]

    done = page.send(offer, password="hunter2")
    assert done.state == "done", done
    assert done.result["words"] == (
        "COM7 took the password and starts its firmware. While it has no name, a new press of STOP "
        "ALL sends it nothing. Press Identify in a few seconds.")
    assert conn.written == ["unlock hunter2\n"] and conn.board.unlocked
    assert rows(page) == []


def test_a_password_goes_as_typed(desk):
    conn = desk.plug()
    page = desk.page()
    page.send(row(page)["unlock"], password="  two  words ")
    assert conn.written == ["unlock   two  words \n"]


def test_a_board_unlocked_under_a_remembered_name_is_to_be_identified(desk):
    desk.plug(firmware="marauder")
    page = desk.page()
    words = page.send(row(page)["unlock"], password="hunter2").result["words"]
    assert words == (
        "COM7 took the password and starts its firmware. Press Identify to check its name.")


def test_a_wrong_password_uses_a_try_and_the_next_review_says_so(desk):
    conn = desk.plug(max_attempts=3)
    page = desk.page()
    done = page.send(row(page)["unlock"], password="nope")
    assert done.state == "done" and done.result["words"] == (
        "COM7 refused the password. 2 tries are left. A wrong password uses one. After the last "
        "the board erases itself.")
    assert conn.board.attempts_spent == 1
    waiting = row(page)
    assert waiting["tries"] == 2
    assert "\n2 tries are left." in page.send(waiting["unlock"], confirm=False, password="x").review
    page.send(waiting["unlock"], password="nope")
    review = page.send(row(page)["unlock"], confirm=False, password="x").review
    assert "\nOne try is left. A wrong password erases the board now." in review


def test_the_last_try_erases_and_the_page_never_says_it_still_waits(desk):
    conn = desk.plug(max_attempts=1)
    page = desk.page()
    done = page.send(row(page)["unlock"], password="nope")
    assert conn.board.erased_by == "ATTEMPTS"
    assert "It may be the last" in done.review
    assert done.state == "done" and done.result["words"] == (
        "COM7 did not answer. It may have taken the password, counted it as wrong, or begun to "
        "erase itself: it says nothing then. Look at the board. Send no other password until its "
        "prompt shows again.")
    assert "still waiting" not in done.result["words"]


def test_pulled_out_before_the_review_and_before_the_confirm(desk):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    desk.manager.close_connection("COM7")
    gone = Bench(desk.client, "inventory").send(offer, password="hunter2")
    assert (gone.state, gone.code, gone.reason, gone.review) == ("refused", "missing", board_gate.GONE, "")
    assert conn.written == []

    conn = desk.replug()
    page = desk.page()
    offer = row(page)["unlock"]
    desk.between_confirm_and_act(lambda: desk.manager.close_connection("COM7"))
    gone = page.send(offer, password="hunter2")
    assert gone.state == "refused" and gone.review and gone.reason == board_gate.GONE
    assert conn.written == [] and conn.board.attempts_spent == 0


def test_a_board_plugged_in_again_needs_a_new_review(desk):
    desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    desk.between_confirm_and_act(lambda: desk.replug())
    reply = page.send(offer, password="hunter2")
    assert (reply.state, reply.reason) == ("refused", board_gate.CHANGED)
    assert desk.ports["COM7"].written == []


def test_pulled_out_after_the_line_leaves_a_note_until_it_is_checked(desk):
    conn = desk.plug(max_attempts=5)
    # The line leaves and its answer never comes: the cable went.
    conn.board.write = lambda data, now: []
    page = desk.page()
    done = page.send(row(page)["unlock"], password="nope")
    assert "did not answer" in done.result["words"] and len(conn.written) == 1
    assert rows(page, "notes") == []
    desk.manager.close_connection("COM7")

    page = desk.page()
    note = row(page, name="notes")
    assert note["about"] == "An unlock" and note["checked"]["label"] == "I checked COM7"
    assert "COM7" in rows(page, "noteWords")[0]
    # Plugged in again, but not started: the app still knows nothing of its gate.
    desk.ports["COM7"] = SimConnection("COM7", conn.board)
    desk.manager.open_connection("COM7")
    page = desk.page()
    put = page.send(row(page, name="notes")["checked"])
    assert put.review.endswith("This only removes the note. It sends nothing to the board and stops "
                               "nothing.")
    assert put.result["words"] == "The note on COM7 is gone. Nothing was sent to the board."
    assert rows(page, "notes") == [] and desk.ports["COM7"].written == []


def test_work_of_the_app_is_put_aside_and_changed_words_are_not(desk):
    desk.plug(firmware="marauder")
    device = desk.manager.get_device("COM7")
    device.app_work = arm_gate.AppWork(first_sent_at=0.0, last_sent_at=0.0, first_sent_time=1.0,
                                       last_sent_time=1.0, last_command="attack -t deauth")
    page = desk.page()
    note = row(page, name="notes")
    assert note["about"] == "Work of this app"
    assert rows(page, "noteWords")[0].startswith("COM7: Started by this app at 1970-01-01")
    desk.between_confirm_and_act(lambda: arm_gate.note_stop_written(device, 5.0))
    changed = page.send(note["checked"])
    assert (changed.state, changed.code) == ("refused", "stale") and device.app_work is not None
    assert page.send(note["checked"]).state == "done"
    assert device.app_work is None and rows(page, "notes") == []


def test_two_windows_the_second_review_is_worth_nothing_after_the_first(desk):
    conn = desk.plug(max_attempts=5)
    first, second = desk.page(), desk.page()
    offer = row(second)["unlock"]
    desk.between_confirm_and_act(lambda: first.send(offer, password="wrong"))
    late = second.send(offer, password="also wrong")
    assert (late.state, late.reason) == ("refused", board_gate.CHANGED)
    assert conn.board.attempts_spent == 1 and conn.written == ["unlock wrong\n"]


def test_a_refusal_without_a_count_still_ends_the_other_review(desk):
    class Mute(Gate):
        def write(self, data, now):
            super().write(data, now)
            return self.power_on(now)

    conn = desk.plug(board=Mute("hunter2", max_attempts=9))
    first, second = desk.page(), desk.page()
    offer = row(second)["unlock"]
    desk.between_confirm_and_act(lambda: first.send(offer, password="wrong"))
    assert second.send(offer, password="wrong").reason == board_gate.CHANGED
    assert len(conn.written) == 1


def test_a_second_password_while_the_first_is_answered_is_not_sent(desk):
    conn = desk.plug(max_attempts=5)
    page = desk.page()
    offer = row(page)["unlock"]
    held, go, write = threading.Event(), threading.Event(), conn.write

    def slow(text):
        held.set()
        assert go.wait(10)
        write(text)
    conn.write = slow
    client = desk.app.test_client()
    with desk.client.session_transaction() as mine, client.session_transaction() as theirs:
        theirs.update(mine)
    other, answers = Bench(client, "inventory"), []
    thread = threading.Thread(target=lambda: answers.append(other.send(offer, password="first")))
    thread.start()
    try:
        assert held.wait(10)
        second = page.send(offer, password="second")
    finally:
        go.set()
        thread.join(10)
    assert (second.state, second.code, second.reason) == (
        "refused", "conflict",
        "COM7 is still answering an earlier password. This one was not sent.")
    assert answers[0].state == "done" and conn.written == ["unlock first\n"]


def standing(desk, port="COM7"):
    """What the older device view reads of the gate it shows."""
    return desk.client.get("/api/safety-state").json["standings"][port]


def older(desk, password, port="COM7", **reviewed):
    """An unlock from the older device view."""
    with desk.client.session_transaction() as kept:
        token = kept["csrf"]
    return desk.client.post("/api/device/gate-unlock", headers={"X-CSRF-Token": token},
                            json={"port": port, "password": password, **reviewed})


def before_the_route(desk, change):
    """Run *change* after the last look of the command and before its password is written."""
    ask = board_gate._ask

    def late(*args, **kwargs):
        change()
        return ask(*args, **kwargs)
    return patch.object(board_gate, "_ask", late)


def test_no_web_unlock_goes_out_without_the_gate_it_was_reviewed_on(desk):
    conn = desk.plug(max_attempts=9)
    desk.page()
    for none in ({}, {"reviewed": None}, {"reviewed": ""}, {"reviewed": 5}):
        bare = older(desk, "hunter2", **none)
        assert bare.status_code == 400 and "Nothing was sent" in bare.json["error"], none

    shown = standing(desk)
    assert older(desk, "wrong", reviewed=shown).json["status"] == "refused"
    assert older(desk, "wrong", reviewed=shown).status_code == 409
    assert conn.board.attempts_spent == 1 and len(conn.written) == 1

    shown = standing(desk)
    late = desk.replug()
    assert older(desk, "hunter2", reviewed=shown).status_code == 409
    assert late.written == []
    assert older(desk, "hunter2", reviewed=standing(desk)).json["unlocked"] is True


def test_an_older_page_that_used_a_try_ends_the_review_at_the_write(desk):
    conn = desk.plug(max_attempts=2)
    page = desk.page()
    offer = row(page)["unlock"]
    with before_the_route(desk, lambda: older(desk, "older", reviewed=standing(desk))):
        late = page.send(offer, password="wrong too")
    assert late.state == "refused" and "Nothing was sent" in late.reason, late
    assert conn.written == ["unlock older\n"] and not conn.board.erased


def test_a_board_plugged_in_again_gets_no_password_at_the_write(desk):
    desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    with before_the_route(desk, desk.replug):
        late = page.send(offer, password="wrong")
    assert late.state == "refused" and "Nothing was sent" in late.reason, late
    assert desk.ports["COM7"].written == []


@pytest.mark.parametrize("late", (False, True), ids=("before the command", "at the write"))
def test_a_prompt_printed_again_ends_the_review(desk, late):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    if late:
        with before_the_route(desk, conn.power_on):
            reply = page.send(offer, password="wrong")
    else:
        desk.between_confirm_and_act(conn.power_on)
        reply = page.send(offer, password="wrong")
    assert reply.state == "refused" and "Nothing was sent" in reply.reason, reply
    assert conn.written == []
    assert page.send(row(page)["unlock"], password="hunter2").state == "done"
    assert conn.board.unlocked


def test_a_password_of_an_older_page_that_is_still_answered_holds_this_one_back(desk):
    conn = desk.plug(max_attempts=2)
    page = desk.page()
    offer = row(page)["unlock"]
    held, go, write = threading.Event(), threading.Event(), conn.write

    def slow(text):
        held.set()
        assert go.wait(10)
        write(text)
    conn.write = slow
    thread = threading.Thread(target=lambda: desk.manager.unlock_gate("COM7", "older"))
    thread.start()
    try:
        assert held.wait(10)
        timer = threading.Timer(1, go.set)      # so that a wrong build ends too
        timer.start()
        late = page.send(offer, password="wrong")
    finally:
        go.set()
        thread.join(10)
    assert (late.state, late.reason) == (
        "refused", "COM7 is still answering an earlier password. This one was not sent.")
    assert conn.written == ["unlock older\n"] and not conn.board.erased


def test_a_page_opened_on_one_board_reaches_no_other(desk):
    desk.plug("COM7")
    other = desk.plug("COM8")
    desk.manager.get_device("COM8").app_work = arm_gate.AppWork(0.0, 0.0, 1.0, 1.0, "scan")
    page = desk.page()
    offers = {item["board"]: item for item in rows(page)}
    one = Bench.__new__(Bench)
    one.client, one.page = desk.client, "inventory"
    _, one.boot, _ = bootstrap(desk.client, "/work/devices/inventory?device=" + offers["COM7"]["id"])
    one.csrf, one.document = page.csrf, one.boot["documentId"]
    assert [item["board"] for item in rows(one)] == ["COM7"] and rows(one, "notes") == []
    refused = one.send(offers["COM8"]["unlock"], password="hunter2")
    assert (refused.state, refused.reason) == ("refused", board_gate.GONE)
    assert other.written == []


def test_a_viewer_a_forwarded_request_and_a_missing_token_send_nothing(desk):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    csrf, page.csrf = page.csrf, "wrong"
    assert page.send(offer, password="hunter2").status == 403
    page.csrf = csrf
    post = page.client.post
    with patch.object(page.client, "post", lambda *args, **kwargs: post(
            *args, **{**kwargs, "headers": {**kwargs["headers"], "X-Forwarded-For": "10.0.0.9"}})):
        assert page.send(offer, password="hunter2").state == "refused"
    desk.field.local_only = False
    viewer = desk.page()
    assert row(viewer)["unlock"] is None
    assert viewer.send(offer, password="hunter2").state == "refused"
    assert conn.written == []


def test_the_erase_question_after_an_unlock_is_not_answered(desk):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]
    conn.typed(b"sm_")
    done = page.send(offer, password="hunter2")
    assert done.state == "done" and done.result["words"] == (
        "COM7 took that line as a request to erase itself and asks for the password to confirm. "
        f"Nothing more is sent. {RESET}")
    again = page.send(offer, password="hunter2")
    assert again.state == "refused" and "asks for its password to erase itself" in again.reason
    assert len(conn.written) == 1 and not conn.board.erased and CONFIRM


def test_a_write_that_broke_is_never_called_refused(desk):
    conn = desk.plug()
    page = desk.page()
    offer = row(page)["unlock"]

    def broken(text):
        raise OSError("lost " + text)
    conn.write = broken
    done = page.send(offer, password="hunter2")
    assert done.state == "done" and "COM7" in done.result["words"]
    assert "hunter2" not in json.dumps(done.result)
    note = row(page, name="notes")
    assert note["checked"] is None


def test_an_unlock_whose_route_fails_is_not_known(desk):
    desk.plug()
    page = desk.page()
    with patch.object(board_gate, "fixed_view", side_effect=RuntimeError("hunter2")):
        done = page.send(row(page)["unlock"], password="hunter2")
    assert done.state == "unknown" and "hunter2" not in done.reason


class Echo(Gate):
    """Prints back what it is sent, as a cable or a terminal firmware may."""

    def write(self, data, now):
        return [Printed(now, data.decode().strip())] + super().write(data, now)


WORDS = ("20characters-marker-", "a", "password")


def everything(desk, page, caplog, password):
    """All the texts one wrong and one broken unlock leave behind, with what must differ out."""
    caplog.clear()
    desk.audited.clear()
    texts, post = [], page.client.post

    def heard(*args, **kwargs):
        reply = post(*args, **kwargs)
        body = {key: value for key, value in reply.json.items() if key not in ("decision", "requestId")}
        texts.append(json.dumps([reply.status_code, body, sorted(
            (key, value) for key, value in reply.headers if key not in ("Set-Cookie", "Date"))]))
        return reply

    with patch.object(page.client, "post", heard):
        page.send(row(page)["unlock"], password=password)
        desk.ports["COM7"].power_on()
        page.send(READ)
        write = desk.ports["COM7"].write

        def broken(text):
            raise OSError("lost " + text)
        desk.ports["COM7"].write = broken
        page.send(row(page)["unlock"], password=password)
        desk.ports["COM7"].write = write
        page.send(READ)
    texts.append(json.dumps([{key: value for key, value in entry.items() if key not in ("requestId", "at", "startedAt", "endedAt")}
                             for entry in page.unseen()], default=str))
    texts.append(json.dumps(desk.audited, default=str))
    texts += [record.getMessage() for record in caplog.records]
    # Random names, the clock and the count of connections, which no password decides.
    return [re.sub(r"nonce-[^']+|\b\d{10}\.\d+|(?<=gate)\W+\(\d+", "...", text.replace(page.document, "the page"))
            for text in texts]


def run_marker(caplog, password):
    log = diagnostics.install_ring_handler(level=logging.DEBUG)
    log.clear()
    with station() as desk, caplog.at_level(logging.DEBUG):
        desk.plug(board=Echo("right one", max_attempts=9))
        texts = everything(desk, desk.page(), caplog, password)
        report = Bench(desk.client, "help").send("help.report", note=None, logs="this_run")
        assert report.state == "done", report
        beside = [json.dumps(report.result), desk.client.get("/api/safety-state").text]
        assert "gate unlock" in beside[0] and "COM7" in beside[1]
        return texts, beside


@pytest.mark.parametrize("password", WORDS)
def test_no_text_depends_on_the_password(caplog, password):
    got, beside = run_marker(caplog, password)
    other, _ = run_marker(caplog, "~" * len(password))
    assert len(got) > 10 and "COM7 refused the password." in "\n".join(got)
    assert "\n".join(got) == "\n".join(other)
    if len(password) == 20:
        assert not [text for text in (*got, *beside) if password in text]
        # The search finds a word that was let through.
        with patch.object(board_gate, "_tries", lambda left: password):
            assert [text for text in run_marker(caplog, password)[0] if password in text]


class Answers(Silent):
    """A board without a gate that answers help, and nothing else, with *line*."""

    def __init__(self, line):
        self.line = line

    def write(self, data, now):
        return [Printed(now, self.line)] if data == b"help\n" else []


MARAUDER, GHOST = "ESP32 Marauder v1.20.0", "GhostESP v1.4 ready"


def stop_all(desk):
    """What a press of STOP ALL sends, by board, through the app's own route."""
    before = {port: len(conn.written) for port, conn in desk.ports.items()}
    client = desk.client
    with client.session_transaction() as kept:
        token = kept["csrf"]
    reply = client.post("/api/broadcast/intent", json={"verb": "stop_all"},
                        headers={"X-CSRF-Token": token})
    assert reply.status_code in (200, 409), reply.text      # 409 is nothing to send to
    return {port: conn.written[before[port]:] for port, conn in desk.ports.items()
            if conn.written[before[port]:]}


def test_what_stop_all_does_is_said_before_and_after_a_name(desk):
    desk.plug(board=Silent())
    page = desk.page()
    found = row(page, name="open")
    assert (found["firmware"], found["named"], found["stop"], found["takeBack"]) == (
        None, "Nobody", "Nothing without a name", None)
    assert rows(page, "openSaid") == [
        "While COM7 has no name, a new press of STOP ALL sends it nothing. It may still be "
        "transmitting."]
    assert stop_all(desk) == {}

    done = page.send(found["name"], firmware="ghost-esp")
    assert done.state == "done" and "COM7" in done.result["words"], done
    assert done.review.split("\n\n")[-1].split("\n") == [
        "The app will speak to COM7 as Ghost ESP. A command in the wrong dialect may do nothing or "
        "something else. A board at a password prompt can count a wrong line as a wrong password. "
        "The name is your word, not the board's.",
        "While COM7 has this name, STOP ALL sends it only the stop line of Ghost ESP. The app "
        "cannot tell whether the board stopped.",
        "Routing rules and anything else the app sends by itself wait until the board is "
        "identified.",
        "It may restart the board."]
    page = desk.page()
    found = row(page, name="open")
    assert (found["firmware"], found["named"], found["stop"]) == (
        "Ghost ESP", "You, not proven", "The stop line of Ghost ESP")
    assert rows(page, "openSaid") == []
    assert stop_all(desk) == {"COM7": ["stop\n"]}

    back = page.send(found["takeBack"])
    assert back.state == "done" and back.review.endswith(
        "The name from before comes back if this is still the same connection. Otherwise the board "
        "has no name, and a new press of STOP ALL sends it nothing.\nIt may restart the board.")
    assert row(desk.page(), name="open")["named"] == "Nobody"
    assert stop_all(desk) == {}


def test_a_stop_of_several_lines_is_counted(desk):
    desk.plug(board=Silent())
    page = desk.page()
    done = page.send(row(page, name="open")["name"], firmware="lxveos")
    assert ("\nWhile COM7 has this name, STOP ALL sends it only the 3 stop lines of LxveOS. The "
            "app cannot tell whether the board stopped.\n") in done.review
    assert row(desk.page(), name="open")["stop"] == "The 3 stop lines of LxveOS"


@pytest.mark.parametrize("firmware, planner, cell, said", (
    ("marauder", None, "Not known", "The app cannot say what STOP ALL would send COM7."),
    ("marauder", "its own", "The stop line of ESP32 Marauder", None),
    ("lxvenode", "its own", "Nothing through a node",
     "STOP ALL sends nothing through COM7 while it is a node's port. The board behind it may still "
     "be transmitting: stop it at the board itself."),
    ("bruce", "its own", "Nothing: no stop line for it",
     "STOP ALL has no stop line for Bruce. COM7 may still be transmitting."),
    ("marauder", "a flash", "Nothing while a flash uses it",
     "STOP ALL skips COM7 while a flash uses it."),
    ("", "its own", "Nothing without a name",
     "While COM7 has no name, a new press of STOP ALL sends it nothing. It may still be "
     "transmitting."),
    ("marauder", "no reason", "Nothing now",
     "STOP ALL plans nothing for COM7 now. COM7 may still be transmitting.")),
    ids=("no planner", "planned", "a node", "no stop line", "a flash", "no name", "else"))
def test_the_row_says_what_the_planner_answers(desk, firmware, planner, cell, said):
    desk.plug(board=Silent(), firmware=firmware)
    own = board_gate._stop_plan
    plans = {None: lambda: None, "its own": own, "a flash": own,
             "no reason": lambda: Mock(concrete=[], kinds={})}
    with (patch.object(board_gate, "_stop_plan", plans[planner]),
          patch.object(desk.app.config["cc_hub"].broadcast, "_busy",
                       lambda _port: planner == "a flash")):
        page = desk.page()
        assert row(page, name="open")["stop"] == cell
        assert rows(page, "openSaid") == ([said] if said else [])


@pytest.mark.parametrize("through", (False, True), ids=("a port", "a node"))
def test_a_stop_already_owed_is_not_said_to_go_out_again(desk, through):
    conn = desk.plug(board=Silent(), firmware="lxvenode" if through else "marauder")
    port = "COM7"
    if through:
        port = "node:6"
        desk.manager.attach_connection(Device(port=port, firmware="marauder", connected=True),
                                       NodeLink(conn, b"k" * 32, 6), owner="test")
    stop = lambda: row(desk.page(), port, "open")["stop"]  # noqa: E731
    assert stop() == "The stop line of ESP32 Marauder"
    with (patch("src.core.broadcast.WAIT_SECONDS", 0.0),
          desk.manager.hold(port, desk.manager.bind(port))):
        assert stop_all(desk) == {}
        assert stop() == "An earlier one has not ended"
        assert rows(desk.page(), "openSaid")[-1] == (
            f"An earlier STOP ALL for {port} has not ended. Until it ends, another press sends "
            f"{port} nothing more. {port} may still be transmitting.")
        assert stop_all(desk) == {}
    assert len(conn.written) == 1
    assert stop() == "The stop line of ESP32 Marauder"


@contextmanager
def owed(desk, port="COM7"):
    """A STOP ALL that waits because another run holds *port*, until the block ends."""
    desk.page()
    with (patch("src.core.broadcast.WAIT_SECONDS", 0.0),
          desk.manager.hold(port, desk.manager.bind(port))):
        assert stop_all(desk) == {}
        yield


def waits(by_name):
    return ("A STOP ALL already waits for COM7. It sends nothing before the port is free. What it "
            f"sends then depends on the name COM7 has at that moment: {by_name}. It may send only "
            "some of these lines, or none. The activity record says how it ends.")


def still_waits(sends, name="keeps this name"):
    return (" A STOP ALL pressed earlier still waits for COM7. "
            f"While the board {name} it sends {sends}.")


@pytest.mark.parametrize("now, chosen, by_name, sends, wire", (
    ("marauder", "ghost-esp", "under the name it has now, only the stop line of ESP32 Marauder; "
     "under this name, only the stop line of Ghost ESP", "only the stop line of ghost-esp",
     ["stop\n"]),
    ("marauder", "lxveos", "under the name it has now, only the stop line of ESP32 Marauder; "
     "under this name, only the 3 stop lines of LxveOS", "only the 3 stop lines of lxveos",
     ["evilportal stop\n", "badble stop\n", "disarm\n"]),
    ("marauder", "marauder", "under the name it has now and under this name alike, only the stop "
     "line of ESP32 Marauder", "only the stop line of marauder", ["stopscan\n"]),
    ("", "ghost-esp", "with no name, as now, only the stop line of ESP32 Marauder; under this "
     "name, only the stop line of Ghost ESP", "only the stop line of ghost-esp", ["stop\n"]),
    ("", "marauder", "with no name, as now, and under this name alike, only the stop line of ESP32 "
     "Marauder", "only the stop line of marauder", ["stopscan\n"]),
    ("meshtastic", "ghost-esp", "under the name it has now, nothing; under this name, only the "
     "stop line of Ghost ESP", "only the stop line of ghost-esp", ["stop\n"])),
    ids=("another name", "a stop of three lines", "the same name", "no name", "no name, the same "
         "stop", "a board that takes no text"))
def test_a_name_given_while_a_stop_waits_says_what_it_sends_under_each(
        desk, now, chosen, by_name, sends, wire):
    conn = desk.plug(board=Silent(), firmware="marauder")
    with owed(desk):
        if now != "marauder":
            assert desk.manager.set_firmware("COM7", now, forced=False)
        page = desk.page()
        done = page.send(row(page, name="open")["name"], firmware=chosen)
        assert done.state == "done", done
        assert done.review.split("\n")[-3] == (
            waits(by_name) + " The app cannot tell whether the board stopped.")
        assert done.result["words"].endswith(still_waits(sends))
        assert conn.written == []
        assert row(desk.page(), name="open")["stop"] == "An earlier one has not ended"
    assert conn.written == wire
    found, = desk.manager.owed_stops()
    assert (found["state"], found["firmware"], found["firmware_chosen"], len(found["lines"])) == (
        "sent", chosen, True, len(wire))


def test_a_stop_that_goes_between_the_check_and_the_name_is_one_the_review_named(desk):
    conn = desk.plug(board=Silent(), firmware="marauder")
    running = owed(desk)
    running.__enter__()
    name_it = board_gate._set_firmware

    def after_the_stop(port, firmware):
        running.__exit__(None, None, None)
        assert conn.written == ["stopscan\n"]
        return name_it(port, firmware)

    page = desk.page()
    with patch.object(board_gate, "_set_firmware", after_the_stop):
        done = page.send(row(page, name="open")["name"], firmware="ghost-esp")
    assert done.state == "done", done
    assert "under the name it has now, only the stop line of ESP32 Marauder;" in done.review
    assert "waits" not in done.result["words"]
    assert conn.written == ["stopscan\n"]
    assert desk.manager.get_device("COM7").firmware == "ghost-esp"


@pytest.mark.parametrize("before, after, wire", (
    ("", still_waits("only the stop line of ghost-esp", "has no name"), ["stop\n"]),
    ("marauder", still_waits("only the stop line of marauder"), ["stopscan\n"]),
    ("bruce", still_waits("only the stop line of ghost-esp"), ["stop\n"]),
    ("lxvenode", still_waits("nothing"), []),
    ("meshtastic", still_waits("nothing"), [])),
    ids=("no name", "a name with a stop", "a name without one", "a node", "a board that takes no "
         "text"))
def test_taking_a_name_back_while_a_stop_waits_says_what_it_sends_under_each(
        desk, before, after, wire):
    conn = desk.plug(board=Silent(), firmware=before)
    assert desk.manager.set_firmware("COM7", "ghost-esp", forced=True)
    with owed(desk):
        page = desk.page()
        done = page.send(row(page, name="open")["takeBack"])
        assert done.state == "done", done
        assert done.review.split("\n")[-3:] == [
            "The name from before comes back if this is still the same connection. Otherwise the "
            "board has no name, and a new press of STOP ALL sends it nothing.",
            waits("under the name it has now, only the stop line of Ghost ESP; under lxvenode, a "
                  "node's port, nothing; under another name with stop lines of its own, only those "
                  "lines; under any other name, or no name, only the stop line of Ghost ESP, as "
                  "when STOP ALL was pressed"),
            "It may restart the board."]
        assert done.result["words"].startswith("Firmware choice cleared for COM7.")
        assert done.result["words"].endswith(after)
        assert desk.manager.get_device("COM7").firmware == before
        assert row(desk.page(), name="open")["stop"] == "An earlier one has not ended"
    assert conn.written == wire


def test_a_stop_that_waited_for_a_board_that_left_was_promised_nowhere(desk):
    conn = desk.plug(board=Silent())
    page = desk.page()
    assert page.send(row(page, name="open")["name"], firmware="ghost-esp").state == "done"
    with owed(desk):
        page = desk.page()
        done = page.send(row(page, name="open")["takeBack"])
        desk.manager.close_connection("COM7")
    assert conn.written == []
    assert desk.manager.owed_stops()[0]["state"] == "not_sent"
    assert "It may send only some of these lines, or none." in done.review
    for words in (done.review, done.result["words"]):
        for promise in ("goes out", "will be sent", "will send", "gets", "is picked"):
            assert promise not in words, words


def test_a_stop_that_went_out_after_the_review_ends_the_review_of_a_name(desk):
    conn = desk.plug(board=Silent(), firmware="marauder")
    running = owed(desk)
    running.__enter__()
    page = desk.page()
    offer = row(page, name="open")["name"]
    desk.between_confirm_and_act(lambda: running.__exit__(None, None, None))
    done = page.send(offer, firmware="ghost-esp")
    assert (done.state, done.reason) == ("refused", board_gate.CHANGED)
    assert conn.written == ["stopscan\n"]
    assert desk.manager.get_device("COM7").firmware == "marauder"


def test_a_name_is_refused_while_the_lines_of_a_stop_go_out(desk):
    conn = desk.plug(board=Silent(), firmware="lxveos")
    page, done = desk.page(), []

    def name_it(_binding):
        done.append(page.send(row(page, name="open")["name"], firmware="marauder"))

    with patch.object(desk.manager, "wait_for_answer", name_it):
        with owed(desk):
            page = desk.page()
            before = row(page, name="open")
    assert [(reply.state, reply.code, reply.reason) for reply in done] == [
        ("refused", "conflict", "STOP ALL is being sent to COM7. The name was not changed. Choose "
                                "it again when the stop has ended.")] * 2
    assert conn.written == ["evilportal stop\n", "badble stop\n", "disarm\n"]
    found = row(desk.page(), name="open")
    assert (found["firmware"], found["named"]) == (before["firmware"], before["named"])


def test_the_panel_does_not_say_that_a_stop_waits_while_its_lines_go_out(desk):
    conn = desk.plug(board=Silent(), firmware="lxveos")
    engine, seen = desk.app.config["cc_hub"].broadcast, []

    def look(_binding):
        page = desk.page()
        shown = page.send(READ).result
        review = page.send(shown["open"][0]["name"], confirm=False, firmware="marauder").review
        seen.append((shown["open"][0]["stop"], shown["openSaid"], "waits" in json.dumps(shown),
                     "STOP ALL already waits" in review, len(conn.written)))
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    with patch.object(desk.manager, "wait_for_answer", look), owed(desk):
        pass
    said = ("An earlier STOP ALL for COM7 has not ended. Until it ends, another press sends COM7 "
            "nothing more. COM7 may still be transmitting.")
    assert seen == [("An earlier one has not ended", [said], False, False, went) for went in (1, 2)]
    assert conn.written == ["evilportal stop\n", "badble stop\n", "disarm\n"]


def test_a_name_that_goes_before_the_unlock_answer_does_not_deny_the_stop_that_waits(desk):
    conn = desk.plug(firmware="marauder")
    page, ask = desk.page(), board_gate._ask
    engine, holding = desk.app.config["cc_hub"].broadcast, []

    def then_the_name_goes(*asked, **body):
        answer = ask(*asked, **body)
        holding.append(desk.manager.hold("COM7", desk.manager.bind("COM7")))
        holding[0].__enter__()
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        assert desk.manager.set_firmware("COM7", "", forced=False)
        return answer

    with (patch("src.core.broadcast.WAIT_SECONDS", 0.0),
          patch.object(board_gate, "_ask", then_the_name_goes)):
        done = page.send(row(page)["unlock"], password="hunter2")
        assert conn.written == ["unlock hunter2\n"]
        holding[0].__exit__(None, None, None)
    assert done.result["words"] == (
        "COM7 took the password and starts its firmware. While it has no name, a new press of STOP "
        "ALL sends it nothing. Press Identify in a few seconds.")
    assert conn.written[1:] == ["stopscan\n"]


def test_the_name_from_before_comes_back(desk):
    desk.plug(board=Silent(), firmware="marauder")
    page = desk.page()
    assert row(page, name="open")["named"] == "Remembered, not proven"
    assert page.send(row(page, name="open")["name"], firmware="ghost-esp").state == "done"
    page = desk.page()
    assert page.send(row(page, name="open")["takeBack"]).state == "done"
    found = row(desk.page(), name="open")
    assert (found["firmware"], found["named"]) == ("ESP32 Marauder", "Remembered, not proven")


def test_another_answer_does_not_change_the_name_and_a_new_connection_ends_it(desk):
    board = Answers(MARAUDER)
    desk.plug(board=board)
    page = desk.page()
    page.send(row(page, name="open")["name"], firmware="ghost-esp")
    page = desk.page()
    done = page.send(row(page, name="open")["identify"])
    assert done.state == "done" and done.result["words"].startswith("COM7 answered. The answer named")
    assert row(page, name="open")["named"] == "You, not proven"

    board.line = GHOST
    done = page.send(row(page, name="open")["identify"])
    assert done.result["words"].startswith("COM7 runs Ghost ESP."), done
    page = desk.page()
    found = row(page, name="open")
    assert (found["named"], found["stop"]) == ("You, proven", "The stop line of Ghost ESP")

    desk.manager.close_connection("COM7")
    assert rows(desk.page(), "open") == []
    desk.manager.remove_device("COM7")
    desk.plug(board=board)
    assert row(desk.page(), name="open")["named"] == "Nobody"


def test_identify_names_a_board_and_takes_it_off_the_list(desk):
    conn = desk.plug(board=Answers(MARAUDER))
    page = desk.page()
    offer = row(page, name="open")["identify"]
    asked = page.send(offer, confirm=False)
    assert conn.written == [] and asked.review.split("\n\n")[-1].split("\n") == [
        "Sends the word help to COM7, and status once it answers. A Flipper gets one word.",
        "If the board waits at a password prompt the app has not seen, each counts as a wrong "
        "password, and the last one erases the board.",
        f"If you are not sure, first: {RESET}"]
    done = page.send(offer)
    assert done.result["words"] == "COM7 runs ESP32 Marauder."
    assert conn.written[0] == "help\n"
    assert rows(desk.page(), "open") == []


def test_a_silent_board_and_an_unknown_answer(desk):
    desk.plug(board=Silent())
    desk.plug("COM8", board=Answers("what?"))
    page = desk.page()
    assert page.send(row(page, name="open")["identify"]).result["words"] == "No answer from COM7."
    assert page.send(row(page, "COM8", "open")["identify"]).result["words"] == (
        "COM8 answered, but not with a name the app knows.")


def test_identify_at_a_prompt_nobody_saw_says_what_it_cost(desk):
    conn = desk.plug(start=False, max_attempts=3)
    page = desk.page()
    done = page.send(row(page, name="open")["identify"])
    assert done.state == "done" and done.result["words"] == (
        "COM7 answered from its Dead Man's Switch prompt. The command that was sent may have counted "
        "as a failed attempt. Unlock the board before sending anything else.")
    assert conn.board.attempts_spent == 1 and len(conn.written) == 1
    assert row(page)["shows"] == "Refused a line, its prompt was not seen"


@pytest.mark.parametrize("command, fields", (
    ("identify", {}), ("name", {"firmware": "ghost-esp"}), ("takeBack", {})))
def test_a_board_that_reached_its_prompt_since_gets_nothing(desk, command, fields):
    conn = desk.plug(start=False)
    desk.manager.set_firmware("COM7", "marauder", forced=True, require_live=True)
    page = desk.page()
    offer = row(page, name="open")[command]
    desk.between_confirm_and_act(conn.power_on)
    late = page.send(offer, **fields)
    assert (late.state, late.reason) == ("refused", "COM7 waits for a password now. Nothing was sent.")
    again = page.send(offer, **fields)
    assert (again.state, again.reason) == (late.state, late.reason)
    assert conn.written == [] and desk.manager.get_device("COM7").firmware == "marauder"


def test_a_board_plugged_in_again_is_not_asked_on_the_older_review(desk):
    desk.plug(board=Silent())
    page = desk.page()
    offer = row(page, name="open")["identify"]
    desk.between_confirm_and_act(desk.replug)
    reply = page.send(offer)
    assert (reply.state, reply.reason) == ("refused", board_gate.CHANGED)
    assert desk.ports["COM7"].written == []


def test_the_stop_column_is_what_stop_all_sends_through_a_node(desk):
    node = desk.plug(board=Silent(), firmware="lxvenode")
    for number, firmware in ((5, "node"), (6, "marauder"), (7, "bruce")):
        desk.manager.attach_connection(
            Device(port=f"node:{number}", firmware=firmware, connected=True),
            NodeLink(node, b"k" * 32, number), owner="test")
    desk.plug("COM8", board=Silent(), firmware="bruce")
    page = desk.page()
    found = {item["board"]: item for item in rows(page, "open")}
    assert {port: item["stop"] for port, item in found.items()} == {
        "COM7": "Nothing through a node", "node:5": "Nothing through a node",
        "node:6": "The stop line of ESP32 Marauder", "node:7": "Nothing through a node",
        "COM8": "Nothing: no stop line for it"}
    assert [port for port, item in found.items() if item["name"]] == ["COM8"]
    assert ("STOP ALL sends nothing through node:5 while it is a node's port. The board behind it "
            "may still be transmitting: stop it at the board itself.") in rows(page, "openSaid")
    # The one line that leaves goes to node 6, sealed, over the port of its gateway.
    sealed, write = [], NodeLink.write

    def heard(link, line):
        sealed.append((link.port, line))
        write(link, line)
    with patch.object(NodeLink, "write", heard):
        assert [len(sent) for sent in stop_all(desk).values()] == [1]
    assert sealed == [("node:6", "stopscan")]


def test_only_an_operator_is_offered_a_name(desk):
    desk.plug(board=Silent())
    page = desk.page()
    offer = row(page, name="open")["name"]
    desk.field.local_only = False
    found = row(desk.page(), name="open")
    assert (found["identify"], found["name"], found["takeBack"]) == (None, None, None)
    assert desk.page().send(offer, firmware="ghost-esp").state == "refused"
    assert not desk.manager.get_device("COM7").firmware_forced


def test_a_busy_or_failing_identify_is_told_apart_from_an_answer(desk):
    conn = desk.plug(board=Silent())
    page = desk.page()
    offer = row(page, name="open")["identify"]
    for reply, state, words in (
            ((409, {"error": "Port COM7 is busy."}), "refused", "Port COM7 is busy."),
            ((409, {"error": "The answer was dropped.", "sent": 0}), "done", "The answer was dropped."),
            ((400, {"error": "No active connection on COM7"}), "refused",
             "No active connection on COM7"),
            ((500, {"error": "internal"}), "unknown", None)):
        with patch.object(board_gate, "_ask", return_value=reply):
            done = page.send(offer)
        assert done.state == state, done
        assert words in (None, done.reason, (done.result or {}).get("words"))
    assert conn.written == []


def test_a_saved_layout_with_the_older_pane_keeps_its_theme():
    state = {**STATE, "page": "inventory", "selection": {"pane": "identity"}}
    assert persistence._validate(state)["theme"] == "light"


def test_no_script_names_a_removed_command():
    gone = re.compile(r"identity\.(unlock|dismiss|identify|options|choose|clear)\b|inventory\.aside")
    found = [path.name for path in routes.ROOT.rglob("*") if path.suffix in (".js", ".json", ".py")
             and gone.search(path.read_text("utf-8"))]
    assert found == [], found
