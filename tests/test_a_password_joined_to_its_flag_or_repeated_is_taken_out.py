"""A password typed straight after its flag with an equals sign is left out of a command as the
activity log keeps it.

A flag of a firmware table is read where a person joined its value to it (``join -a 0 -p=x``) as
where they wrote a space. Only in a command that starts with the table entry's own words: ``-p``
and ``-s`` are a port or an index in other commands, and those are kept as typed.
"""
from __future__ import annotations

import pytest

from src.core.command_secrets import REMOVED, lines_without_secrets, without_secrets
from src.core.redaction import Known, redact


@pytest.mark.parametrize("command, shown", [
    ("join -a 0 -p=hunter2", "join -a 0 -p=[removed]"),
    ("JOIN -A 0 -P=hunter2", "JOIN -A 0 -P=[removed]"),
    ('join -a 0 -p="my pass"', "join -a 0 -p=[removed]"),
    ("join -a 0 -p='my pass'", "join -a 0 -p=[removed]"),
    ("join -p=hunter2 -a 3", "join -p=[removed]"),
    ("attack -s=hunter2", "attack -s=[removed]"),
    ("attack -g=NET7 hunter2", "attack -g=NET7 [removed]"),
    ("join -a=3 -p hunter2", "join -a=3 -p [removed]"),
    ("link --password=hunter2", "link --password=[removed]"),
])
def test_a_password_joined_to_its_flag_by_an_equals_sign_is_taken_out(command, shown):
    assert without_secrets(command) == (shown, True)


@pytest.mark.parametrize("command", [
    "join -a 0 -p=", "karma -p=3", "led -p=rainbow", "channel -s=6", "select -s=all",
    "portscan -s=ssh", "ssid -a -g=5", "gps -g=fix", "attack -t=deauth", "attack -t deauth -c=6",
    "join -a=3", "stopscan --passive=1", "passive=1",
])
def test_a_flag_joined_to_what_is_no_password_keeps_its_line_whole(command):
    assert without_secrets(command) == (command, False)


@pytest.mark.parametrize("lines, shown", [
    (["join -a 0 -p=", "hunter2"], ["join -a 0 -p=", REMOVED]),
    (["join -a 0 -p=", "scanall"], ["join -a 0 -p=", REMOVED]),
    (["join -a 0 -p=hunter2", "scanall"], ["join -a 0 -p=[removed]", "scanall"]),
], ids=["its password in the next line", "the next line taken as its password",
        "a line after it"])
def test_a_run_with_a_flag_joined_by_an_equals_sign_loses_its_password(lines, shown):
    assert lines_without_secrets(lines) == (shown, True)


def test_a_limit_a_password_joined_to_its_flag_by_a_colon_is_still_shown():
    # No firmware table writes a flag joined by a colon, so none is read so.
    assert without_secrets("join -a 0 -p:hunter2") == ("join -a 0 -p:hunter2", False)


def test_a_report_takes_out_a_password_joined_to_its_flag():
    text = redact("12:00:01 sent to the board: join -a 0 -p=hunter2", Known()).text

    assert "hunter2" not in text and text.startswith("12:00:01 sent to the board: join -a 0 -p=")

