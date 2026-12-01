"""What STOP ALL says of a Flipper whose port printed a line after its presses, or none.

The app does not take any such line as a stop: a device in a Sub-GHz chat with the Flipper can
send a line that looks the same, and the Flipper prints it as it came. So the words say what the
line means when a Flipper prints it, that whether the Flipper stopped is not known, and what the
app knows of what its connection runs. The line itself goes beside the words and never into them,
because the firmware's own lines hold the word that the words must not say.
"""
from __future__ import annotations

import itertools

import pytest

from src.protocols import flipper
from tests.test_flipper_stop_lines import LINES
from tests.test_stop_all_reaches_a_flipper import says_it_stopped

PORT = "COM8"

#: What E3ic's words say of Ctrl+C, an app, the nfc shell and a chat, from "Ctrl+C ends a
#: command" on.
ABOUT_CTRL_C = (
    "Ctrl+C ends a command running at its command line, such as subghz rx, rfid emulate or ir "
    "rx. It does not close an app open on the Flipper, and it does not leave the nfc shell. To "
    "leave an app, press Back on the Flipper. In a Sub-GHz chat the Flipper sends its leave "
    "message before it stops.")

NOTHING_SENT = ("Nothing the app sent it on this connection is a command the app knows to print "
                "what other devices send.")
NOT_KNOWN = ("The app cannot tell whether something on it prints what other devices send now, "
             "such as a Sub-GHz chat.")


def a_line_was_read(meaning: str, air: str) -> str:
    return flipper.STOP_ALL_PRINTED.format(port=PORT, meaning=meaning, air=air)


def test_the_words_for_a_line_read_are_the_words_of_the_settled_text():
    assert a_line_was_read("its Sub-GHz receive ends", NOTHING_SENT) == (
        "Ctrl+C went to COM8 three times. Then its port printed the line a Flipper prints when "
        "its Sub-GHz receive ends. Whether the Flipper stopped is not known. A device in a "
        "Sub-GHz chat with it can send a line that looks the same. " + NOTHING_SENT + " "
        + ABOUT_CTRL_C)


def test_the_words_for_no_line_read_are_the_words_of_the_settled_text():
    assert flipper.STOP_ALL_PRINTED_NOTHING.format(port=PORT, n=2.0) == (
        "Ctrl+C went to COM8 three times. Whether the Flipper stopped is not known. Within 2.0 "
        "seconds its port printed none of the lines a Flipper prints when a command ends or its "
        "prompt takes a press. " + ABOUT_CTRL_C)


def test_the_two_sentences_about_what_the_connection_runs_are_the_settled_text():
    assert flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR == NOTHING_SENT
    assert flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR == NOT_KNOWN


@pytest.mark.parametrize("words", [
    flipper.STOP_ALL_SENT, flipper.STOP_ALL_PRINTED, flipper.STOP_ALL_PRINTED_NOTHING])
def test_every_set_of_words_ends_in_what_ctrl_c_does_and_does_not_do(words):
    assert words.endswith(ABOUT_CTRL_C)


def test_the_words_the_app_already_says_are_as_they_were():
    assert flipper.STOP_ALL_SENT == (
        "Ctrl+C went to {port} three times. Whether the Flipper stopped is not known: the app "
        "does not read its answer. " + ABOUT_CTRL_C)


@pytest.mark.parametrize(("meaning", "air"), itertools.product(
    sorted({meaning for _line, meaning in LINES}), [NOTHING_SENT, NOT_KNOWN]))
def test_no_words_for_a_line_read_say_the_flipper_stopped(meaning, air):
    words = a_line_was_read(meaning, air)
    assert not says_it_stopped({"status": "sent", "detail": words})
    assert words.count("stopped") == 1 and "Whether the Flipper stopped is not known." in words


def test_no_words_for_no_line_read_say_the_flipper_stopped():
    words = flipper.STOP_ALL_PRINTED_NOTHING.format(port=PORT, n=2.0)
    assert not says_it_stopped({"status": "sent", "detail": words})


@pytest.mark.parametrize("words", [
    flipper.STOP_ALL_PRINTED, flipper.STOP_ALL_PRINTED_NOTHING,
    flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR, flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR])
def test_the_words_hold_no_line_a_flipper_prints_and_no_word_of_failure(words):
    for line, _meaning in LINES:
        assert flipper.without_colour(line).strip() not in words
    for word in ("failed", "nothing was written", "not sent", "ended it", "—", "  "):
        assert word not in words


def test_each_meaning_reads_after_the_words_that_name_it():
    for _line, meaning in LINES:
        assert meaning.startswith("its ")
        sentence = a_line_was_read(meaning, NOT_KNOWN)
        assert f"prints when {meaning}. Whether" in sentence
