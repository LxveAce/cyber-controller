"""The real app and hub talk to a fake LxveOS board that replies as lxveos_cli.c does with the
bridge off."""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.core import device_manager as dm_module
from src.core.cross_comm_hub import CrossCommHub
from src.core.safety import lab_only_warning_text
from src.core.serial_handler import ConnectionState, nothing_written
from src.models import device as device_module
from src.models.device import Device
from src.protocols import lxveos
from src.ui.web import arm_api
from tests.ports import identified
from tests.test_a_send_that_may_have_gone_says_so import _Port, _through_the_serial_layer
from tests.test_web_send_gate import HDR, PROMPT_LINE, FakeSerial
from tests.test_web_target_actions import (  # noqa: F401
    Workspace,
    _creds,
    clock,
    reported_flashing,
    safety_settings,
)

CODE = "4242"
REQUESTED = f"arm requested. Confirm within 30s:  arm {CODE}"
ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
ALREADY_ARMED = ("already ARMED — offensive TX permitted. Run 'disarm' to return to SAFE "
                 "(also auto-disarms after inactivity).")
FAILED = "arm confirm failed (ESP_ERR_INVALID_ARG) — state now safe. Re-run 'arm' to start over."
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
NOT_PERMITTED = "offensive TX not permitted — run 'arm' first (this is an offensive-TX op)."


class LxveOS(FakeSerial):
    """An LxveOS board with its terms accepted and the bridge off. It keeps its gate as
    ``lxveos_arm.c`` does, without the clock, and prints what ``lxveos_cli.c`` prints. A silent
    board prints nothing. A build without TX answers every arm command with its two lines, and
    its gate stays safe (lxveos_cli.c:1871-1877)."""

    def __init__(self, port, line_ending="\n", silent=False):
        super().__init__(port, line_ending)
        self.state = "safe"
        self.tx = True
        self.silent = silent
        self.watchers: list = []

    def on_state_change(self, cb):
        self.watchers.append(cb)

    def _now(self, state):
        for cb in list(self.watchers):
            cb(state)

    def disconnect(self):
        super().disconnect()
        self._now(ConnectionState.DISCONNECTED)

    def lose(self):
        """The link drops on its own: a cable pulled, or a board whose USB goes with a reset."""
        self.is_connected = False
        self._now(ConnectionState.ERROR)

    def answer(self, text):
        words = text.split()
        if words == ["status"]:
            return [STATUS.format(self.state).replace("tx=1", f"tx={int(self.tx)}")]
        if words[:1] == ["arm"] and not self.tx:
            return [TX_OFF, "recon/defense ops need no arming; they run as usual."]
        if words == ["arm"] and self.state == "armed":
            return [ALREADY_ARMED]
        if words == ["arm"]:
            self.state = "pending"
            return [REQUESTED]
        if words == ["arm", "status"]:
            return [f"arm state: {self.state}"]
        if words[:1] == ["arm"]:
            if self.state == "pending" and words[1] == CODE:
                self.state = "armed"
                return [ARMED]
            self.state = "safe" if self.state == "pending" else self.state
            return [FAILED.replace("state now safe", f"state now {self.state}")]
        if words == ["disarm"]:
            self.state = "safe"
            return [DISARMED]
        if words == ["evilportal", "stop"]:
            return ["evil-portal stopped (0 credential(s) captured)"]
        if words == ["badble", "stop"]:
            return ["badble stopped"]
        if words[:1] == ["evilportal"]:
            if self.state != "armed":
                return [NOT_PERMITTED]
            return [f'evil-portal up: OPEN AP "{words[1]}" — captive login at '
                    'http://192.168.4.1/  (armed)']
        return []

    def write(self, text):
        self.wire.append(text + self.line_ending)
        for line in [] if self.silent else self.answer(text):
            self.emit(line)


