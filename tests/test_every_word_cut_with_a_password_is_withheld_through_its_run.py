"""What a record of a run keeps of a word that went out with a password.

A command is cut at its password, and all of it from there to the end goes, because where a
password with a space in it ends cannot be told. Every word of what went, and the whole of it, is
then held against the other words of the command and of every line of the same run: such a word
standing whole elsewhere goes too. That takes out the second word of a password with a space, and
a second password later in the same command, wherever they stand again.

The price: an ordinary word of a password with a space, or a word after a password in its line,
goes wherever it stands whole in that run, and so does each word of a line that came after a bare
password flag.
"""
from __future__ import annotations

import pytest

from src.core.command_secrets import REMOVED, lines_without_secrets, without_secrets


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
], ids=["a line after a bare flag", "a word of an AT argument",
        "an AT argument on the next line", "in its own command"])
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
    "apcred -x=Guest", "connect -x=Guest", "wifi add -x=Guest", "crypto encrypt_to_file -x=Guest"])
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
