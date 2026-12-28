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
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.workspace.handlers import board_gate
from tests.support.sim_devices import SimConnection
from tests.support.sim_gate import CONFIRM, PROMPT, Gate, wrong_line
from tests.test_gate_unlock_form import Booted
from tests.workspace import test_dispatch
from tests.workspace.bench import Bench, signed_in, workspace_app
from tests.workspace.test_dispatch import bootstrap

READ, UNLOCK, ASIDE = "boardGate.read", "boardGate.unlock", "boardGate.putAside"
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
    assert result == {"waiting": [], "said": [], "notes": [], "noteWords": []}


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
        "COM7 took the password and starts its firmware. STOP ALL skips it until it has a name. "
        "Press Identify in a few seconds.")
    assert conn.written == ["unlock hunter2\n"] and conn.board.unlocked
    assert rows(page) == []


def test_a_password_goes_as_typed(desk):
    conn = desk.plug()
    page = desk.page()
    page.send(row(page)["unlock"], password="  two  words ")
    assert conn.written == ["unlock   two  words \n"]


def test_a_remembered_name_says_what_stop_all_sends(desk):
    desk.plug(firmware="marauder")
    page = desk.page()
    words = page.send(row(page)["unlock"], password="hunter2").result["words"]
    assert words.endswith("STOP ALL sends it the stop line of ESP32 Marauder, the name the app "
                          "remembers. Press Identify to check it.")
    plan = desk.app.config["cc_hub"].broadcast.plan(BroadcastVerb.STOP_ALL)
    assert [command.port for command in plan.concrete] == ["COM7"]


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
    # Random names and the clock, which no password decides.
    return [re.sub(r"nonce-[^']+|\b\d{10}\.\d+", "...", text.replace(page.document, "the page"))
            for text in texts]


def run_marker(caplog, password):
    class Echo(Gate):
        """Prints back what it is sent, as a cable or a terminal firmware may."""

        def write(self, data, now):
            from tests.support.sim_gate import Printed
            return [Printed(now, data.decode().strip())] + super().write(data, now)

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
