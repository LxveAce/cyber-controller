"""The test controls the clock and the arrival time of each line. AIR models LxveOS, where nearby
devices can supply a whole reply. It tracks outstanding questions but leaves their answers
uncertain. AIR counts the beacon as stopped on a reply. The stricter table counts the write
because the beacon itself could print the reply.
"""
from __future__ import annotations

import threading
from dataclasses import replace

import pytest

from src.core.hearing import Hearing, Hears, Standing, Stop, standing_of

BEACON, KEYS, SNIFF, BEFORE = "the beacon", "the keys", "the sniffer", "what ran before"
TABLE = Hears(
    questions={("ask",): "said", ("tell", "me"): "said", ("count",): "number"},
    stops={("halt",): Stop(frozenset({BEACON}), by_writing=True),
           ("drop", "keys"): Stop(frozenset({KEYS}), by_writing=False)},
    from_air=frozenset({BEACON}), starts={}, at_connect="",
    quiet_s=1.0, wait_s=1.5, air_writes=False)
#: A firmware that stops everything for every stop it reads, and whose commands start sniffers.
WRITTEN = replace(
    TABLE, stops={("off",): Stop(frozenset({SNIFF, BEFORE}), by_writing=True),
                  ("halt",): Stop(frozenset({BEACON}), by_writing=True)},
    from_air=frozenset({BEACON, SNIFF, BEFORE}), starts={("sniff",): SNIFF})
#: The same firmware, answering on the line on which it prints what other devices send.
AIR = replace(TABLE, stops={**TABLE.stops, ("halt",): Stop(frozenset({BEACON}), by_writing=False)},
              air_writes=True)
#: A firmware whose `reboot` restarts the board once it is written.
RESTARTS = replace(WRITTEN, restarts=frozenset({("reboot",)}))
#: The first lines an ESP32's boot ROM prints as the chip starts: a classic ESP32's, then an
#: ESP32-S2's (arduino-esp32 2.0.11, libraries/WiFi/examples/WPS/README.md:11-13 and
#: FTM/FTM_Initiator/README.md:67-69).
ROM_LINES = ["ets Jun  8 2016 00:22:57",
             "rst:0x10 (RTCWDT_RTC_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)",
             "ESP-ROM:esp32s2-rc4-20191025", "rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)"]


