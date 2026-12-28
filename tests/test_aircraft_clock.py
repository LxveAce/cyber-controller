"""Aircraft times against a wrong system clock, a real GPS sentence and a computer that pauses."""

from datetime import UTC, datetime
from functools import reduce
from operator import xor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import gps_tracker
from src.core.aircraft import avr, captures, service
from src.core.field.hub import FieldHub
from src.core.geo import gpsd, position
from src.ui.web.workspace.handlers.parity_aircraft_captures import Recording

T = 1735689600
HZ = 12_000_000
FRAME = "8D40621D58C382D690C8AC2863A7"


class Rig:
    now = T

    def time(self):
        return self.now

    def monotonic(self):
        return self.now - T + 100

    def gps(self, offset):
        sent = self.now + offset
        when = datetime.fromtimestamp(sent, UTC)
        body = f"GPRMC,{when:%H%M%S},A,4500.000,N,07300.000,W,0,0,{when:%d%m%y},,,A"
        self.tracker.update(f"${body}*{reduce(xor, body.encode()):02X}", "fake")
        status = self.position.status()
        assert status["usable"] and status["utc"] == sent, status

    def slow(self, monkeypatch, owner, name, seconds, *, after=False, times=1):
        """Let the clocks run on by *seconds*, before or after the named step."""
        step = getattr(owner, name)
        pauses = [seconds] * times

        def paused(*args, **kwargs):
            pause = pauses.pop() if pauses else 0
            if not after:
                self.now += pause
            answer = step(*args, **kwargs)
            if after:
                self.now += pause
            return answer

        monkeypatch.setattr(owner, name, paused)

    def batch(self):
        self.app._batch("rtl_adsb", self.now, [dict(hex="abc123", lat=45, lon=-73)], [FRAME])

    def start(self):
        info = self.app.capture(True)
        assert info["ok"], info
        return info["stem"]

    def check(self, stem, offset, times):
        assert self.app.capture(False)["ok"]
        ticks = [avr.parse(row)[0] for row in self.library.read(stem, "avr").splitlines()]
        track = [datetime.fromisoformat(row.split(",")[0]).timestamp() - T
                 for row in self.library.read(stem, "track").decode().splitlines()[1:]]
        assert service.stem_time(stem) - T == offset
        assert track == [t + offset for t in times]
        assert ticks == [t * HZ for t in times]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig()
    for module in (gps_tracker, position, captures, service):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=r.time, monotonic=r.monotonic))
    r.tracker = gps_tracker.GpsTracker(lambda _: (), r.monotonic)
    r.position = position.PositionService(r.tracker, lambda: {}, FieldHub())
    r.position._unsubscribe = lambda: None
    r.position._pref = "auto"
    r.position.start = lambda: None
    r.library = captures.CaptureLibrary(tmp_path, position=r.position)
    r.app = service.AircraftService(None, r.position, r.library, SimpleNamespace(hub=FieldHub()))
    r.app._viewer = True
    r.batch()
    return r


def test_first_fix_while_the_recording_starts(rig, monkeypatch):
    check = rig.library._check_limits

    def late_check():
        monkeypatch.setattr(rig.library, "_check_limits", check)
        rig.now += 5
        rig.gps(90)
        check()

    monkeypatch.setattr(rig.library, "_check_limits", late_check)
    stem = rig.start()
    assert stem == rig.library.status()["stem"]
    rig.now += 1
    rig.batch()
    rig.check(stem, 90, [0, 6])


@pytest.mark.parametrize("offset", (90, -90))
def test_a_lost_fix_keeps_its_offset(rig, offset):
    rig.gps(offset)
    rig.now += 1
    stem = rig.start()
    rig.now += 6
    assert not rig.position.status()["usable"]
    rig.batch()
    rig.gps(offset)
    rig.now += 1
    rig.batch()
    rig.check(stem, offset, [0, 7, 8])


PAUSES = {
    "status answers late": (position, "_snapshot", False),
    "status asked late": (position.PositionService, "status", False),
    "status returned late": (position.PositionService, "status", True),
    "before the system clock": ("clock", "time", False),
    "after the system clock": ("clock", "time", True),
}