class Arming(Workspace):
    """Build the hub first so it sees lines from newly opened connections."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
        self.stand_ins: dict = {}

    def start(self, **kwargs):
        client = super().start(hub=False, **kwargs)
        self.app.config["cc_hub"] = self.hub
        return client

    def lxveos(self, port="COM7", silent=False, firmware="lxveos", identify=True):
        self.dm.add_device(Device(port=port, firmware=firmware))
        return self.connect(port, silent, identify)

    def connect(self, port="COM7", silent=False, identify=True):
        """Reconnecting a board preserves its gate state."""
        before = self.stand_ins.get(port)

        def made(port_, baud=115200, line_ending="\n", dtr=False):
            conn = LxveOS(port_, line_ending, silent)
            conn.state = before.state if before is not None else conn.state
            return conn
        self._monkeypatch.setattr(dm_module, "SerialConnection", made)
        conn = self.stand_ins[port] = self.dm.open_connection(port, owner="web")
        if identify:
            identified(self.dm, port)
        return conn


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps: list = []
    workspace = Arming(monkeypatch, apps)
    # Only the test advances the parser clock. Quiet time defaults to zero.
    workspace.board_time = Clock()
    monkeypatch.setattr(lxveos, "time", workspace.board_time)
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def arm_state(ws, port="COM7"):
    return ws.client.get("/api/arm", query_string={"port": port})


def test_the_arm_state_is_what_the_board_last_said_in_words(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "status")

    answer = arm_state(ws)

    assert answer.status_code == 200
    view = answer.get_json()
    assert (view["supports_arm"], view["state"]) == (True, "safe")
    assert view["words"] == f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}"
    assert 0 <= view["age_s"] < 60


def test_a_board_that_said_nothing_of_its_gate_is_said_not_to_have(ws):
    ws.lxveos()
    ws.start()

    view = arm_state(ws).get_json()

    assert (view["state"], view["age_s"]) == ("", None)
    assert view["words"] == "The board has not said whether it is armed. Ask it."


def test_a_port_the_app_does_not_know_is_refused(ws):
    ws.start()

    answer = arm_state(ws, "COM99")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: COM99"})


def test_no_port_is_refused(ws):
    ws.start()

    answer = ws.client.get("/api/arm")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: "})


def test_a_port_with_no_board_registered_on_it_is_said_to_have_none(ws, monkeypatch):
    ws.start()
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [Device(port="COM9")])

    answer = arm_state(ws, "COM9")

    assert (answer.status_code, answer.get_json()) == (404, {"error": "No board on that port."})


def test_the_arm_state_is_given_only_to_a_session_that_signed_in(ws):
    ws.lxveos()
    ws.start()
    with ws.client.session_transaction() as sess:
        sess.clear()

    assert arm_state(ws).status_code == 401


UNKNOWN_WORDS = "The board has not said whether it is armed. Ask it."


def closed(ws, port="COM7"):
    ws.dm.close_connection(port, owner="web")


def lost(ws, port="COM7"):
    ws.stand_ins[port].lose()


@pytest.mark.parametrize("end", [closed, lost])
def test_what_a_board_said_before_its_connection_ended_is_not_read_after_it(ws, waits, end):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal MyNet",
                                    "confirm": True}).status_code == 200
    end(ws)

    away = arm_state(ws).get_json()
    ws.connect()
    back = arm_state(ws).get_json()

    for view in (away, back):
        assert (view["state"], view["age_s"], view["since_s"]) == ("", None, None)
        assert view["words"] == UNKNOWN_WORDS
    assert attack(ws).get_json()["arm_state"] == ""
    dev = ws.dm.get_device("COM7")
    assert (dev.attack_sent_at, dev.arm_window_s) == (None, None)
    assert ws.stand_ins["COM7"].state == "armed", "the board itself was never disarmed"


@pytest.mark.parametrize("end", [closed, lost])
def test_a_board_connected_again_is_read_by_what_it_says_then(ws, waits, end):
    ws.lxveos()
    ws.start()
    step(ws, "status")
    end(ws)
    ws.connect()

    view = step(ws, "status").get_json()["arm"]

    assert (view["state"], view["words"]) == ("safe", f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}")
    assert view["since_s"] is not None


@pytest.fixture
def waits(monkeypatch):
    """Check once as if the timeout elapsed and record how long the app would have waited."""
    asked: list = []

    def once(said, seconds):
        asked.append(seconds)
        return said()
    monkeypatch.setattr(arm_api, "answered_within", once)
    return asked


def step(ws, name, port="COM7", **fields):
    return ws.post("/api/arm", {"port": port, "step": name, **fields})


def test_a_request_asks_the_board_for_a_code_and_says_it_waits_for_it(ws, waits):
    board = ws.lxveos()
    ws.start()

    answer = step(ws, "request")

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["status"], body["step"], body["answered"]) == ("sent", "request", True)
    assert body["arm"]["state"] == "pending"
    assert body["arm"]["words"] == ("Waiting for the code. Type the number the board printed "
                                    "after arm within 30 seconds.")
    assert "words" not in body
    assert 0 <= body["arm"]["age_s"] < 60
    assert board.wire == ["arm\n"]
    assert waits == [1.5]


def test_the_code_a_person_typed_arms_the_board(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")

    answer = step(ws, "confirm", code=CODE)

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["status"], body["step"], body["answered"]) == ("sent", "confirm", True)
    assert body["arm"]["state"] == "armed"
    assert board.wire == ["arm\n", f"arm {CODE}\n"]


def test_a_wrong_code_reads_the_state_the_board_fell_back_to(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")

    body = step(ws, "confirm", code="17").get_json()

    assert (body["answered"], body["arm"]["state"]) == (True, "safe")
    assert board.wire == ["arm\n", "arm 17\n"]


def test_a_confirm_with_no_code_asks_for_it_and_sends_nothing(ws, waits):
    board = ws.lxveos()
    ws.start()

    for missing in ({}, {"code": None}, {"code": ""}):
        answer = step(ws, "confirm", **missing)
        assert (answer.status_code, answer.get_json()) == (
            400, {"error": "Type the number the board printed after arm."})
    assert board.wire == []


@pytest.mark.parametrize("code", ["0", "12a", "12345678901", " 4242", 4242, ["4242"]])
def test_a_code_the_board_cannot_read_is_refused_and_nothing_is_sent(ws, waits, code):
    board = ws.lxveos()
    ws.start()

    answer = step(ws, "confirm", code=code)

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "The code is the number the board printed after arm: 1 to 10 digits."})
    assert board.wire == []


@pytest.mark.parametrize("name, line", [("request", "arm"), ("status", "arm status"),
                                        ("disarm", "disarm")])
@pytest.mark.parametrize("code", ["", CODE, "12a", 17, None])
def test_a_code_with_any_other_step_is_not_looked_at(ws, waits, name, line, code):
    # A page may send its code field with every button, empty or still holding the code.
    board = ws.lxveos()
    ws.start()

    answer = step(ws, name, code=code)

    assert answer.status_code == 200
    assert answer.get_json()["status"] == "sent"
    assert board.wire == [line + "\n"]
    assert CODE not in repr(ws.audit.records)


def test_a_status_asks_the_board_and_changes_nothing(ws, waits):
    board = ws.lxveos()
    ws.start()

    body = step(ws, "status").get_json()

    assert (body["status"], body["step"], body["answered"]) == ("sent", "status", True)
    assert body["arm"]["state"] == "safe"
    assert board.wire == ["arm status\n"]
    assert board.state == "safe"


def test_arm_pressed_on_an_armed_board_leaves_it_armed_and_its_2_minutes_as_they_were(ws,
                                                                                     waits):
    # lxveos_cli.c:1901-1910: "otherwise checking would drop a live armed session back to
    # PENDING".
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    dev = ws.dm.get_device("COM7")
    began = dev.arm_state_since

    body = step(ws, "request").get_json()

    assert (body["answered"], body["arm"]["state"]) == (True, "armed")
    assert body["arm"]["words"].startswith("ARMED. ")
    assert dev.arm_state_since == began
    assert board.wire[-1] == "arm\n"
    assert [(b["port"], b["state"]) for b in safety(ws)["armed_boards"]] == [("COM7", "armed")]


def test_a_disarm_returns_an_armed_board_to_safe(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    body = step(ws, "disarm").get_json()

    assert (body["status"], body["step"], body["answered"]) == ("sent", "disarm", True)
    assert body["arm"]["state"] == "safe"
    assert board.wire[-1] == "disarm\n"


@pytest.mark.parametrize("name", ["arm", "Disarm", "", None, ["disarm"]])
def test_a_step_that_is_not_one_of_the_four_is_refused(ws, waits, name):
    board = ws.lxveos()
    ws.start()

    answer = step(ws, name)

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "step must be one of: request, confirm, status, disarm"})
    assert board.wire == []


@pytest.mark.parametrize("port", ["COM99", "", None, 7])
def test_a_port_the_app_does_not_know_is_sent_nothing(ws, waits, port):
    board = ws.lxveos()
    ws.start()

    answer = step(ws, "disarm", port=port)

    assert answer.status_code == 400
    assert answer.get_json()["error"].startswith("Unknown/unregistered port: ")
    assert board.wire == []


def test_a_board_with_no_live_connection_is_refused_in_words(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.is_connected = False

    answer = step(ws, "disarm")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "COM7 has no live connection. Nothing was sent."})
    assert board.wire == []


def test_a_port_known_to_the_system_with_no_board_on_it_has_no_connection(ws, waits,
                                                                           monkeypatch):
    ws.start()
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [Device(port="COM9")])

    answer = step(ws, "status", port="COM9")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "COM9 has no live connection. Nothing was sent."})


def test_a_registered_board_that_is_not_connected_has_no_live_connection(ws, waits):
    ws.dm.add_device(Device(port="COM9", firmware="lxveos"))
    ws.start()

    answer = step(ws, "disarm", port="COM9")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "COM9 has no live connection. Nothing was sent."})


def test_no_port_is_looked_for_among_the_system_s_ports(ws, waits, monkeypatch):
    ws.start()
    scans: list = []
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: scans.append(1) or [])

    assert ws.client.get("/api/arm").status_code == 400
    for port in (None, "", 7):
        assert step(ws, "status", port=port).status_code == 400

    assert scans == []


@pytest.mark.parametrize("name", ["request", "disarm"])
def test_a_firmware_with_no_arm_gate_is_sent_nothing(ws, waits, name):
    board = ws.board("COM7", "marauder")
    ws.start()

    answer = step(ws, name)

    assert (answer.status_code, answer.get_json()) == (400, {
        "error": "This board's firmware has no arm gate. Its attacks are confirmed one by one."})
    assert board.wire == []


@pytest.mark.parametrize("name", ["request", "disarm"])
@pytest.mark.parametrize("firmware", ["", "nosuchfirmware"])
def test_a_board_whose_firmware_the_app_does_not_know_is_told_so(ws, waits, name, firmware):
    board = ws.lxveos(firmware=firmware)
    ws.start()

    answer = step(ws, name)

    assert (answer.status_code, answer.get_json()) == (400, {
        "error": "The app does not know this board's firmware, so it does not know whether it "
                 "has an arm gate. Nothing was sent. You can type disarm in its terminal."})
    assert board.wire == []


def test_each_step_goes_to_a_board_the_app_has_not_identified_as_the_person_s_own_act(ws, waits):
    # The device manager lets an automatic send reach only a board identified on its connection.
    board = ws.lxveos(identify=False)
    ws.start()

    answers = [step(ws, "disarm"), step(ws, "status"), step(ws, "request"),
               step(ws, "confirm", code=CODE)]

    assert [answer.status_code for answer in answers] == [200, 200, 200, 200]
    assert board.wire == ["disarm\n", "arm status\n", "arm\n", f"arm {CODE}\n"]


def test_a_board_at_its_dead_man_s_switch_prompt_is_sent_nothing(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT_LINE)

    answer = step(ws, "disarm")

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["gated"] is True and "Dead Man's Switch" in body["error"]
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert board.wire == []


def test_a_port_busy_with_a_flash_is_sent_nothing(ws, waits):
    board = ws.lxveos()
    ws.start()

    with reported_flashing(ws.engine, "COM7"):
        answer = step(ws, "disarm")

    assert (answer.status_code, answer.get_json()) == (
        409, {"error": "COM7 is busy with a flash. Nothing was sent."})
    assert board.wire == []


def test_a_refusal_of_the_device_layer_is_said_in_its_words(ws, waits, monkeypatch):
    board = ws.lxveos()
    ws.start()

    def refuse(port, command, *, origin, bound=None, stop=None, unless=None):
        raise dm_module.SendRefused(f"The device on {port} has no text command channel.")
    monkeypatch.setattr(ws.dm, "send_text", refuse)

    answer = step(ws, "status")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "The device on COM7 has no text command channel."})
    assert board.wire == []
    assert arm_records(ws) == []


def test_a_write_that_failed_in_the_app_is_not_known(ws, waits, caplog):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")

    def fail(text):
        board.wire.append(text + "\n")
        raise OSError(f"the port went away while writing {text}")
    board.write = fail

    with caplog.at_level(logging.DEBUG):
        answer = step(ws, "confirm", code=CODE)

    assert (answer.status_code, answer.get_json()) == (500, {
        "error": "The app failed while sending to COM7. It cannot tell whether the line "
                 "reached the board."})
    assert board.wire[-1] == f"arm {CODE}\n"
    assert CODE not in caplog.text
    assert "arm step confirm on COM7 failed in the app (OSError)" in caplog.text
    request, confirm = arm_records(ws)
    assert request["step"] == "request"
    assert (confirm["step"], confirm["answered"], confirm["not_known"]) == (
        "confirm", False, True), "a line that may be on the wire is recorded as not known"
    assert "said" not in confirm
    assert CODE not in str(ws.audit.records)


NOT_SENT = ("The app failed while sending to COM7, before any of the line reached the port. The "
            "step was not sent to the board, which is as it was before this request.")
NOT_DISARMED = (NOT_SENT + " This request did not disarm the board. Send disarm again, or type "
                "disarm in its terminal.")
MAY_HAVE_GONE = ("The app failed while sending to COM7. It cannot tell whether the line reached "
                 "the board.")


def _refused_by_the_device_layer(ws, _board, monkeypatch):
    def refuse(port, command, *, origin, bound=None, stop=None, unless=None):
        raise dm_module.SendRefused(f"The device on {port} has no text command channel.")
    monkeypatch.setattr(ws.dm, "send_text", refuse)


def _failing(took, failure):
    """The board's write puts the first *took* characters of the line on the wire, then raises
    what *failure* makes of the line. Its words carry the line, and a code in it."""
    def install(_ws, board, monkeypatch):
        def write(text):
            line = text + board.line_ending
            board.wire.extend([line[:took]] if took else [])
            raise failure(line)
        monkeypatch.setattr(board, "write", write)
    return install


def _carrying(receipt):
    def failure(line):
        error = OSError(f"the port went away while writing {line}")
        error.receipt = receipt
        return error
    return failure


#: Each way an arm step's write can end, and what the route makes of it.
ARM_ENDS = {
    "the port took the whole line": ("sent", None),
    "the device layer refused it": ("refused", _refused_by_the_device_layer),
    "the board waits at its gate": ("gated", lambda _ws, board, _mp: board.emit(PROMPT_LINE)),
    "a receipt of no byte": ("not_written", _failing(0, lambda line: nothing_written(
        OSError(f"the port went away while writing {line}"), len(line)))),
    "an OSError after the line": ("may_have_gone", _failing(99, lambda line: OSError(
        f"the port went away while writing {line}"))),
    "a ValueError after two bytes, through the serial layer": (
        "may_have_gone", _through_the_serial_layer(
            lambda: _Port(2, write_exc=ValueError("I/O operation on closed file")))),
    "a receipt that is no receipt": ("may_have_gone", _failing(1, _carrying(object()))),
}


@pytest.mark.parametrize("name", ["request", "confirm", "disarm"])
@pytest.mark.parametrize("end", ARM_ENDS)
def test_each_end_of_an_arm_step_s_write(ws, waits, caplog, monkeypatch, name, end):
    kind, install = ARM_ENDS[end]
    board = ws.lxveos()
    ws.start()
    if install is not None:
        install(ws, board, monkeypatch)

    with caplog.at_level(logging.DEBUG):
        answer = step(ws, name, code=CODE)

    body = answer.get_json()
    records = arm_records(ws)
    if kind == "sent":
        assert (answer.status_code, body["status"]) == (200, "sent")
        assert [(r["step"], "not_known" in r) for r in records] == [(name, False)]
    elif kind == "may_have_gone":
        assert (answer.status_code, body) == (500, {"error": MAY_HAVE_GONE})
        assert [(r["step"], r["answered"], r["not_known"]) for r in records] == [
            (name, False, True)]
    else:
        assert records == [] and board.wire == []
        assert (answer.status_code, body.get("error")) == {
            "refused": (400, "The device on COM7 has no text command channel."),
            "gated": (409, body.get("error")),
            "not_written": (500, NOT_DISARMED if name == "disarm" else NOT_SENT),
        }[kind]
        assert body.get("gated", False) is (kind == "gated")
    if kind in ("not_written", "may_have_gone"):
        assert f"arm step {name} on COM7 failed in the app (" in caplog.text
    assert CODE not in answer.get_data(as_text=True)
    assert CODE not in repr(ws.audit.records)
    assert all(CODE not in record.getMessage() for record in caplog.records)


def test_a_disarm_after_one_the_port_took_none_of_is_sent(ws, waits, monkeypatch):
    board = ws.lxveos()
    ws.start()
    _failing(0, lambda line: nothing_written(OSError("the port went away"), len(line)))(
        ws, board, monkeypatch)
    first = step(ws, "disarm")
    monkeypatch.delattr(board, "write")

    second = step(ws, "disarm")

    assert (first.status_code, first.get_json()) == (500, {"error": NOT_DISARMED})
    assert (second.get_json()["status"], second.get_json()["step"]) == ("sent", "disarm")
    assert board.wire == ["disarm\n"]


def test_a_disarm_the_board_did_not_answer_leaves_it_armed_everywhere(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.silent = True

    body = step(ws, "disarm").get_json()

    assert (body["status"], body["answered"], body["arm"]["state"]) == ("sent", False, "armed")
    lamp = safety(ws)
    assert lamp["armed"] is True
    assert [(b["port"], b["state"]) for b in lamp["armed_boards"]] == [("COM7", "armed")]
    assert (arm_records(ws)[-1]["answered"], arm_records(ws)[-1]["said"]) == (False, None)
    assert board.wire[-1] == "disarm\n"


def test_a_board_that_does_not_answer_is_said_not_to_have(ws, waits):
    board = ws.lxveos(silent=True)
    ws.start()

    answer = step(ws, "request")

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["status"], body["answered"], body["arm"]["state"]) == ("sent", False, "")
    assert body["words"] == (
        "The board did not answer about its arm state. If it says it is locked, type agree "
        "in its terminal: the app does not accept its terms for you.")
    assert board.wire == ["arm\n"]


def test_a_board_that_repeats_its_state_has_answered(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "status")

    assert step(ws, "status").get_json()["answered"] is True


def test_no_step_asks_for_consent(ws, waits, safety_settings):  # noqa: F811
    safety_settings(confirm=True)
    board = ws.lxveos()
    ws.start()

    for name in ("request", "status", "disarm"):
        assert step(ws, name).status_code == 200
    assert step(ws, "confirm", code=CODE).status_code == 200
    assert board.wire == ["arm\n", "arm status\n", "disarm\n", f"arm {CODE}\n"]


def test_a_step_needs_the_page_s_token(ws, waits):
    board = ws.lxveos()
    ws.start()

    answer = ws.client.post("/api/arm", json={"port": "COM7", "step": "disarm"})

    assert answer.status_code == 403
    assert board.wire == []


def test_a_step_is_taken_only_from_a_session_that_signed_in(ws, waits):
    board = ws.lxveos()
    ws.start()
    with ws.client.session_transaction() as sess:
        sess.clear()

    assert step(ws, "disarm").status_code == 401
    assert board.wire == []


#: A reading of the monotonic clock with the code's digits in it, as on a machine that has been
#: up for eleven hours and 47 minutes. The device keeps such readings of when its board spoke.
UP_ELEVEN_HOURS = 42421.5


def test_no_answer_record_log_or_state_of_the_app_holds_the_code(ws, waits, caplog, monkeypatch):
    arm_clock = SimpleNamespace(monotonic=lambda: UP_ELEVEN_HOURS)
    monkeypatch.setattr(device_module, "time", arm_clock)
    monkeypatch.setattr(arm_api, "time", arm_clock)
    board = ws.lxveos()
    ws.start()
    answers = []

    with caplog.at_level(logging.DEBUG):
        for name, fields in (("request", {}), ("status", {}), ("confirm", {"code": CODE}),
                             ("status", {}), ("disarm", {})):
            answers.append(step(ws, name, **fields))
        answers.append(arm_state(ws))
        answers.append(ws.client.get("/api/devices"))
        answers.append(ws.client.get("/api/safety-state"))

    assert board.wire == ["arm\n", "arm status\n", f"arm {CODE}\n", "arm status\n",
                          "disarm\n"]
    assert all(answer.status_code == 200 for answer in answers)
    assert str(UP_ELEVEN_HOURS) in repr(vars(ws.dm.get_device("COM7"))), "the clock was read"
    for answer in answers:
        assert CODE not in answer.get_data(as_text=True)
    assert CODE not in repr(ws.audit.records)
    assert all(CODE not in record.getMessage() for record in caplog.records)
    device_state = {name: value for name, value in vars(ws.dm.get_device("COM7")).items()
                    if name not in {"arm_state_at", "arm_state_since", "attack_sent_at", "link_ts"}}
    assert CODE not in repr(device_state)


def test_secrecy_check_ignores_code_digits_in_a_clock_age(ws, waits, caplog, monkeypatch):
    monkeypatch.setattr(arm_api, "time",
                        SimpleNamespace(monotonic=lambda: UP_ELEVEN_HOURS + 4242.0))
    test_no_answer_record_log_or_state_of_the_app_holds_the_code(ws, waits, caplog, monkeypatch)


def test_secrecy_check_ignores_a_log_source_line_with_code_digits(
        ws, waits, caplog, monkeypatch):
    record = logging.LogRecord("tests.safe", logging.WARNING, "safe.py", 4242, "safe", (), None)
    caplog.handler.handle(record)
    test_no_answer_record_log_or_state_of_the_app_holds_the_code(ws, waits, caplog, monkeypatch)


def test_secrecy_check_rejects_a_log_echo_with_the_code_joined_to_arm(
        ws, waits, caplog, monkeypatch):
    real_step = step

    def logged_step(workspace, name, port="COM7", **fields):
        answer = real_step(workspace, name, port=port, **fields)
        if name == "confirm":
            logging.getLogger(__name__).warning("arm%s", CODE)
        return answer

    monkeypatch.setattr("tests.test_web_arm.step", logged_step)
    with pytest.raises(AssertionError):
        test_no_answer_record_log_or_state_of_the_app_holds_the_code(
            ws, waits, caplog, monkeypatch)


def test_the_app_never_sends_a_code_it_read(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")

    refused = [step(ws, "confirm"), step(ws, "confirm", code=None), step(ws, "confirm", code="")]
    sent = [step(ws, name) for name in ("request", "status", "disarm")]

    assert [answer.status_code for answer in refused] == [400, 400, 400]
    assert [answer.status_code for answer in sent] == [200, 200, 200]
    assert board.wire == ["arm\n", "arm\n", "arm status\n", "disarm\n"]


def test_the_code_sent_is_the_one_the_request_carried(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")

    body = step(ws, "confirm", code="1717").get_json()

    assert board.wire == ["arm\n", "arm 1717\n"]
    assert (body["answered"], body["arm"]["state"]) == (True, "safe")


def arm_records(ws):
    return [details for action, details in ws.audit.records if action == "arm_step"]


def test_each_step_sent_has_one_record_with_who_where_what_and_what_the_board_said(ws, waits):
    ws.lxveos()
    ws.lxveos("COM8", silent=True)
    ws.start()

    step(ws, "request")
    step(ws, "confirm", code=CODE)
    step(ws, "status", port="COM8")
    step(ws, "disarm")

    assert [(r["user"], r["port"], r["step"], r["answered"], r["said"])
            for r in arm_records(ws)] == [
        ("admin", "COM7", "request", True, "pending"), ("admin", "COM7", "confirm", True, "armed"),
        ("admin", "COM8", "status", False, None), ("admin", "COM7", "disarm", True, "safe")]
    assert all(set(r) == {"ip", "user", "port", "step", "answered", "said"}
               for r in arm_records(ws))


def test_a_disarm_answered_by_another_word_is_recorded_with_that_word(ws, waits):
    # A status line or another step's answer can land in the wait before the disarm is read.
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.answer = lambda text: ["arm state: armed"]

    body = step(ws, "disarm").get_json()

    assert (body["answered"], body["arm"]["state"]) == (True, "armed")
    assert (arm_records(ws)[-1]["step"], arm_records(ws)[-1]["said"]) == ("disarm", "armed")


def test_a_step_whose_word_was_lost_with_its_connection_is_recorded_with_none(ws, waits,
                                                                            monkeypatch):
    board = ws.lxveos()
    ws.start()

    def answered_then_lost(said, seconds):
        board.lose()
        return said()
    monkeypatch.setattr(arm_api, "answered_within", answered_then_lost)

    step(ws, "status")

    assert (arm_records(ws)[-1]["answered"], arm_records(ws)[-1]["said"]) == (True, None)


def test_a_step_that_sent_nothing_has_no_record(ws, waits, monkeypatch):
    board = ws.lxveos()
    ws.board("COM8", "marauder")
    ws.start()

    step(ws, "confirm")
    step(ws, "confirm", code="0")
    step(ws, "arm")
    step(ws, "disarm", port="COM99")
    step(ws, "disarm", port="COM8")
    with reported_flashing(ws.engine, "COM7"):
        step(ws, "disarm")
    board.emit(PROMPT_LINE)
    step(ws, "disarm")

    assert arm_records(ws) == []


def test_a_disarm_already_on_its_way_has_no_record_of_its_own(ws, monkeypatch):
    ws.lxveos()
    ws.start()
    holding, go = first_wait_holds(monkeypatch)
    first = threading.Thread(target=lambda: page(ws).post(
        "/api/arm", json={"port": "COM7", "step": "disarm"}, headers=HDR))
    first.start()

    try:
        handed(holding, "the first disarm never reached its wait")
        assert step(ws, "disarm").get_json() == ALREADY
    finally:
        go.set()
        first.join(HAND_OVER_S)

    assert not first.is_alive(), "the first disarm never ended"
    assert [(r["port"], r["step"]) for r in arm_records(ws)] == [("COM7", "disarm")]


def safety(ws):
    answer = ws.client.get("/api/safety-state")
    assert answer.status_code == 200
    return answer.get_json()


def test_a_board_that_says_it_is_armed_arms_the_lamp_and_is_named(ws, waits):
    ws.lxveos()
    ws.lxveos("COM8")
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    step(ws, "status", port="COM8")

    state = safety(ws)

    assert state["armed"] is True and state["armed_rules"] == []
    [board] = state["armed_boards"]
    assert (board["port"], board["state"]) == ("COM7", "armed")
    assert set(board) == {"port", "state", "age_s"}
    assert 0 <= board["age_s"] < 60


def test_a_named_board_s_age_is_since_it_last_said_its_state(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    ws.dm.get_device("COM7").arm_state_since -= 500.0

    [board] = safety(ws)["armed_boards"]

    assert 0 <= board["age_s"] < 60


def test_a_board_waiting_for_its_code_is_named_and_does_not_arm_the_lamp(ws, waits,
                                                                         sure_answers):
    ws.lxveos()
    ws.start()
    step(ws, "request")

    state = safety(ws)

    assert state["armed"] is False
    assert [(b["port"], b["state"]) for b in state["armed_boards"]] == [("COM7", "pending")]


def test_a_board_disarmed_again_leaves_the_lamp(ws, waits, sure_answers):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    step(ws, "disarm")

    state = safety(ws)

    assert (state["armed"], state["armed_boards"]) == (False, [])


@pytest.mark.parametrize("tx", [True, False])
def test_a_board_that_says_it_is_safe_or_cannot_transmit_is_not_named(ws, waits, tx,
                                                                       sure_answers):
    board = ws.lxveos()
    ws.start()
    board.tx = tx
    step(ws, "status")

    state = safety(ws)

    assert (state["armed"], state["sure"], state["armed_boards"], state["not_known"]) == (
        False, True, [], [])


def not_known(port, why, words, **more):
    return {"port": port, "why": why, "words": words, **more}


def test_a_connected_board_that_has_not_said_its_state_is_not_known(ws):
    ws.lxveos()
    ws.start()

    state = safety(ws)

    assert (state["armed"], state["sure"], state["armed_boards"]) == (True, False, [])
    assert state["not_known"] == [not_known(
        "COM7", "not_said", "COM7 has not said whether it is armed since it was connected. "
                            "Ask it.")]


STATUS = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
          "panel=none caps=0x007 ops=12/3/6 ops_attach=0 heap=184988 arm={} tx=1")


def asked_status(ws, said, port="COM7"):
    """The person types status in the terminal of *port*, and the board says *said* in it."""
    ws.stand_ins[port].state = said
    assert ws.post("/api/command", {"port": port, "command": "status"}).status_code == 200


def test_a_board_that_said_a_word_the_app_does_not_know_is_not_known(ws):
    # lxveos_arm.c:44: the firmware's own word for a state it cannot name.
    ws.lxveos()
    ws.start()
    asked_status(ws, "?")

    state = safety(ws)

    assert (state["armed"], state["sure"], state["armed_boards"]) == (True, False, [])
    assert state["not_known"] == [not_known(
        "COM7", "not_said", "COM7 said a state this app does not know. Ask it.")]


def test_a_board_whose_firmware_has_no_arm_gate_is_not_named(ws):
    ws.board("COM8", "marauder")
    ws.start()

    state = safety(ws)

    assert (state["armed"], state["sure"], state["not_known"]) == (False, True, [])


def test_a_board_that_says_its_state_is_known_again(ws, waits, sure_answers):
    ws.lxveos()
    ws.start()
    assert safety(ws)["sure"] is False

    step(ws, "status")

    assert (safety(ws)["sure"], safety(ws)["not_known"]) == (True, [])


ENDED_ARMED = "COM7 said it was armed when its connection ended. The app cannot see it now."


@pytest.mark.parametrize("end", [closed, lost])
def test_a_board_whose_connection_ended_while_it_said_armed_is_not_known(ws, waits, end):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    end(ws)

    state = safety(ws)

    assert (state["armed"], state["sure"], state["armed_boards"]) == (True, False, [])
    assert state["not_known"] == [not_known("COM7", "ended_armed", ENDED_ARMED)]


@pytest.mark.parametrize("end", [closed, lost])
def test_a_board_whose_connection_ended_while_it_said_safe_is_not_named(ws, waits, end):
    ws.lxveos()
    ws.start()
    step(ws, "status")
    end(ws)

    state = safety(ws)

    assert (state["armed"], state["sure"], state["not_known"]) == (False, True, [])


@pytest.mark.parametrize("end", [closed, lost])
def test_a_board_that_ended_armed_is_asked_again_once_it_is_connected_again(ws, waits, end):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    end(ws)
    ws.connect()

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["not_said"]
    step(ws, "status")
    state = safety(ws)
    assert (state["sure"], [b["state"] for b in state["armed_boards"]]) == (True, ["armed"])


def test_a_board_taken_out_of_the_list_takes_its_entry_with_it(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    closed(ws)
    assert safety(ws)["sure"] is False

    ws.dm.remove_device("COM7")

    assert (safety(ws)["sure"], safety(ws)["not_known"]) == (True, [])


PORTAL_UP = ('evil-portal up: OPEN AP "MyNet" — captive login at http://192.168.4.1/  (armed)')
KEYBOARD_UP = ('badble: advertising as BLE keyboard "LxveOS-KB" — pair a target within 60s to '
               'inject (armed)')


def test_an_attack_seen_start_and_not_stop_keeps_the_lamp_armed_after_a_disarm(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(KEYBOARD_UP)
    step(ws, "disarm")

    state = safety(ws)
    view = arm_state(ws).get_json()

    assert state["armed_boards"] == []
    assert state["still_running"] == [{"port": "COM7", "what": ["the BLE keyboard"]}]
    assert state["armed"] is True
    assert view["state"] == "safe"
    assert view["words"].endswith(
        "The app saw the BLE keyboard start and has not seen it stop. Type badble stop in "
        "its terminal.")


def test_an_attack_still_running_alone_arms_the_lamp(ws, waits, sure_answers):
    # On a board taken at its word, nothing else makes the lamp armed or unsure here.
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(KEYBOARD_UP)
    step(ws, "disarm")

    state = safety(ws)

    assert (state["armed_boards"], state["not_known"], state["sure"]) == ([], [], True)
    assert state["armed"] is True


def test_an_attack_seen_to_stop_leaves_the_lamp(ws, waits, sure_answers):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(KEYBOARD_UP)
    step(ws, "disarm")
    assert ws.post("/api/command", {"port": "COM7", "command": "badble stop"}).status_code == 200

    state = safety(ws)

    assert (state["armed"], state["still_running"]) == (False, [])
    assert "start" not in arm_state(ws).get_json()["words"]


def test_each_board_with_attacks_still_running_is_named_with_them(ws, waits):
    com7, com8 = ws.lxveos("COM7"), ws.lxveos("COM8")
    ws.lxveos("COM9")
    ws.start()
    com7.emit(KEYBOARD_UP)
    com7.emit(PORTAL_UP)
    com8.emit(PORTAL_UP)

    assert safety(ws)["still_running"] == [
        {"port": "COM7", "what": ["the BLE keyboard", "the evil portal"]},
        {"port": "COM8", "what": ["the evil portal"]}]


ENDED_RUNNING = ("COM7 was running the evil portal when its connection ended, and the app did "
                 "not see it stop. It may still be sending. ")


@pytest.mark.parametrize("end", [closed, lost])
def test_an_attack_running_when_the_connection_ended_is_not_known(ws, waits, end):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    step(ws, "disarm")
    end(ws)

    state = safety(ws)

    assert (state["armed"], state["sure"], state["still_running"]) == (True, False, [])
    assert state["not_known"] == [not_known(
        "COM7", "ended_running", ENDED_RUNNING + "Stop it at the board, or connect it again.",
        what=["the evil portal"])]


@pytest.mark.parametrize("end", [closed, lost])
def test_an_attack_running_when_the_connection_ended_is_not_known_when_it_is_back(ws, waits,
                                                                               end):
    # A disarm leaves a portal running, and a connection that ends sees no stop.
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    step(ws, "disarm")
    end(ws)
    ws.connect()
    step(ws, "status")

    state = safety(ws)

    assert (state["armed"], state["sure"], state["still_running"]) == (True, False, [])
    assert state["not_known"] == [not_known(
        "COM7", "ended_running", ENDED_RUNNING + "Type evilportal stop in its terminal.",
        what=["the evil portal"])]
    assert arm_state(ws).get_json()["state"] == "", "the portal may still print from the air"


def test_several_attacks_running_when_the_connection_ended_are_all_named(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)
    board.emit(PORTAL_UP)
    closed(ws)

    [entry] = safety(ws)["not_known"]

    assert entry["what"] == ["the BLE keyboard", "the evil portal"]
    assert entry["words"] == (
        "COM7 was running the BLE keyboard and the evil portal when its connection ended, and "
        "the app did not see them stop. It may still be sending. Stop them at the board, or "
        "connect it again.")


def test_an_attack_the_board_says_it_stopped_once_it_is_back_is_no_longer_named(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)
    board.emit(PORTAL_UP)
    closed(ws)
    ws.connect()

    ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})
    assert [entry["what"] for entry in safety(ws)["not_known"]] == [["the BLE keyboard"]]
    ws.post("/api/command", {"port": "COM7", "command": "badble stop"})
    step(ws, "status")

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["air_can_write"]


def plugged(ws, *looks):
    """Each item in looks supplies one port listing to the hot-plug monitor."""
    monitor = dm_module.HotPlugMonitor(ws.dm, interval=0)
    looks = list(looks)

    def scan():
        ports = looks.pop(0)
        if not looks:
            monitor._stop_event.set()
        return ports
    ws._monkeypatch.setattr(ws.dm, "scan_ports", scan)
    monitor.run()


def unplugged(ws, port="COM7"):
    plugged(ws, [Device(port=port)], [])


def plugged_in(ws, port="COM7", **usb):
    """The port is there again, and the board on it is connected and identified as LxveOS."""
    plugged(ws, [], [Device(port=port, **usb)])
    ws.dm.set_firmware(port, "lxveos")
    return ws.connect(port)


USB = {"vid": "303A", "pid": "1001", "serial_number": "F4:12:FA:00:11:22"}
AWAY = ENDED_RUNNING + "Stop it at the board, or connect it again."
HERE = "Type evilportal stop in its terminal."
ANOTHER = (" The port went away in between, so the board on it now may be another one. This "
           "warning goes when the app is started again, or when you remove it in the app.")


def portal_up_on_a_board_known_by_its_usb(ws):
    ws.dm.add_device(Device(port="COM7", firmware="lxveos", **USB))
    board = ws.connect()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    return board


@pytest.mark.parametrize("end", [closed, lost, None])
def test_what_ran_when_the_port_went_away_is_said_to_be_sending(ws, waits, end):
    portal_up_on_a_board_known_by_its_usb(ws)
    if end is not None:
        end(ws)

    unplugged(ws)

    assert ws.dm.get_device("COM7") is None
    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"], lamp["still_running"]) == (True, False, [])
    assert lamp["not_known"] == [not_known("COM7", "ended_running", AWAY,
                                           what=["the evil portal"])]


def test_the_lamp_names_what_ran_as_soon_as_the_link_of_a_port_gone_says_it_ended(ws, waits):
    # Pages ask the lamp again when a link says it ended.
    board = portal_up_on_a_board_known_by_its_usb(ws)
    seen: list = []
    board.on_state_change(lambda _state: seen.append(safety(ws)["not_known"]))

    unplugged(ws)

    assert seen == [[not_known("COM7", "ended_running", AWAY, what=["the evil portal"])]]


def test_a_board_that_said_armed_when_its_port_went_away_is_said_so(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    unplugged(ws)

    assert safety(ws)["not_known"] == [not_known("COM7", "ended_armed", ENDED_ARMED)]


def test_a_board_that_ran_nothing_and_said_safe_leaves_nothing_when_its_port_goes(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "status")

    unplugged(ws)

    assert (safety(ws)["sure"], safety(ws)["not_known"]) == (True, [])
    assert ws.dm.list_gone() == []


@pytest.mark.parametrize("usb, words", [(USB, ENDED_ARMED), ({}, ENDED_ARMED + ANOTHER)],
                         ids=["the same board", "no serial number"])
def test_a_port_back_that_is_not_connected_yet_is_said_to_have_ended_armed(ws, waits, usb,
                                                                          words):
    ws.dm.add_device(Device(port="COM7", firmware="lxveos", **usb))
    ws.connect()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    unplugged(ws)

    plugged(ws, [], [Device(port="COM7", **usb)])

    assert ws.dm.list_gone() == []
    assert safety(ws)["not_known"] == [not_known("COM7", "ended_armed", words)]


def test_what_runs_on_a_board_back_after_its_port_kept_only_that_it_was_armed_is_its_own(ws,
                                                                                        waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    unplugged(ws)
    board = plugged_in(ws)

    board.emit(PORTAL_UP)
    lost(ws)

    assert safety(ws)["not_known"] == [not_known("COM7", "ended_running", AWAY,
                                                 what=["the evil portal"])]


def test_a_port_that_went_away_twice_may_still_be_another_board(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    lost(ws)
    unplugged(ws)
    other = {**USB, "serial_number": "F4:12:FA:00:99:99"}
    plugged(ws, [], [Device(port="COM7", **other)])
    unplugged(ws)

    plugged_in(ws, **other)

    assert safety(ws)["not_known"][0]["words"] == ENDED_RUNNING + HERE + ANOTHER


def test_the_same_board_back_on_its_port_is_given_what_ran(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    lost(ws)
    unplugged(ws)
    board = plugged_in(ws, **USB)
    board.state = "safe"  # it started again, or says so

    body = step(ws, "status").get_json()

    assert arm_state(ws).get_json()["state"] == "", "the portal may still print from the air"
    assert (body["answered"], arm_records(ws)[-1]["said"]) == (True, None)
    lamp = safety(ws)
    assert lamp["not_known"] == [not_known(
        "COM7", "ended_running", ENDED_RUNNING + HERE, what=["the evil portal"])]
    assert ws.dm.list_gone() == []


@pytest.mark.parametrize("usb", [{}, {**USB, "serial_number": "F4:12:FA:00:99:99"},
                                 {**USB, "pid": "0002"}, {**USB, "serial_number": ""}])
def test_a_board_on_the_port_that_may_be_another_is_given_the_warning_and_told_so(ws, waits,
                                                                                usb):
    portal_up_on_a_board_known_by_its_usb(ws)
    lost(ws)
    unplugged(ws)

    plugged_in(ws, **usb)

    [entry] = safety(ws)["not_known"]
    assert (entry["why"], entry["what"]) == ("ended_running", ["the evil portal"])
    assert entry["words"] == ENDED_RUNNING + HERE + ANOTHER


def test_a_board_with_no_serial_number_is_never_known_to_be_the_same(ws, waits):
    ws.lxveos()
    ws.start()
    ws.stand_ins["COM7"].emit(PORTAL_UP)
    lost(ws)
    unplugged(ws)

    plugged_in(ws)

    assert safety(ws)["not_known"][0]["words"].endswith(ANOTHER)


def test_the_app_s_own_stop_answered_on_the_port_back_ends_what_ran(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    lost(ws)
    unplugged(ws)
    plugged_in(ws)

    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["not_said"]
    ws.stand_ins["COM7"].emit(PORTAL_UP)
    lost(ws)
    assert not safety(ws)["not_known"][0]["words"].endswith(ANOTHER)


def test_a_person_removing_the_board_takes_what_was_kept_with_it(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    unplugged(ws)

    ws.dm.remove_device("COM7")

    assert (safety(ws)["sure"], safety(ws)["not_known"], ws.dm.list_gone()) == (True, [], [])
    plugged_in(ws, **USB)
    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["not_said"]


@pytest.mark.parametrize("usb, words", [(USB, ENDED_RUNNING + HERE),
                                        ({}, ENDED_RUNNING + HERE + ANOTHER)],
                         ids=["the same board", "no serial number"])
def test_a_board_connected_before_the_port_watcher_saw_its_port_again_keeps_the_warning(
        ws, waits, usb, words):
    portal_up_on_a_board_known_by_its_usb(ws)
    lost(ws)
    unplugged(ws)
    # A person's Connect registers the port from the system's list and connects it.
    ws.dm.add_device(Device(port="COM7", firmware="lxveos", **usb))
    ws.connect()

    plugged(ws, [], [Device(port="COM7", **usb)])

    assert ws.dm.get_device("COM7").connected is True
    assert safety(ws)["not_known"] == [not_known("COM7", "ended_running", words,
                                                 what=["the evil portal"])]


def test_the_port_watcher_says_a_port_registered_by_another_path_is_there(ws, waits):
    ws.dm.add_device(Device(port="COM7", firmware="lxveos"))
    record = ws.dm.get_device("COM7")
    seen: list = []
    ws.dm.on_device_connected(seen.append)

    plugged(ws, [], [Device(port="COM7")])

    assert ws.dm.get_device("COM7") is record
    assert seen == [record]


def test_a_record_put_over_a_record_of_its_port_takes_what_that_one_saw(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)

    ws.dm.add_device(Device(port="COM7"))

    record = ws.dm.get_device("COM7")
    assert (record.running_when_ended, record.armed_when_ended, record.may_be_another) == (
        ("the evil portal",), True, False)
    assert safety(ws)["not_known"] == [not_known("COM7", "ended_running", AWAY,
                                                 what=["the evil portal"])]


def test_a_record_added_again_keeps_what_its_board_said_and_runs(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    record = ws.dm.get_device("COM7")

    ws.dm.add_device(record)

    assert (record.arm_state, record.seen_running, record.running_when_ended) == (
        "armed", ("the evil portal",), ())


def test_a_record_put_over_a_kept_warning_keeps_that_it_may_be_another_board(ws, waits):
    ws.lxveos()
    ws.start()
    ws.stand_ins["COM7"].emit(PORTAL_UP)
    lost(ws)
    unplugged(ws)
    plugged(ws, [], [Device(port="COM7")])

    ws.dm.add_device(Device(port="COM7"))

    assert safety(ws)["not_known"][0]["words"].endswith(ANOTHER)


def remove_warning(ws, port="COM7"):
    return ws.post("/api/arm/remove-warning", {"port": port})


def removals(ws):
    return [details for action, details in ws.audit.records if action == "arm_warning_removed"]


def test_connected_board_work_can_be_put_aside_without_a_board_write(ws):
    from src.models.device import AppWork

    board = ws.lxveos()
    ws.start()
    device = ws.dm.get_device("COM7")
    device.app_work = AppWork(10.0, 10.0, 1000.0, 1000.0, "badble GUI r", 1001.0)
    words = safety(ws)["app_work"][0]["words"]
    before = list(board.wire)

    answer = remove_warning(ws)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "put_aside", "port": "COM7"})
    assert board.wire == before
    assert device.app_work is None
    assert "app_work" not in safety(ws)
    assert [(action, record["port"], record["words"]) for action, record in ws.audit.records
            if action == "app_work_put_aside"] == [("app_work_put_aside", "COM7", words)]


def test_connected_board_without_work_keeps_existing_removal_refusal(ws):
    ws.lxveos()
    ws.start()
    assert remove_warning(ws).status_code == 409


def test_putting_aside_work_requires_session_and_page_token(ws):
    from src.models.device import AppWork

    ws.lxveos()
    ws.start()
    device = ws.dm.get_device("COM7")
    device.app_work = AppWork(10.0, 10.0, 1000.0, 1000.0, "badble GUI r")
    assert ws.client.post("/api/arm/remove-warning", json={"port": "COM7"}).status_code == 403
    assert device.app_work is not None
    with ws.client.session_transaction() as sess:
        sess.clear()
    assert remove_warning(ws).status_code == 401
    assert device.app_work is not None


def test_a_person_removes_the_warning_kept_for_a_port_that_went_away(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    unplugged(ws)

    answer = remove_warning(ws)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "removed", "port": "COM7"})
    assert (safety(ws)["sure"], safety(ws)["not_known"], ws.dm.list_gone()) == (True, [], [])
    assert [{k: r[k] for k in ("user", "port", "what", "armed")} for r in removals(ws)] == [
        {"user": "admin", "port": "COM7", "what": ["the evil portal"], "armed": True}]


def test_a_warning_given_to_a_board_of_another_firmware_can_be_removed_once_it_is_not_connected(
        ws, waits):
    ws.lxveos()
    ws.start()
    ws.stand_ins["COM7"].emit(PORTAL_UP)
    lost(ws)
    unplugged(ws)
    plugged(ws, [], [Device(port="COM7")])
    ws.dm.set_firmware("COM7", "marauder")
    ws.connect()
    assert safety(ws)["not_known"][0]["words"] == ENDED_RUNNING[:-1] + ANOTHER

    refused = remove_warning(ws)

    assert (refused.status_code, refused.get_json()) == (409, {"error": (
        "COM7 is connected, and the app removes nothing of a connected board. Disconnect it, "
        "then remove its warning.")})
    assert ws.dm.get_connection("COM7").is_connected
    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["ended_running"]
    assert removals(ws) == []

    closed(ws)
    assert remove_warning(ws).status_code == 200
    assert (safety(ws)["sure"], ws.dm.get_device("COM7").firmware) == (True, "marauder")
    unplugged(ws)
    assert ws.dm.list_gone() == []


def test_a_warning_that_a_board_ended_armed_is_removed_too(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    unplugged(ws)

    assert remove_warning(ws).status_code == 200

    assert (safety(ws)["not_known"], ws.dm.list_gone()) == ([], [])
    assert [(r["what"], r["armed"]) for r in removals(ws)] == [([], True)]


def test_a_board_back_and_not_connected_has_its_warning_removed_and_stays_listed(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    unplugged(ws)
    plugged(ws, [], [Device(port="COM7")])

    assert remove_warning(ws).status_code == 200

    record = ws.dm.get_device("COM7")
    assert (record.running_when_ended, record.armed_when_ended, record.may_be_another) == (
        (), False, False)
    assert safety(ws)["not_known"] == []


@pytest.mark.parametrize("registered", [False, True])
def test_a_port_with_no_warning_kept_is_told_so(ws, waits, registered):
    if registered:
        ws.dm.add_device(Device(port="COM9"))
    ws.start()

    answer = remove_warning(ws, "COM9")

    assert (answer.status_code, answer.get_json()) == (
        404, {"error": "No warning is kept for COM9."})
    assert removals(ws) == []


@pytest.mark.parametrize("port", [None, "", 7, ["COM7"]])
def test_a_removal_with_no_port_is_refused(ws, waits, port):
    ws.start()
    answer = ws.post("/api/arm/remove-warning", {"port": port})
    assert (answer.status_code, answer.get_json()) == (400, {"error": "port is required"})


def test_a_removal_needs_the_page_s_token_and_a_session(ws, waits):
    portal_up_on_a_board_known_by_its_usb(ws)
    unplugged(ws)

    assert ws.client.post("/api/arm/remove-warning", json={"port": "COM7"}).status_code == 403
    with ws.client.session_transaction() as sess:
        sess.clear()
    assert remove_warning(ws).status_code == 401
    assert [d.port for d in ws.dm.list_gone()] == ["COM7"]


def test_a_port_back_by_a_flash_s_chip_reading_is_given_what_ran(ws, waits, monkeypatch):
    portal_up_on_a_board_known_by_its_usb(ws)
    unplugged(ws)
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [Device(port="COM7", **USB)])

    ws.dm.set_detected_chip("COM7", "esp32s3")

    assert ws.dm.list_gone() == []
    assert ws.dm.get_device("COM7").running_when_ended == ("the evil portal",)
    assert not ws.dm.get_device("COM7").may_be_another


# lxveos_cli.c:2947-2948, as ESP-IDF logs it at info.
STARTED = "I (412) lxveos_cli: LxveOS ready on 'bare_esp32_headless' (ui: headless, boot #7)."


def test_a_board_that_started_again_keeps_what_ran_before_and_since(ws, waits):
    # Its start line can be typed by a visitor of its portal (lxveos_cli.c:1944).
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    closed(ws)
    back = ws.connect()
    back.emit(KEYBOARD_UP)

    back.emit(STARTED)

    state = safety(ws)
    assert state["still_running"] == [{"port": "COM7", "what": ["the BLE keyboard"]}]
    assert [(entry["why"], entry["what"]) for entry in state["not_known"]] == [
        ("ended_running", ["the evil portal"])]


def test_a_board_that_started_again_keeps_the_word_it_said_before(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    board.emit(STARTED)

    assert arm_state(ws).get_json()["state"] == "safe"
    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["air_can_write"]


@pytest.fixture
def told(ws, monkeypatch):
    """Starts the app and keeps each time it tells pages that the SAFE lamp's answer moved."""
    ws.start()
    events: list = []
    emit = ws.sio.emit

    def kept(event, *args, **kwargs):
        if event == "safety_changed":
            events.append(event)
        return emit(event, *args, **kwargs)
    monkeypatch.setattr(ws.sio, "emit", kept)
    return events


