"""A radio survey against a stand-in board: what it sends, what it waits for, how it ends. No
port is opened and no board is used."""
from __future__ import annotations

import pytest

from src.core.recon import radio
from src.core.recon.radio import MODES, BoardInfo, RadioRefused
from tests.recon_fakes import (
    BLUETOOTH_START,
    BOARD,
    SCANALL_START,
    STOP_LINE,
    Clock,
    FakeBoards,
    ap_row,
    echo,
    station_row,
)


class Survey:
    """One run of ``run_survey`` with everything it was handed kept for the test to read."""

    def __init__(self, boards: FakeBoards, mode="wifi", seconds=None, stop_after=None,
                 clock=None, during=()) -> None:
        self.boards, self.taken, self.output = boards, [], []
        self._stop_after, self._asked = stop_after, 0
        self._during = list(during)
        self.result = radio.run_survey(
            boards, BOARD, MODES[mode], seconds, take=self._take, on_output=self.output.append,
            should_cancel=self._stop, clock=clock or Clock(), poll_s=0, on_host=None,
            on_progress=None)

    def _take(self, event_type, data) -> bool:
        self.taken.append((event_type, data))
        return event_type != "info"

    def _stop(self) -> bool:
        # A survey asks this at each look, so the count is how long it has gone on.
        self._asked += 1
        assert self._asked < 200_000, "the survey went on listening and did not end"
        # The board prints what the test queued for the time the survey is listening.
        while self._during:
            step = self._during.pop(0)
            step() if callable(step) else self.boards.hear("SIM7", *step)
        return self._stop_after is not None and len(self.taken) >= self._stop_after


def kinds(taken) -> list[str]:
    """The rows among what was handed on. Echoes and other plain lines are handed on too, and
    the log that takes them keeps none of them."""
    return [event_type for event_type, _data in taken if event_type != "info"]


def names(taken) -> list[str]:
    return [data["ssid"] for event_type, data in taken if event_type == "ap_found"]


# -- a survey from start to stop ------------------------------------------------------------------

def test_a_wifi_survey_sends_scanall_takes_the_rows_and_stops_the_board():
    boards = FakeBoards()

    ran = Survey(boards, during=[ap_row(), station_row()], stop_after=2)

    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]
    assert kinds(ran.taken) == ["ap_found", "client_found"]
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])
    assert (ran.result.engine, ran.result.label, ran.result.command) == (
        "radio", "Wi-Fi survey", "scanall")
    assert ran.result.scanner == "ESP32 Marauder v1.20.0 on SIM7" and ran.result.hosts == []
    assert ran.output == ["#scanall", SCANALL_START, ap_row()[2], station_row()[2], "#stopscan",
                          STOP_LINE]
    assert boards.watched() == 0, "the survey went on watching the port after it ended"


def test_a_bluetooth_survey_sends_sniffbt_and_waits_for_its_own_start_line():
    boards = FakeBoards()
    report = ("ble_observation", {"label": "Tracker", "rssi": -60}, "-60 Device: Tracker")

    ran = Survey(boards, mode="bluetooth", during=[report], stop_after=1)

    assert boards.sent == [("SIM7", "sniffbt"), ("SIM7", "stopscan")]
    assert (ran.result.label, ran.result.command, ran.result.state) == (
        "Bluetooth survey", "sniffbt", "done")
    assert ran.taken[0] == ("ble_observation", {"label": "Tracker", "rssi": -60})
    assert kinds(ran.taken) == ["ble_observation"]
    assert BLUETOOTH_START in ran.output


def test_a_password_in_the_echo_of_a_command_is_left_out_of_the_output():
    # The board echoes every command it takes, one typed in the Console included.
    boards = FakeBoards()
    typed = "join -a 0 -p hunter2 and more"
    behind_a_prompt = ("status", {"message": "#" + typed}, "> #" + typed)

    ran = Survey(boards, during=[echo(typed), behind_a_prompt, ap_row()], stop_after=1)

    assert ran.output[2:5] == ["#join -a 0 -p [removed]", "> #join -a 0 -p [removed]", ap_row()[2]]
    assert not any("hunter2" in line for line in ran.output)


def test_a_row_that_holds_a_command_is_kept_as_the_board_printed_it():
    # Only the echo of a command starts with the mark. A name from the air does not.
    boards = FakeBoards()
    row = ap_row(name="#join -a 0 -p x")

    ran = Survey(boards, during=[row], stop_after=1)

    assert row[2] in ran.output


