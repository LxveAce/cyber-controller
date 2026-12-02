"""An action by number on a Marauder board, from the workspace, through the real app, hub and
ingestor, over the stand-in serial port of the send gate's tests.

Every line a board prints here is what the app's reader makes of what the firmware prints
(ESP32 Marauder v1.20.0 and v1.21.0, kept source): the echo of each command behind the prompt
(CommandLine.cpp:86-87, 270), the start of scanall (:985-986), the stop line (:392), a scan row
(WiFiScan.cpp:7580-7678) and the answer to ``info -a`` (tests/marauder_answers.py).
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import action_resolver, safety
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.models.target import Target, TargetType
from src.ui.web.app import create_app
from tests import test_web_target_actions as actions_tests
from tests.marauder_answers import asked_words
from tests.marauder_lines import SCANALL_START
from tests.test_gps_sure_by_what_the_board_showed import _Board
from tests.test_marauder_numbers_not_sure import printed, read
from tests.test_web_gps_port import _NORTH
from tests.test_web_send_gate import PROMPT_LINE

# The workspace of the target actions' tests, with its sign-in, its Safety settings and its
# board that answers the question.
_creds = actions_tests._creds
safety_settings = actions_tests.safety_settings
ws = actions_tests.ws

A = "02:00:00:00:00:0a"
B = "02:00:00:00:00:0b"
C = "02:00:00:00:00:0c"


def emit(conn, *texts: str) -> None:
    """The board prints *texts*, and the reader hands over their lines."""
    for line in read(*texts):
        conn.emit(line)


def scanned(ws, conn, *rows: str) -> None:
    """The person starts scanall on COM7 and the board prints its start and *rows*."""
    assert ws.post("/api/command", {"port": "COM7", "command": "scanall"}).status_code == 200
    emit(conn, "> #scanall\r\n", SCANALL_START + "\r\n", *rows)


# -- what holds already: no number the board may not hold, no position taken as sure --------

def test_a_name_with_a_line_end_leaves_no_action_by_number_and_its_run_writes_nothing(ws):
    ws.start()
    conn = ws.board()
    scanned(ws, conn, printed(A, "Home"), printed(B, "\n"), printed(C, "Lab"))
    assert conn.wire == ["scanall\n"]

    for mac, number in ((A, 0), (C, 2)):
        key = ws.pool.get("ap:" + mac).key
        [board] = ws.actions(key).get_json()["boards"]
        run = ws.run({"target": key, "port": "COM7", "action": "Deauth AP",
                      "lines": [f"select -a {number}", "attack -t deauth"]})

        assert not any(action["uses_index"] for action in board["actions"])
        assert (run.status_code, run.get_json()) == (404, {
            "error": "That board offers no action of that name for this target now. "
                     "Nothing was sent.", "sent": 0})
    assert conn.wire == ["scanall\n"]


class _Written(_Board):
    """The stand-in connection of the position tests, which keeps what is written to it."""

    line_ending = "\n"

    def __init__(self, port):
        super().__init__(port)
        self.wire: list[str] = []

    def write(self, text):
        self.wire.append(text)


@pytest.fixture
def position(monkeypatch):
    """A Marauder board on COM7 connected through the real app and the hub the web runtime puts
    on it. Gives its connection, the device manager and a way to ask /api/gps."""
    made = []
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    board = _Written("COM7")

    def open_connection(port, baud=115200, owner=None):
        dm._connections[port] = board
        dm._devices[port].connected = True
        dm._fire_conn_opened(port, board)
        return board

    monkeypatch.setattr(dm, "open_connection", open_connection)
    hub = CrossCommHub(dm)
    app, _sio = create_app(dm, FlashEngine(), hub.bus, hub.pool)
    app.config["cc_hub"] = hub
    made.append((app, hub))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    assert client.post("/api/connect", json={"port": "COM7"},
                       headers={"X-CSRF-Token": "tok"}).status_code == 200
    yield board, dm, lambda: client.get("/api/gps").get_json()
    for app, hub in made:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
        hub.close()


def test_a_position_from_a_marauder_board_after_the_app_stopped_its_scan_is_not_sure(position):
    # The board prints no state of what runs. A scan started on its own screen after the app's
    # stopscan prints names from the air, and no line of the board's would say so.
    board, dm, gps = position
    dm.send_text("COM7", "scanall", origin=Origin.PERSON)
    board.say("> #scanall", SCANALL_START)
    dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    board.say("> #stopscan", "Stopping WiFi tran/recv")

    board.say(_NORTH)

    assert board.wire == ["scanall", "stopscan"]
    data = gps()
    assert (data["has_fix"], data["sure"]) == (True, False)
    assert data["why"] == (
        "The position came from COM7. The app does not know what COM7 is running. If it prints "
        "what other devices send, a device nearby could have sent this position as a name.")


# -- what is shown before ---------------------------------------------------------------------

NOTE_3 = ("The board acts on its own number 3. Before the action, the app asks the board which "
          "network that is (info -a 3) and sends nothing more if the board names another network "
          "or gives no whole answer. A device nearby can write the board's answer, so an answer "
          "that names this network is not sure.")


def test_an_action_by_number_shows_the_question_it_asks_first_and_what_it_is_worth(ws):
    ws.board()
    ws.start()
    key = ws.found()

    [board] = ws.actions(key).get_json()["boards"]
    actions = {action["name"]: action for action in board["actions"]}

    for name, lines in (("Deauth AP", "select -a 3 ; attack -t deauth"),
                        ("Probe Flood", "select -a 3 ; attack -t probe"),
                        ("Evil Portal", "evilportal -c setap 3 ; evilportal -c start")):
        assert actions[name]["check"] == "info -a 3", name
        assert actions[name]["label"] == "\n\n".join((
            NOTE_3, safety.lab_only_warning_text(lines, "lab-only"),
            "The board's list read at row 3: Lab")), name
    assert actions["Deauth AP"]["names"] == [{"row": 3, "name": "Lab"}]
    assert {name: action["check"] for name, action in actions.items()
            if not action["uses_index"]} == dict.fromkeys(
        ("Beacon Clone", "Sniff PMKID", "Monitor Channel", "Rickroll Beacon", "Wardrive Log"), "")


def test_the_deauth_of_a_client_s_network_asks_about_that_network_s_number(ws):
    ws.board()
    ws.start()
    client = Target(mac="02:00:00:00:00:99", target_type=TargetType.CLIENT, device_source="COM7",
                    extra={"index": 4, "ap_mac": "aa:bb:cc:dd:ee:01"})
    ws.pool.add(client)

    [board] = ws.actions(client.key).get_json()["boards"]

    deauth = next(action for action in board["actions"] if action["name"] == "Deauth Client's AP")
    assert (deauth["lines"], deauth["check"]) == (["select -a 4", "attack -t deauth"],
                                                   "info -a 4")


def test_a_firmware_with_no_question_in_its_table_shows_none(ws):
    # GhostESP selects by number too, and its module has no question to ask its board.
    ws.board(firmware="ghost_esp")
    ws.start()

    [board] = ws.actions(ws.found()).get_json()["boards"]

    deauth = next(action for action in board["actions"] if action["name"] == "Deauth AP")
    assert (deauth["lines"], deauth["check"]) == (["select -a 3", "attack -d"], "")
    assert "info -a" not in deauth["label"]


# -- a run --------------------------------------------------------------------------------------

SAID = ("The app asked COM7 which network number 2 is, and it answered 02:00:00:00:00:0c, this "
        "network's address. A device nearby can send a name that writes that answer, so the app "
        "is not sure of it.")


def deauth_c(**changed):
    return {"target": "ap:" + C, "port": "COM7", "action": "Deauth AP",
            "lines": ["select -a 2", "attack -t deauth"], **changed}


def test_a_run_on_a_number_of_a_scan_asks_the_person_before_the_board(ws):
    # The board scanned three networks and holds them at 0, 1 and 2, as the app counted.
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: B, 2: C}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    asked = ws.post("/api/targets/action", deauth_c())
    went = ws.post("/api/targets/action", deauth_c(confirm=True))

    assert asked.status_code == 403
    assert asked.get_json()["label"] == asked_words("select -a 2 ; attack -t deauth", 2)
    assert (went.status_code, went.get_json()) == (200, {
        "status": "sent", "port": "COM7", "action": "Deauth AP",
        "lines": ["select -a 2", "attack -t deauth"], "note": SAID})
    assert conn.wire == ["scanall\n", "info -a 2\n", "select -a 2\n",
                         "attack -t deauth\n"]


def test_a_board_that_names_another_network_is_sent_no_action_and_the_run_says_why(ws):
    # The board holds another network at 2 than the app counted: an add that failed after its
    # row was printed, a scan started on its screen, a name the app cannot see through.
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: C, 2: B}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    answer = ws.run(deauth_c())

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "COM7 answered 02:00:00:00:00:0b for network number 2; the app expected "
                 "02:00:00:00:00:0c. A device nearby can write such an answer. The app sent "
                 "only the question info -a 2. Scan again for fresh numbers, then run the "
                 "action.", "sent": 0})
    assert conn.wire == ["scanall\n", "info -a 2\n"]


def test_a_board_that_gives_no_whole_answer_is_sent_no_action_and_the_run_says_why(ws):
    ws.start()
    conn = ws.board()
    ws.holds = {}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    answer = ws.run(deauth_c())

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "COM7 gave no whole answer to info -a 2, so the app does not know which network "
                 "that number is there. A scan that runs prints its rows into the answer, and a "
                 "name can break it. The app sent only that question. Stop what the board runs "
                 "(stopscan), then run the action again.", "sent": 0})
    assert conn.wire == ["scanall\n", "info -a 2\n"]


ROW_QUESTION = ("A scan row on COM7 was incomplete. The app cannot be sure which network "
                "number 1 stands for. You chose 02:00:00:00:00:0c. It sent only the question "
                "info -a 1. Send the action anyway?")
ROW_SENT = ("The app sent network number 1 on COM7 while it could not be sure which network "
            "that number stands for.")


def split_row_action(ws):
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: C}
    scanned(ws, conn, printed(A, "Home"), printed(C, "Lab"),
            printed(B, "Partial\nmore", kept=False))
    key = "ap:" + C
    [board] = ws.actions(key).get_json()["boards"]
    deauth = next(action for action in board["actions"] if action["name"] == "Deauth AP")
    return conn, {"target": key, "port": "COM7", "action": "Deauth AP",
                  "lines": deauth["lines"]}


def test_a_split_row_asks_its_own_question_after_the_danger_yes(ws):
    conn, body = split_row_action(ws)
    danger = ws.post("/api/targets/action", body)
    doubt = ws.post("/api/targets/action", {**body, "confirm": True})

    assert danger.status_code == 403
    assert (doubt.status_code, doubt.get_json().get("label"),
            doubt.get_json().get("number_doubt")) == (403, ROW_QUESTION, True)
    repeat = ws.post("/api/targets/action", {**body, "confirm": True})
    assert repeat.get_json().get("label") == ROW_QUESTION
    assert conn.wire == ["scanall\n", "info -a 1\n"]
    neighbour = ws.pool.get("ap:" + B)
    assert neighbour is not None
    assert (neighbour.ssid, neighbour.rssi, neighbour.channel) == ("", -50, 6)
    assert neighbour.extra.get("name_incomplete") is True
    assert [(record["command"], record["written"], record["of"], record["offensive"])
            for record in records(ws)] == [("info -a 1", 1, 1, False)]


def test_the_split_row_acknowledgement_checks_again_and_records_the_doubt(ws):
    conn, body = split_row_action(ws)
    assert ws.post("/api/targets/action", body).status_code == 403
    assert ws.post("/api/targets/action", {**body, "confirm": True}).status_code == 403

    sent = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})

    assert sent.status_code == 200
    assert ROW_SENT in sent.get_json()["note"]
    assert conn.wire == ["scanall\n", "info -a 1\n", "info -a 1\n",
                         "select -a 1\n", "attack -t deauth\n"]
    assert ROW_SENT in records(ws)[-1].get("note", "")


def test_the_split_row_acknowledgement_refuses_a_contradictory_fresh_answer(ws):
    conn, body = split_row_action(ws)
    assert ws.post("/api/targets/action", body).status_code == 403
    assert ws.post("/api/targets/action", {**body, "confirm": True}).status_code == 403
    ws.holds[1] = B

    refused = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})

    assert refused.status_code == 409
    assert "answered 02:00:00:00:00:0b" in refused.get_json()["error"]
    assert conn.wire == ["scanall\n", "info -a 1\n", "info -a 1\n"]


def test_a_new_split_row_after_the_acknowledgement_requires_a_new_yes(ws, monkeypatch):
    conn, body = split_row_action(ws)
    assert ws.post("/api/targets/action", body).status_code == 403
    assert ws.post("/api/targets/action", {**body, "confirm": True}).status_code == 403
    monkeypatch.setattr(action_resolver.time, "sleep",
                        lambda _seconds: emit(conn, printed(B, "New\ncut", kept=False)))
    again = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})

    assert (again.status_code, again.get_json().get("label")) == (
        403, ROW_QUESTION
    ), again.get_json()
    assert conn.wire == ["scanall\n", "info -a 1\n", "info -a 1\n"]


def test_questions_off_sends_under_doubt_and_says_so(ws, safety_settings):
    conn, body = split_row_action(ws)
    safety_settings(confirm=False)

    sent = ws.post("/api/targets/action", body)

    assert sent.status_code == 200
    assert ROW_SENT in sent.get_json()["note"]
    assert ROW_SENT in records(ws)[-1]["note"]
    assert conn.wire == ["scanall\n", "info -a 1\n",
                         "select -a 1\n", "attack -t deauth\n"]


def test_switching_questions_off_after_the_doubt_question_sends_and_says_so(
        ws, safety_settings):
    conn, body = split_row_action(ws)
    assert ws.post("/api/targets/action", body).status_code == 403
    assert ws.post("/api/targets/action", {**body, "confirm": True}).status_code == 403
    safety_settings(confirm=False)

    sent = ws.post("/api/targets/action", body)

    assert sent.status_code == 200
    assert ROW_SENT in sent.get_json()["note"]
    assert ROW_SENT in records(ws)[-1]["note"]
    assert conn.wire == ["scanall\n", "info -a 1\n", "info -a 1\n",
                         "select -a 1\n", "attack -t deauth\n"]


def test_with_no_question_in_the_settings_the_sent_run_says_the_board_s_answer_is_not_sure(
        ws, safety_settings):
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: B, 2: C}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))
    safety_settings(confirm=False)

    answer = ws.post("/api/targets/action", deauth_c())

    assert (answer.status_code, answer.get_json()) == (200, {
        "status": "sent", "port": "COM7", "action": "Deauth AP",
        "lines": ["select -a 2", "attack -t deauth"], "note": SAID})
    assert conn.wire == ["scanall\n", "info -a 2\n", "select -a 2\n", "attack -t deauth\n"]


def test_a_board_at_its_gate_is_written_no_question_from_the_workspace(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    conn.emit(PROMPT_LINE)

    answer = ws.run({"target": key, "port": "COM7", "action": "Deauth AP",
                     "lines": ["select -a 3", "attack -t deauth"]})

    assert answer.status_code == 409
    assert answer.get_json()["gated"] is True
    assert conn.wire == []
    assert records(ws) == []


# -- the records ------------------------------------------------------------------------------

def records(ws):
    """The records of target actions, without the address the request came from."""
    return [{name: value for name, value in details.items() if name != "ip"}
            for action, details in ws.audit.records if action == "target_action"]


QUESTION = {"command": "info -a 2", "user": "admin", "port": "COM7", "target": "ap:" + C,
            "name": "Deauth AP", "offensive": False, "written": 1, "of": 1}


def test_the_question_is_recorded_on_its_own_before_the_action(ws):
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: B, 2: C}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    assert ws.run(deauth_c()).status_code == 200

    assert records(ws) == [QUESTION, {
        "command": "select -a 2 ; attack -t deauth", "user": "admin", "port": "COM7",
        "target": "ap:" + C, "name": "Deauth AP", "offensive": True, "written": 2, "of": 2}]


def test_a_run_the_board_s_answer_stopped_records_only_its_question(ws):
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: C, 2: B}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    assert ws.run(deauth_c()).status_code == 409

    assert records(ws) == [QUESTION]


def test_a_question_that_may_have_gone_is_recorded_as_not_known(ws):
    ws.start()
    conn = ws.board()
    ws.holds = {0: A, 1: B, 2: C}
    scanned(ws, conn, printed(A, "Home"), printed(B, "Shop"), printed(C, "Lab"))

    def write(text):
        raise OSError("The port went away")
    conn.write = write

    answer = ws.run(deauth_c())

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "The app cannot tell whether the question info -a 2 reached COM7: The port went "
                 "away. It sent nothing of the action. Run the action again.", "sent": 0})
    assert records(ws) == [{**QUESTION, "command": "", "written": 0, "not_known": "info -a 2"}]
