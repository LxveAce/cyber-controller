"""GhostESP's echo of a command the app wrote is told from the board's answer.

GhostESP v2.2.2 prints its prompt with no line end: `ghost> `, or the name a person set and `> `,
the name in colour codes unless colour is off (main/core/commands/cmd_shell.c:150-160). The name
is at most 31 characters (cmd_shell.c:55, 62). The console echoes each byte typed on the same
line and ends it at the line end (main/core/serial_manager.c:937-992). So a command the app
writes comes back as one line, the prompt and the command, and a name the person typed in it
(`beaconadd`, `connect`, `sinkhole add`) must not be read as the board's rows.

The prompt is printed 50 ms after each command (serial_manager.c:964-968, 1007-1011), and what
the board prints later starts on that line, behind the prompt.
"""

from __future__ import annotations

import re

import pytest

from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

COLOUR = "\x1b[38;5;36mghost\x1b[0m> "
AP = "aa:bb:cc:dd:ee:ff"


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def events(proto, lines):
    return [ev for line in lines if (ev := proto.parse_line(line)) is not None]


def noted(*commands: str) -> GhostESPProtocol:
    proto = GhostESPProtocol()
    for command in commands:
        proto.note_command(command)
    return proto


def test_the_echo_of_a_noted_command_is_an_echo_and_nothing_else() -> None:
    proto = noted("beaconadd Handshake found")
    ev = proto.parse_line("ghost> beaconadd Handshake found")
    assert ev is not None
    assert (ev.event_type, ev.data) == ("command_echo", {"command": "beaconadd Handshake found"})


def test_the_echo_behind_a_coloured_prompt_is_an_echo() -> None:
    proto = noted("beaconadd Handshake found")
    ev = proto.parse_line(COLOUR + "beaconadd Handshake found")
    assert (ev.event_type, ev.data) == ("command_echo", {"command": "beaconadd Handshake found"})


def test_the_echo_behind_a_name_the_person_set_is_an_echo() -> None:
    proto = noted("scanap")
    assert proto.parse_line("lab-bench-7> scanap").event_type == "command_echo"
    proto.note_command("scanap")
    assert proto.parse_line("Lab_9> scanap").event_type == "command_echo"
    # `hostname` takes 1 to 31 letters, digits, '_' or '-' (cmd_shell.c:205-211, 602).
    proto.note_command("scanap")
    assert proto.parse_line("b" * 31 + "> scanap").event_type == "command_echo"


def test_the_echo_behind_the_longest_coloured_name_is_an_echo() -> None:
    # The name may be 31 characters; with its colour codes the prompt is longer than any name.
    proto = noted("scanap")
    name = "n" * 31
    ev = proto.parse_line(f"\x1b[38;5;196m{name}\x1b[0m> scanap")
    assert (ev.event_type, ev.data) == ("command_echo", {"command": "scanap"})


def test_the_echo_behind_a_name_of_one_character_is_an_echo() -> None:
    assert noted("scanap").parse_line("g> scanap").event_type == "command_echo"


def test_a_prompt_that_no_board_prints_is_no_echo() -> None:
    proto = noted("scanap")
    assert proto.parse_line("b" * 32 + "> scanap").event_type != "command_echo"
    assert proto.parse_line("lab bench> scanap").event_type != "command_echo"
    assert proto.parse_line("> scanap").event_type != "command_echo"
    assert proto.parse_line("ghost>scanap").event_type != "command_echo"
    assert proto.parse_line("ghost> scanap").event_type == "command_echo"


@pytest.mark.parametrize("name", ["a=b", "lab.bench", "ghost!", "connected_ssid=", "gh:ost"])
def test_a_first_word_the_board_cannot_take_for_its_name_is_no_prompt(name: str) -> None:
    proto = noted("scanap")
    ev = proto.parse_line(f"{name}> scanap")
    assert (ev.event_type, ev.data) == ("info", {"message": f"{name}> scanap"})