def test_a_list_that_starts_again_for_another_reason_is_not_the_start_of_the_scan():
    boards = FakeBoards()
    boards.answers["scanall"] = [echo("scanall"),
                                 ("ap_list_restarted", {"cause": "clearlist"}, "#clearlist -a")]

    ran = Survey(boards, stop_after=0)

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert boards.sent == [("SIM7", "scanall")]


def test_a_bluetooth_survey_that_heard_nothing_says_nothing_about_late_rows():
    ran = Survey(FakeBoards(), mode="bluetooth", stop_after=0)

    assert (ran.result.state, ran.result.warnings) == ("done", [])


def test_a_port_that_cannot_be_watched_fails_the_survey_and_the_board_is_sent_nothing():
    boards = FakeBoards()

    def nobody_reads(port, heard):
        raise RadioRefused("Cyber Controller is not reading any board right now.")

    boards.watch = nobody_reads

    ran = Survey(boards, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", "Cyber Controller is not reading any board right now.")
    assert boards.sent == []


def test_a_board_that_did_not_say_its_version_is_not_given_one():
    assert BoardInfo("COM7").scanner == "ESP32 Marauder on COM7"


# -- a survey that does not start -----------------------------------------------------------------

def test_a_board_that_only_echoes_the_command_started_nothing_and_is_not_stopped():
    boards = FakeBoards()
    boards.answers["scanall"] = [echo("scanall"), ap_row()]

    ran = Survey(boards, clock=Clock())

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert boards.sent == [("SIM7", "scanall")], "a scan that is somebody else's was stopped"
    assert ran.taken == [] and boards.watched() == 0
    assert ran.output == ["#scanall", ap_row()[2]]


@pytest.mark.parametrize("mode, other", [("wifi", "sniffbt"), ("bluetooth", "scanall")])
def test_the_start_line_of_another_scan_is_not_this_one_s(mode, other):
    boards = FakeBoards()
    boards.answers[MODES[mode].command] = FakeBoards().answers[other]

    ran = Survey(boards, mode=mode, clock=Clock())

    assert ran.result.state == "failed" and boards.sent == [("SIM7", MODES[mode].command)]


def test_a_command_the_app_s_send_refuses_fails_the_survey_with_its_reason():
    boards = FakeBoards()
    boards.refuse["scanall"] = "The board on SIM7 is waiting at its Dead Man's Switch prompt."

    ran = Survey(boards)

    assert (ran.result.state, ran.result.message) == ("failed", boards.refuse["scanall"])
    assert boards.sent == [] and boards.watched() == 0


def test_rows_before_the_start_line_are_shown_and_are_no_sightings():
    boards = FakeBoards()
    boards.answers["scanall"] = [echo("scanall"), ap_row(name="early"),
                                 ("ap_list_restarted", {"cause": "scanall"}, SCANALL_START)]

    ran = Survey(boards, during=[ap_row(name="late")], stop_after=1)

    assert names(ran.taken) == ["late"]
    assert ap_row(name="early")[2] in ran.output


# -- the ways a survey ends -----------------------------------------------------------------------

def test_a_survey_with_a_length_stops_itself_when_the_time_is_up():
    boards = FakeBoards()

    ran = Survey(boards, seconds=5, clock=Clock())

    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]
    assert (ran.result.state, ran.result.warnings) == ("done", [])


def test_a_survey_with_no_length_goes_on_until_it_is_stopped():
    boards = FakeBoards()
    rows = [ap_row(bssid=f"02:00:00:aa:bb:{n:02x}") for n in range(40)]

    ran = Survey(boards, during=rows, stop_after=40, clock=Clock())

    assert len(kinds(ran.taken)) == 40 and ran.result.state == "done"


def test_a_board_that_is_disconnected_ends_the_survey_as_interrupted_and_is_sent_nothing():
    boards = FakeBoards()

    def pull_the_cable():
        boards.is_connected = False

    ran = Survey(boards, during=[ap_row(), pull_the_cable])

    assert ran.result.state == "interrupted"
    assert ran.result.message == ("The board on SIM7 was disconnected. What it had seen is kept.")
    assert boards.sent == [("SIM7", "scanall")] and boards.watched() == 0
    assert kinds(ran.taken) in (["ap_found"], []), "what was read before the cable went is kept"


def test_a_stop_from_outside_the_survey_ends_it_and_is_not_sent_again():
    boards = FakeBoards()

    ran = Survey(boards, during=[ap_row(), ("scan_stopped", {}, STOP_LINE)])

    assert (ran.result.state, ran.result.message) == ("done", radio.STOPPED_ELSEWHERE)
    assert boards.sent == [("SIM7", "scanall")] and kinds(ran.taken) == ["ap_found"]


