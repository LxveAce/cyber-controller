"""GpsTracker — the live-position holder behind the Flock GPS-follow map."""
from __future__ import annotations

import time

import pytest

from src.core.gps_tracker import GpsTracker

# A valid GGA fix (37.86N, 122.2W, 8 sats) and an RMC fix, both real NMEA.
_GGA = "$GPGGA,123519,3751.65,N,12212.00,W,1,08,0.9,545.4,M,46.9,M,,*56"
_RMC = "$GPRMC,123519,A,3751.65,N,12212.00,W,022.4,084.4,230394,003.1,W*7B"


def test_empty_tracker_has_no_fix():
    assert GpsTracker().snapshot() == {"has_fix": False}


def test_gga_line_produces_a_fix():
    t = GpsTracker()
    t.update(_GGA)
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 37.86
    assert round(snap["lon"], 2) == -122.20
    assert snap["sats"] == 8


def test_rmc_line_produces_a_fix():
    t = GpsTracker()
    t.update(_RMC)
    assert t.snapshot()["has_fix"] is True


def test_non_nmea_lines_are_ignored_cheaply():
    t = GpsTracker()
    t.update(_GGA)
    t.update("18 APs, 41 stations")      # marauder chatter, no GGA/RMC
    t.update("[flash] Hash of data verified")
    t.update("")
    # the earlier fix is untouched, and none of the junk crashed or overwrote it
    assert t.snapshot()["has_fix"] is True


def test_stale_fix_reads_as_no_fix():
    t = GpsTracker()
    t.update(_GGA)
    t._at = time.monotonic() - 100  # pretend the fix is 100s old
    snap = t.snapshot(max_age_s=30.0)
    assert snap["has_fix"] is False
    assert snap.get("stale") is True


def test_reset_clears_the_fix():
    t = GpsTracker()
    t.update(_GGA)
    t.reset()
    assert t.snapshot() == {"has_fix": False}


# The shortest sentence a network's name can hold. Its sum is 01.
_SHORT = "$GPRMC,,A,1000,N,1000,E"


def test_a_sentence_whose_sum_is_wrong_is_no_fix():
    t = GpsTracker()
    t.update(_SHORT + "*00")
    assert t.snapshot() == {"has_fix": False}


def test_a_sentence_with_its_right_sum_is_a_fix():
    t = GpsTracker()
    t.update(_SHORT + "*01")
    snap = t.snapshot()
    assert snap["has_fix"] is True
    assert round(snap["lat"], 2) == 10.0


def test_a_sentence_with_no_sum_is_a_fix_as_before():
    t = GpsTracker()
    t.update(_SHORT)
    assert t.snapshot()["has_fix"] is True


def test_the_sum_may_be_written_in_small_letters():
    t = GpsTracker()
    t.update(_RMC.replace("*7B", "*7b"))
    assert t.snapshot()["has_fix"] is True


@pytest.mark.parametrize("tail", ["*", "*0", "*001", "*0G", "*01 x", "* 01"])
def test_a_star_with_something_other_than_two_hex_digits_is_no_fix(tail):
    t = GpsTracker()
    t.update(_SHORT + tail)
    assert t.snapshot() == {"has_fix": False}


def test_the_sum_covers_every_character_between_the_dollar_and_the_first_star():
    t = GpsTracker()
    t.update("$GPGGA,184353.07,1929.045,S,02410.506,E,1,04,2.6,100.00,M,-33.9,M,,0000*6D")
    assert t.snapshot()["has_fix"] is True
    t.reset()
    t.update("$GPGGA,184353.07,1929.045,S,02410.506,E,1,04,2.6,100.00,M,-33.9,M,,0001*6D")
    assert t.snapshot() == {"has_fix": False}