def test_a_board_s_word_that_moves_the_lamp_tells_the_page_once(ws, told, waits):
    board = ws.lxveos()
    told.clear()

    board.emit("arm state: armed")
    assert told == ["safety_changed"]
    board.emit("arm state: armed")
    board.emit(STATUS.format("armed"))
    assert told == ["safety_changed"], "a word said again moves nothing"
    step(ws, "disarm")
    assert told == ["safety_changed"] * 2


def test_an_attack_seen_start_or_stop_tells_the_page(ws, told, waits):
    board = ws.lxveos()
    step(ws, "status")
    told.clear()

    board.emit(PORTAL_UP)
    ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})

    assert told == ["safety_changed"] * 2


def test_the_start_line_tells_the_page_nothing(ws, told, waits):
    board = ws.lxveos()
    step(ws, "status")
    told.clear()

    board.emit(STARTED)

    assert told == []


@pytest.mark.parametrize("end", [closed, lost])
def test_the_end_of_a_connection_tells_the_page(ws, told, end):
    ws.lxveos()
    ws.stand_ins["COM7"].emit("arm state: armed")
    told.clear()

    end(ws)

    assert told and set(told) == {"safety_changed"}
    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["ended_armed"]


def test_a_step_that_moves_the_lamp_tells_the_page(ws, told, waits):
    ws.lxveos()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    told.clear()

    step(ws, "disarm")

    assert told == ["safety_changed"]