@pytest.mark.parametrize("pause", PAUSES)
@pytest.mark.parametrize("fix_during", (False, True))
def test_a_pause_is_not_an_offset(rig, monkeypatch, pause, fix_during):
    owner, name, after = PAUSES[pause]
    if fix_during:
        rig.start()
    rig.gps(90)
    rig.now += 1
    rig.slow(monkeypatch, captures.time if owner == "clock" else owner, name, 3, after=after)
    if not fix_during:
        rig.start()
    assert rig.app.capture(False)["ok"]
    group, = rig.library.list()
    rig.check(group["stem"], 90, [0])


@pytest.mark.parametrize("after", (False, True))
def test_two_stalled_clock_readings_are_not_used(rig, monkeypatch, after):
    rig.gps(90)
    rig.slow(monkeypatch, captures.time, "time", 3, after=after, times=2)
    rig.check(rig.start(), 90, [0])


@pytest.mark.parametrize("after", (False, True))
def test_a_kept_offset_waits_for_a_clean_clock_reading(rig, monkeypatch, after):
    rig.gps(90)
    rig.start()
    assert rig.app.capture(False)["ok"]
    rig.now += 6
    rig.slow(monkeypatch, captures.time, "time", 3, after=after, times=2)
    stem = rig.start()
    assert service.stem_time(stem) == T and not rig.library._active.dated
    rig.now += 6
    rig.batch()
    stem = rig.library.status()["stem"]
    assert rig.library._active.dated
    assert rig.app.capture(False)["ok"]
    assert service.stem_time(stem) == T + 90
    assert avr.parse(rig.library.read(stem, "avr").splitlines()[-1])[0] == (rig.now - T) * HZ


@pytest.mark.parametrize("pause", PAUSES)
def test_a_pause_does_not_move_drive_times(rig, monkeypatch, pause):
    owner, name, after = PAUSES[pause]
    rig.gps(90)
    rig.now += 1
    changes = []
    rig.app._ctx.hub.subscribe("aircraft", changes.append)
    rig.app._drive = service._Drive("drive", T)
    rig.slow(monkeypatch, captures.time if owner == "clock" else owner, name, 3, after=after)
    rig.batch()
    plane, = changes
    assert plane.last_seen == T + 91


def stall_every_clock(rig, monkeypatch, times):
    rig.gps(90)
    rig.slow(monkeypatch, gps_tracker.time, "time", 1, times=times)
    rig.slow(monkeypatch, captures.time, "time", 1, times=2)


def test_a_recording_stays_provisional_until_the_clocks_run(rig, monkeypatch):
    stall_every_clock(rig, monkeypatch, 2)
    assert service.stem_time(rig.start()) == T and not rig.library._active.dated
    rig.gps(90)
    assert rig.app.capture(False)["ok"]
    group, = rig.library.list()
    rig.check(group["stem"], 90, [0])


def test_a_drive_waits_until_the_clocks_run(rig, monkeypatch):
    # The batch reads the position twice, once for the fix and once for its date.
    stall_every_clock(rig, monkeypatch, 4)
    changes = []
    rig.app._ctx.hub.subscribe("aircraft", changes.append)
    rig.app._drive = service._Drive("drive", T)
    rig.batch()
    assert not changes and rig.app._drive.shift is None
    rig.gps(90)
    rig.batch()
    assert changes[-1].last_seen == rig.now + 90


def status_late(rig, monkeypatch):
    rig.now += 4
    rig.slow(monkeypatch, position.PositionService, "status", 2)


def stalled_readings(seconds):
    return lambda rig, monkeypatch: rig.slow(
        monkeypatch, gps_tracker.time, "time", seconds, times=4)


def port_forgotten(rig, monkeypatch):
    status = rig.position.status

    def forgotten():
        monkeypatch.setattr(rig.position, "status", status)
        rig.tracker.forget("fake")
        return status()

    monkeypatch.setattr(rig.position, "status", forgotten)


@pytest.mark.parametrize("lapse", (
    pytest.param(status_late, id="status late"),
    pytest.param(stalled_readings(1.5), id="stalled 1.5 s"),
    pytest.param(stalled_readings(2), id="stalled 2 s"),
    pytest.param(port_forgotten, id="port forgotten"),
))
def test_a_drive_waits_when_its_fix_is_gone_by_the_second_read(rig, monkeypatch, lapse):
    rig.gps(90)
    changes = []
    rig.app._ctx.hub.subscribe("aircraft", changes.append)
    drive = rig.app._drive = service._Drive("drive", T)
    lapse(rig, monkeypatch)
    rig.batch()
    assert not changes and drive.shift is None
    assert rig.app.status()["waiting_for_fix"]
    rig.now += 1
    rig.gps(90)
    stamp = rig.now
    rig.batch()
    plane, = changes
    assert drive.shift == 90 and plane.last_seen == stamp + 90


