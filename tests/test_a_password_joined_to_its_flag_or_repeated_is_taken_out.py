"""The activity log masks both spaced and joined password flags only on matching commands.
Elsewhere -p and -s may be ports or indices. Mask whole words repeated anywhere in the run,
ignoring case and quotes, including words withheld because the password's end is unclear.

A flag of a firmware table is read where a person joined its value to it (``join -a 0 -p=x``) as
where they wrote a space. Only in a command that starts with the table entry's own words: ``-p``
and ``-s`` are a port or an index in other commands, and those are kept as typed.

A word that is the same as a password taken out, in the same command or in another line of the
same run, is taken out too, whatever its case and with or without quotes. Only a whole word, and
the password's first word: a part of a word, or a later word of a password with a space in it,
is kept.

A diagnostics report reads commands with ``password_start``, which neither rule changes. What it
found in every line of the tests' lists that holds a word a table's command starts with is kept
in ``tests/fixtures/password_start_kept_answers.json``, by the line's digest, as the code gave it
before these rules.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core import command_secrets
from src.core.command_secrets import (
    REMOVED,
    lines_without_secrets,
    password_start,
    without_secrets,
)
from src.core.redaction import Known, redact
from tests.test_identify_names_every_kept_answer_as_before import digest, kept_texts

REPORT_ANSWERS = json.loads((Path(__file__).parent / "fixtures" /
                             "password_start_kept_answers.json").read_text("utf-8"))
#: Password positions from the firmware tables.
RULES = {
    (("apcred",), None, 2), (("at+cwjap",), None, 2), (("at+cwsap",), None, 2),
    (("attack",), "-g", 2), (("attack",), "-s", 1), (("connect",), None, 2),
    (("crypto", "decrypt_from_file"), None, 3), (("crypto", "encrypt_to_file"), None, 3),
    (("crypto", "type_from_file"), None, 3), (("decrypt",), None, 2), (("encrypt",), None, 2),
    (("join",), "-p", 1), (("saeflood",), None, 1), (("unlock",), None, 1),
    (("wifi", "add"), None, 3), (("wigle", "api"), None, 2),
}


def test_the_tables_are_read_as_before():
    assert command_secrets._rules() == RULES


def test_a_report_finds_a_password_where_it_did_before_in_every_line_of_the_tests():
    found = {digest(text): password_start(text) for lines in kept_texts() for text in lines
             if digest(text) in REPORT_ANSWERS}

    assert len(found) > 150, "the lines were not read"
    assert found == {key: REPORT_ANSWERS[key] for key in found}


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


@pytest.mark.parametrize("command", ["apcred my=net hunter2", "apcred -1=net hunter2"])
def test_a_word_with_an_equals_sign_that_is_no_flag_is_one_word(command):
    # A name may hold an equals sign. Read as two words, it would move where the password is.
    assert without_secrets(command) == (command.replace("hunter2", REMOVED), True)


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


@pytest.mark.parametrize("command, shown", [
    ("apcred hunter2 hunter2", "apcred [removed] [removed]"),
    ("connect HUNTER2 hunter2", "connect [removed] [removed]"),
    ('connect "hunter2" hunter2', "connect [removed] [removed]"),
    ("wifi add hunter2 hunter2", "wifi add [removed] [removed]"),
    ('AT+CWJAP="hunter2","hunter2"', "AT+CWJAP=[removed],[removed]"),
    ('AT+CWJAP="hunter2", "hunter2"', "AT+CWJAP=[removed],[removed]"),
    ("join -a 0 -p 0", "join -a [removed] -p [removed]"),
])
def test_a_word_that_is_the_same_as_the_password_taken_out_is_taken_out_too(command, shown):
    assert without_secrets(command) == (shown, True)


@pytest.mark.parametrize("command, shown", [
    ("apcred Guest hunter2", "apcred Guest [removed]"),
    # The words after the password go only because where it ends cannot be told.
    ('AT+CWSAP="1","hunter2",1,3', 'AT+CWSAP="1",[removed]'),
    ("apcred NET7 hunter2 token another-secret", "apcred NET7 [removed]"),
    ('connect "" ""', 'connect "" [removed]'),
])
def test_a_word_that_is_not_the_password_taken_out_is_kept(command, shown):
    assert without_secrets(command) == (shown, True)


@pytest.mark.parametrize("lines, shown", [
    (["apcred hunter2", "hunter2"], ["apcred [removed]", REMOVED]),
    (["join -a 0 -p hunter2", "ssid -a -n hunter2"],
     ["join -a 0 -p [removed]", "ssid -a -n [removed]"]),
    (["select -a 3", "join -a 3 -p 3"], ["select -a [removed]", "join -a [removed] -p [removed]"]),
    (["join -a 0 -p", "scanall"], ["join -a 0 -p", REMOVED]),
    (["join -a 3 -p hunter2", "channel -s 6"], ["join -a 3 -p [removed]", "channel -s 6"]),
], ids=["a password in the next line", "a password in a later line",
        "a password in a later line that is an index", "a word in the next line",
        "no word the same"])
def test_a_word_of_a_run_that_is_the_same_as_its_password_is_taken_out(lines, shown):
    assert lines_without_secrets(lines) == (shown, True)


def test_a_limit_a_word_that_holds_the_password_among_other_letters_is_kept():
    # Taking a part of a word would show by what is missing what it was.
    assert without_secrets("apcred hunter2-guest hunter2") == (
        "apcred hunter2-guest [removed]", True)


def test_a_limit_a_word_that_is_a_later_word_of_a_password_with_a_space_is_kept():
    assert without_secrets('wifi add home "my home"') == ("wifi add home [removed]", True)


def test_a_limit_a_report_still_shows_a_word_that_is_the_same_as_the_password():
    text = redact("12:00:01 sent to the board: apcred hunter2 hunter2", Known()).text

    assert text.startswith("12:00:01 sent to the board: apcred hunter2 ")
    assert text.count("hunter2") == 1


#: What a person reads of these rules, at the end of Fixed under Unreleased.
CHANGELOG_LINE = (
    "- A password typed straight after its flag with an equals sign, as in "
    "`join -a 0 -p=<password>`, is now left out of the activity log, the audit records, the log "
    "file and a survey's output, as `join -a 0 -p=[removed]`. So is a word of a command, or of "
    "another line of the same run, that is the same as its password, in any case and with or "
    "without quotes, such as a network name used as its own password. It is shown as "
    "`[removed]` too, also where it was only an index or a name. A password joined to its flag "
    "with a colon, the second word of a password that has a space in it, and a password inside "
    "a longer word are still shown. A diagnostics report already left out the first and still "
    "shows the second. The board gets every command as typed.")


def test_the_changelog_says_what_a_record_now_leaves_out_and_what_it_still_shows():
    changelog = (Path(__file__).parent.parent / "CHANGELOG.md").read_text("utf-8")
    unreleased = changelog.split("\n## [")[1]
    fixed = unreleased.split("\n### Fixed\n")[1].split("\n### ")[0]

    assert CHANGELOG_LINE in fixed.splitlines()
