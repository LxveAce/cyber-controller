"""Bruce echoes commands before their output (src/core/serialcmds.cpp). Its prompt has no
line ending, so it prefixes the next line the board prints.
"""

from __future__ import annotations

from src.protocols.bruce import BruceProtocol


def _parse(lines):
    parser = BruceProtocol()
    return [parser.parse_line(line) for line in lines]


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
