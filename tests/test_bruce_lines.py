"""What the Bruce parser makes of the lines Bruce prints on its serial port.

The lines are the firmware's own print calls filled in (src/core/serialcmds.cpp): a typed line
is echoed as ``COMMAND: <line>``, its output follows, and the prompt ``# `` is printed with no
line end, so from the second command on the prompt is the start of the next line the board
prints.
"""

from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.handshake import detect_firmware
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol
from src.protocols.bruce import BruceProtocol


def _parse(lines):
    parser = BruceProtocol()
    return [parser.parse_line(line) for line in lines]


# The echo, with and without the prompt before it

def test_the_echo_of_the_second_command_arrives_behind_the_prompt():
    first, version, second = _parse(["COMMAND: info", "Bruce v1.17", "# COMMAND: help"])
    assert (first.event_type, first.data["command"]) == ("command", "info")
    assert version.event_type == "info"
    assert (second.event_type, second.data["command"]) == ("command", "help")


def test_the_echo_is_the_same_command_with_or_without_the_prompt():
    plain, behind_prompt = _parse(["COMMAND: storage list /", "# COMMAND: storage list /"])
    assert plain.data["command"] == behind_prompt.data["command"] == "storage list /"


def test_a_result_line_behind_the_prompt_is_a_result():
    true, false = _parse(["# [CLI] Result: TRUE", "# [CLI] Result: FALSE"])
    assert (true.event_type, true.data["success"]) == ("status", True)
    assert (false.event_type, false.data["success"]) == ("status", False)


# The echo of what the app wrote

def test_the_echo_of_a_line_the_app_wrote_is_told():
    parser = BruceProtocol()
    parser.note_command("help")
    assert parser.parse_line("# COMMAND: help").data["noted"] is True


def test_the_echo_of_a_line_nobody_noted_is_not_told():
    parser = BruceProtocol()
    assert "noted" not in parser.parse_line("# COMMAND: help").data
    parser.note_command("info")
    assert "noted" not in parser.parse_line("# COMMAND: help").data


def test_the_first_of_two_echoes_of_a_line_takes_the_note_and_may_not_be_the_boards():
    """A note is used in order: the first echo of the text takes it, whoever printed that echo,
    and the second comes unmarked."""
    parser = BruceProtocol()
    parser.note_command("help")
    assert parser.parse_line("COMMAND: help").data["noted"] is True
    assert "noted" not in parser.parse_line("# COMMAND: help").data


def test_each_note_of_the_same_line_is_for_its_own_echo():
    parser = BruceProtocol()
    parser.note_command("info")
    parser.note_command("info")
    assert parser.parse_line("COMMAND: info").data["noted"] is True
    assert parser.parse_line("# COMMAND: info").data["noted"] is True
    assert "noted" not in parser.parse_line("# COMMAND: info").data


def test_taking_a_note_back_leaves_the_ones_before_it():
    parser = BruceProtocol()
    parser.note_command("info")
    parser.note_command("help")
    parser.note_command("info")
    parser.forget_command("info")
    assert parser.parse_line("COMMAND: help").data["noted"] is True
    assert parser.parse_line("# COMMAND: info").data["noted"] is True
    assert "noted" not in parser.parse_line("# COMMAND: info").data


def test_taking_back_a_line_that_was_not_noted_changes_nothing():
    parser = BruceProtocol()
    parser.note_command("info")
    parser.forget_command("help")
    assert parser.parse_line("COMMAND: info").data["noted"] is True


def test_the_notes_kept_are_the_newest():
    parser = BruceProtocol()
    for number in range(20):
        parser.note_command(f"gpio read {number}")
    assert "noted" not in parser.parse_line("COMMAND: gpio read 0").data
    assert parser.parse_line("COMMAND: gpio read 19").data["noted"] is True


def test_the_ingestor_tells_the_parser_what_it_is_about_to_write_and_takes_it_back():
    ingest = TargetIngestor(TargetPool(EventBus()))
    board = _Board()
    ingest.attach(board, get_protocol("bruce"))
    seen = []
    ingest.add_event_observer(lambda event, port: seen.append(event))

    ingest.note_command_writing(board.port, "help")
    take_back = ingest.note_command_writing(board.port, "info")
    take_back()
    board.feed("COMMAND: help", "COMMAND: info")

    assert [event.data.get("noted") for event in seen] == [True, None]


class _Board:
    """A connection that hands the lines it is given to whoever listens."""
    port = "COM7"

    def __init__(self):
        self._cbs = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        self._cbs.remove(cb)

    def feed(self, *lines):
        for line in lines:
            for cb in list(self._cbs):
                cb(line)


# The prompt is the start of the next line

def test_the_line_after_the_prompt_is_told_from_one_without_it():
    first, version, second = _parse(["COMMAND: info", "Bruce v1.17", "# COMMAND: help"])
    assert "after_prompt" not in first.data
    assert "after_prompt" not in version.data
    assert second.data["after_prompt"] is True


