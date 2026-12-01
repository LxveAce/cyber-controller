"""GpsTracker — the live-position holder behind the Flock GPS-follow map."""
from __future__ import annotations

import pytest

from src.core.gps_tracker import GpsTracker

# A valid GGA fix (37.86N, 122.2W, 8 sats) and an RMC fix, both real NMEA.
_GGA = "$GPGGA,123519,3751.65,N,12212.00,W,1,08,0.9,545.4,M,46.9,M,,*56"
_RMC = "$GPRMC,123519,A,3751.65,N,12212.00,W,022.4,084.4,230394,003.1,W*7B"


def _not_known(port):
    return None


def _tracker(air=_not_known, clock=None):
    return GpsTracker(air, clock) if clock else GpsTracker(air)


def test_empty_tracker_has_no_fix():
    assert _tracker().snapshot() == {"has_fix": False}


def test_gga_line_produces_a_fix():
    t = _tracker()
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 37.86
    assert round(snap["lon"], 2) == -122.20
    assert snap["sats"] == 8


def test_rmc_line_produces_a_fix():
    t = _tracker()
    t.update(_RMC, "COM7")
    assert t.snapshot()["has_fix"] is True


def test_non_nmea_lines_are_ignored_cheaply():
    t = _tracker()
    t.update(_GGA, "COM7")
    t.update("18 APs, 41 stations", "COM7")      # marauder chatter, no GGA/RMC
    t.update("[flash] Hash of data verified", "COM7")
    t.update("", "COM7")
    # the earlier fix is untouched, and none of the junk crashed or overwrote it
    assert t.snapshot()["has_fix"] is True


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_stale_fix_reads_as_no_fix():
    clock = _Clock()
    t = _tracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 100  # the fix is 100s old
    snap = t.snapshot(max_age_s=30.0)
    assert snap == {"has_fix": False, "stale": True, "age_s": 100.0}


def test_a_fix_exactly_as_old_as_the_limit_still_counts():
    clock = _Clock()
    t = _tracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 30
    assert t.snapshot(max_age_s=30.0)["has_fix"] is True
    clock.now += 0.1
    assert t.snapshot(max_age_s=30.0)["has_fix"] is False


def test_reset_clears_the_fix():
    t = _tracker()
    t.update(_GGA, "COM7")
    t.reset()
    assert t.snapshot() == {"has_fix": False}


_GGA_SOUTH = "$GPGGA,184353.07,1929.045,S,02410.506,E,1,04,2.6,100.00,M,-33.9,M,,0000*6D"

# The shortest sentence a network's name can hold. Its sum is 01.
_SHORT = "$GPRMC,,A,1000,N,1000,E"


