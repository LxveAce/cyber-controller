"""Passwords can contain spaces, so redact the entire command suffix and matching whole words
throughout the run. This may hide ordinary words too. Ignore case, surrounding quotes and
whitespace. Preserve the command prefix and split attached values only for recognized
flags. Network names can forge command echoes, so the tests feed bytes through the serial
reader and ingestor without opening a port.
"""
from __future__ import annotations

import pytest

from src.core.command_secrets import REMOVED, lines_without_secrets, without_secrets
from tests.test_recon_a_name_through_the_reader import Board, Survey, row


def test_each_word_of_a_password_with_a_space_is_withheld_on_a_later_line():
    password = "ZXH95KRM3F extra"
    shown, removed = lines_without_secrets([
        f"join -a 4 -p {password}",
        f"ssid -a -n {password.lower()}",
    ])

    assert removed is True
    assert shown == ["join -a 4 -p [removed]", "ssid -a -n [removed] [removed]"]
    assert "extra" not in "\n".join(shown)


def test_a_second_password_in_what_was_cut_is_withheld_on_an_earlier_line():
    shown, removed = lines_without_secrets([
        "ssid -a -n ZXSECOND99",
        "join -a 0 -p ZXFIRST88 --token ZXSECOND99",
    ])

    assert removed is True
    assert shown == ["ssid -a -n [removed]", "join -a 0 -p [removed]"]


@pytest.mark.parametrize("lines, shown", [
    (["join -a 0 -p", "my home", "ssid -a -n home"],
     ["join -a 0 -p", REMOVED, "ssid -a -n [removed]"]),
    (['AT+CWSAP="Guest","my home",1,3', "ssid -a -n home"],
     ['AT+CWSAP="Guest",[removed]', "ssid -a -n [removed]"]),
    (['AT+CWJAP="Guest",', '"my home",1', "ssid -a -n home"],
     ['AT+CWJAP="Guest",[removed]', REMOVED, "ssid -a -n [removed]"]),
    (['wifi add home "my home"'], ["wifi add [removed] [removed]"]),
    (['AT+CWJAP="my home","my home"'], ["AT+CWJAP=[removed],[removed]"]),
], ids=["a line after a bare flag", "a word of an AT argument",
        "an AT argument on the next line", "in its own command",
        "an AT argument with a space, whole"])
def test_a_word_of_what_was_cut_is_withheld_wherever_it_stands_in_the_run(lines, shown):
    assert lines_without_secrets(lines) == (shown, True)


def test_a_cost_each_word_of_a_line_after_a_bare_flag_is_withheld():
    # The next line may be the password, so each of its words is withheld, a flag among them.
    assert lines_without_secrets(["join -a 0 -p", "list -a"]) == (
        ["join [removed] 0 -p", REMOVED], True)


def test_a_cost_a_word_after_a_password_in_its_line_is_withheld_in_the_run():
    assert lines_without_secrets(["link --password hunter2 --retry 3", "select -a 3"]) == (
        ["link --password [removed]", "select -a [removed]"], True)


@pytest.mark.parametrize("command, shown", [
    # The arguments after the password's own are no words of their own: the channel is kept.
    ('AT+CWSAP="1","hunter2",1,3', 'AT+CWSAP="1",[removed]'),
    ("apcred NET7 hunter2 token another-secret", "apcred NET7 [removed]"),
    # An empty password is nothing to look for.
    ('connect "" ""', 'connect "" [removed]'),
    ('AT+CWSAP="NET7","hunter2 with spaces",NET7,NET7', 'AT+CWSAP="NET7",[removed]'),
])
def test_a_word_that_was_not_cut_out_is_kept(command, shown):
    assert lines_without_secrets([command]) == ([shown], True)


def test_a_password_in_another_case_by_unicode_folding_is_withheld():
    password = "ZXSTRASSE99"
    shown, removed = lines_without_secrets([
        f"join -a 0 -p {password}", "ssid -a -n zxstraße99",
    ])

    assert removed is True
    assert shown == ["join -a 0 -p [removed]", "ssid -a -n [removed]"]


def test_white_space_before_an_at_argument_does_not_keep_its_equal_name():
    shown, removed = without_secrets('AT+CWJAP="ZXTAB99",\t"ZXTAB99"')

    assert removed is True
    assert shown == 'AT+CWJAP=[removed],[removed]'


@pytest.mark.parametrize("command", [
    'AT+CWJAP="ZXNB99",\u00a0"ZXNB99"', 'AT+CWJAP="ZXQ99","\tZXQ99"',
    'AT+CWJAP="ZXQ99",\'ZXQ99\t\'', 'AT+CWJAP=\t"ZXK99","ZXK99"',
    'AT+CWJAP="ZXK99" ,"ZXK99"', 'AT+CWJAP=" ZXK99\t","ZXK99"'],
    ids=["a no-break space before it", "a tab inside its quotes", "a tab at its end",
         "a tab before the name", "a no-break space after the name",
         "white space inside the name's quotes"])
def test_white_space_of_any_kind_around_a_password_is_left_aside(command):
    assert without_secrets(command) == ("AT+CWJAP=[removed],[removed]", True)