def test_the_prompt_is_taken_off_before_any_rule_is_tried():
    event = BruceProtocol().parse_line("# Bruce v1.17")
    assert event.event_type == "info"
    assert event.data == {"message": "Bruce v1.17", "after_prompt": True}


def test_a_result_behind_the_prompt_says_so():
    event = BruceProtocol().parse_line("# [CLI] Result: TRUE")
    assert event.data == {"success": True, "result": "TRUE", "after_prompt": True}


def test_the_prompt_alone_is_the_prompt():
    for line in ("#", "# ", "#\r\n"):
        event = BruceProtocol().parse_line(line)
        assert (event.event_type, event.data) == ("status", {"prompt": True})


def test_a_hash_that_is_not_followed_by_a_space_is_not_a_prompt():
    for line in ("#COMMAND: help", "#Bruce v1.17", "## COMMAND: help"):
        event = BruceProtocol().parse_line(line)
        assert event.event_type == "info"
        assert event.data == {"message": line}


def test_only_one_prompt_is_taken_off():
    event = BruceProtocol().parse_line("# # COMMAND: help")
    assert event.event_type == "info"
    assert event.data == {"message": "# COMMAND: help", "after_prompt": True}


# The result line is a whole line

def test_a_result_inside_a_longer_line_is_plain_output():
    for line in ("x [CLI] Result: TRUE", "[3] SSID: [CLI] Result: FALSE",
                 "[CLI] Result: TRUE and more", "[CLI] Result: TRUEFALSE",
                 "# x [CLI] Result: TRUE"):
        event = BruceProtocol().parse_line(line)
        assert event.event_type == "info", line
        assert "success" not in event.data


def test_the_result_the_firmware_prints_is_read_with_its_line_end_or_the_prompt_before_it():
    for line, success in (("[CLI] Result: TRUE\r\n", True), ("[CLI] Result: FALSE\n", False),
                          ("# [CLI] Result: TRUE", True)):
        event = BruceProtocol().parse_line(line)
        assert event.event_type == "status"
        assert event.data["success"] is success
        assert event.data["result"] == ("TRUE" if success else "FALSE")


def test_a_result_that_is_neither_true_nor_false_is_plain_output():
    for line in ("[CLI] Result: MAYBE", "[CLI] Result:", "[CLI] Result: true"):
        assert BruceProtocol().parse_line(line).event_type == "info", line


# Bruce is claimed only by a line that begins with its words

def test_the_lines_bruce_prints_about_itself_claim_bruce():
    parser = BruceProtocol()
    for line in ("Bruce v1.17", "Bruce v1.17\r\n", "# Bruce v1.17", "[CLI] Result: TRUE",
                 "[CLI] Result: FALSE", "# [CLI] Result: FALSE"):
        assert parser.identify(line), line


def test_a_word_inside_a_line_claims_nothing():
    parser = BruceProtocol()
    for line in (
        "Wifi: connected",
        "Bruce",
        "Bruce is here",
        "bruce v1.17",
        # karma_attack.cpp prints the probe's name in its line
        "[TIER-1] Launching background portal for Bruce",
        "[3] SSID: Bruce,",
        "x Bruce v1.17",
        "# x Bruce v1.17",
        "# # Bruce v1.17",
        "x [CLI] Result: TRUE",
        "[CLI] Result: TRUE and more",
        "[CLI] Result: MAYBE",
    ):
        assert not parser.identify(line), line


# Each firmware that prints the names of networks, with a network named Bruce in its row
_ROWS_WITH_THE_NAME = {
    "marauder": "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: Bruce 11 04",
    "ghost-esp": "[3] SSID: Bruce,",
    "bw16": "3: Bruce (CH 6, RSSI -40)",
    "bruce": "[TIER-1] Launching background portal for Bruce",
}


def test_a_network_named_after_bruce_does_not_make_a_board_a_bruce_board():
    for firmware, row in _ROWS_WITH_THE_NAME.items():
        assert not BruceProtocol().identify(row), firmware
        assert detect_firmware([row]) != "bruce", firmware


def test_what_bruce_answers_to_help_still_makes_a_board_a_bruce_board():
    assert detect_firmware(["Bruce v1.17", "", "These shell commands are defined internally."]) \
        == "bruce"


# What the prompt takes off, and what the notes hold

def test_the_prompt_takes_off_its_own_two_bytes_and_no_more():
    event = BruceProtocol().parse_line("#   COMMAND: help")
    assert event.event_type == "info"
    assert event.data == {"message": "  COMMAND: help", "after_prompt": True}
    assert not BruceProtocol().identify("#  Bruce v1.17")


def test_the_event_keeps_the_line_as_the_board_printed_it():
    parser = BruceProtocol()
    for line in ("# COMMAND: help", "# [CLI] Result: TRUE", "# Bruce v1.17",
                 "COMMAND: help", "[CLI] Result: FALSE", "Bruce v1.17"):
        assert parser.parse_line(line).raw == line