def test_a_survey_ended_by_a_stop_line_says_a_stopscan_was_sent_and_not_that_the_board_stopped():
    # The line a name can write: the app read "Stopping WiFi tran/recv" and cannot tell who
    # printed it. What it knows is that the parser took it after a stopscan the app wrote.
    boards = FakeBoards()

    ran = Survey(boards, during=[("scan_stopped", {}, STOP_LINE)])

    assert ran.result.message == (
        "A stopscan was sent to this board from outside this survey, so the survey ended and "
        "sent no stop of its own. If the board is still scanning, send stopscan from the "
        "Console.")
    assert "board stopped" not in ran.result.message.lower()


def test_a_board_that_does_not_say_it_stopped_leaves_a_warning():
    boards = FakeBoards()
    boards.answers["stopscan"] = [echo("stopscan")]

    ran = Survey(boards, stop_after=0, clock=Clock())

    assert ran.result.state == "done" and ran.result.warnings == [radio.NOT_CONFIRMED]


def test_a_stop_the_app_s_send_refuses_leaves_a_warning_with_the_reason():
    boards = FakeBoards()
    boards.refuse["stopscan"] = "No active connection on SIM7"

    ran = Survey(boards, stop_after=0)

    assert ran.result.state == "done"
    assert ran.result.warnings == [
        "The board could not be told to stop: No active connection on SIM7"]


def test_rows_the_board_printed_before_it_stopped_are_sightings_too():
    boards = FakeBoards()
    boards.answers["stopscan"] = [echo("stopscan"), ap_row(name="on the way"),
                                  ("scan_stopped", {}, STOP_LINE), ap_row(name="after the stop")]

    ran = Survey(boards, stop_after=0)

    assert names(ran.taken) == ["on the way"]
    assert ran.result.warnings == []


def test_every_line_is_handed_on_and_the_log_decides_what_a_sighting_is():
    boards = FakeBoards()

    ran = Survey(boards, during=[("info", {"message": "x"}, "x"), ap_row()], stop_after=2)

    assert [event_type for event_type, _data in ran.taken] == ["info", "ap_found", "info"]
    assert ran.taken[-1] == echo("stopscan")[:2]


def test_a_bluetooth_survey_whose_rows_all_came_at_the_stop_says_so():
    # A build with no screen: the rows arrive in front of the echo of the stop.
    boards = FakeBoards()
    report = ("ble_observation", {"label": "Tracker", "rssi": -60}, "-60 Device: Tracker")
    boards.answers["stopscan"] = [report, report, echo("stopscan"),
                                  ("scan_stopped", {}, STOP_LINE)]

    ran = Survey(boards, mode="bluetooth", stop_after=0)

    assert kinds(ran.taken) == ["ble_observation", "ble_observation"]
    assert (ran.result.state, ran.result.warnings) == ("done", [radio.LATE_ROWS])


def test_rows_that_came_while_listening_leave_no_such_warning():
    boards = FakeBoards()
    report = ("ble_observation", {"label": "Tracker", "rssi": -60}, "-60 Device: Tracker")
    boards.answers["stopscan"] = [report, echo("stopscan"), ("scan_stopped", {}, STOP_LINE)]

    ran = Survey(boards, mode="bluetooth", during=[report], stop_after=1)

    assert ran.result.warnings == []


def test_a_wifi_survey_with_rows_on_the_way_at_the_stop_is_not_called_late():
    boards = FakeBoards()
    boards.answers["stopscan"] = [ap_row(), echo("stopscan"), ("scan_stopped", {}, STOP_LINE)]

    ran = Survey(boards, stop_after=0)

    assert ran.result.warnings == [] and kinds(ran.taken) == ["ap_found"]


def test_a_line_whose_data_is_no_table_is_taken_as_one_with_nothing_in_it():
    boards = FakeBoards()

    ran = Survey(boards, during=[("ap_found", None, "odd"), ("ap_found", ["x"], "odder")],
                 stop_after=2)

    assert ran.taken[:2] == [("ap_found", {}), ("ap_found", {})]


def test_the_survey_stops_watching_when_its_caller_s_code_raises():
    boards = FakeBoards()

    def broken(_event_type, _data):
        raise RuntimeError("the disk is full")

    with pytest.raises(RuntimeError):
        radio.run_survey(boards, BOARD, MODES["wifi"], None, take=broken,
                         on_output=lambda _line: boards.hear("SIM7", *ap_row())
                         if boards.watched() and len(boards.sent) == 1 else None,
                         should_cancel=lambda: False, clock=Clock(), poll_s=0)

    assert boards.watched() == 0