def test_a_word_left_out_by_its_folded_case_is_shown_as_typed_around_it():
    assert lines_without_secrets(["join -a 0 -p Straße", "ssid -a -n STRASSE Home"]) == (
        ["join -a 0 -p [removed]", "ssid -a -n [removed] Home"], True)


@pytest.mark.parametrize("command", [
    "apcred -x=Guest", "connect -x=Guest", "wifi add -x=Guest", "crypto encrypt_to_file -x=Guest",
    # Flags that another command's entry reads.
    "apcred -s=Guest", "connect -p=Guest", "wifi add -g=Guest"])
def test_a_flag_joined_to_a_value_its_command_does_not_read_keeps_the_line_whole(command):
    # A firmware that reads "apcred <ssid> <pwd>" reads "-x=Guest" as the network's name.
    assert without_secrets(command) == (command, False)


@pytest.mark.parametrize("command, shown", [
    ("join -a 4 -p==ZXVALUE", "join -a 4 -p=[removed]"),
    ("JOIN -A 4 -P=ZXVALUE", "JOIN -A 4 -P=[removed]"),
    ("ATTACK -S=ZXVALUE", "ATTACK -S=[removed]"),
    ("ATTACK -G=Guest ZXVALUE", "ATTACK -G=Guest [removed]"),
    ('AT+CWJAP="Guest","=ZXVALUE"', 'AT+CWJAP="Guest",[removed]'),
    ("apcred =Guest ZXVALUE", "apcred =Guest [removed]"),
    ("join -x=foo -a 0 -p foo", "join -x=[removed] -a 0 -p [removed]"),
])
def test_a_flag_its_command_reads_is_still_read_where_its_value_is_joined(command, shown):
    assert without_secrets(command) == (shown, True)


def test_a_limit_the_value_of_any_joined_flag_is_held_against_a_password_of_the_run():
    assert lines_without_secrets(["join -a 0 -p Guest", "apcred -x=Guest"]) == (
        ["join -a 0 -p [removed]", "apcred -x=[removed]"], True)


@pytest.mark.parametrize("word", ["my=Guest", "-1=Guest"])
def test_a_word_containing_the_password_after_an_equals_sign_is_hidden_whole(word):
    assert lines_without_secrets(["join -a 0 -p Guest", f"ssid -a -n {word}"]) == (
        ["join -a 0 -p [removed]", "ssid -a -n [removed]"], True)


@pytest.mark.parametrize("lines, shown", [
    (["join -a 0 -p join"], ["join -a 0 -p [removed]"]),
    (["JOIN -a 0 -p Join"], ["JOIN -a 0 -p [removed]"]),
    (['AT+CWJAP="AT+CWJAP","AT+CWJAP"'], ["AT+CWJAP=[removed],[removed]"]),
    (["unlock unlock"], ["unlock [removed]"]),
    (["join -a 0 -p wifi", "wifi add Home x"],
     ["join -a 0 -p [removed]", "wifi add Home [removed]"]),
    (["join -a 0 -p add", "wifi add Home x"],
     ["join -a 0 -p [removed]", "wifi add Home [removed]"]),
], ids=["its own name", "in other cases", "an AT command's name", "a command with no flag",
        "a later command's name", "the second word of a later command's name"])
def test_the_name_of_a_command_that_takes_a_password_is_kept(lines, shown):
    # Every such line has the name, so a reader learns nothing from it.
    assert lines_without_secrets(lines) == (shown, True)


@pytest.mark.parametrize("lines, shown", [
    (["join -a 0 -p 0"], ["join -a [removed] -p [removed]"]),
    (["join -a 0 -p ssid", "ssid -a -n Home"], ["join -a 0 -p [removed]", "[removed] -a -n Home"]),
    (["apcred Home Home"], ["apcred [removed] [removed]"]),
    (["join -a 0 -p Home", "wigle Home"], ["join -a 0 -p [removed]", "wigle [removed]"]),
], ids=["a number", "the first word of a command no rule knows", "a network's name",
        "a word after a rule's first word that is not its second"])
def test_a_limit_any_other_word_equal_to_a_password_is_withheld(lines, shown):
    assert lines_without_secrets(lines) == (shown, True)


ENDS = {"LF": b"\n", "CRLF": b"\r\n", "CR": b"\r"}
WHERE = {"first": 1, "middle": 3, "last": 6}
ECHOES = {
    "a flag its command does not read": (b"#apcred -x=Guest", "#apcred -x=Guest"),
    "a password that is its command's name": (b"#join -a 0 -p join", "#join -a 0 -p [removed]"),
}


@pytest.mark.parametrize("echo", ECHOES.values(), ids=ECHOES.keys())
@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
def test_an_echo_a_name_writes_keeps_what_is_no_password(monkeypatch, look, end, echo):
    written, shown = echo
    board = Board(monkeypatch)

    ran = Survey(board, {look: row(end + written + end)})

    assert shown in ran.output


@pytest.mark.parametrize("echo", [written for written, _shown in ECHOES.values()],
                         ids=ECHOES.keys())
def test_the_same_echo_inside_a_scan_row_is_shown_as_the_board_printed_it(monkeypatch, echo):
    board = Board(monkeypatch)

    ran = Survey(board, {2: row(b"Tracker " + echo)})

    assert "-60 Device: Tracker " + echo.decode() in ran.output