class Clock:
    """The record's clock, handed in. It moves only when a test moves it."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Bytes:
    """When the connection last brought bytes, handed in."""

    def __init__(self, at: float | None = None) -> None:
        self.at = at

    def __call__(self) -> float | None:
        return self.at


def record(table: Hears | None = TABLE, *, running=(), stamp: Bytes | None = None):
    """A record of a connection that opened long ago, on a clock that stands still."""
    clock = Clock(0.0)
    hearing = Hearing(table, clock)
    hearing.seed(running, stamp or Bytes())
    clock.now = 100.0
    return hearing, clock


def ask(hearing: Hearing, line: str) -> None:
    hearing.note(line, line.split())


def heard(hearing: Hearing, clock: Clock, at: float) -> None:
    """Record a line at the given time without advancing the clock."""
    now, clock.now = clock.now, at
    hearing.heard("AP: Home")
    clock.now = now


def doubt(hearing: Hearing, clock: Clock, kind: str = "said", after: float = 0.1):
    return hearing.doubt(kind, clock.now + after)


@pytest.mark.parametrize("before, why", [
    (0.2, Standing.PRINTING), (0.99, Standing.PRINTING), (1.0, Standing.TAKEN),
    (1.1, Standing.TAKEN)])
def test_bytes_with_no_line_end_before_a_question_make_its_answer_printing(before, why):
    stamp = Bytes()
    hearing, clock = record(stamp=stamp)
    stamp.at = clock.now - before
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) == why


def test_with_no_stamp_a_line_read_counts_as_heard():
    hearing, clock = record()
    heard(hearing, clock, clock.now - 0.2)
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"printing": True}}


def test_the_later_of_the_stamp_and_the_last_line_read_counts():
    stamp = Bytes(98.0)
    hearing, clock = record(stamp=stamp)
    heard(hearing, clock, clock.now - 0.5)
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) is Standing.PRINTING
    heard(hearing, clock, 98.0)
    stamp.at = clock.now - 0.5
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) is Standing.PRINTING


def test_a_line_that_answers_is_heard_in_the_same_step():
    hearing, clock = record()
    assert hearing.doubt("said", clock.now) is None
    clock.now += 0.2
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"printing": True}}


def test_a_line_read_at_the_very_moment_of_its_question_answers_it():
    """A question and its immediate reply can fall within one clock tick."""
    hearing, clock = record()
    ask(hearing, "ask")
    assert hearing.doubt("said", clock.now) == {"answer": {}}


def test_a_question_written_after_the_line_was_read_is_not_its_question():
    hearing, clock = record()
    ask(hearing, "ask")
    assert hearing.doubt("said", clock.now - 0.1) is None
    assert doubt(hearing, clock) == {"answer": {}}, "it is still out for its own answer"


def test_the_connection_s_start_counts_as_heard():
    clock = Clock(100.0)
    hearing = Hearing(TABLE, clock)
    hearing.seed((), Bytes())
    clock.now += 0.99
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) is Standing.PRINTING
    clock.now += 1.6
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) is Standing.TAKEN


def test_a_line_of_a_kind_nobody_asked_about_changes_nothing():
    hearing, clock = record()
    assert doubt(hearing, clock) is None
    clock.now += 5.0
    ask(hearing, "count")
    assert doubt(hearing, clock, "said") is None
    assert doubt(hearing, clock, "number") == {"answer": {}}


@pytest.mark.parametrize("line", ["ask", "ask me", "tell me", "tell me now"])
def test_each_question_of_the_table_is_asked_by_its_first_words(line):
    hearing, clock = record()
    ask(hearing, line)
    assert doubt(hearing, clock) == {"answer": {}}


@pytest.mark.parametrize("line", ["asked", "tell", "Ask", "me ask", "", "tell them"])
def test_a_line_that_does_not_begin_with_a_question_asks_nothing(line):
    hearing, clock = record()
    ask(hearing, line)
    assert doubt(hearing, clock) is None


def test_a_line_two_questions_begin_asks_the_longer_whatever_the_table_s_order():
    hearing, clock = record(replace(TABLE, questions={("tell",): "said", ("tell", "me"): "number"}))
    ask(hearing, "tell me now")
    assert doubt(hearing, clock, "said") is None
    assert doubt(hearing, clock, "number") == {"answer": {}}


def test_the_questions_out_are_kept_only_for_their_wait():
    hearing, clock = record()
    for _never_answered in range(1000):
        clock.now += 2.0
        ask(hearing, "ask")
    assert len(hearing._asked) == 1


def test_a_line_after_the_wait_answers_nothing():
    hearing, clock = record()
    ask(hearing, "ask")
    assert doubt(hearing, clock, after=1.5) == {"answer": {}}
    ask(hearing, "ask")
    assert doubt(hearing, clock, after=1.51) is None


def test_a_question_taken_back_makes_no_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    hearing.forget("ask")
    assert doubt(hearing, clock) is None


def test_one_question_takes_one_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}
    assert doubt(hearing, clock) is None


def test_an_answer_uses_up_the_newest_question_of_its_kind():
    hearing, clock = record(AIR)
    heard(hearing, clock, clock.now)
    ask(hearing, "ask")
    clock.now += 1.0
    ask(hearing, "tell me")
    assert doubt(hearing, clock) == {"answer": {}}
    assert doubt(hearing, clock) == {"answer": {"printing": True}}, "the first came right after"


def test_a_question_asked_again_while_it_is_out_takes_no_answer_at_all():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 1.0
    ask(hearing, "ask me")
    for _board_and_name in range(3):
        assert doubt(hearing, clock) is None, "no line can be told the answer to either"
    clock.now += 1.6
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}, "both waits over: a question of its own"


def test_a_question_asked_again_after_the_first_was_answered_takes_its_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"printing": True}}, "the first one's answer"


def test_a_question_asked_again_after_the_first_one_s_wait_takes_its_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 1.51
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}
    assert doubt(hearing, clock) is None


def test_a_question_asked_again_at_the_end_of_the_first_one_s_wait_takes_no_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 1.5
    ask(hearing, "ask")
    assert doubt(hearing, clock) is None


def test_two_questions_of_other_words_answered_by_one_kind_take_an_answer_each_where_air_writes():
    hearing, clock = record(AIR)
    ask(hearing, "ask")
    ask(hearing, "tell me")
    assert doubt(hearing, clock) == {"answer": {}}
    assert doubt(hearing, clock) == {"answer": {}}
    assert doubt(hearing, clock) is None


def test_two_questions_of_one_kind_out_at_once_take_no_answer_whatever_their_words():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 0.2
    ask(hearing, "tell me")
    assert doubt(hearing, clock, after=0.1) is None, "the board's answer to the first"
    assert doubt(hearing, clock, after=0.2) is None, "a name's line after it"


def test_a_question_of_a_kind_whose_other_question_s_wait_is_over_takes_its_answer():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 1.51
    ask(hearing, "tell me")
    assert doubt(hearing, clock) == {"answer": {}}


def test_a_second_question_not_written_after_all_still_leaves_the_first_unanswered():
    hearing, clock = record()
    ask(hearing, "ask")
    ask(hearing, "ask")
    hearing.forget("ask")
    assert doubt(hearing, clock) is None


def test_a_stop_sent_again_while_the_first_is_out_ends_nothing_by_its_answer():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    ask(hearing, "halt")
    assert doubt(hearing, clock, "halt") is None
    assert hearing.prints_from_air() is None
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEACON]}}, "written"


def test_a_run_of_questions_that_began_quiet_is_quiet():
    hearing, clock = record(AIR)
    ask(hearing, "ask")
    heard(hearing, clock, clock.now + 0.1)
    clock.now += 0.2
    ask(hearing, "count")
    heard(hearing, clock, clock.now + 0.1)
    clock.now += 0.2
    ask(hearing, "halt")
    assert doubt(hearing, clock, "number") == {"answer": {}}
    assert doubt(hearing, clock, "halt") == {"answer": {"stopped": [BEACON]}}


def test_anything_else_sent_in_a_run_of_questions_ends_it():
    hearing, clock = record(AIR)
    ask(hearing, "ask")
    ask(hearing, "scan")
    heard(hearing, clock, clock.now)
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_a_run_ends_with_the_wait_of_its_last_question():
    hearing, clock = record(AIR)
    ask(hearing, "ask")
    clock.now += 1.5
    heard(hearing, clock, clock.now)
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {}}
    clock.now += 1.51
    heard(hearing, clock, clock.now)
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_a_question_taken_back_ends_a_run():
    hearing, clock = record(AIR)
    ask(hearing, "ask")
    hearing.forget("ask")
    heard(hearing, clock, clock.now)
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_a_question_asked_while_the_board_printed_starts_no_run():
    hearing, clock = record(AIR)
    heard(hearing, clock, clock.now)
    ask(hearing, "ask")
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_a_question_after_the_board_printed_is_printing_in_a_chain_of_questions():
    stamp = Bytes()
    hearing, clock = record(stamp=stamp)
    ask(hearing, "ask")
    stamp.at = clock.now + 1.2
    clock.now += 1.3
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_a_line_read_between_two_questions_makes_the_second_printing():
    hearing, clock = record()
    ask(hearing, "ask")
    heard(hearing, clock, clock.now + 0.5)
    clock.now += 1.0
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_questions_that_keep_each_other_in_their_waits_are_printing_while_the_board_prints():
    hearing, clock = record()
    for line in ["ask", "count"] * 5:
        ask(hearing, line)
        heard(hearing, clock, clock.now + 0.5)
        clock.now += 1.0
    ask(hearing, "ask")
    assert standing_of(doubt(hearing, clock)) is Standing.PRINTING


@pytest.mark.parametrize("after, why", [(1.3, Standing.PRINTING), (1.5, Standing.PRINTING),
                                        (1.6, Standing.TAKEN)])
def test_a_question_inside_another_s_wait_is_printing_when_the_board_printed_since_it(after,
                                                                                      why):
    hearing, clock = record()
    ask(hearing, "ask")
    heard(hearing, clock, clock.now + 0.2)
    clock.now += after
    ask(hearing, "count")
    assert standing_of(doubt(hearing, clock, "number")) == why, "quiet for over 1 s each time"


def test_a_line_read_at_the_very_moment_of_a_question_counts_as_printed_since_it():
    """The clock may give an immediate reply the same timestamp as the question."""
    hearing, clock = record()
    ask(hearing, "ask")
    heard(hearing, clock, clock.now)
    clock.now += 1.1
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {"printing": True}}


def test_questions_on_a_quiet_line_are_each_quiet_inside_the_others_waits():
    hearing, clock = record()
    ask(hearing, "ask")
    clock.now += 0.2
    ask(hearing, "count")
    assert doubt(hearing, clock, "number") == {"answer": {}}


def test_a_thing_seen_to_start_that_prints_from_the_air_doubts_every_answer():
    hearing, clock = record()
    hearing.started(BEACON)
    ask(hearing, "ask")
    fields = doubt(hearing, clock)
    assert fields == {"answer": {}, "air": [BEACON]} and standing_of(fields) is Standing.AIR
    assert hearing.prints_from_air() == (BEACON,)


def test_a_thing_that_prints_nothing_from_the_air_doubts_nothing():
    hearing, clock = record()
    hearing.started(KEYS)
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}
    assert hearing.prints_from_air() == ()


def test_what_the_app_knew_to_run_before_the_connection_is_seeded_and_not_named():
    hearing, clock = record(running=(KEYS, BEACON, BEACON))
    assert hearing.prints_from_air() is None, "the board has not shown it on this connection"
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}
    hearing.started(BEACON)
    assert hearing.prints_from_air() == (BEACON,)


def test_the_app_s_stop_sent_before_the_question_lets_its_answer_count_where_air_writes():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEACON]}}
    assert hearing.prints_from_air() is None, "an unanswered stop ends nothing"


def test_the_board_s_answer_to_a_stop_ends_its_things_for_the_questions_after_it():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    assert doubt(hearing, clock, "halt") == {"answer": {"stopped": [BEACON]}}
    assert hearing.prints_from_air() == ()
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEACON]}}


def test_a_stop_sent_after_the_question_is_not_with_its_answer():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "ask")
    ask(hearing, "halt")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}


def test_a_start_after_the_question_doubts_its_answer_whatever_was_stopped():
    hearing, clock = record()
    ask(hearing, "halt")
    ask(hearing, "ask")
    hearing.started(BEACON)
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}
    hearing, clock = record()
    ask(hearing, "ask")
    hearing.started(BEACON)
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}


def test_a_start_after_its_stop_takes_it_out_of_the_stops():
    hearing, clock = record(AIR)
    ask(hearing, "drop keys")
    ask(hearing, "halt")
    hearing.started(KEYS)
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEACON]}}


def test_an_answer_to_the_stop_that_is_not_taken_ends_nothing():
    hearing, clock = record(AIR, running=(BEACON,))
    heard(hearing, clock, clock.now)
    ask(hearing, "halt")
    assert standing_of(doubt(hearing, clock, "halt")) is Standing.PRINTING
    assert hearing.prints_from_air() is None


def test_an_answer_to_another_stop_ends_nothing_that_runs():
    hearing, clock = record(running=(BEACON,))
    ask(hearing, "drop keys")
    assert doubt(hearing, clock, "drop keys") == {"answer": {"stopped": [KEYS]}, "air": [BEACON]}
    assert hearing.prints_from_air() is None


def test_a_stop_taken_back_is_not_among_the_stops():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    ask(hearing, "halt")
    hearing.forget("halt")
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEACON]}}, "the first was written"
    hearing.forget("halt")
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}


def test_a_thing_a_written_command_starts_doubts_every_answer_and_is_named_once_shown():
    hearing, clock = record(WRITTEN)
    ask(hearing, "sniff -c 6")
    assert hearing.prints_from_air() is None, "the board may have refused it"
    ask(hearing, "ask")
    fields = doubt(hearing, clock)
    assert fields == {"answer": {}, "air": [SNIFF]} and standing_of(fields) is Standing.AIR
    hearing.started(SNIFF)
    assert hearing.prints_from_air() == (SNIFF,)


def test_a_written_start_is_another_line_in_a_run_of_questions():
    hearing, clock = record(WRITTEN)
    ask(hearing, "ask")
    ask(hearing, "sniff")
    heard(hearing, clock, clock.now)
    ask(hearing, "count")
    assert doubt(hearing, clock, "number")["answer"] == {"printing": True}


def test_a_written_start_after_its_stop_takes_it_out_of_the_stops():
    hearing, clock = record(WRITTEN)
    ask(hearing, "off")
    ask(hearing, "sniff")
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [BEFORE]}, "air": [SNIFF]}


def test_a_start_not_written_after_all_still_counts():
    hearing, clock = record(WRITTEN)
    ask(hearing, "sniff")
    hearing.forget("sniff")
    assert hearing.prints_from_air() is None
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [SNIFF]}


def test_what_the_table_takes_to_run_at_connect_doubts_every_answer():
    hearing, clock = record(replace(WRITTEN, at_connect=BEFORE), running=(BEACON,))
    assert hearing.prints_from_air() is None
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON, BEFORE]}


def test_a_stop_that_ends_by_being_written_ends_at_once():
    hearing, clock = record(replace(WRITTEN, at_connect=BEFORE))
    ask(hearing, "sniff")
    ask(hearing, "off")
    assert hearing.prints_from_air() == ()
    ask(hearing, "ask")
    fields = doubt(hearing, clock)
    assert fields == {"answer": {"stopped": [SNIFF, BEFORE]}}
    assert standing_of(fields) is Standing.TAKEN


def test_the_answer_to_a_stop_that_ends_by_being_written_is_never_doubted():
    hearing, clock = record(WRITTEN, running=(BEACON,))
    ask(hearing, "sniff")
    heard(hearing, clock, clock.now)
    ask(hearing, "off")
    assert doubt(hearing, clock, "off") == {"answer": {"stopped": [SNIFF, BEFORE]}}
    assert hearing.prints_from_air() is None, "it ends only what it ends"


def test_a_stop_that_ends_by_being_written_taken_back_ends_nothing():
    hearing, clock = record(replace(WRITTEN, at_connect=BEFORE))
    ask(hearing, "sniff")
    ask(hearing, "off")
    hearing.forget("off")
    assert hearing.prints_from_air() is None
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEFORE, SNIFF]}


def test_the_table_says_which_line_stops_each_thing():
    assert WRITTEN.stop_lines == {SNIFF: "off", BEFORE: "off", BEACON: "halt"}
    assert TABLE.stop_lines == {BEACON: "halt", KEYS: "drop keys"}


def test_a_note_whose_answer_was_read_cannot_be_taken_back():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    assert doubt(hearing, clock, "halt") == {"answer": {"stopped": [BEACON]}}
    hearing.forget("halt")
    assert hearing.prints_from_air() == (), "what its answer ended stays ended"


def test_the_names_a_stop_ended_come_in_their_sorted_order():
    names = [f"thing {letter}" for letter in "hgfedcba"]
    hearing, clock = record(replace(AIR, stops={("halt",): Stop(frozenset(names), False)},
                                    from_air=frozenset(names)), running=names)
    ask(hearing, "halt")
    assert doubt(hearing, clock, "halt") == {"answer": {"stopped": sorted(names)}}


def test_a_note_taken_back_is_the_newest_of_its_own_line():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    ask(hearing, "ask")
    hearing.forget("halt")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}


def test_an_answer_to_the_stop_doubted_by_a_start_after_it_ends_nothing():
    hearing, clock = record(AIR, running=(BEACON,))
    ask(hearing, "halt")
    hearing.started(BEACON)
    assert doubt(hearing, clock, "halt") == {"answer": {}, "air": [BEACON]}
    assert hearing.prints_from_air() == (BEACON,)


@pytest.mark.parametrize("stops, line, names", [
    ({("halt",): Stop(frozenset({BEACON}), by_writing=False)}, "halt", BEACON),
    ({("drop", "keys"): Stop(frozenset({KEYS}), by_writing=False),
      ("halt", "all"): Stop(frozenset({KEYS, BEACON, SNIFF}), by_writing=False)},
     "halt all", f"{BEACON}, {SNIFF}")])
def test_a_table_the_air_cannot_write_with_a_stop_its_thing_could_answer_is_refused(stops, line,
                                                                                    names):
    with pytest.raises(ValueError) as refused:
        replace(TABLE, stops=stops, from_air=frozenset({BEACON, SNIFF}))
    assert str(refused.value) == (
        f"The stop '{line}' ends, by the board's answer, what prints what other devices send "
        f"({names}), which could print that answer itself. On a table whose answer the air "
        f"cannot write, such a stop has to end it by being written.")


def test_such_a_stop_is_kept_where_the_air_writes_or_where_it_ends_by_writing():
    assert AIR.stops[("halt",)] == Stop(frozenset({BEACON}), by_writing=False)
    assert TABLE.stops[("halt",)] == Stop(frozenset({BEACON}), by_writing=True)
    assert TABLE.stops[("drop", "keys")] == Stop(frozenset({KEYS}), by_writing=False)


def test_a_stop_that_ends_by_its_answer_is_not_among_the_stops_until_then():
    hearing, clock = record()
    ask(hearing, "drop keys")
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}}


def test_a_start_seen_before_the_stop_s_answer_leaves_its_thing_unstopped_by_it():
    hearing, clock = record()
    ask(hearing, "drop keys")
    hearing.started(KEYS)
    assert doubt(hearing, clock, "drop keys") == {"answer": {}}


def test_a_stop_of_a_thing_that_prints_nothing_from_the_air_may_end_by_its_answer():
    hearing, clock = record()
    ask(hearing, "drop keys")
    assert doubt(hearing, clock, "drop keys") == {"answer": {"stopped": [KEYS]}}
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {"stopped": [KEYS]}}


def test_what_the_board_showed_start_is_named_beside_what_it_did_not_show():
    hearing, clock = record(WRITTEN, running=(BEACON,))
    hearing.started(SNIFF)
    assert hearing.prints_from_air() == (SNIFF,)
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON, SNIFF]}


def test_a_thing_ended_and_started_again_by_the_app_s_write_alone_is_not_named():
    hearing, _clock = record(WRITTEN)
    hearing.started(SNIFF)
    ask(hearing, "off")
    assert hearing.prints_from_air() == ()
    ask(hearing, "sniff")
    assert hearing.prints_from_air() is None


def test_a_thing_the_board_showed_whose_written_stop_is_taken_back_is_not_named():
    hearing, _clock = record(WRITTEN)
    hearing.started(SNIFF)
    ask(hearing, "off")
    hearing.forget("off")
    assert hearing.prints_from_air() is None


@pytest.mark.parametrize("line", ["reboot", "reboot now"])
def test_a_command_that_restarts_the_board_unnames_what_it_showed(line):
    hearing, clock = record(RESTARTS)
    hearing.started(BEACON)
    ask(hearing, line)
    assert hearing.prints_from_air() is None
    hearing.forget(line)
    assert hearing.prints_from_air() is None, "a restart is not taken back"
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}, "no less careful"
    hearing.started(BEACON)
    assert hearing.prints_from_air() == (BEACON,), "shown again after it"


@pytest.mark.parametrize("line", ["rebooted", "Reboot", "now reboot", "ask"])
def test_a_line_that_does_not_begin_with_a_restart_unnames_nothing(line):
    hearing, _clock = record(RESTARTS)
    hearing.started(BEACON)
    ask(hearing, line)
    assert hearing.prints_from_air() == (BEACON,)


def test_a_table_that_names_no_restart_restarts_on_no_line():
    hearing, _clock = record(WRITTEN)
    hearing.started(BEACON)
    ask(hearing, "reboot")
    assert hearing.prints_from_air() == (BEACON,)


@pytest.mark.parametrize("line", ROM_LINES)
def test_a_line_of_the_boot_rom_unnames_what_the_board_showed(line):
    hearing, clock = record(WRITTEN)
    hearing.started(BEACON)
    hearing.heard(line)
    assert hearing.prints_from_air() is None
    clock.now += 5.0
    ask(hearing, "ask")
    assert doubt(hearing, clock) == {"answer": {}, "air": [BEACON]}, "no less careful"
    hearing.started(BEACON)
    assert hearing.prints_from_air() == (BEACON,), "shown again after it"


@pytest.mark.parametrize("line", [
    "AP: rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)", " ets Jun  8 2016 00:22:57",
    "said ESP-ROM:esp32s3-20210327", "rst:0x1", "rst: 0x1 (POWERON)", "ets Jun 8",
    "ESP-ROM:", "esp-rom:esp32s3-20210327", "ets jun  8 2016 00:22:57", "RST:0x1 (POWERON)"])
def test_the_boot_rom_s_words_anywhere_but_at_a_line_s_start_unname_nothing(line):
    hearing, _clock = record(WRITTEN)
    hearing.started(BEACON)
    hearing.heard(line)
    assert hearing.prints_from_air() == (BEACON,)


def test_a_restart_with_nothing_known_to_run_leaves_nothing_known_to_run():
    hearing, _clock = record(RESTARTS)
    hearing.heard(ROM_LINES[1])
    ask(hearing, "reboot")
    assert hearing.prints_from_air() == ()


def test_a_record_with_no_table_asks_nothing_and_proves_nothing():
    hearing, clock = record(None, running=(BEACON,))
    for line in ("ask", "halt", "count"):
        ask(hearing, line)
    hearing.started(BEACON)
    for kind in ("said", "halt", "number"):
        assert doubt(hearing, clock, kind) is None
    assert hearing.prints_from_air() is None, "not known, which is not nothing"


class _Held:
    """The record's lock, held by the test, which says when a call asks for it."""

    def __init__(self, asked: threading.Event) -> None:
        self.lock, self.asked, self.was_asked = threading.Lock(), asked, False

    def __enter__(self):
        self.was_asked = True
        self.asked.set()
        self.lock.acquire()

    def __exit__(self, *_exc):
        self.lock.release()
        return False


