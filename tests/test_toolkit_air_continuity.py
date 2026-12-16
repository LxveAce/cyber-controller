from dataclasses import asdict

import pytest

from src.core.field.aircraft import Aircraft
from src.core.remote_id import parse_detection_json
from src.core.toolkit.air_continuity import (
    AirObservation, from_air_frame, from_aircraft, from_remote_id, measure_continuity,
)
from src.core.toolkit.air_frames import beast_frames, iq_frames


FRAME = bytes.fromhex("8D40621D58C382D690C8AC2863A7")


def _beast(frame: bytes, ticks: int) -> bytes:
    body = ticks.to_bytes(6, "big") + b"\x20" + frame
    return b"\x1a\x33" + body.replace(b"\x1a", b"\x1a\x1a")


def _iq(frame: bytes) -> list[complex]:
    chips = [1, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0]
    for byte in frame:
        for shift in range(7, -1, -1):
            bit = (byte >> shift) & 1
            chips.extend((bit, 1 - bit))
    return [complex(chip, 0) for chip in chips]


def test_generated_frames_conflicting_clocks_and_restart_split_the_timeline():
    broken = bytearray(FRAME)
    broken[-1] ^= 1
    frames = beast_frames(_beast(FRAME, 0) + _beast(broken, 12_000_000), 100)
    assert [frame.status for frame in frames] == ["valid", "corrupt"]
    iq, = iq_frames(_iq(FRAME), 2_000_000, 100)
    assert from_air_frame(iq, source="saved-iq", session="drive").position_quality == "unresolved"
    observations = [from_air_frame(frame, source="saved-beast", session="drive", receiver_s=100 + i)
                    for i, frame in enumerate(frames)]
    observations += [
        AirObservation("aircraft", "saved-beast", "drive", 110, 120, "valid", "aged"),
        AirObservation("aircraft", "saved-beast", "drive", 111, 90, "valid", "missing"),
        AirObservation("aircraft", "saved-beast", "drive", 112, None, "restart", "missing"),
        AirObservation("aircraft", "saved-beast", "drive", 113, 113, "valid", "reported"),
        AirObservation("aircraft", "saved-beast", "drive", 125, 125, "valid", "reported"),
    ]
    windows = measure_continuity(observations, max_gap_s=5, max_report_lag_s=10)
    assert [(w.start_s, w.end_s, w.gap_reason) for w in windows] == [
        (100, 101, None), (110, 111, "broken_frame"),
        (113, 113, "source_restart"), (125, 125, "silence"),
    ]
    assert windows[0].broken_frames == 1
    assert windows[1].clock_conflicts == 2
    assert windows[1].positions_aged == 1
    assert windows[1].positions_missing == 1
    assert windows[2].positions_reported == 1
    assert windows[3].gap_before_s == 12


def test_saved_aircraft_and_remote_id_keep_position_and_time_quality_separate():
    aircraft = Aircraft.from_json(dict(
        icao="A0AB12", callsign="TEST", squawk="", category="A1",
        first_seen=90, last_seen=100, messages=2, position_valid=True,
        pos_time=95, lat=45, lon=-73, source="import",
    ))
    drone = parse_detection_json(
        '{"mac":"aa:bb:cc:dd:ee:ff","basic_id":"SERIAL",'
        '"drone_lat":45,"drone_long":-73}'
    )
    assert drone is not None
    saved = from_aircraft(aircraft, source="saved-feed", session="drive", receiver_s=101)
    reported = from_remote_id(drone, source="saved-events", session="drive", receiver_s=102)
    assert (saved.report_s, saved.position_quality) == (100, "aged")
    assert (reported.report_s, reported.position_quality) == (None, "reported")
    windows = measure_continuity((saved, reported), max_gap_s=5, max_report_lag_s=10)
    assert [(w.kind, w.positions_aged, w.positions_reported) for w in windows] == [
        ("aircraft", 1, 0), ("remote_id", 0, 1),
    ]
    assert "A0AB12" not in str(windows)
    assert "aa:bb:cc:dd:ee:ff" not in str(windows)
    assert "SERIAL" not in str([asdict(window) for window in windows])
    assert "45" not in str([asdict(window) for window in windows])


def test_unstamped_broken_frame_requires_saved_receiver_time_and_bad_times_fail():
    clipped, = beast_frames(_beast(FRAME, 0)[:-3], 100)
    assert clipped.timestamp_utc is None
    with pytest.raises(ValueError):
        from_air_frame(clipped, source="saved", session="one")
    observation = from_air_frame(clipped, source="saved", session="one", receiver_s=100)
    assert observation.status == "clipped"
    with pytest.raises(ValueError):
        AirObservation("aircraft", "saved", "one", float("nan"), None, "valid", "missing")
    with pytest.raises(ValueError):
        measure_continuity((observation,), max_gap_s=0, max_report_lag_s=5)


def test_receiver_clock_regression_does_not_reorder_saved_records():
    observations = (
        AirObservation("remote_id", "saved", "one", 20, None, "valid", "missing"),
        AirObservation("remote_id", "saved", "one", 10, None, "valid", "reported"),
    )
    first, second = measure_continuity(observations, max_gap_s=5, max_report_lag_s=5)
    assert (first.start_s, second.start_s) == (20, 10)
    assert second.gap_reason == "clock_conflict"
    assert second.gap_before_s == 0
