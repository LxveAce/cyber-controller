"""What the activity log keeps of a command that went to a board: every line, without a password.

A password is told by the firmware command tables, and they know a command by its first words.
So each line of a run is cleaned on its own: read as one text, the lines after the first are no
command the tables know, and a password in them would stay. The routes go through the real app
over the stand-in serial ports of the send gate's tests.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.broadcast import BroadcastVerb
from src.models.action import ActionCategory, TargetAction
from src.protocols import get_protocol_module
from tests.test_web_broadcast_intents import swap_after
from tests.test_web_target_actions import (  # noqa: F401
    _creds,
    records,
    safety_settings,
    with_table,
    ws,
)

JOIN = "join -a {index} -p hunter2"
JOINED = "join -a 3 -p [removed]"
#: Two lines that carry nothing secret, on either side of the one that does.
OTHERS = ["select -a {index}", "channel -s 6"]


def three_lines(monkeypatch, at):
    """Every board offers "Join" for a network, in three lines with Marauder's join as line
    *at* (from 1). Gives the lines as they are sent for the network numbered 3, and as the
    record may hold them."""
    lines = [*OTHERS]
    lines.insert(at - 1, JOIN)
    with_table(monkeypatch, TargetAction("Join", lines[-1], "Join this network",
                                         ActionCategory.UTILITY, pre_commands=lines[:-1]))
    sent = [line.format(index=3) for line in lines]
    return sent, [JOINED if line == JOIN else line.format(index=3) for line in lines]


def fail_after(conn, count):
    """The port takes *count* lines and fails the write of the next in a way that may have put
    it on the board."""
    original = conn.write

    def write(text):
        if len(conn.wire) == count:
            raise OSError("The port went away")
        original(text)
    conn.write = write


#: How a run of three lines can end: every line went, it was cut off after some went, or the
#: app could not be sure of one. Each with the lines the app saw go.
ENDINGS = [("every line went", 3), ("cut off after 1", 1), ("cut off after 2", 2),
           ("not sure of line 1", 0), ("not sure of line 2", 1), ("not sure of line 3", 2)]


@pytest.mark.parametrize("ending, went", ENDINGS, ids=[ending for ending, _went in ENDINGS])
@pytest.mark.parametrize("at", [1, 2, 3], ids=["in line 1", "in line 2", "in line 3"])
def test_no_password_of_any_line_of_a_target_action_is_in_its_record(
        ws, monkeypatch, at, ending, went):  # noqa: F811
    sent, kept = three_lines(monkeypatch, at)
    conn = ws.board()
    ws.start()
    if ending.startswith("cut off"):
        swap_after(ws, conn, went)
    elif ending.startswith("not sure"):
        fail_after(conn, went)

    answer = ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7",
                                             "action": "Join", "lines": sent, "confirm": True})

    assert answer.status_code == (200 if went == 3 else 502)
    assert conn.wire[:went] == [line + "\n" for line in sent[:went]]
    [record] = records(ws)
    unsure = ending.startswith("not sure")
    assert record["command"] == " ; ".join(kept[:went])
    assert record.get("not_known") == (kept[went] if unsure else None)
    recorded = kept[:went + 1] if unsure else kept[:went]
    assert record.get("secret_removed", False) is (JOINED in recorded)
    assert "hunter2" not in str(ws.audit.records)


def test_a_password_in_the_first_line_is_cut_where_it_starts_to_the_end_of_its_line(
        ws, monkeypatch):  # noqa: F811
    # A password may hold spaces, so nothing of its line after where it starts is kept. The
    # line after it is a command of its own, and is kept as any other is.
    with_table(monkeypatch, TargetAction("Join", "channel -s 6", "Join this network",
                                         ActionCategory.UTILITY,
                                         pre_commands=["join -a {index} -p hunter 2 two"]))
    ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", {
        "target": ws.found(), "port": "COM7", "action": "Join",
        "lines": ["join -a 3 -p hunter 2 two", "channel -s 6"]})

    assert answer.status_code == 200
    [record] = records(ws)
    assert (record["command"], record["secret_removed"]) == (f"{JOINED} ; channel -s 6", True)
    assert "hunter" not in str(ws.audit.records) and "two" not in str(ws.audit.records)


def test_a_command_of_one_line_with_no_password_is_recorded_as_before(ws):  # noqa: F811
    ws.board()
    ws.start()

    assert ws.post("/api/command", {"port": "COM7", "command": "led -p rainbow"}).status_code == 200

    [record] = [details for action, details in ws.audit.records if action == "serial_command"]
    assert list(record.items()) == [
        ("ip", "127.0.0.1"), ("command", "led -p rainbow"), ("user", "admin"), ("port", "COM7")]


def test_a_target_action_of_one_line_with_no_password_is_recorded_as_before(
        ws, monkeypatch):  # noqa: F811
    with_table(monkeypatch, TargetAction("Mark", "select -a {index}", "Mark this network",
                                         ActionCategory.UTILITY))
    ws.board()
    ws.start()
    key = ws.found()

    answer = ws.post("/api/targets/action", {"target": key, "port": "COM7", "action": "Mark",
                                             "lines": ["select -a 3"]})

    assert answer.status_code == 200
    [record] = records(ws)
    assert list(record.items()) == [
        ("ip", "127.0.0.1"), ("command", "select -a 3"), ("user", "admin"), ("port", "COM7"),
        ("target", key), ("name", "Mark"), ("offensive", False), ("written", 1), ("of", 1)]


@pytest.mark.parametrize("at, command, not_known", [
    (2, "select -a 3", JOINED), (1, JOINED, "select -a 3")],
    ids=["in the line not known", "in a line that went"])
def test_a_line_the_app_is_not_sure_of_is_cleaned_as_the_lines_that_went(
        ws, monkeypatch, at, command, not_known):  # noqa: F811
    sent, _kept = three_lines(monkeypatch, at)
    conn = ws.board()
    ws.start()
    key = ws.found()
    fail_after(conn, 1)

    answer = ws.post("/api/targets/action", {"target": key, "port": "COM7", "action": "Join",
                                             "lines": sent, "confirm": True})

    assert answer.status_code == 502
    [record] = records(ws)
    assert list(record.items())[1:] == [
        ("command", command), ("user", "admin"), ("port", "COM7"), ("target", key),
        ("name", "Join"), ("offensive", False), ("written", 1), ("of", 3),
        ("not_known", not_known), ("secret_removed", True)]


def test_an_intent_s_record_with_no_password_is_as_before(ws):  # noqa: F811
    conn = ws.board()
    ws.start()
    [signature] = [intent["signature"] for intent in ws.client.get("/api/broadcast/intents")
                   .get_json() if intent["verb"] == "deauth_all"]
    fail_after(conn, 1)

    answer = ws.post("/api/broadcast/intent",
                     {"verb": "deauth_all", "signature": signature, "confirm": True})

    assert answer.get_json()["unknown"] == 1
    [record] = [details for action, details in ws.audit.records if action == "broadcast_intent"]
    assert list(record.items())[1:] == [
        ("command", "select -a all"), ("not_known", "attack -t deauth"), ("user", "admin"),
        ("port", "COM7"), ("verb", "deauth_all"), ("label", "Deauth All"), ("offensive", True),
        ("status", "unknown"), ("written", 1), ("of", 2), ("boards", 1)]


#: Two lines whose password begins the second: after the flag of a command the tables know,
#: and after a name that says a secret follows.
SPLIT = [("join -a {index} -p", "hunter2 two"), ("set ap_psk", "hunter2 two")]
SPLIT_IDS = ["after a flag", "after a name"]


def split_action(monkeypatch, first, second):
    """Every board offers "Join" for a network in three lines: *first*, *second* and one with
    nothing secret. Gives them as they are sent for the network numbered 3."""
    with_table(monkeypatch, TargetAction("Join", "channel -s 6", "Join this network",
                                         ActionCategory.UTILITY, pre_commands=[first, second]))
    return [first.format(index=3), second.format(index=3), "channel -s 6"]


def split_intent(monkeypatch, first, second):
    """Find APs is sent to a Marauder as *first* and then *second*. Gives the two lines."""
    lines = (first.format(index=3), second.format(index=3))
    monkeypatch.setitem(get_protocol_module("marauder").BROADCAST_CAPABILITIES,
                        BroadcastVerb.FIND_APS, (lines[:1], lines[1]))
    return lines


def intent_record(ws, verb):  # noqa: F811
    signature = next(intent["signature"] for intent in ws.client.get("/api/broadcast/intents")
                     .get_json() if intent["verb"] == verb)
    answer = ws.post("/api/broadcast/intent", {"verb": verb, "signature": signature,
                                               "confirm": True})
    [record] = [details for action, details in ws.audit.records if action == "broadcast_intent"]
    return answer, record


@pytest.mark.parametrize("first, second", SPLIT, ids=SPLIT_IDS)
def test_a_password_that_begins_the_next_line_of_a_target_action_is_left_out(
        ws, monkeypatch, first, second):  # noqa: F811
    sent = split_action(monkeypatch, first, second)
    ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7",
                                             "action": "Join", "lines": sent, "confirm": True})

    assert answer.status_code == 200
    [record] = records(ws)
    assert (record["command"], record["secret_removed"]) == (
        f"{sent[0]} ; [removed] ; channel -s 6", True)
    assert "hunter2" not in str(ws.audit.records)


@pytest.mark.parametrize("first, second", SPLIT, ids=SPLIT_IDS)
def test_a_password_that_begins_the_line_the_app_is_not_sure_of_is_left_out(
        ws, monkeypatch, first, second):  # noqa: F811
    sent = split_action(monkeypatch, first, second)
    conn = ws.board()
    ws.start()
    fail_after(conn, 1)

    answer = ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7",
                                             "action": "Join", "lines": sent, "confirm": True})

    assert answer.status_code == 502
    [record] = records(ws)
    assert (record["command"], record["not_known"], record["secret_removed"]) == (
        sent[0], "[removed]", True)
    assert "hunter2" not in str(ws.audit.records)


def test_a_run_cut_off_before_the_password_records_the_line_that_ends_in_its_flag_as_it_is(
        ws, monkeypatch):  # noqa: F811
    sent = split_action(monkeypatch, *SPLIT[0])
    conn = ws.board()
    ws.start()
    swap_after(ws, conn, 1)

    ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7", "action": "Join",
                                    "lines": sent, "confirm": True})

    [record] = records(ws)
    assert (record["command"], "secret_removed" in record) == ("join -a 3 -p", False)


@pytest.mark.parametrize("first, second", SPLIT, ids=SPLIT_IDS)
@pytest.mark.parametrize("sure", [True, False], ids=["both went", "not sure of the second"])
def test_a_password_that_begins_the_next_line_of_an_intent_is_left_out(
        ws, monkeypatch, first, second, sure):  # noqa: F811
    lines = split_intent(monkeypatch, first, second)
    conn = ws.board()
    ws.start()
    if not sure:
        fail_after(conn, 1)

    answer, record = intent_record(ws, "find_aps")

    assert answer.status_code == 200
    held = (lines[0], "[removed]") if sure else (lines[0],)
    assert conn.wire == [line + "\n" for line in lines[:len(held)]]
    assert (record["command"], record.get("not_known"), record["secret_removed"]) == (
        " ; ".join(held), None if sure else "[removed]", True)
    assert "hunter2" not in str(ws.audit.records)


#: Runs with a password: inside a line, and at the start of the line after its flag or name.
RUNS = [("select -a {index}", "join -a {index} -p hunter2 two"), *SPLIT]
RUN_IDS = ["inside a line", *(f"beginning the line {split}" for split in SPLIT_IDS)]


def told(bus):
    """Every event *bus* carries from now on, as ``(topic, payload)``."""
    heard = []
    bus.subscribe("*", lambda topic, payload: heard.append((topic, payload)))
    return heard


@pytest.mark.parametrize("first, second", RUNS, ids=RUN_IDS)
def test_a_password_of_a_target_action_is_in_no_record_and_in_no_event_of_its_run(
        ws, monkeypatch, first, second):  # noqa: F811
    sent = split_action(monkeypatch, first, second)
    ws.board()
    ws.start()
    heard = told(ws.bus)

    answer = ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7",
                                             "action": "Join", "lines": sent, "confirm": True})

    assert answer.status_code == 200
    [record] = records(ws)
    [executed] = [payload for topic, payload in heard if topic == "action.executed"]
    assert executed["detail"] == record["command"]
    assert "hunter2" not in str(ws.audit.records) + str(heard)


@pytest.mark.parametrize("first, second", RUNS, ids=RUN_IDS)
def test_a_password_of_an_intent_is_in_no_record_and_in_no_event_of_its_run(
        ws, monkeypatch, first, second):  # noqa: F811
    split_intent(monkeypatch, first, second)
    ws.board()
    ws.start()
    heard = told(ws.bus)

    answer, record = intent_record(ws, "find_aps")

    assert answer.status_code == 200
    [executed] = [payload for topic, payload in heard if topic == "action.executed"]
    assert executed["command"] == record["command"].split(" ; ")[-1]
    assert "hunter2" not in str(ws.audit.records) + str(heard)


def test_an_intent_cut_off_part_way_records_the_lines_that_went_and_none_as_not_known(
        ws):  # noqa: F811
    conn = ws.board()
    ws.start()
    swap_after(ws, conn, 1)

    answer, record = intent_record(ws, "deauth_all")

    assert answer.get_json()["failed"] == 1
    assert (record["command"], record["status"], "not_known" in record) == (
        "select -a all", "failed", False)