@pytest.mark.parametrize("prompt", ["\x1b[31mghost\x1b[0m> ", "\x1b[38;5;1234mghost\x1b[0m> ",
                                    "\x1b[38;5;36mgh ost\x1b[0m> ", "\x1b[0mghost\x1b[38;5;36m> "])
def test_colour_codes_the_board_does_not_print_make_no_prompt(prompt: str) -> None:
    assert noted("scanap").parse_line(prompt + "scanap").event_type != "command_echo"


@pytest.mark.parametrize("prompt", ["\x1b[38;5;0mghost\x1b[0m> ", "\x1b[38;5;255mghost\x1b[0m> ",
                                    "ghost\x1b[0m> ", "\x1b[38;5;36mghost> "])
def test_each_colour_code_of_the_board_may_be_there_or_not(prompt: str) -> None:
    assert noted("scanap").parse_line(prompt + "scanap").event_type == "command_echo"


def test_a_line_of_spaces_gives_nothing() -> None:
    assert GhostESPProtocol().parse_line("     ") is None


def test_a_line_behind_the_prompt_is_read_without_the_spaces_it_begins_with() -> None:
    # A C5 prints an access point's Band line in a call of its own (ap_scan.c:158), so the
    # prompt of a command written between two calls lands in front of its indent.
    ev = GhostESPProtocol().parse_line("ghost>      Band: 5GHz,")
    assert ev.data == {"message": "Band: 5GHz,"}


def test_a_name_of_a_network_behind_fixed_text_is_left_as_the_board_printed_it() -> None:
    # `wifistatus` prints the joined network's name raw behind `connected_ssid=` (cmd_wifi.c:562).
    proto = GhostESPProtocol()
    lines = ["connected_ssid=> Handshake found!", f"AP={AP}", "Pair=M1/M2"]
    found = events(proto, lines)
    assert "handshake_captured" not in [ev.event_type for ev in found]
    assert found[0].data == {"message": "connected_ssid=> Handshake found!"}


def test_the_same_line_of_a_command_not_noted_is_no_echo() -> None:
    ev = GhostESPProtocol().parse_line("ghost> beaconadd Handshake found")
    assert ev is not None and ev.event_type == "info"


def test_the_echo_of_a_command_written_after_a_background_line_is_an_echo() -> None:
    # The prompt is printed once until the next command's line end (serial_manager.c:592-597,
    # 966-978), and the first line a scan prints lands behind it. A command written after that
    # is echoed at the start of a fresh line with no prompt.
    proto = noted("stopscan")
    lines = board("ghost> New Station:\nStation: 12:34:56:78:9A:BC,\n     STA Vendor: Google,\n"
                  "     Associated AP: Cafe,\n     AP BSSID: B4:BF:E9:11:19:AD,\n"
                  "     AP Vendor: Cisco\n")
    assert [ev.event_type for ev in events(proto, lines)] == ["client_found"]
    ev = proto.parse_line("stopscan")
    assert (ev.event_type, ev.data) == ("command_echo", {"command": "stopscan"})
    assert proto.parse_line("a> stopscan").event_type != "command_echo"


def test_a_bare_echo_after_a_probe_line_takes_its_note() -> None:
    proto = noted("stopscan")
    assert proto.parse_line(
        "ghost> Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for x").event_type == "info"
    assert proto.parse_line("stopscan").event_type == "command_echo"
    assert proto.parse_line("zz> stopscan").event_type != "command_echo"
    assert proto.parse_line("stopscan").event_type != "command_echo"


def test_a_bare_line_of_a_command_not_noted_is_no_echo() -> None:
    ev = GhostESPProtocol().parse_line("stopscan")
    assert (ev.event_type, ev.data) == ("info", {"message": "stopscan"})


def test_a_bare_echo_ends_an_open_station() -> None:
    proto = noted("select -a 3")
    lines = board("[0] Station MAC: AA:BB:CC:DD:EE:F0,\n     Station Vendor: Apple,\n"
                  "select -a 3\n"
                  "     Associated AP: Home,\n     AP BSSID: B4:BF:E9:11:19:AD,\n"
                  "     AP Vendor: Espressif\n")
    assert [ev.event_type for ev in events(proto, lines) if ev.event_type != "info"] == [
        "command_echo"]


