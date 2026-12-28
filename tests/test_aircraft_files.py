import gzip
import json
from types import SimpleNamespace

import pytest

from src.core.aircraft import captures
from src.core.aircraft.captures import CaptureLibrary
from src.core.aircraft.files import (
    read_aircraft_csv, read_aircraft_gz, recover_drive_files, write_drive_files,
)
from src.core.field.aircraft import Aircraft, AircraftPoint
from src.core.field.files import atomic_write


START = 1704067200
STEM = "quartermaster_20240101-000000"
FRAME = "abc01234567890"
NEAR = AircraftPoint(START + 0.1259, 45, -73, 750, 98, 20, -64, "0123", -8, 1.25, False)
FAR = AircraftPoint(START + 5, 46, -74, None, None, None, None, None, -30, 100, False)


def test_drive_summary_preserves_both_extremes_and_snapshot_only_the_closest():
    plane = Aircraft.from_json(dict(
        icao="A0AB12", callsign="A,B", squawk="0123", category="A1", messages=10,
        first_seen=START, last_seen=START + 5, rssi_strongest=-8, rssi_weakest=-30,
        position_valid=True, source="external", closest=NEAR.to_json(), furthest=FAR.to_json(),
    ))
    outputs = write_drive_files([plane], "20240101-000000")
    text = outputs[STEM + ".aircraft.csv"].decode()
    assert text == (
        "ICAO,Callsign,Squawk,Category,FirstSeen,LastSeen,StrongestRSSI,WeakestRSSI,"
        "ClosestKm,ClosestLatitude,ClosestLongitude,ClosestAltitudeFt,ClosestSpeedKt,"
        "ClosestTrack,ClosestTime,FurthestKm,FurthestLatitude,FurthestLongitude,"
        "FurthestAltitudeFt,FurthestSpeedKt,FurthestTrack,FurthestTime\n"
        'a0ab12,"A,B",0123,A1,2024-01-01 00:00:00,2024-01-01 00:00:05,-8.0,-30.0,'
        '1.25,45.000000,-73.000000,750,98,20,2024-01-01 00:00:00,'
        '100.00,46.000000,-74.000000,,,,2024-01-01 00:00:05\n'
    )
    restored, = read_aircraft_csv(text + "damaged\n")
    assert restored.furthest.distance_km == 100
    assert restored.callsign == "A,B"
    data = outputs[STEM + ".aircraft.json.gz"]
    doc = json.loads(gzip.decompress(data))
    assert doc["messages"] == 0 and int.from_bytes(data[4:8], "little") == int(doc["now"])
    saved, = read_aircraft_gz(data)
    assert saved.icao == plane.icao and saved.closest.lon == -73 and saved.furthest is None
    assert write_drive_files([], STEM) == {}
    with pytest.raises(ValueError):
        read_aircraft_csv("ICAO,Callsign\n")
    with pytest.raises(ValueError):
        read_aircraft_gz(b"bad")


def test_journal_recovers_missing_companion_only(tmp_path):
    row = ["abc123", "AC", "", "", START, START, -7, -8, 800, None, None]
    doc = {"name": "../outside", "now": START, "aircraft": [[], row]}
    atomic_write(tmp_path / f".{STEM}.aircraft.json.part", json.dumps(doc).encode())
    summary = tmp_path / (STEM + ".aircraft.csv")
    atomic_write(summary, b"original")
    filename, = recover_drive_files(tmp_path)
    assert filename == STEM + ".aircraft.json.gz" and summary.read_bytes() == b"original"
    assert read_aircraft_gz((tmp_path / filename).read_bytes())[0].alt_baro_ft == 800


