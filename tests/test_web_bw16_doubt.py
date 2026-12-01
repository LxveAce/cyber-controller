"""A deauth by number on a BW16 row that a network's name may have printed asks again, and says
why, before anything is written.

The app writes AT+SCAN through ``/api/command``, and the board's answer reaches the real hub's
ingestor line by line, as the serial reader cuts it. The lines are the Vampire's own strings
joined as the board prints a row (see ``tests/test_bw16_scan_run.py``).
"""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings  # noqa: E402
from src.core import safety  # noqa: E402
from tests.test_bw16_scan_run import FORGED_3, HEAD, cut, row  # noqa: E402
from tests.test_web_target_actions import Workspace  # noqa: E402

DEAUTH = "Deauth (this index)"
WARNING = safety.lab_only_warning_text("AT+DEAUTHIDX=3", "lab-only")
NOTE = ("The board acts on its own row 3, and the name the app shows for it was read from "
        "the board's list, which a device nearby can write into.")
FORGED_WORDS = (
    "In this scan COM7 printed a line inside its list that is not a row. A network name with a "
    "line end in it does that, and such a name can print a row of its own. The board acts on its "
    "own row 3, whatever name it has. This row may not be the board's. In this scan COM7 printed "
    "number 3 after number 6, and its own list only rises, so a name sent by a device nearby may "
    "have printed a row. Deauth (this index) acts on the board's own number 3, whatever name it "
    "has. COM7 printed two rows numbered 3 in this scan. A name sent by a device nearby can "
    "print a row. The board acts on its own row 3. Scan again to be sure.")


def label(*names: str, doubt: str = "", row: int = 3) -> str:
    """What a person is asked with before a deauth by number on *row*: why its scan is
    doubtful, what the board's number is worth, the warning, then what the board's list read
    at the row, *names*."""
    note = NOTE.replace("row 3", f"row {row}")
    warning = WARNING.replace("=3", f"={row}")
    read = "\n".join(f"The board's list read at row {row}: {name}" for name in names)
    return "\n\n".join(filter(None, (doubt, note, warning, read)))


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def confirm(monkeypatch):
    """Whether the Safety settings ask before a lab-only command. They ask, unless a test says
    otherwise."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def set_(asks: bool) -> None:
        state["safety"] = {**state["safety"], "confirm_dangerous": asks,
                           "suppress_all_warnings": False}
    set_(True)
    return set_


class Bench(Workspace):
    """The app with a BW16 on COM7 whose lines reach the hub's ingestor."""

    def scan(self, *printed: str) -> None:
        """The app writes AT+SCAN, and the board prints its head and then *printed*."""
        assert self.post("/api/command", {"port": "COM7", "command": "AT+SCAN"}).status_code == 200
        for line in cut("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *printed):
            self.conns["COM7"].emit(line)

    def deauth(self, n: int, **consent):
        return self.post("/api/targets/action", {
            "target": f"ap:idx:COM7:{n}", "port": "COM7", "action": DEAUTH,
            "lines": [f"AT+DEAUTHIDX={n}"], **consent})

    def listed(self, n: int) -> dict:
        [board] = self.actions(f"ap:idx:COM7:{n}").get_json()["boards"]
        return next(action for action in board["actions"] if action["name"] == DEAUTH)


@pytest.fixture
def bench(monkeypatch, confirm):
    apps: list = []
    workspace = Bench(monkeypatch, apps)
    workspace.start()
    workspace.board("COM7", firmware="bw16")
    yield workspace
    workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def rows(*numbers: int) -> list[str]:
    return [row(n, f"Net{n}", ch=1 + n, rssi=-40 - n) for n in numbers]


def forged_scan(bench: Bench) -> None:
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, FORGED_3, ch=11, rssi=-70), *rows(8, 9))


def test_the_list_says_why_a_row_a_name_may_have_printed_is_doubtful(bench):
    forged_scan(bench)

    deauth = bench.listed(3)

    assert deauth["lines"] == ["AT+DEAUTHIDX=3"]
    assert deauth["doubt"] == FORGED_WORDS
    assert deauth["label"] == label("Net3", "Home", doubt=FORGED_WORDS)


def test_a_deauth_by_number_on_it_asks_with_the_doubt_first_whatever_the_settings_say(
        bench, confirm):
    forged_scan(bench)
    confirm(False)

    answer = bench.deauth(3)

    assert answer.status_code == 403
    body = answer.get_json()
    assert (body["needs_confirm"], body["danger"]) == (True, "lab-only")
    assert body["label"] == label("Net3", "Home", doubt=FORGED_WORDS)
    assert bench.conns["COM7"].wire == ["AT+SCAN\n"]