def recording(rig):
    active = rig.library._active
    return Recording("test", active, {}, {}, active.shift, False, None)


@pytest.mark.parametrize("step", ("atomic_write", "promote"))
def test_a_failed_correction_is_not_called_gps_time(rig, monkeypatch, step):
    def refuse(*args, **kwargs):
        raise OSError("refused")

    stem = rig.start()
    shown = recording(rig)
    parts = sorted(path.name for path in rig.library.root.iterdir())
    assert len(parts) == 2
    rig.now += 6
    rig.gps(90)
    with monkeypatch.context() as patch:
        patch.setattr(captures.files, step, refuse)
        rig.batch()
    for later in (0, 6):
        rig.now += later
        if later:
            rig.gps(90)
            rig.batch()
        progress = shown.progress(rig.app, rig.library)
        assert progress["clock"] == "Provisional system time"
        assert progress["reason"] == (
            "GPS time correction failed. Recording with original times.")
        assert not shown.active.dated and rig.library.status()["stem"] == stem
        assert sorted(path.name for path in rig.library.root.iterdir()) == parts
    rig.check(stem, 0, [0, 6, 12])


def test_a_recording_started_on_a_dated_fix_shows_gps_time(rig):
    rig.gps(90)
    stem = rig.start()
    assert recording(rig).progress(rig.app, rig.library)["clock"] == "GPS time"
    rig.check(stem, 90, [0])


def test_a_first_fix_that_agrees_with_the_computer_shows_gps_time(rig):
    stem = rig.start()
    shown = recording(rig)
    assert shown.progress(rig.app, rig.library)["clock"] == "Provisional system time"
    rig.now += 6
    rig.gps(1)
    rig.batch()
    assert shown.active.dated
    assert shown.progress(rig.app, rig.library)["clock"] == "GPS time"
    rig.check(stem, 0, [0, 6])


@pytest.mark.parametrize("after", (False, True))
@pytest.mark.parametrize("times", (1, 2))
def test_a_reading_places_the_fix_when_it_was_heard(rig, monkeypatch, after, times):
    rig.gps(90)
    rig.now += 1
    rig.slow(monkeypatch, gps_tracker.time, "time", 2, after=after, times=times)
    fix, details = rig.tracker.readings()["fake"]
    assert fix.time_utc == T and details["received"] == T


@pytest.mark.parametrize("step", ("sum_is_right", "parse_nmea", "_prints_from_air"))
def test_a_sentence_is_timed_before_it_is_checked(rig, monkeypatch, step):
    owner = rig.tracker if step == "_prints_from_air" else gps_tracker
    rig.slow(monkeypatch, owner, step, 3)
    rig.gps(90)
    rig.check(rig.start(), 90, [0])


def test_only_a_receiver_date_sets_the_offset(rig):
    body = "GPGGA,000000,4500.000,N,07300.000,W,1,7,1,10,M,0,M,,"
    rig.tracker.update(f"${body}*{reduce(xor, body.encode()):02X}", "fake")
    status = rig.position.status()
    assert status["usable"] and status["utc"] == T and status["utc_monotonic"] is None
    rig.start()
    rig.gps(90)
    rig.app.capture(False)
    group, = rig.library.list()
    rig.check(group["stem"], 90, [0])


def test_a_gps_service_message_is_timed_before_it_is_decoded(rig, monkeypatch):
    monkeypatch.setattr(gpsd, "time", SimpleNamespace(time=rig.time, monotonic=rig.monotonic))
    rig.slow(monkeypatch, gpsd.json, "loads", 3)
    rig.position._pref = "gpsd"
    watch = rig.position._watch = gpsd.Watch()
    stream = Mock()
    stream.recv.side_effect = [
        b'{"class":"TPV","mode":3,"time":"2025-01-01T00:00:04Z","lat":45,"lon":-73}\n', b""]

    def report(fix, details):
        rig.position._gpsd = fix, details

    watch._receive(stream, report)
    details = rig.position._gpsd[1]
    assert details["at"] == 100 and details["received"] == T
    rig.check(rig.start(), 4, [0])