def test_a_status_line_that_moves_the_lamp_tells_the_page(ws, told, waits):
    board = ws.lxveos()
    step(ws, "status")
    told.clear()

    board.emit(STATUS.format("armed"))

    assert told == ["safety_changed"]


def test_ages_alone_tell_the_page_nothing(ws, told, waits):
    com7 = ws.lxveos("COM7")
    ws.lxveos("COM8")
    com7.emit("arm state: armed")
    step(ws, "status", port="COM8")
    told.clear()
    ws.dm.get_device("COM7").arm_state_at -= 10.0

    step(ws, "status", port="COM8")

    assert told == []


def test_a_line_that_says_nothing_of_the_gate_tells_the_page_nothing(ws, told, waits):
    board = ws.lxveos()
    step(ws, "status")
    told.clear()

    board.emit("scan done")
    board.emit(NOT_PERMITTED)

    assert told == []


def test_an_attack_sent_to_an_armed_board_is_kept_as_its_last(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    dev = ws.dm.get_device("COM7")
    assert ws.post("/api/command", {"port": "COM7", "command": "scan"}).status_code == 200
    assert dev.attack_sent_at is None

    sent = ws.post("/api/command", {"port": "COM7", "command": "evilportal MyNet",
                                    "confirm": True})

    assert sent.status_code == 200
    assert dev.attack_sent_at is not None and dev.attack_sent_at >= dev.arm_state_since


def test_an_attack_to_another_board_is_not_kept_for_this_one(ws, waits):
    ws.lxveos()
    ws.lxveos("COM8")
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    ws.post("/api/command", {"port": "COM8", "command": "evilportal MyNet", "confirm": True})

    assert ws.dm.get_device("COM7").attack_sent_at is None


def attack(ws, port="COM7", **fields):
    return ws.post("/api/command", {"port": port, "command": "evilportal MyNet", **fields})


def label_of(command):
    return lab_only_warning_text(command, "lab-only")


def test_an_attack_to_a_board_that_said_safe_asks_with_its_state_and_goes_with_consent(
        ws, waits, sure_answers):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    asked = attack(ws)

    assert asked.status_code == 403
    body = asked.get_json()
    assert body["arm_state"] == "safe"
    assert body["label"] == label_of("evilportal MyNet") + (
        "\n\nThe board last said it is not armed. It refuses this command until it is armed.")
    assert board.wire == ["arm status\n"]

    sent = attack(ws, confirm=True)

    assert sent.status_code == 200
    assert board.wire == ["arm status\n", "evilportal MyNet\n"]


def test_an_attack_to_a_board_waiting_for_its_code_says_so(ws, waits, sure_answers):
    ws.lxveos()
    ws.start()
    step(ws, "request")

    body = attack(ws).get_json()

    assert body["arm_state"] == "pending"
    assert body["label"].endswith("\n\nThe board last said it is waiting for its arm code. It "
                                  "refuses this command until it is armed.")


DOES_NOT_KNOW = ("\n\nThe app does not know whether this board is armed. It may transmit when "
                 "you confirm.")


def test_an_attack_to_a_board_that_said_nothing_of_its_gate_says_the_app_does_not_know(ws):
    ws.lxveos()
    ws.start()

    body = attack(ws).get_json()

    assert body["arm_state"] == ""
    assert body["label"].endswith(DOES_NOT_KNOW)


def test_an_attack_to_a_board_that_said_a_word_the_app_does_not_know_says_so(ws):
    ws.lxveos()
    ws.start()
    asked_status(ws, "?")

    body = attack(ws).get_json()

    assert body["arm_state"] == "?"
    assert body["label"].endswith(DOES_NOT_KNOW)


def test_an_attack_to_a_board_armed_longer_than_the_app_can_count_says_it_does_not_know(ws,
                                                                                    waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    ws.dm.get_device("COM7").arm_state_since -= 120.0

    body = attack(ws).get_json()

    assert body["arm_state"] == "armed"
    assert body["label"].endswith(DOES_NOT_KNOW)


def test_an_attack_to_a_build_that_cannot_transmit_says_so(ws, waits, sure_answers):
    board = ws.lxveos()
    ws.start()
    board.tx = False
    step(ws, "status")

    body = attack(ws).get_json()

    assert body["arm_state"] == "tx_disabled"
    assert body["label"] == label_of("evilportal MyNet") + (
        "\n\nThis build of LxveOS cannot transmit attacks. There is nothing to arm.")


@pytest.mark.parametrize("command", [
    "subghz replay 4", "nrf24 mousejack hello", "nfc clone DEADBEEF", "evilportal creds"])
@pytest.mark.parametrize("said, last", [
    ("status", "it is not armed"), ("request", "it is waiting for its arm code")])
def test_an_attack_the_app_has_not_read_the_gate_hold_may_transmit(ws, waits, command, said,
                                                                    last, sure_answers):
    # Their components are not among the firmware's sources read, or the handler returns before
    # the gate (lxveos_cli.c:1971-1980).
    ws.lxveos()
    ws.start()
    step(ws, said)

    body = ws.post("/api/command", {"port": "COM7", "command": command}).get_json()

    assert body["label"] == label_of(command) + (
        f"\n\nThe board last said {last}. The app has not read that the board holds this "
        "command to its arm gate, so it may transmit.")


@pytest.mark.parametrize("command", [
    "evilportal", "evilportal karma", "evilportal Free WiFi", "evilportal template",
    'badble "GUI r;ENTER"'])
def test_each_attack_the_board_asks_its_gate_about_is_said_to_be_refused(ws, waits, command,
                                                                         sure_answers):
    # lxveos_cli.c:1999, :2020, :2068
    ws.lxveos()
    ws.start()
    step(ws, "status")

    body = ws.post("/api/command", {"port": "COM7", "command": command}).get_json()

    assert body["label"].endswith("It refuses this command until it is armed.")


@pytest.mark.parametrize("command", ['evilportal "stop"', 'evilportal "creds"', 'badble "stop"',
                                     'badble "status"', 'evilportal "templates"'])
def test_a_quoted_stop_listing_or_status_is_never_said_to_be_refused(ws, waits, command,
                                                                     sure_answers):
    # The board takes a quoted word without its quotes (lxveos_cli.c:2036-2038), and runs these
    # unarmed (:1965-1993, :2048-2057).
    ws.lxveos()
    ws.start()
    step(ws, "status")

    body = ws.post("/api/command", {"port": "COM7", "command": command}).get_json()

    assert not body["label"].endswith(REFUSES)
    assert body["label"].endswith("The app has not read that the board holds this command to "
                                  "its arm gate, so it may transmit.")


def test_a_line_the_app_cannot_split_as_the_board_does_may_transmit(ws, waits, sure_answers):
    ws.lxveos()
    ws.start()
    step(ws, "status")

    body = ws.post("/api/command", {"port": "COM7", "command": 'evilportal "Free WiFi'}
                   ).get_json()

    assert body["label"].endswith("so it may transmit.")


@pytest.mark.parametrize("state", ["safe", "pending", "?"])
def test_no_sentence_of_the_label_carries_the_firmware_s_word(ws, state):
    ws.lxveos()
    ws.start()
    asked_status(ws, state)
    assert ws.dm.get_device("COM7").arm_state == state

    label = attack(ws).get_json()["label"]

    assert f"said {state}" not in label and "tx_disabled" not in label


def scan_row(name):
    """The lines the app's reader makes of the row ``scan`` prints for a network called *name*,
    as the name came (lxveos_cli.c:473-477): it cuts at every line end (serial_handler.py)."""
    row = "  %-32s %4ddB %3u %-8s %s\n" % (name, -40, 6, "WPA2_PSK", "aa:bb:cc:dd:ee:ff")
    return [line for line in re.split(r"[\r\n]+", row) if line]


def aired(ws, board, name):
    """A name another device chose, printed by *board* as it came, once every step's wait for
    its answer is over."""
    ws.board_time.sleep(lxveos.ANSWER_WAIT_S + 1.0)
    for line in scan_row(name):
        board.emit(line)


REFUSES = "It refuses this command until it is armed."
TX_OFF = "offensive TX is compiled OUT of this build (LXVEOS_TX_DISABLE set) — nothing to arm."
# Every line of the firmware's that says the gate is lower than armed (lxveos_cli.c:200-212,
# :1872-1876, :1881-1883, :1893-1897, :1918-1920, :1934-1936; lxveos_arm.c:99).
LOWERING = ["arm state: safe", "arm state: tx_disabled", "LXVEOS/1 arm state=safe",
            "LXVEOS/1 arm state=tx_disabled", STATUS.format("safe"), DISARMED, TX_OFF, FAILED,
            "W (412) lxveos_arm: disarmed", REQUESTED,
            f"LXVEOS/1 arm state=pending token={CODE} window=30"]


def test_a_network_named_with_the_safe_line_leaves_an_armed_board_armed(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    aired(ws, board, "\narm state: safe\n")

    label = attack(ws).get_json()["label"]
    lamp = safety(ws)
    assert board.state == "armed"
    assert not label.endswith(REFUSES) and label == label_of("evilportal MyNet")
    assert (lamp["armed"], [b["state"] for b in lamp["armed_boards"]]) == (True, ["armed"])


@pytest.mark.parametrize("line", LOWERING)
def test_no_line_that_lowers_the_gate_is_taken_from_a_name_on_an_armed_board(ws, waits, line):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    aired(ws, board, f"\n{line}\n")

    lamp = safety(ws)
    assert (lamp["armed"], [b["state"] for b in lamp["armed_boards"]]) == (True, ["armed"])
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet")
    assert arm_state(ws).get_json()["state"] == "armed"


@pytest.mark.parametrize("line", LOWERING)
def test_no_line_that_lowers_the_gate_is_taken_from_a_name_on_a_board_not_heard(ws, line):
    board = ws.lxveos()
    ws.start()

    aired(ws, board, f"\n{line}\n")

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert [entry["why"] for entry in lamp["not_known"]] == ["not_said"]
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


@pytest.mark.parametrize("line", ["arm state: armed", ARMED, "LXVEOS/1 arm state=armed",
                                  STATUS.format("armed")])
def test_a_line_that_says_armed_is_taken_at_once_from_anywhere(ws, waits, line):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    aired(ws, board, f"\n{line}\n")

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, True)
    assert [(b["port"], b["state"]) for b in lamp["armed_boards"]] == [("COM7", "armed")]
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet")


# Only a quiet line can carry a trusted reply. A running scan or portal can print text from
# nearby devices.

QUIET_S = 1.0


@pytest.fixture
def quiet(ws, monkeypatch):
    """The time a board must have printed nothing before a question, handed in."""
    monkeypatch.setattr(lxveos, "QUIET_S", QUIET_S)
    return QUIET_S


def quietly(ws):
    """The board prints nothing for as long as a question needs before it."""
    ws.board_time.sleep(QUIET_S)


def armed_quietly(ws):
    quietly(ws)
    step(ws, "request")
    step(ws, "confirm", code=CODE)


def test_an_answer_that_came_while_the_board_was_printing_is_not_taken(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")

    body = step(ws, "disarm").get_json()

    assert board.wire[-1] == "disarm\n" and board.state == "safe", "the disarm went at once"
    assert (body["status"], body["answered"], body["arm"]["state"]) == ("sent", True, "armed")
    assert "words" not in body
    assert (arm_records(ws)[-1]["answered"], arm_records(ws)[-1]["said"]) == (True, None)
    assert [(b["port"], b["state"]) for b in safety(ws)["armed_boards"]] == [("COM7", "armed")]


def test_the_same_answer_asked_again_on_a_quiet_line_is_taken(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")
    step(ws, "disarm")
    quietly(ws)

    body = step(ws, "status").get_json()

    assert body["arm"]["state"] == "safe"
    assert arm_records(ws)[-1]["said"] == "safe"
    assert safety(ws)["armed_boards"] == []


def test_a_line_just_before_the_quiet_time_is_over_holds_the_answer(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")
    ws.board_time.sleep(QUIET_S - 0.01)
    step(ws, "disarm")
    assert arm_state(ws).get_json()["state"] == "armed"
    aired(ws, board, "MyNet")
    ws.board_time.sleep(QUIET_S)

    step(ws, "disarm")

    assert arm_state(ws).get_json()["state"] == "safe"


def test_a_question_right_after_the_connection_opened_is_not_quiet(ws, waits, quiet):
    # The app cannot know what the board printed before it connected.
    ws.lxveos()
    ws.start()

    step(ws, "status")

    assert arm_state(ws).get_json()["state"] == ""
    quietly(ws)
    step(ws, "status")
    assert arm_state(ws).get_json()["state"] == "safe"


def printing(ws, board):
    """The board printed a line just now, as one that prints without end always has."""
    board.emit("I (5) wifi: some log line")


def test_every_step_goes_at_once_to_a_board_printing_without_end(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    answers = []
    for name, fields in (("request", {}), ("confirm", {"code": CODE}), ("status", {}),
                         ("disarm", {})):
        printing(ws, board)
        answers.append(step(ws, name, **fields))
        assert arm_state(ws).get_json()["state"] in ("", "armed"), name

    assert [(a.status_code, a.get_json()["status"]) for a in answers] == [(200, "sent")] * 4
    assert board.wire == ["arm\n", f"arm {CODE}\n", "arm status\n", "disarm\n"]
    assert board.state == "safe"
    lamp = safety(ws)
    assert lamp["armed"] is True
    assert [(b["port"], b["state"]) for b in lamp["armed_boards"]] == [("COM7", "armed")]


def test_stop_all_sent_on_a_quiet_line_is_answered_line_after_line(ws, waits, quiet):
    # Each answer comes before the next line is sent: one question after another, the first of
    # them on a quiet line, is still quiet.
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    ws.board_time.sleep(lxveos.ANSWER_WAIT_S + QUIET_S)

    assert ws.post("/api/broadcast/intent", {"verb": "stop_all"}).status_code == 200

    assert board.wire[-3:] == ["evilportal stop\n", "badble stop\n", "disarm\n"]
    assert arm_state(ws).get_json()["state"] == "safe"


def stop_all_with_the_portal_and_the_keyboard(ws, answer):
    """An armed board runs its portal and its keyboard, and STOP ALL is sent. *answer* gives
    the lines the board prints for each line it takes, from the stand-in's own answer and the
    line."""
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    board.emit(PORTAL_UP)
    board.emit(KEYBOARD_UP)
    ws.board_time.sleep(QUIET_S)
    board.answer = lambda text: answer(LxveOS.answer(board, text), text)
    assert ws.post("/api/broadcast/intent", {"verb": "stop_all"}).status_code == 200
    assert board.wire[-3:] == ["evilportal stop\n", "badble stop\n", "disarm\n"]
    return board


def what_the_lamp_the_view_and_the_label_say(ws):
    lamp = safety(ws)
    return (lamp["armed"], lamp["sure"], lamp["armed_boards"], lamp["still_running"],
            lamp["not_known"], arm_state(ws).get_json()["words"], attack(ws).get_json()["label"])


def stopped_all():
    """What the lamp, the view and the label say once STOP ALL was answered line by line:
    nothing runs, and the board last said it is not armed."""
    unsure = f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}"
    return (True, False, [], [], [{"port": "COM7", "why": "air_can_write", "said": "safe",
                                   "words": unsure}],
            unsure,
            label_of("evilportal MyNet") + f"\n\n{NOT_ARMED} {UNSURE} It may transmit when you "
                                           "confirm.")


def test_stop_all_answered_ends_what_ran_and_the_board_last_said_it_is_not_armed(ws, waits,
                                                                              quiet):
    board = stop_all_with_the_portal_and_the_keyboard(ws, lambda lines, text: lines)

    assert what_the_lamp_the_view_and_the_label_say(ws) == stopped_all()
    assert board.state == "safe"


def test_stop_all_with_a_log_line_between_the_stops_and_the_disarm_says_the_same(ws, waits,
                                                                              quiet):
    stop_all_with_the_portal_and_the_keyboard(
        ws, lambda lines, text: lines + ["I (5) wifi: some log line"] if text == "badble stop"
        else lines)

    assert what_the_lamp_the_view_and_the_label_say(ws) == stopped_all()


def test_stop_all_whose_portal_stop_is_not_answered_says_the_portal_runs_and_what_to_do(
        ws, waits, quiet):
    stop_all_with_the_portal_and_the_keyboard(
        ws, lambda lines, text: [] if text == "evilportal stop" else lines)

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"], lamp["armed_boards"]) == (True, False, [])
    assert lamp["still_running"] == [{"port": "COM7", "what": ["the evil portal"]}]
    assert lamp["not_known"] == [not_known("COM7", "not_taken", AIRBORNE,
                                           what=["the evil portal"])]
    assert arm_state(ws).get_json()["words"] == AIRBORNE
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


def in_the_wait(ws, monkeypatch, *lines):
    """While a step waits for the board's answer, *lines* come half a second into the wait, as
    a visitor of a portal or a name in a scan's rows can write them."""
    def wait(said, seconds):
        ws.board_time.sleep(0.5)
        for line in lines:
            ws.stand_ins["COM7"].emit(line)
        return said()
    monkeypatch.setattr(arm_api, "answered_within", wait)


def test_a_gate_line_after_the_board_s_answer_in_the_same_wait_lowers_nothing(ws, waits, quiet,
                                                                            monkeypatch):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    quietly(ws)
    in_the_wait(ws, monkeypatch, "arm state: safe")

    body = step(ws, "status").get_json()

    assert board.state == "armed"
    assert (body["answered"], body["arm"]["state"]) == (True, "armed")
    assert arm_records(ws)[-1]["said"] == "armed"
    assert arm_state(ws).get_json()["state"] == "armed"
    assert [b["state"] for b in safety(ws)["armed_boards"]] == ["armed"]


def test_a_line_from_a_name_before_the_board_s_answer_is_taken_and_then_put_right(ws, waits,
                                                                                quiet,
                                                                                monkeypatch):
    # The first word about the gate after a question is its answer, whoever wrote it. The
    # board's own armed, later, is taken from anywhere.
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    quietly(ws)
    board.silent = True
    in_the_wait(ws, monkeypatch, *scan_row("\narm state: safe\n"))

    body = step(ws, "status").get_json()

    assert (body["answered"], body["arm"]["state"]) == (True, "safe")
    assert body["arm"]["words"] == f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}"
    assert arm_records(ws)[-1]["said"] == "safe"
    board.emit("arm state: armed")
    assert arm_state(ws).get_json()["state"] == "armed"
    lamp = safety(ws)
    assert ([b["state"] for b in lamp["armed_boards"]], lamp["not_known"]) == (["armed"], [])


def test_a_line_the_app_sent_that_is_no_question_ends_a_run_of_questions(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    assert ws.post("/api/command", {"port": "COM7", "command": "scan"}).status_code == 200
    for line in scan_row("MyNet"):
        board.emit(line)

    step(ws, "disarm")

    assert arm_state(ws).get_json()["state"] == "armed"


def test_an_answer_while_the_board_runs_its_portal_is_not_taken(ws, waits):
    # lxveos_cli.c:2028: a running portal logs what its visitors submit, at any time.
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)

    body = step(ws, "disarm").get_json()

    assert board.wire[-1] == "disarm\n" and board.state == "safe", "the disarm went at once"
    assert (body["answered"], body["arm"]["state"]) == (True, "armed")
    assert arm_records(ws)[-1]["said"] is None
    assert [b["state"] for b in safety(ws)["armed_boards"]] == ["armed"]


def test_an_answer_once_the_app_sent_the_portal_its_stop_is_taken(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    step(ws, "disarm")
    board.silent = True
    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200
    board.silent = False

    body = step(ws, "status").get_json()

    assert body["arm"]["state"] == "safe"
    assert arm_records(ws)[-1]["said"] == "safe"
    # The board did not answer the stop, so the portal is still seen to run: the board's word
    # is kept as what it said, and the lamp and the words say the portal may print from the air.
    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"], lamp["armed_boards"]) == (True, False, [])
    assert lamp["still_running"] == [{"port": "COM7", "what": ["the evil portal"]}]
    assert lamp["not_known"] == [not_known("COM7", "not_taken", AIRBORNE,
                                           what=["the evil portal"])]
    assert body["arm"]["words"] == AIRBORNE
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


def test_a_portal_started_again_after_its_stop_holds_the_answer_again(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    board.silent = True
    ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})
    board.silent = False
    board.emit(PORTAL_UP)

    step(ws, "disarm")

    assert arm_state(ws).get_json()["state"] == "armed"
    lamp = safety(ws)
    assert [b["state"] for b in lamp["armed_boards"]] == ["armed"]
    assert lamp["not_known"] == [not_known("COM7", "not_taken", AIRBORNE,
                                           what=["the evil portal"])]
    assert arm_state(ws).get_json()["words"] == AIRBORNE
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


def test_a_portal_running_when_the_connection_ended_holds_the_answer_when_it_is_back(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    step(ws, "disarm")
    closed(ws)
    ws.connect()

    step(ws, "status")

    view = arm_state(ws).get_json()
    assert (view["state"], view["words"]) == ("", UNKNOWN_WORDS)
    assert arm_records(ws)[-1]["said"] is None


def test_the_ble_keyboard_running_does_not_hold_an_answer(ws, waits):
    # Not read that it prints anything a host chose: its component is not among the sources.
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(KEYBOARD_UP)

    step(ws, "disarm")

    assert arm_state(ws).get_json()["state"] == "safe"


AIRBORNE = ("COM7 is running something that prints what other devices send (the evil portal). "
            "A name sent by a device nearby can look like the board's own line, so the app does "
            "not take its word about its arm gate until that has stopped. Type evilportal stop "
            "in its terminal, then ask again.")
WAS_PRINTING = ("COM7 was printing when it was asked, so the app does not take that answer. Ask "
                "again when it is quiet.")


def test_a_board_running_its_portal_is_not_known_and_says_why(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)

    lamp = safety(ws)

    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert lamp["not_known"] == [not_known("COM7", "not_taken", AIRBORNE,
                                           what=["the evil portal"])]
    view = arm_state(ws).get_json()
    assert (view["state"], view["words"]) == ("armed", AIRBORNE)
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


def test_a_board_running_the_portal_under_a_heard_name_is_named_so(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")
    board.emit('karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)')

    [entry] = safety(ws)["not_known"]

    assert (entry["why"], entry["what"]) == ("not_taken", ["the karma access point"])
    assert "(the karma access point)" in entry["words"]


def test_a_board_whose_answer_came_while_it_was_printing_is_not_known_and_says_why(ws, waits,
                                                                                  quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")

    body = step(ws, "disarm").get_json()

    assert body["arm"]["words"] == WAS_PRINTING
    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert lamp["not_known"] == [not_known("COM7", "not_taken", WAS_PRINTING)]
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW


def test_an_answer_taken_after_one_that_was_not_takes_the_reason_away(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")
    step(ws, "disarm")
    quietly(ws)

    step(ws, "status")

    lamp = safety(ws)
    assert [entry["why"] for entry in lamp["not_known"]] == ["air_can_write"]
    assert arm_state(ws).get_json()["words"] == f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}"


@pytest.mark.parametrize("end", [closed, lost])
def test_the_reason_goes_with_its_connection(ws, waits, quiet, end):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    aired(ws, board, "MyNet")
    step(ws, "disarm")

    end(ws)

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["ended_armed"]


def test_a_portal_seen_to_stop_takes_its_reason_away(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")
    board.emit(PORTAL_UP)
    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["not_taken"]

    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["air_can_write"]


def test_an_answer_not_taken_tells_the_page(ws, told, waits, quiet):
    board = ws.lxveos()
    armed_quietly(ws)
    aired(ws, board, "MyNet")
    told.clear()

    step(ws, "disarm")

    assert told == ["safety_changed"]


UNSURE = ("This firmware prints names and text from nearby devices as they come, so a device "
          "near it can write that line. The app cannot be sure.")
TO_BE_SURE = "Disarm it at the board, or unplug it, to be sure."
NOT_ARMED = "The board last said it is not armed."
NO_TX = "The board last said this build cannot transmit attacks."
WAITS = "The board last said it is waiting for its arm code."


def said_safe(ws):
    step(ws, "status")


def disarmed(ws):
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    step(ws, "disarm")


def said_it_cannot_transmit(ws):
    ws.stand_ins["COM7"].tx = False
    step(ws, "status")


def code_lapsed(ws):
    step(ws, "request")
    ws.dm.get_device("COM7").arm_state_since -= 30.0


LOWER_WORDS = [(said_safe, "safe", NOT_ARMED), (disarmed, "safe", NOT_ARMED),
               (said_it_cannot_transmit, "tx_disabled", NO_TX), (code_lapsed, "pending", WAITS)]


@pytest.mark.parametrize("said, state, last", LOWER_WORDS)
def test_a_word_lower_than_armed_never_makes_the_lamp_sure(ws, waits, said, state, last):
    ws.lxveos()
    ws.start()

    said(ws)

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert lamp["not_known"] == [{"port": "COM7", "why": "air_can_write", "said": state,
                                  "words": f"{last} {UNSURE} {TO_BE_SURE}"}]
    view = arm_state(ws).get_json()
    assert (view["state"], view["words"]) == (state, f"{last} {UNSURE} {TO_BE_SURE}")


def test_the_lamp_s_words_for_a_board_that_said_safe_are_these():
    assert f"{NOT_ARMED} {UNSURE} {TO_BE_SURE}" == (
        "The board last said it is not armed. This firmware prints names and text from nearby "
        "devices as they come, so a device near it can write that line. The app cannot be sure. "
        "Disarm it at the board, or unplug it, to be sure.")


@pytest.mark.parametrize("command", ["evilportal MyNet", 'badble "GUI r"', "nfc clone DEADBEEF"])
@pytest.mark.parametrize("said, state, last", LOWER_WORDS)
def test_the_words_before_an_attack_never_say_the_board_refuses_it(ws, waits, said, state, last,
                                                                   command):
    ws.lxveos()
    ws.start()
    said(ws)

    body = ws.post("/api/command", {"port": "COM7", "command": command}).get_json()

    assert body["arm_state"] == state
    assert body["label"] == (
        label_of(command) + f"\n\n{last} {UNSURE} It may transmit when you confirm.")


def test_a_board_waiting_for_its_code_is_told_to_type_it_and_is_not_sure(ws, waits):
    ws.lxveos()
    ws.start()

    body = step(ws, "request").get_json()

    assert body["arm"]["words"] == ("Waiting for the code. Type the number the board printed "
                                    "after arm within 30 seconds.")
    assert safety(ws)["not_known"] == [{"port": "COM7", "why": "air_can_write",
                                        "said": "pending",
                                        "words": f"{WAITS} {UNSURE} {TO_BE_SURE}"}]


def test_an_armed_word_is_believed_and_makes_the_lamp_sure(ws, waits):
    ws.lxveos()
    ws.start()
    said_safe(ws)

    step(ws, "request")
    step(ws, "confirm", code=CODE)

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"], lamp["not_known"]) == (True, True, [])
    assert attack(ws).get_json()["label"] == label_of("evilportal MyNet")


@pytest.fixture
def sure_answers(monkeypatch):
    """A firmware whose answer no device nearby can write: the gate's table of the firmwares
    that answer on a line the air can write, handed in without LxveOS."""
    monkeypatch.setattr(arm_gate, "AIR_WRITES", frozenset())


def test_a_firmware_whose_answer_the_air_cannot_write_is_taken_at_its_word(ws, waits,
                                                                           sure_answers):
    ws.lxveos()
    ws.start()

    disarmed(ws)

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"], lamp["not_known"]) == (False, True, [])
    assert arm_state(ws).get_json()["words"].startswith("SAFE. ")
    assert attack(ws).get_json()["label"].endswith(REFUSES)


def creds_row(user, password):
    """The lines the app's reader makes of the row ``evilportal creds`` prints for what a visitor
    typed, as typed (lxveos_cli.c:1942-1945)."""
    row = "  user='%s' pass='%s'\n" % (user, password)
    return [line for line in re.split(r"[\r\n]+", row) if line]


def typed(ws, board, name):
    """What a visitor of the portal typed as their name, printed by *board* as it came, once
    every step's wait for its answer is over."""
    ws.board_time.sleep(lxveos.ANSWER_WAIT_S + 1.0)
    for line in creds_row(name, "y"):
        board.emit(line)


KEYBOARD_RAN = ("COM7 was running the BLE keyboard when its connection ended, and the app did "
                "not see it stop. It may still be sending. Type badble stop in its terminal.")
# lxveos_cli.c:2044-2046 and :1961-1963: a build whose capability is not active answers every
# line of the command with this, its stop too, and runs nothing.
BLE_OFF = "ble capability is not active on this build — cannot run HID injection"
WIFI_OFF = "wifi capability is not active on this build — cannot run evil-portal"


def test_a_build_without_ble_ends_a_keyboard_a_visitor_typed_in_answer_to_the_app_s_stop(ws,
                                                                                        waits):
    board = ws.lxveos()
    ws.start()
    board.emit(PORTAL_UP)
    typed(ws, board, f"\n{KEYBOARD_UP}\n")
    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200
    closed(ws)
    board = ws.connect()
    board.answer = lambda text: [BLE_OFF]
    assert safety(ws)["not_known"] == [not_known("COM7", "ended_running", KEYBOARD_RAN,
                                                 what=["the BLE keyboard"])]

    assert ws.post("/api/command", {"port": "COM7", "command": "badble stop"}).status_code == 200

    assert [entry["why"] for entry in safety(ws)["not_known"]] == ["not_said"]


def test_a_build_without_wifi_ends_the_portal_in_answer_to_the_app_s_stop(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(PORTAL_UP)
    board.emit('karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)')
    board.answer = lambda text: [WIFI_OFF]

    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200

    assert safety(ws)["still_running"] == []


@pytest.mark.parametrize("sent", [None, "badble status", 'badble "GUI r"', "evilportal stop"])
def test_a_build_s_refusal_ends_nothing_but_as_the_answer_to_the_app_s_own_stop(ws, waits, sent):
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)
    board.answer = lambda text: [BLE_OFF]

    if sent is None:
        board.emit(BLE_OFF)
    else:
        ws.post("/api/command", {"port": "COM7", "command": sent, "confirm": True})

    assert safety(ws)["still_running"] == [{"port": "COM7", "what": ["the BLE keyboard"]}]


def test_a_network_named_with_the_keyboard_s_stop_line_leaves_it_running_after_a_reconnect(
        ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)
    step(ws, "disarm")
    closed(ws)
    board = ws.connect()

    aired(ws, board, "\nbadble stopped\n")

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert lamp["not_known"] == [not_known("COM7", "ended_running", KEYBOARD_RAN,
                                           what=["the BLE keyboard"])]


@pytest.mark.parametrize("name", [
    "x\rI (1) lxveos_cli: LxveOS ready on 'b' (ui: h, boot #2).\r",
    "\revil-portal stopped (0 credential(s) captured)\r"])
def test_a_visitor_typing_the_start_or_the_stop_line_leaves_the_portal_running(ws, waits, name):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    step(ws, "disarm")

    typed(ws, board, name)
    aired(ws, board, "\narm state: safe\n")

    lamp = safety(ws)
    assert lamp["still_running"] == [{"port": "COM7", "what": ["the evil portal"]}]
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert not attack(ws).get_json()["label"].endswith(REFUSES)


# Every line of the firmware's that says something stopped or that it started anew
# (lxveos_cli.c:1967, :2050, :2947-2948).
ENDING = ["evil-portal stopped (0 credential(s) captured)", "badble stopped", STARTED]


def armed_with_the_keyboard(ws):
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    ws.stand_ins["COM7"].emit(KEYBOARD_UP)


def armed_with_the_portal(ws):
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    ws.stand_ins["COM7"].emit(PORTAL_UP)


def disarmed_with_the_keyboard(ws):
    ws.stand_ins["COM7"].emit(KEYBOARD_UP)
    step(ws, "disarm")


def back_after_the_keyboard_ran(ws):
    ws.stand_ins["COM7"].emit(KEYBOARD_UP)
    step(ws, "disarm")
    closed(ws)
    ws.connect()


def what_is_said(ws):
    """Everything a person reads of COM7's gate and of what runs on it, ages aside."""
    lamp = safety(ws)
    for board in lamp["armed_boards"]:
        del board["age_s"]
    view = arm_state(ws).get_json()
    dev = ws.dm.get_device("COM7")
    return (lamp, view["state"], view["words"], attack(ws).get_json()["label"],
            dev.seen_running, dev.running_when_ended)


@pytest.mark.parametrize("door", [aired, typed])
@pytest.mark.parametrize("line", LOWERING + ENDING)
@pytest.mark.parametrize("scene", [armed_with_the_keyboard, armed_with_the_portal,
                                   back_after_the_keyboard_ran])
def test_no_line_in_a_name_moves_the_lamp_the_label_or_what_runs(ws, waits, scene, line, door):
    ws.lxveos()
    ws.start()
    scene(ws)
    before = what_is_said(ws)

    door(ws, ws.stand_ins["COM7"], f"\n{line}\n")

    assert what_is_said(ws) == before
    assert before[0]["armed"] is True and not before[3].endswith(REFUSES)


WAITING_LINES = [REQUESTED, f"LXVEOS/1 arm state=pending token={CODE} window=30"]


@pytest.mark.parametrize("door", [aired, typed])
@pytest.mark.parametrize("line", [line for line in LOWERING + ENDING if line not in WAITING_LINES])
def test_no_line_in_a_name_moves_what_a_board_not_armed_said_or_what_runs(ws, waits, line,
                                                                          door):
    ws.lxveos()
    ws.start()
    disarmed_with_the_keyboard(ws)
    before = what_is_said(ws)

    door(ws, ws.stand_ins["COM7"], f"\n{line}\n")

    assert what_is_said(ws) == before
    assert before[0]["armed"] is True


@pytest.mark.parametrize("tx", [True, False])
@pytest.mark.parametrize("line", WAITING_LINES)
def test_a_board_not_armed_said_to_wait_for_its_code_is_taken_from_anywhere(ws, waits, line,
                                                                            tx):
    # The app is no more sure of it than before: only the word it last said changes.
    board = ws.lxveos()
    ws.start()
    board.tx = tx
    step(ws, "status")
    assert arm_state(ws).get_json()["state"] == ("safe" if tx else "tx_disabled")

    aired(ws, board, f"\n{line}\n")

    assert arm_state(ws).get_json()["state"] == "pending"
    assert attack(ws).get_json()["label"].endswith(
        f"\n\n{WAITS} {UNSURE} It may transmit when you confirm.")


@pytest.mark.parametrize("line, what", [
    (PORTAL_UP, "the evil portal"), (KEYBOARD_UP, "the BLE keyboard"),
    ('karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)',
     "the karma access point")])
def test_a_line_that_says_something_started_is_taken_at_once_from_anywhere(ws, waits, line, what):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    aired(ws, board, f"\n{line}\n")

    lamp = safety(ws)
    assert lamp["armed"] is True
    assert lamp["still_running"] == [{"port": "COM7", "what": [what]}]


def test_the_app_s_own_stop_answered_ends_what_it_stops(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    board.emit('karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)')

    assert ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"}
                   ).status_code == 200

    lamp = safety(ws)
    assert (lamp["still_running"], lamp["not_known"]) == ([], [])
    step(ws, "disarm")
    lamp = safety(ws)
    assert (lamp["armed_boards"], lamp["still_running"]) == ([], [])
    assert [entry["why"] for entry in lamp["not_known"]] == ["air_can_write"]


def test_a_stop_answered_while_the_board_was_printing_leaves_it_running(ws, waits, quiet):
    board = ws.lxveos()
    ws.start()
    armed_quietly(ws)
    board.emit(KEYBOARD_UP)
    aired(ws, board, "MyNet")

    ws.post("/api/command", {"port": "COM7", "command": "badble stop"})

    lamp = safety(ws)
    assert lamp["still_running"] == [{"port": "COM7", "what": ["the BLE keyboard"]}]
    assert lamp["not_known"] == [not_known("COM7", "not_taken", WAS_PRINTING)]
    quietly(ws)
    ws.post("/api/command", {"port": "COM7", "command": "badble stop"})
    assert (safety(ws)["still_running"], safety(ws)["not_known"]) == ([], [])


def test_the_keyboard_s_stop_answered_while_the_portal_runs_is_not_taken(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(KEYBOARD_UP)
    board.emit(PORTAL_UP)

    ws.post("/api/command", {"port": "COM7", "command": "badble stop"})

    assert safety(ws)["still_running"] == [
        {"port": "COM7", "what": ["the BLE keyboard", "the evil portal"]}]


def test_a_stop_the_board_prints_by_itself_ends_nothing(ws, waits):
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)

    board.emit("badble stopped")

    assert safety(ws)["still_running"] == [{"port": "COM7", "what": ["the BLE keyboard"]}]


def test_after_a_real_reset_what_ran_stays_until_it_is_stopped_and_asked(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    board.state = "safe"  # the board starts again: nothing runs, the gate is safe (lxveos_arm.c:19)
    board.emit(STARTED)

    lamp = safety(ws)
    assert lamp["still_running"] == [{"port": "COM7", "what": ["the evil portal"]}]
    assert [b["state"] for b in lamp["armed_boards"]] == ["armed"]
    ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})
    step(ws, "status")
    lamp = safety(ws)
    assert (lamp["armed_boards"], lamp["still_running"]) == ([], [])
    assert [entry["why"] for entry in lamp["not_known"]] == ["air_can_write"]


def never_spoke(ws):
    ws.stand_ins["COM7"].state = "armed"  # armed before the app connected, and never asked


def closed_while_armed(ws):
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    closed(ws)


def lost_while_armed(ws):
    step(ws, "request")
    step(ws, "confirm", code=CODE)
    lost(ws)


def back_after_it_was_closed(ws):
    step(ws, "status")
    closed(ws)
    ws.stand_ins["COM7"].state = "armed"  # armed while the app was away
    ws.connect()


def back_after_it_was_lost(ws):
    step(ws, "status")
    lost(ws)
    ws.stand_ins["COM7"].state = "armed"
    ws.connect()


@pytest.mark.parametrize("unseen", [never_spoke, closed_while_armed, lost_while_armed,
                                    back_after_it_was_closed, back_after_it_was_lost])
def test_no_answer_says_a_board_is_not_armed_or_refuses_unless_it_said_so_now(ws, waits,
                                                                             unseen):
    ws.lxveos()
    ws.start()

    unseen(ws)

    lamp = safety(ws)
    assert (lamp["armed"], lamp["sure"]) == (True, False)
    assert [entry["port"] for entry in lamp["not_known"]] == ["COM7"]
    view = arm_state(ws).get_json()
    assert (view["state"], view["words"]) == ("", UNKNOWN_WORDS)
    asked = attack(ws)
    if ws.dm.get_device("COM7").connected:
        assert asked.get_json()["label"] == label_of("evilportal MyNet") + DOES_NOT_KNOW
    else:
        assert asked.status_code == 400 and "label" not in asked.get_json()


def test_an_attack_to_an_armed_board_asks_as_before(ws, waits):
    ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code=CODE)

    body = attack(ws).get_json()

    assert body["arm_state"] == "armed"
    assert body["label"] == label_of("evilportal MyNet")


def test_an_attack_to_a_firmware_with_no_arm_gate_asks_as_before(ws):
    ws.board("COM7", "marauder")
    ws.start()

    body = ws.post("/api/command", {"port": "COM7", "command": "attack -t deauth"}).get_json()

    assert "arm_state" not in body
    assert body["label"] == label_of("attack -t deauth")


def test_an_attack_asked_about_for_several_boards_at_once_names_no_board_s_state(ws, waits):
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    asked = ws.post("/api/broadcast", {"command": "evilportal MyNet", "ports": ["COM7"]})

    assert asked.status_code == 403
    body = asked.get_json()
    assert "arm_state" not in body
    assert body["label"] == label_of("evilportal MyNet")
    assert board.wire == ["arm status\n"]


def test_the_app_does_not_refuse_an_attack_to_an_arming_board_that_is_not_armed(
        ws, waits, safety_settings):  # noqa: F811
    safety_settings(confirm=False)
    board = ws.lxveos()
    ws.start()
    step(ws, "status")

    assert attack(ws).status_code == 200
    assert board.wire == ["arm status\n", "evilportal MyNet\n"]


LIMIT, WINDOW = 60, 10.0


@pytest.mark.parametrize("name, fields", [("request", {}), ("confirm", {"code": CODE}),
                                          ("status", {})])
def test_every_step_but_disarm_draws_on_the_limit(ws, waits, clock, name, fields):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    for _ in range(LIMIT):
        assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 200
    sent = list(board.wire)

    answer = step(ws, name, **fields)

    assert (answer.status_code, answer.get_json()) == (429, {"error": "rate limited"})
    assert board.wire == sent
    clock[0] += WINDOW
    assert step(ws, name, **fields).status_code == 200


def test_a_step_counts_against_the_limit(ws, waits, clock):  # noqa: F811
    ws.lxveos()
    ws.start()
    for _ in range(LIMIT):
        assert step(ws, "status").status_code == 200

    assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 429


def test_a_disarm_is_never_refused_by_the_limit(ws, waits, clock):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    for _ in range(LIMIT):
        assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 200

    answer = step(ws, "disarm")

    assert answer.status_code == 200
    assert board.wire[-1] == "disarm\n"
    assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 429


def test_a_disarm_in_other_letters_draws_on_the_limit(ws, waits, clock):  # noqa: F811
    ws.lxveos()
    ws.start()
    for _ in range(LIMIT):
        assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 200

    assert step(ws, "Disarm").status_code == 429


def test_a_disarm_does_not_count_against_the_limit(ws, waits, clock):  # noqa: F811
    ws.lxveos()
    ws.start()
    for _ in range(LIMIT):
        assert step(ws, "disarm").status_code == 200

    assert ws.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 200


def page(ws):
    """Another page of the same signed-in session, for a request made beside the test's own."""
    client = ws.app.test_client()
    with client.session_transaction() as sess:
        sess.update(user="admin", authenticated=True, csrf="tok",
                    cred_gen=ws.app.extensions["cc_web_credentials"].generation)
    return client


#: How long a hand-over between threads may take before its test fails in words. No test passes
#: by it: it bounds only a hand-over that never comes, so that the run fails and goes on.
HAND_OVER_S = 60.0


def handed(event, what):
    assert event.wait(HAND_OVER_S), what


def first_wait_holds(monkeypatch):
    """The first wait for the board's answer, made on a thread other than the test's own,
    holds until the test lets it go. Every other one asks once. Gives the event set when the
    first is holding and the event that lets it go."""
    holding, go, waits = threading.Event(), threading.Event(), []

    def held(said, seconds):
        waits.append(seconds)
        if len(waits) == 1 and threading.current_thread() is not threading.main_thread():
            holding.set()
            handed(go, "the test never let the first wait go")
        return said()
    monkeypatch.setattr(arm_api, "answered_within", held)
    return holding, go


ALREADY = {"status": "already_disarming", "step": "disarm",
           "words": "Disarm is already being sent to COM7."}


def test_a_second_disarm_goes_when_the_board_was_armed_after_the_first(ws, monkeypatch):
    board = ws.lxveos()
    ws.start()
    holding, go = first_wait_holds(monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(page(ws).post, "/api/arm", json={"port": "COM7", "step": "disarm"},
                            headers=HDR)
        try:
            handed(holding, "the first disarm never waited for its answer")
            assert step(ws, "disarm").get_json() == ALREADY
            step(ws, "request")
            step(ws, "confirm", code=CODE)
            assert board.state == "armed"
            second = step(ws, "disarm")
        finally:
            go.set()
        assert first.result(HAND_OVER_S).status_code == 200
    assert second.get_json()["status"] == "sent"
    assert board.state == "safe"


def test_disarm_pressed_three_times_at_once_reaches_the_board_once(ws, monkeypatch):
    board = ws.lxveos()
    ws.start()
    _holding, go = first_wait_holds(monkeypatch)
    together, answered, answers = threading.Barrier(3), threading.Semaphore(0), []

    def press():
        client = page(ws)
        together.wait(HAND_OVER_S)
        try:
            answers.append(client.post("/api/arm", json={"port": "COM7", "step": "disarm"},
                                       headers=HDR))
        finally:
            answered.release()
    threads = [threading.Thread(target=press) for _ in range(3)]
    for thread in threads:
        thread.start()
    try:
        # The first disarm waits for the board's answer. The other two answer while it does.
        assert answered.acquire(timeout=HAND_OVER_S), "no disarm was answered at once"
        assert answered.acquire(timeout=HAND_OVER_S), "a second disarm was not answered at once"
    finally:
        go.set()
        for thread in threads:
            thread.join(HAND_OVER_S)

    assert not any(thread.is_alive() for thread in threads), "a disarm never ended"
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    bodies = [answer.get_json() for answer in answers]
    assert bodies[:2] == [ALREADY, ALREADY]
    assert (bodies[2]["status"], bodies[2]["answered"]) == ("sent", True)
    assert board.wire == ["disarm\n"]


def test_a_third_disarm_while_the_first_is_on_its_way_is_answered_the_same(ws, monkeypatch):
    board = ws.lxveos()
    ws.start()
    holding, go = first_wait_holds(monkeypatch)
    first = threading.Thread(target=lambda: page(ws).post(
        "/api/arm", json={"port": "COM7", "step": "disarm"}, headers=HDR))
    first.start()

    try:
        handed(holding, "the first disarm never reached its wait")
        second, third = step(ws, "disarm").get_json(), step(ws, "disarm").get_json()
    finally:
        go.set()
        first.join(HAND_OVER_S)

    assert not first.is_alive(), "the first disarm never ended"
    assert (second, third) == (ALREADY, ALREADY)
    assert board.wire == ["disarm\n"]


@pytest.mark.parametrize("name, fields, line", [
    ("status", {}, "arm status"), ("request", {}, "arm"), ("confirm", {"code": CODE}, "arm 4242")])
def test_a_disarm_pressed_while_another_step_waits_goes_at_once(ws, monkeypatch, name, fields,
                                                               line):
    board = ws.lxveos()
    ws.start()
    holding, go = first_wait_holds(monkeypatch)
    answers: list = []
    first = threading.Thread(target=lambda: answers.append(page(ws).post(
        "/api/arm", json={"port": "COM7", "step": name, **fields}, headers=HDR)))
    first.start()

    try:
        handed(holding, f"the {name} never reached its wait")
        disarm = step(ws, "disarm").get_json()
        wire = list(board.wire)
    finally:
        go.set()
        first.join(HAND_OVER_S)

    assert not first.is_alive(), f"the {name} never ended"
    assert disarm["status"] == "sent"
    assert wire == [line + "\n", "disarm\n"], "the disarm reached the board while the other waited"
    assert answers[0].get_json()["status"] == "sent"


def test_a_disarm_whose_wait_failed_lets_its_port_go(ws, monkeypatch):
    board = ws.lxveos()
    ws.start()

    def broken(said, seconds):
        raise RuntimeError("the wait failed")
    monkeypatch.setattr(arm_api, "answered_within", broken)
    assert step(ws, "disarm").status_code == 500
    monkeypatch.setattr(arm_api, "answered_within", lambda said, seconds: said())

    assert step(ws, "disarm").get_json()["status"] == "sent"
    assert board.wire == ["disarm\n", "disarm\n"]


def test_a_disarm_goes_again_once_the_last_one_was_answered(ws, waits):
    board = ws.lxveos()
    ws.start()

    assert step(ws, "disarm").get_json()["status"] == "sent"
    assert step(ws, "disarm").get_json()["status"] == "sent"
    assert board.wire == ["disarm\n", "disarm\n"]


def test_a_disarm_goes_again_after_one_that_failed(ws, waits):
    board = ws.lxveos()
    ws.start()
    write = board.write

    def fail(text):
        raise OSError("the port went away")
    board.write = fail
    assert step(ws, "disarm").status_code == 500
    board.write = write

    assert step(ws, "disarm").get_json()["status"] == "sent"
    assert board.wire == ["disarm\n"]


def test_another_step_and_another_board_go_while_a_disarm_is_on_its_way(ws, monkeypatch):
    com7, com8 = ws.lxveos("COM7"), ws.lxveos("COM8")
    ws.start()
    holding, go = first_wait_holds(monkeypatch)
    answers: list = []
    first = threading.Thread(target=lambda: answers.append(
        page(ws).post("/api/arm", json={"port": "COM7", "step": "disarm"}, headers=HDR)))
    first.start()

    try:
        handed(holding, "the first disarm never reached its wait")
        status = step(ws, "status")
        other = step(ws, "disarm", port="COM8")
    finally:
        go.set()
        first.join(HAND_OVER_S)

    assert not first.is_alive(), "the first disarm never ended"
    assert status.get_json()["status"] == "sent"
    assert other.get_json()["status"] == "sent"
    assert answers[0].get_json()["status"] == "sent"
    assert com7.wire == ["disarm\n", "arm status\n"]
    assert com8.wire == ["disarm\n"]


class Clock:
    """The clock the wait counts by. It moves only when the wait pauses."""

    def __init__(self):
        self.now, self.pauses = 100.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds


def test_the_wait_ends_as_soon_as_the_board_answered(monkeypatch):
    ticks = Clock()
    monkeypatch.setattr(arm_api, "time", ticks)
    said = iter([False, False, True])

    assert arm_api.answered_within(lambda: next(said), 1.5) is True
    assert ticks.pauses == [0.05, 0.05]


def test_the_wait_pauses_between_two_looks(monkeypatch):
    ticks = Clock()
    monkeypatch.setattr(arm_api, "time", ticks)
    looked_at: list = []

    def said():
        assert ticks.now not in looked_at, "the wait looked twice without a pause"
        looked_at.append(ticks.now)
        return False

    assert arm_api.answered_within(said, 1.5) is False
    assert len(looked_at) == len(ticks.pauses) + 1 and set(ticks.pauses) == {0.05}


def test_an_answer_there_before_the_wait_needs_no_pause(monkeypatch):
    ticks = Clock()
    monkeypatch.setattr(arm_api, "time", ticks)

    assert arm_api.answered_within(lambda: True, 1.5) is True
    assert ticks.pauses == []


def test_the_wait_gives_up_when_its_time_ran_out(monkeypatch):
    ticks = Clock()
    monkeypatch.setattr(arm_api, "time", ticks)
    asked: list = []

    def said():
        asked.append(ticks.now)
        return False

    assert arm_api.answered_within(said, 0.1) is False
    assert ticks.now == pytest.approx(100.1)
    assert len(asked) == 3