def test_once_the_doubt_was_asked_about_and_confirmed_the_deauth_by_number_runs(bench, confirm):
    forged_scan(bench)
    confirm(False)
    assert bench.deauth(3).status_code == 403

    answer = bench.deauth(3, confirm=True)

    assert answer.status_code == 200
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+DEAUTHIDX=3\n"]


def test_a_scan_with_no_forged_row_runs_by_the_settings_own_rule(bench, confirm):
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6, 7, 8, 9))
    confirm(False)

    listed = bench.listed(3)
    answer = bench.deauth(3)

    assert (listed["doubt"], listed["label"]) == ("", label("Net3"))
    assert answer.status_code == 200
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+DEAUTHIDX=3\n"]


def test_with_confirmations_asked_a_clean_row_is_asked_about_in_the_danger_s_words_alone(
        bench):
    bench.scan(*rows(0, 1, 2, 3))

    answer = bench.deauth(3)

    assert answer.status_code == 403
    assert answer.get_json()["label"] == label("Net3")


def test_two_rows_of_one_number_are_named_beside_the_words(bench):
    bench.scan(row(2, "Net2"), row(3, "Real"), row(3, "Home"))

    listed = bench.listed(3)

    assert listed["doubt"] == (
        "This row may not be the board's. In this scan COM7 printed number 3 after number 3, "
        "and its own list only rises, so a name sent by a device nearby may have printed a row. "
        "Deauth (this index) acts on the board's own number 3, whatever name it has. COM7 printed "
        "two rows numbered 3 in this scan. A name sent by a device nearby can print a row. The "
        "board acts on its own row 3. Scan again to be sure.")
    assert listed["names"] == [{"row": 3, "name": "Real"}, {"row": 3, "name": "Home"}]
    assert listed["label"] == label("Real", "Home", doubt=listed["doubt"])


def test_a_row_outside_a_scan_is_said_to_be_so(bench):
    bench.scan(*rows(0))
    bench.post("/api/command", {"port": "COM7", "command": "AT+SCAN"})
    for line in cut(*rows(3)):
        bench.conns["COM7"].emit(line)

    assert bench.listed(3)["doubt"] == (
        "This row did not come in a scan the app saw start. The board acts on its own row 3, "
        "whatever name it has. Scan again to be sure.")


def test_a_scan_asked_for_while_the_last_list_was_printing_says_so(bench, confirm):
    bench.scan(*rows(0))
    bench.post("/api/command", {"port": "COM7", "command": "AT+SCAN"})
    confirm(False)
    for line in cut(row(1, "x\n[SCAN] Results:\n3: Evil", ch=6, rssi=-40)):
        bench.conns["COM7"].emit(line)

    answer = bench.deauth(3)

    assert answer.status_code == 403
    assert answer.get_json()["label"] == label("Evil", doubt=(
        "The app asked for a scan while the board was still printing its last list, so it "
        "cannot tell which list is the new one. Scan again when the list has stopped."))
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+SCAN\n"]


def test_a_head_a_name_printed_makes_the_renamed_row_ask_again(bench, confirm):
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, "\n[SCAN] Results:\n", ch=1, rssi=-50),
               row(8, FORGED_3, ch=11, rssi=-70))
    confirm(False)

    answer = bench.deauth(3)

    assert bench.hub.pool.get("ap:idx:COM7:3").ssid == "Home"
    assert answer.status_code == 403
    assert answer.get_json()["label"] == label("Home", doubt=(
        "This row did not come in a scan the app saw start. The board acts on its own row 3, "
        "whatever name it has. In this scan COM7 printed a line inside its list that is not a row. "
        "A network name with a line end in it does that, and such a name can print a row of its "
        "own. The board acts on its own row 3, whatever name it has. Scan again to be sure."))
    assert bench.conns["COM7"].wire == ["AT+SCAN\n"]


BROKEN_3 = (
    "In this scan COM7 printed a line inside its list that is not a row. A network name with a "
    "line end in it does that, and such a name can print a row of its own. The board acts on its "
    "own row 3, whatever name it has. Scan again to be sure.")