@pytest.mark.parametrize("call", [
    lambda hearing: hearing.seed((BEACON,), Bytes()),
    lambda hearing: hearing.note("ask", ["ask"]),
    lambda hearing: hearing.forget("ask"),
    lambda hearing: hearing.started(BEACON),
    lambda hearing: hearing.heard(ROM_LINES[0]),
    lambda hearing: hearing.doubt("said", 100.1),
    lambda hearing: hearing.standing("said", 100.1),
    lambda hearing: hearing.prints_from_air()],
    ids=["seed", "note", "forget", "started", "heard", "doubt", "standing", "prints_from_air"])
def test_each_call_waits_for_the_record_s_lock_held_by_another_thread(call):
    hearing, _clock = record()
    moved, done = threading.Event(), []
    held = hearing._lock = _Held(moved)
    held.lock.acquire()

    def other_thread():
        try:
            call(hearing)
            done.append(True)
        finally:
            moved.set()

    thread = threading.Thread(target=other_thread)
    thread.start()
    moved.wait()
    try:
        assert (held.was_asked, done) == (True, []), "it went on without the lock"
    finally:
        held.lock.release()
        thread.join()
    assert done == [True]


@pytest.mark.parametrize("data, why", [
    ({}, Standing.UNASKED), ({"state": "safe"}, Standing.UNASKED),
    ({"answer": None}, Standing.UNASKED),
    ({"answer": {}}, Standing.TAKEN), ({"answer": {"stopped": [BEACON]}}, Standing.TAKEN),
    ({"answer": {"printing": True}}, Standing.PRINTING),
    ({"answer": {}, "air": [BEACON]}, Standing.AIR),
    ({"answer": {"printing": True}, "air": [BEACON]}, Standing.AIR),
    ({"answer": {}, "air": []}, Standing.TAKEN)])