def test_capture_seeds_history_then_appends_live_rows(tmp_path):
    library = CaptureLibrary(tmp_path)
    frames = [(START + 0.25, FRAME)]
    stem = library.start([("ABC123", "", FAR), ("abc123", " AC ", NEAR)], frames)
    assert stem == STEM
    assert frames == [(START + 0.25, FRAME)]
    library.add_point(("DEF456", "", FAR))
    library.add_frame(1, FRAME)
    assert library.recover() == [] and library.list() == []
    library.close()
    track = library.read(stem, "track")
    assert track.splitlines()[:2] == [
        b"Time,ICAO,Callsign,Latitude,Longitude,AltitudeFt,SpeedKt,Heading,VerticalRateFpm,Squawk",
        b"2024-01-01T00:00:00.125Z,ABC123,AC,45.000000,-73.000000,750,98.0,20.0,-64,0123",
    ]
    assert len(json.loads(library.read(stem, "geojson"))["features"]) == 3
    raw = library.read(stem, "avr")
    assert raw == b"@0000002DC6C0ABC01234567890;\n@000000000001ABC01234567890;\n"
    group, = library.list()
    assert group["epoch"] == START and group["bytes"] == len(track) + len(raw)
    assert library.start([("ABC123", "", NEAR)], []) == STEM + "-1"
    library.stop()
    assert library.list()[0]["types"] == ["track"]


def test_recover_complete_lines_and_leave_existing_files_alone(tmp_path):
    library = CaptureLibrary(tmp_path)
    part = tmp_path / f".{STEM}.frames.avr.part"
    line = b"@000000000000ABC01234567890;\n"
    atomic_write(part, line + b"@001")
    assert library.recover() == [STEM + ".frames.avr"]
    atomic_write(part, line * 2)
    assert library.recover() == []
    assert library.read(STEM, "avr") == line and part.read_bytes() == line * 2
    with pytest.raises(ValueError):
        library.delete("../" + STEM)


def test_capture_refuses_bad_clock_and_low_space(tmp_path, monkeypatch):
    library = CaptureLibrary(tmp_path)
    monkeypatch.setattr(captures.time, "time", lambda: START - 1)
    with pytest.raises(ValueError, match="clock"):
        library.start([], [])
    monkeypatch.setattr(captures.time, "time", lambda: START)
    monkeypatch.setattr(captures.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(OSError, match="32 MiB"):
        library.start([], [])
    assert not list(tmp_path.iterdir())


def test_first_fix_shifts_track_and_stem_together(tmp_path, monkeypatch):
    fix = {}
    monkeypatch.setattr(captures.time, "time", lambda: START)
    library = CaptureLibrary(tmp_path, position=SimpleNamespace(status=lambda: fix))
    library.start([("ABC123", "", NEAR)], [(START, FRAME)])
    fix.update(usable=True, utc=START + 9, utc_monotonic=captures.time.monotonic() - 1)
    library.stop()
    stem = library.list()[0]["stem"]
    assert stem == "quartermaster_20240101-000010"
    assert b"00:00:10.125Z" in library.read(stem, "track")
    assert library.read(stem, "avr").startswith(b"@000000000000")


@pytest.mark.parametrize("ahead", (0, 90))
def test_a_slow_start_keeps_the_clock_offset_it_read(tmp_path, monkeypatch, ahead):
    clock = SimpleNamespace(now=START + 60.0)
    monkeypatch.setattr(captures, "time", SimpleNamespace(
        time=lambda: clock.now, monotonic=lambda: clock.now - START))

    def slow_disk(path):
        clock.now += 3
        return SimpleNamespace(free=1 << 30)

    monkeypatch.setattr(captures.shutil, "disk_usage", slow_disk)
    position = SimpleNamespace(status=lambda: dict(
        usable=bool(ahead), utc=clock.now + ahead - 1, utc_monotonic=clock.now - START - 1))
    library = CaptureLibrary(tmp_path, position=position)
    stem = library.start([("ABC123", "", NEAR)], [(START, FRAME)])
    library.add_point(("ABC123", "", FAR))
    library.stop()
    group, = library.list()
    assert group["stem"] == stem and group["epoch"] == START + ahead
    minute, second = divmod(ahead, 60)
    rows = library.read(stem, "track").decode().splitlines()[1:]
    assert [row.split(",")[0] for row in rows] == [
        f"2024-01-01T00:{minute:02}:{second:02}.125Z",
        f"2024-01-01T00:{minute:02}:{second + 5:02}.000Z",
    ]
    assert library.read(stem, "avr").startswith(b"@000000000000")