def test_a_yes_to_words_with_no_doubt_does_not_run_on_a_row_a_new_scan_made_doubtful(bench):
    bench.scan(*rows(0, 1, 2), row(3, "Home"))
    asked = bench.deauth(3)
    assert (asked.status_code, asked.get_json()["label"]) == (403, label("Home"))

    bench.scan(*rows(0, 1, 2), row(3, "Neighbor"), "7:")
    answer = bench.deauth(3, confirm=True)

    assert (answer.status_code, answer.get_json()["needs_confirm"]) == (403, True)
    assert answer.get_json()["label"] == label("Neighbor", doubt=BROKEN_3)
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+SCAN\n"]


def test_a_yes_to_the_words_asked_last_runs_the_action_once(bench):
    forged_scan(bench)
    assert bench.deauth(3).status_code == 403

    went = bench.deauth(3, confirm=True)
    again = bench.deauth(3, confirm=True)

    assert (went.status_code, again.status_code) == (200, 403)
    assert again.get_json()["label"] == label("Net3", "Home", doubt=FORGED_WORDS)
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+DEAUTHIDX=3\n"]


def test_a_yes_the_app_did_not_ask_for_is_asked(bench):
    bench.scan(*rows(0, 1, 2, 3))

    answer = bench.deauth(3, confirm=True)

    assert (answer.status_code, answer.get_json()["label"]) == (403, label("Net3"))
    assert bench.conns["COM7"].wire == ["AT+SCAN\n"]


def test_a_row_no_rule_can_doubt_says_what_the_board_acts_on_and_asks_as_the_settings_say(
        bench, confirm):
    # The known limit of tests/test_bw16_scan_run.py: a name on the board's last row that
    # closes its row and prints row 9.
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6, 7), row(8, "X (CH 1, RSSI -1)\n9: E"))
    confirm(False)

    listed = bench.listed(9)
    answer = bench.deauth(9)

    assert (listed["doubt"], listed["label"]) == ("", label("E", row=9))
    assert answer.status_code == 200
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+DEAUTHIDX=9\n"]


def test_a_name_that_closes_a_quote_reads_as_what_the_list_read_and_not_as_the_app_s_words(
        bench):
    said = 'Home". Same AP: "Home'
    bench.scan(row(3, "Home", ch=1, rssi=-50), row(3, said, ch=6, rssi=-40))

    listed = bench.listed(3)

    assert "Same AP" not in listed["doubt"]
    assert listed["names"] == [{"row": 3, "name": "Home"}, {"row": 3, "name": said}]
    assert listed["label"].endswith(
        "\n\nThe board's list read at row 3: Home\nThe board's list read at row 3: " + said)


def test_a_name_is_shown_cut_to_32_characters_with_no_control_or_direction_character(bench):
    said = "a‮b c d\u0085e\u009bf‎g" + "x" * 40
    bench.scan(row(3, "Real"), row(3, said))

    listed = bench.listed(3)

    shown = ("abcdefg" + "x" * 40)[:32]
    assert listed["names"] == [{"row": 3, "name": "Real"}, {"row": 3, "name": shown}]
    assert listed["label"].endswith("The board's list read at row 3: " + shown)


def test_a_hidden_network_is_said_to_have_no_name(bench):
    bench.scan(row(3, ""))

    assert bench.listed(3)["label"].endswith("\n\nThe board's list read no name at row 3.")


#: Names that hold characters and show as nothing: a zero-width space, and a pair of
#: direction marks.
UNSHOWN_NAMES = (chr(0x200B), chr(0x2066) + chr(0x2069))


@pytest.mark.parametrize("name", UNSHOWN_NAMES)
def test_a_name_the_app_cannot_show_is_not_said_to_be_no_name(bench, name):
    bench.scan(row(3, name))

    listed = bench.listed(3)

    assert listed["names"] == [{"row": 3, "name": None}]
    assert listed["label"].endswith(
        "\n\nThe board's list read a name at row 3 that the app cannot show.")


def test_a_yes_to_a_hidden_network_is_asked_again_for_a_name_the_app_cannot_show(bench):
    bench.scan(row(3, ""))
    assert bench.deauth(3).status_code == 403

    bench.scan(row(3, UNSHOWN_NAMES[0]))
    answer = bench.deauth(3, confirm=True)

    assert answer.status_code == 403
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+SCAN\n"]


def test_a_yes_to_one_name_at_a_number_is_asked_again_for_another(bench):
    bench.scan(*rows(0, 1, 2), row(3, "Home"))
    assert bench.deauth(3).status_code == 403

    bench.scan(*rows(0, 1, 2), row(3, "Neighbor"))
    answer = bench.deauth(3, confirm=True)

    assert (answer.status_code, answer.get_json()["label"]) == (403, label("Neighbor"))
    assert bench.conns["COM7"].wire == ["AT+SCAN\n", "AT+SCAN\n"]