def test_a_note_is_taken_without_the_line_end_it_was_written_with():
    parser = BruceProtocol()
    parser.note_command("  help \r\n")
    assert parser.parse_line("# COMMAND: help").data["noted"] is True


def test_a_note_of_nothing_is_not_kept():
    parser = BruceProtocol()
    parser.note_command("help")
    for _ in range(10):
        parser.note_command("  \n")
    assert parser.parse_line("# COMMAND: help").data["noted"] is True


def test_the_eight_newest_notes_are_kept():
    parser = BruceProtocol()
    for number in range(9):
        parser.note_command(f"gpio read {number}")
    assert "noted" not in parser.parse_line("COMMAND: gpio read 0").data
    for number in range(1, 9):
        assert parser.parse_line(f"COMMAND: gpio read {number}").data["noted"] is True


def test_a_result_line_has_the_spaces_the_firmware_prints_and_no_others():
    for line in ("[CLI]  Result: TRUE", "[CLI] Result:  TRUE", "[CLI] Result:TRUE",
                 "[CLI]Result: TRUE"):
        assert BruceProtocol().parse_line(line).event_type == "info", line
        assert not BruceProtocol().identify(line), line


def test_a_line_is_stripped_before_it_is_asked_whether_it_is_bruce():
    parser = BruceProtocol()
    for line in ("[CLI] Result: TRUE\r\n", "  Bruce v1.17", "# [CLI] Result: FALSE\n"):
        assert parser.identify(line), line


def test_an_echo_inside_a_longer_line_is_plain_output():
    for line in ("[3] SSID: COMMAND: factory_reset", "x COMMAND: help", "# x COMMAND: help"):
        event = BruceProtocol().parse_line(line)
        assert event.event_type == "info", line
        assert "command" not in event.data


def test_a_note_is_taken_back_by_the_line_as_it_was_written():
    parser = BruceProtocol()
    parser.note_command("help\r\n")
    parser.forget_command("help\r\n")
    assert "noted" not in parser.parse_line("COMMAND: help").data


# What a noted echo, a result line and a second prompt are

def test_a_noted_echo_is_the_whole_command_event():
    parser = BruceProtocol()
    parser.note_command("help")
    event = parser.parse_line("# COMMAND: help")
    assert event.event_type == "command"
    assert event.data == {"command": "help", "noted": True, "after_prompt": True}
    assert event.raw == "# COMMAND: help"

    parser.note_command("storage list /")
    event = parser.parse_line("COMMAND: storage list /")
    assert event.event_type == "command"
    assert event.data == {"command": "storage list /", "noted": True}
    assert event.raw == "COMMAND: storage list /"


def test_a_result_line_missing_its_tag_or_its_word_is_plain_output():
    for line in ("Result: TRUE", "[CLI] TRUE", "TRUE", "FALSE", "[CLI] Result", "[CLI]",
                 "# Result: TRUE", "# [CLI] TRUE", "# TRUE"):
        event = BruceProtocol().parse_line(line)
        assert event.event_type == "info", line
        assert "success" not in event.data
        assert event.data["message"] == line.removeprefix("# ")
        assert not BruceProtocol().identify(line), line


def test_every_line_behind_the_prompt_says_so_as_a_yes():
    for line in ("# [CLI] Result: FALSE", "# Bruce v1.17", "# COMMAND: help"):
        assert BruceProtocol().parse_line(line).data["after_prompt"] is True, line


def test_a_line_with_nothing_in_it_is_no_event():
    parser = BruceProtocol()
    for line in ("", " ", "\r\n", "  \t\n"):
        assert parser.parse_line(line) is None, repr(line)


def test_each_parser_keeps_its_own_notes():
    first, second = BruceProtocol(), BruceProtocol()
    first.note_command("help")
    assert "noted" not in second.parse_line("COMMAND: help").data
    assert first.parse_line("COMMAND: help").data["noted"] is True
    second.note_command("info")
    assert "noted" not in first.parse_line("COMMAND: info").data


def test_one_take_back_gives_up_one_note_of_the_line():
    parser = BruceProtocol()
    parser.note_command("info")
    parser.note_command("info")
    parser.forget_command("info")
    assert parser.parse_line("COMMAND: info").data["noted"] is True
    assert "noted" not in parser.parse_line("# COMMAND: info").data


def test_one_echo_uses_up_one_note_of_the_line():
    parser = BruceProtocol()
    parser.note_command("info")
    parser.note_command("info")
    parser.note_command("help")
    assert parser.parse_line("COMMAND: info").data["noted"] is True
    parser.forget_command("help")
    assert parser.parse_line("# COMMAND: info").data["noted"] is True
    assert "noted" not in parser.parse_line("# COMMAND: info").data
    assert "noted" not in parser.parse_line("# COMMAND: help").data