def test_what_the_fields_of_an_event_say(data, why):
    assert standing_of(data) is why


class _OwnDict(dict):
    pass


@pytest.mark.parametrize("data", [
    None, "answer", ["answer"], 1, {"state": "safe", "answer": "1"}, {"answer": ""},
    {"answer": 1, "air": [BEACON]}, {"answer": True}, {"answer": ["printing"]},
    {"answer": _OwnDict()}], ids=repr)
def test_what_no_record_marked_answers_no_question(data):
    """A line's own key=value lands beside the record's marks, and is always text."""
    assert standing_of(data) is Standing.UNASKED


def test_each_standing_but_the_unasked_and_the_taken_is_a_doubt():
    assert {member for member in Standing if not member.doubted} == {
        Standing.UNASKED, Standing.TAKEN}
    assert (Standing.AIR.value, Standing.PRINTING.value) == ("air", "printing")


def _quiet(hearing, clock):
    ask(hearing, "ask")


def _under_the_beacon(hearing, clock):
    hearing.started(BEACON)
    ask(hearing, "ask")


def _while_it_prints(hearing, clock):
    heard(hearing, clock, clock.now - 0.2)
    ask(hearing, "ask")


@pytest.mark.parametrize("before, expected", [
    (lambda hearing, clock: None, Standing.UNASKED), (_quiet, Standing.TAKEN),
    (_under_the_beacon, Standing.AIR), (_while_it_prints, Standing.PRINTING)],
    ids=["unasked", "taken", "air", "printing"])
def test_the_standing_of_a_line_is_its_member_and_uses_up_its_question(before, expected):
    hearing, clock = record()
    before(hearing, clock)
    assert hearing.standing("said", clock.now + 0.1) is expected
    assert hearing.standing("said", clock.now + 0.2) is Standing.UNASKED


def test_a_record_with_no_table_gives_every_line_the_standing_of_an_unasked_one():
    hearing, clock = record(None)
    ask(hearing, "ask")
    assert hearing.standing("said", clock.now + 0.1) is Standing.UNASKED