def test_one_note_is_taken_by_one_echo() -> None:
    proto = noted("scanap")
    assert proto.parse_line("ghost> scanap").event_type == "command_echo"
    assert proto.parse_line("ghost> scanap").event_type != "command_echo"


def test_a_note_taken_back_gives_no_echo() -> None:
    proto = noted("scanap", "scanap")
    proto.forget_command("scanap")
    assert proto.parse_line("ghost> scanap").event_type == "command_echo"
    assert proto.parse_line("ghost> scanap").event_type != "command_echo"


def test_a_note_is_matched_whatever_the_spaces_around_its_words() -> None:
    proto = noted("  beaconadd   Cafe  ")
    assert proto.parse_line("ghost> beaconadd Cafe").event_type == "command_echo"


def test_the_echo_of_a_command_with_spaces_inside_is_an_echo() -> None:
    # The console echoes each byte typed, the spaces as they were written.
    proto = noted("beaconadd   Cafe")
    assert proto.parse_line("ghost> beaconadd   Cafe").event_type == "command_echo"


def test_a_note_written_with_spaces_is_taken_back() -> None:
    proto = noted("  scanap  ")
    proto.forget_command("  scanap  ")
    assert proto.parse_line("ghost> scanap").event_type != "command_echo"


def test_a_note_its_echo_took_is_taken_back_without_harm() -> None:
    # The echo can be read before the write returns; a write that then fails takes its note back.
    proto = noted("scanap")
    assert proto.parse_line("ghost> scanap").event_type == "command_echo"
    proto.forget_command("scanap")
    assert proto.parse_line("ghost> scanap").event_type != "command_echo"


def test_the_newest_eight_notes_are_kept() -> None:
    proto = noted(*[f"select -a {n}" for n in range(9)])
    assert proto.parse_line("ghost> select -a 0").event_type != "command_echo"
    for n in range(1, 9):
        assert proto.parse_line(f"ghost> select -a {n}").event_type == "command_echo"


def test_an_echo_ends_an_open_station() -> None:
    proto = noted("list -s")
    lines = board("[0] Station MAC: AA:BB:CC:DD:EE:F0,\n     Station Vendor: Apple,\n"
                  "ghost> list -s\n"
                  "     Associated AP: Home,\n     AP BSSID: B4:BF:E9:11:19:AD,\n"
                  "     AP Vendor: Espressif\n")
    assert [ev.event_type for ev in events(proto, lines) if ev.event_type != "info"] == [
        "command_echo"]


def test_an_echo_ends_an_open_handshake() -> None:
    proto = noted("scanap")
    lines = ["Handshake found!", "ghost> scanap", f"AP={AP}", "Pair=M1/M2"]
    assert "handshake_captured" not in [ev.event_type for ev in events(proto, lines)]


def test_a_record_the_board_prints_behind_its_prompt_is_read() -> None:
    proto = GhostESPProtocol()
    handshake = events(proto, board(f"{COLOUR}Handshake found!\nAP={AP}\nPair=M1/M2\n"))
    assert [ev.event_type for ev in handshake] == ["handshake_captured"]
    station = events(proto, board("ghost> New Station:\nStation: 12:34:56:78:9A:BC,\n"
                                  "     STA Vendor: Google,\n     Associated AP: Cafe,\n"
                                  "     AP BSSID: B4:BF:E9:11:19:AD,\n     AP Vendor: Cisco\n"))
    assert [ev.event_type for ev in station] == ["client_found"]


def test_the_ingestor_tells_the_parser_what_the_app_writes() -> None:
    ingestor = TargetIngestor(pool=None)
    proto = GhostESPProtocol()
    ingestor._parsers["COM4"] = proto
    take_back = ingestor.note_command_writing("COM4", "beaconadd Handshake found")
    assert take_back is not None
    assert proto.parse_line("ghost> beaconadd Handshake found").event_type == "command_echo"
    ingestor.note_command_writing("COM4", "scanap")()
    assert proto.parse_line("ghost> scanap").event_type != "command_echo"