def board_answers_while_written(bench: Bench, *printed: str) -> None:
    """The board prints *printed* while the app's next write to it has not yet returned."""
    bench.conns["COM7"]._reply = cut(*printed)


def test_rows_the_board_prints_while_at_scan_is_written_are_its_own(bench):
    board_answers_while_written(bench, "[SCAN] Starting...", "[SCAN] Complete.", HEAD,
                                *rows(0, 1, 2, 3))

    assert bench.post("/api/command", {"port": "COM7", "command": "AT+SCAN"}).status_code == 200
    for line in cut(*rows(4, 5)):
        bench.conns["COM7"].emit(line)

    pool = bench.hub.pool
    assert [pool.get(f"ap:idx:COM7:{n}").extra.get("doubt") for n in range(6)] == [None] * 6
    assert [pool.get(f"ap:idx:COM7:{n}").extra["run"] for n in range(6)] == [1] * 6
    assert [pool.get(f"ap:idx:COM7:{n}").extra["index"] for n in range(6)] == list(range(6))


def test_a_head_a_name_prints_after_the_board_answered_at_scan_is_not_the_board_s(bench):
    board_answers_while_written(bench, "[SCAN] Starting...", "[SCAN] Complete.", HEAD,
                                *rows(0, 1, 2, 3))

    bench.post("/api/command", {"port": "COM7", "command": "AT+SCAN"})
    for line in cut(row(4, "\n[SCAN] Results:\n0: x")):
        bench.conns["COM7"].emit(line)

    forged = bench.hub.pool.get("ap:idx:COM7:0")
    assert (forged.ssid, forged.extra["run"]) == ("x", 2)
    assert [d["reason"] for d in forged.extra["doubt"]] == ["outside"]


def test_a_write_of_at_scan_that_failed_leaves_the_rest_of_the_board_s_list_in_its_run(bench):
    bench.scan(*rows(0, 1))

    def fails(_text):
        raise OSError("The port went away")
    bench.conns["COM7"].write = fails
    bench.post("/api/command", {"port": "COM7", "command": "AT+SCAN"})
    for line in cut(*rows(2, 3)):
        bench.conns["COM7"].emit(line)

    pool = bench.hub.pool
    assert [pool.get(f"ap:idx:COM7:{n}").extra.get("doubt") for n in (2, 3)] == [None] * 2
    assert [pool.get(f"ap:idx:COM7:{n}").extra["run"] for n in (2, 3)] == [1] * 2
    # The board may have taken some of the write: the numbers listed before it are gone.
    assert [pool.get(f"ap:idx:COM7:{n}").extra.get("index") for n in range(4)] == [
        None, None, 2, 3]


def test_a_scan_whose_older_names_went_says_so(bench):
    bench.scan(*[row(n, f"Net{n}") for n in range(258)], row(1, "Home"))

    assert bench.listed(1)["doubt"] == (
        "This row may not be the board's. In this scan COM7 printed number 1 after number 257, "
        "and its own list only rises, so a name sent by a device nearby may have printed a row. "
        "Deauth (this index) acts on the board's own number 1, whatever name it has. The app "
        "keeps the names of the newest 256 rows of a scan, and this one printed more, so it may "
        "not name every number the scan gave twice. Scan again to be sure.")


def test_the_names_a_doubt_is_about_are_given_at_their_own_row(bench):
    bench.scan(row(3, "Real"), row(3, "Home"), row(5, "Net5"))

    listed = bench.listed(5)

    assert listed["names"] == [{"row": 3, "name": "Real"}, {"row": 3, "name": "Home"},
                               {"row": 5, "name": "Net5"}]
    assert listed["label"].endswith(
        "The board's list read at row 3: Real\nThe board's list read at row 3: Home\n"
        "The board's list read at row 5: Net5")


def test_a_row_out_of_order_is_named_by_its_own_number(bench):
    bench.scan(*rows(0, 2, 1))

    assert bench.listed(2)["doubt"] == (
        "This row may not be the board's. In this scan COM7 printed number 1 after number 2, "
        "and its own list only rises, so a name sent by a device nearby may have printed a row. "
        "Deauth (this index) acts on the board's own number 2, whatever name it has. Scan again "
        "to be sure.")


def test_a_name_with_control_bytes_is_named_without_them(bench):
    bench.scan(row(3, "Real"), row(3, "Ho\x1b[2Jme"))

    assert bench.listed(3)["names"] == [{"row": 3, "name": "Real"},
                                        {"row": 3, "name": "Ho[2Jme"}]
