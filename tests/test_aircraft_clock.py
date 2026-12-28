"""Aircraft times against a wrong system clock, a real GPS sentence and a computer that pauses."""

from datetime import UTC, datetime
from functools import reduce
from operator import xor
from types import SimpleNamespace

import pytest

from src.core import gps_tracker
from src.core.aircraft import avr, captures, service
from src.core.field.hub import FieldHub
from src.core.geo import gpsd, position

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

    def slow(self, monkeypatch, owner, name, seconds, *, after=False):
        """Let the clocks run on by *seconds* once, before or after the named step."""
        step = getattr(owner, name)
        pauses = [seconds]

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


@pytest.mark.parametrize("pause", PAUSES)
def test_a_pause_does_not_move_drive_times(rig, monkeypatch, pause):
    owner, name, after = PAUSES[pause]
    rig.gps(90)
    rig.now += 1
    changes = []
    rig.app._ctx.hub.subscribe("aircraft", changes.append)
    rig.app._drive = service._Drive("drive", T)
    rig.slow(monkeypatch, service.time if owner == "clock" else owner, name, 3, after=after)
    rig.batch()
    plane, = changes
    assert plane.last_seen == T + 91


@pytest.mark.parametrize("after", (False, True))
def test_a_reading_places_the_fix_when_it_was_heard(rig, monkeypatch, after):
    rig.gps(90)
    rig.now += 1
    rig.slow(monkeypatch, gps_tracker.time, "time", 2, after=after)
    fix, details = rig.tracker.readings()["fake"]
    assert fix.time_utc == T and details["received"] == T


def test_a_sentence_is_timed_before_the_port_is_looked_up(rig, monkeypatch):
    rig.slow(monkeypatch, rig.tracker, "_prints_from_air", 3)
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


def test_gps_service_time_is_paired_with_its_arrival(monkeypatch):
    clock = SimpleNamespace(now=T)

    def slow_time():
        clock.now += 3
        return clock.now

    monkeypatch.setattr(gpsd, "time", SimpleNamespace(
        time=slow_time, monotonic=lambda: clock.now - T + 100))
    receiver = gpsd._Receiver()
    receiver.update({"class": "TPV", "mode": 3, "lat": 45, "lon": -73,
                     "time": "2025-01-01T00:00:00Z"})
    assert receiver.details["utc"] == T and receiver.details["at"] == 100
