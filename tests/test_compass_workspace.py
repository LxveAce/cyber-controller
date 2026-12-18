"""Offline courses use seconds from recording start, including the fix clock."""

import pytest

from src.core.alerts.finder import review_trail

EAST = """0,-72,0,0,0
10,-40,0,0.00018,10
12,-38,0,0.00020,12
14,-39,0,0.00022,14
24,-62,0.0001,0.0001,24
34,-74,0,0,34"""

NORTH = """0,-45,0.0003,0,0
5,-47,0.00025,0,5
15,-70,0,0,15"""


def test_peak_area_and_return_from_last_fix():
    result = review_trail(EAST)
    peak = result["peak"]
    assert (peak["lat"], peak["lon"], peak["rssi"]) == (0, 0.0002, -38)
    assert peak["support"] == 3 and peak["radius_m"] == pytest.approx(2.22, abs=.01)
    assert peak["bearing_deg"] == pytest.approx(90)
    assert peak["range_m"] == pytest.approx(22.24, abs=.01)
    assert peak["confidence"] == "High"
    assert result["walked_m"] == pytest.approx(57.56, abs=.1)
    assert result["count"] == 6 and len(result["segments"]) == 1


def test_north_and_five_second_limit():
    result = review_trail(NORTH.replace("0,5\n", "0,0\n"))
    assert result["peak"]["confidence"] == "Moderate"
    assert result["peak"]["bearing_deg"] == 0
    assert result["walked_m"] == pytest.approx(33.36, abs=.01)


@pytest.mark.parametrize("bad", ["10,-40,0,0.00018,4", "10,-40,0,0.00018,16",
                                 "10,-40,,,", "10,-40,0,0.00018,"])
def test_partial_recording_never_bridges_or_directs(bad):
    result = review_trail(EAST.replace(EAST.splitlines()[1], bad))
    assert result["peak"] is None and result["walked_m"] is None
    assert list(map(len, result["segments"])) == [1, 4]
    assert result["stale"] + result["unplaced"] == 1


def test_no_position_or_stale_end():
    assert review_trail("0,-42,,,")["segments"] == []
    assert review_trail(NORTH + "\n31,-90,0,0,15")["peak"] is None
    assert review_trail("0,-70,0,0,9")["stale"] == 1


def test_gaps_weak_contrast_and_stationary_courses():
    gap = review_trail(NORTH + "\n46,-84,0,0,46")
    assert gap["peak"] is gap["walked_m"] is None and gap["gaps"] == 1
    assert review_trail(NORTH.replace("-70", "-48"))["peak"] is None
    still = review_trail("0,-70,0,0,0\n1,-40,0,0,1")
    assert still["walked_m"] == 0 and still["peak"] is None
    assert review_trail("0,-42,0,0,0")["walked_m"] is None


def test_dateline_short_arc_and_end_inside_peak():
    result = review_trail("0,-44,0,-179.9999,0\n8,-67,0,179.9999,8")
    assert result["peak"]["bearing_deg"] == pytest.approx(90)
    assert result["peak"]["confidence"] == "Low"
    assert result["walked_m"] == pytest.approx(22.24, abs=.01)
    peak = review_trail(NORTH + "\n30,-44,0.0003,0,30")["peak"]
    assert peak["range_m"] == 0 and peak["bearing_deg"] is None


@pytest.mark.parametrize("recording", [
    "", "   ", "0,-40,91,0,0", "0,-40,0,181,0", "0,nan,0,0,0", "0,-40,0,inf,0",
    "0,0,0,0,0", "0,-62,0,0", "0,-50,0,,0", NORTH + "\n4,-90,1,2,4",
    "0,-50,0,0,0\n0,-60,0,0,0", pytest.param("x" * 49153, id="byte-limit"),
    pytest.param("\n".join(f"{i},-60,0,0,{i}" for i in range(901)), id="sample-limit"),
])
def test_reject_invalid_or_oversized_recordings(recording):
    with pytest.raises(ValueError):
        review_trail(recording)