def test_a_sentence_whose_sum_is_wrong_is_no_fix():
    t = _tracker()
    t.update(_SHORT + "*00", "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_a_sentence_with_its_right_sum_is_a_fix():
    t = _tracker()
    t.update(_SHORT + "*01", "COM7")
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 10.0


def test_a_sentence_with_no_sum_is_a_fix_as_before():
    t = _tracker()
    t.update(_SHORT, "COM7")
    assert t.snapshot()["has_fix"] is True


def test_the_sum_may_be_written_in_small_letters():
    t = _tracker()
    t.update(_RMC.replace("*7B", "*7b"), "COM7")
    assert t.snapshot()["has_fix"] is True


@pytest.mark.parametrize(
    "tail", ["*", "*0", "*1", "*001", "*0G", "*01 x", "* 01", "*01*2A", "*2A*01"])
def test_a_star_with_something_other_than_two_hex_digits_is_no_fix(tail):
    t = _tracker()
    t.update(_SHORT + tail, "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_the_sum_covers_every_character_between_the_dollar_and_the_first_star():
    t = _tracker()
    t.update(_GGA_SOUTH, "COM7")
    assert t.snapshot()["has_fix"] is True
    t.reset()
    t.update(_GGA_SOUTH.replace(",0000*", ",0001*"), "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_each_port_keeps_its_own_fix_and_the_newer_is_named():
    clock = _Clock()
    t = _tracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot()
    assert snap["port"] == "COM9"
    assert round(snap["lat"], 2) == -19.48
    assert snap["age_s"] == 0.0


def test_a_port_that_gives_a_fix_again_is_the_newer_again():
    clock = _Clock()
    t = _tracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    clock.now += 5
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["port"] == "COM7"
    assert round(snap["lat"], 2) == 37.86


def test_two_fixes_in_the_same_instant_name_the_one_fed_last():
    t = _tracker(clock=_Clock())
    t.update(_GGA, "COM7")
    t.update(_GGA_SOUTH, "COM9")
    assert t.snapshot()["port"] == "COM9"
    t.update(_GGA, "COM7")
    assert t.snapshot()["port"] == "COM7"


def test_the_older_port_goes_stale_alone_and_the_newer_is_still_answered():
    clock = _Clock()
    t = _tracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 40
    t.update(_GGA_SOUTH, "COM9")
    assert t.snapshot(max_age_s=30.0)["port"] == "COM9"


def test_a_fix_names_its_port_in_the_answer():
    t = _tracker(clock=_Clock())
    t.update(_GGA, "COM7")
    assert t.snapshot()["port"] == "COM7"


# What the app says when the air rule names what runs on the port, and when it does not know.
_WHY_NAMES = (
    "The position came from {port}, which is running {names} and prints what other devices send. "
    "A device nearby could have sent it as a name."
)
_WHY_NOT_KNOWN = (
    "The position came from {port}. The app does not know what {port} is running. "
    "If it prints what other devices send, a device nearby could have sent this position as a name."
)


def _air(**by_port):
    return lambda port: by_port[port]


def test_a_port_the_air_rule_knows_to_run_nothing_of_the_kind_is_sure():
    t = _tracker(_air(COM7=()))
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["sure"] is True
    assert "why" not in snap


def test_a_port_the_air_rule_does_not_know_is_not_sure_and_says_so():
    t = _tracker(_air(COM7=None))
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["sure"] is False
    assert snap["why"] == _WHY_NOT_KNOWN.format(port="COM7")


def test_a_port_running_what_prints_from_the_air_is_not_sure_and_names_it():
    t = _tracker(_air(COM7=("sniffbeacon",)))
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["sure"] is False
    assert snap["why"] == _WHY_NAMES.format(port="COM7", names="sniffbeacon")


def test_several_names_are_all_said():
    t = _tracker(_air(COM7=("sniffbeacon", "sniffprobe")))
    t.update(_GGA, "COM7")
    assert "running sniffbeacon, sniffprobe and prints" in t.snapshot()["why"]


def test_the_newest_sure_fix_is_answered_before_a_newer_one_that_is_not():
    clock = _Clock()
    t = _tracker(_air(COM7=(), COM9=("sniffbeacon",)), clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot()
    assert snap["port"] == "COM7"
    assert snap["sure"] is True
    assert round(snap["lat"], 2) == 37.86
    assert snap["age_s"] == 5.0


def test_the_newer_of_two_sure_fixes_is_answered():
    clock = _Clock()
    t = _tracker(_air(COM7=(), COM9=()), clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    assert t.snapshot()["port"] == "COM9"


def test_with_only_fixes_that_are_not_sure_the_newest_is_answered_marked():
    clock = _Clock()
    t = _tracker(_air(COM7=("sniffbeacon",), COM9=None), clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot()
    assert snap["port"] == "COM9"
    assert snap["sure"] is False
    assert snap["why"] == _WHY_NOT_KNOWN.format(port="COM9")


def test_a_sure_fix_past_the_age_limit_does_not_outrank_a_fresh_one_that_is_not_sure():
    clock = _Clock()
    t = _tracker(_air(COM7=(), COM9=None), clock)
    t.update(_GGA, "COM7")
    clock.now += 40
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot(max_age_s=30.0)
    assert snap["port"] == "COM9"
    assert snap["sure"] is False


def test_with_every_fix_past_the_age_limit_the_answer_is_stale_as_before():
    clock = _Clock()
    t = _tracker(_air(COM7=(), COM9=None), clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    clock.now += 40
    assert t.snapshot(max_age_s=30.0) == {"has_fix": False, "stale": True, "age_s": 40.0}


def test_the_air_rule_is_asked_with_the_port_when_a_fix_is_taken_and_not_before():
    asked = []

    def air(port):
        asked.append(port)
        return ()

    t = _tracker(air)
    t.update("18 APs, 41 stations", "COM7")
    t.update(_SHORT + "*00", "COM7")
    assert asked == []
    t.update(_GGA, "COM9")
    assert asked == ["COM9"]


def test_the_answer_of_the_air_rule_is_kept_with_the_fix_it_was_asked_for():
    answers = {"COM7": ()}
    t = _tracker(lambda port: answers[port])
    t.update(_GGA, "COM7")
    answers["COM7"] = ("sniffbeacon",)
    assert t.snapshot()["sure"] is True
    t.update(_GGA, "COM7")
    assert t.snapshot()["sure"] is False


_BLANKED = [" " + _SHORT + "*01", _SHORT + "*01  ", "\t" + _SHORT + "*01\r\n"]


@pytest.mark.parametrize("line", _BLANKED)
def test_blanks_around_a_sentence_with_its_right_sum_leave_it_a_fix(line):
    t = _tracker()
    t.update(line, "COM7")
    assert t.snapshot()["has_fix"] is True


def test_a_sure_fix_exactly_as_old_as_the_limit_still_outranks_a_newer_one_that_is_not():
    clock = _Clock()
    t = _tracker(_air(COM7=(), COM9=None), clock)
    t.update(_GGA, "COM7")
    clock.now += 30
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot(max_age_s=30.0)
    assert snap["port"] == "COM7"
    assert snap["age_s"] == 30.0
