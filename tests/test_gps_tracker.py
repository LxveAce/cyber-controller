"""GpsTracker — the live-position holder behind the Flock GPS-follow map."""
from __future__ import annotations

import pytest

from src.core.gps_tracker import GpsTracker

# A valid GGA fix (37.86N, 122.2W, 8 sats) and an RMC fix, both real NMEA.
_GGA = "$GPGGA,123519,3751.65,N,12212.00,W,1,08,0.9,545.4,M,46.9,M,,*56"
_RMC = "$GPRMC,123519,A,3751.65,N,12212.00,W,022.4,084.4,230394,003.1,W*7B"


def test_empty_tracker_has_no_fix():
    assert GpsTracker().snapshot() == {"has_fix": False}


def test_gga_line_produces_a_fix():
    t = GpsTracker()
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 37.86
    assert round(snap["lon"], 2) == -122.20
    assert snap["sats"] == 8


def test_rmc_line_produces_a_fix():
    t = GpsTracker()
    t.update(_RMC, "COM7")
    assert t.snapshot()["has_fix"] is True


def test_non_nmea_lines_are_ignored_cheaply():
    t = GpsTracker()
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
    t = GpsTracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 100  # the fix is 100s old
    snap = t.snapshot(max_age_s=30.0)
    assert snap == {"has_fix": False, "stale": True, "age_s": 100.0}


def test_a_fix_exactly_as_old_as_the_limit_still_counts():
    clock = _Clock()
    t = GpsTracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 30
    assert t.snapshot(max_age_s=30.0)["has_fix"] is True
    clock.now += 0.1
    assert t.snapshot(max_age_s=30.0)["has_fix"] is False


def test_reset_clears_the_fix():
    t = GpsTracker()
    t.update(_GGA, "COM7")
    t.reset()
    assert t.snapshot() == {"has_fix": False}


_GGA_SOUTH = "$GPGGA,184353.07,1929.045,S,02410.506,E,1,04,2.6,100.00,M,-33.9,M,,0000*6D"

# The shortest sentence a network's name can hold. Its sum is 01.
_SHORT = "$GPRMC,,A,1000,N,1000,E"


def test_a_sentence_whose_sum_is_wrong_is_no_fix():
    t = GpsTracker()
    t.update(_SHORT + "*00", "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_a_sentence_with_its_right_sum_is_a_fix():
    t = GpsTracker()
    t.update(_SHORT + "*01", "COM7")
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 10.0


def test_a_sentence_with_no_sum_is_a_fix_as_before():
    t = GpsTracker()
    t.update(_SHORT, "COM7")
    assert t.snapshot()["has_fix"] is True


def test_the_sum_may_be_written_in_small_letters():
    t = GpsTracker()
    t.update(_RMC.replace("*7B", "*7b"), "COM7")
    assert t.snapshot()["has_fix"] is True


@pytest.mark.parametrize("tail", ["*", "*0", "*001", "*0G", "*01 x", "* 01"])
def test_a_star_with_something_other_than_two_hex_digits_is_no_fix(tail):
    t = GpsTracker()
    t.update(_SHORT + tail, "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_the_sum_covers_every_character_between_the_dollar_and_the_first_star():
    t = GpsTracker()
    t.update(_GGA_SOUTH, "COM7")
    assert t.snapshot()["has_fix"] is True
    t.reset()
    t.update(_GGA_SOUTH.replace(",0000*", ",0001*"), "COM7")
    assert t.snapshot() == {"has_fix": False}


def test_each_port_keeps_its_own_fix_and_the_newer_is_named():
    clock = _Clock()
    t = GpsTracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    snap = t.snapshot()
    assert snap["port"] == "COM9"
    assert round(snap["lat"], 2) == -19.48
    assert snap["age_s"] == 0.0


def test_a_port_that_gives_a_fix_again_is_the_newer_again():
    clock = _Clock()
    t = GpsTracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 5
    t.update(_GGA_SOUTH, "COM9")
    clock.now += 5
    t.update(_GGA, "COM7")
    snap = t.snapshot()
    assert snap["port"] == "COM7"
    assert round(snap["lat"], 2) == 37.86


def test_two_fixes_in_the_same_instant_name_the_one_fed_last():
    t = GpsTracker(clock=_Clock())
    t.update(_GGA, "COM7")
    t.update(_GGA_SOUTH, "COM9")
    assert t.snapshot()["port"] == "COM9"
    t.update(_GGA, "COM7")
    assert t.snapshot()["port"] == "COM7"


def test_the_older_port_goes_stale_alone_and_the_newer_is_still_answered():
    clock = _Clock()
    t = GpsTracker(clock=clock)
    t.update(_GGA, "COM7")
    clock.now += 40
    t.update(_GGA_SOUTH, "COM9")
    assert t.snapshot(max_age_s=30.0)["port"] == "COM9"


def test_a_fix_names_its_port_in_the_answer():
    t = GpsTracker(clock=_Clock())
    t.update(_GGA, "COM7")
    assert t.snapshot()["port"] == "COM7"
