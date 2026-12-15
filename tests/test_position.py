import threading
import time
from functools import reduce
from operator import xor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.field.hub import FieldHub
from src.core.geo import gpsd, position
from src.core.gps_tracker import GpsTracker


GGA = "GNGGA,000000,4807.038,N,01131.000,E,2,08,0.9,545.4,M,,M,,"


def sentence(body):
    return "$" + body + f"*{reduce(xor, body.encode()):02X}"


def test_port_pairs_midnight_reports_without_changing_the_map_snapshot():
    tracker = GpsTracker(lambda port: ())
    tracker.update("$" + GGA, "A")
    assert tracker.snapshot()["has_fix"]
    assert tracker.fix_of("A") is None
    tracker.update(sentence("BDRMC,235959,A,4807.038,N,01131.000,E,10,84,311225,,"), "A")
    tracker.update(sentence(GGA), "A")
    fix = tracker.fix_of("A")
    assert (fix.source, fix.quality, fix.satellites, fix.alt_m) == ("nmea:A", "dgps", 8, 545.4)
    assert (fix.speed_mps, fix.track_deg) == (pytest.approx(5.14444), 84)
    assert time.gmtime(tracker.readings()["A"][1]["utc"]).tm_yday == 1
    tracker.update(sentence(GGA.replace("4807", "4861")), "B")
    tracker.update(sentence(GGA) + "0", "B")
    assert tracker.fix_of("B") is None


def test_delayed_placement_requires_a_current_fix(monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    tracker = GpsTracker(lambda port: (), clock=lambda: now)
    service = position.PositionService(tracker, lambda: {"gps": {"source": "A"}}, FieldHub())
    service.start()
    assert service.status()["state"] == "missing"
    tracker.update(sentence(GGA), "A")
    first = now
    now += 3
    tracker.update(sentence(GGA.replace("4807", "4810")), "A")
    service.set_source("nmea:A")
    assert service.nearest(first - 1) is None
    assert service.nearest(first).lat < service.current().lat
    now += 5
    assert service.current().time_utc == first + 3
    now += 5
    assert service.nearest(first) is None
    assert service.status()["state"] == "stale" and service.status()["valid"]
    now += 1
    assert "latitude" not in service.status()
    now += 5
    assert service.status()["reason"] == "silent"
    service.close()


def test_forced_source_never_borrows_another_ports_fix():
    tracker = GpsTracker(lambda port: None if port == "B" else ())
    service = position.PositionService(tracker, lambda: {"gps": {"max_hdop": 2}}, FieldHub())
    tracker.update(sentence(GGA), "A")
    tracker.update(sentence(GGA), "B")
    assert service.current().source == "nmea:A"
    service.set_source("nmea:B")
    assert service.current() is None and service.status()["state"] == "rejected"
    service.set_source("A")
    tracker.update(sentence(GGA.replace("0.9", "3.0")), "A")
    assert service.status()["reason"] == "hdop"
    tracker.update(sentence(GGA.replace(",2,08", ",0,08")), "A")
    assert service.status()["reason"] == "finding_satellites"
    service.set_source("off")
    assert service.current() is None and service.status()["state"] == "off"


def test_auto_uses_gpsd_until_the_receiver_disappears(monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    stream = Mock()
    connect = Mock(return_value=stream)
    monkeypatch.setattr(gpsd.socket, "create_connection", connect)
    ready, disconnect, fallback = threading.Event(), threading.Event(), threading.Event()

    def chunks():
        yield b'bad\n[]\n{"class":"DEVICE","path":"gps"}\n{"class":"SK'
        yield (b'Y","satellites":[{"used":true},{}],"hdop":1}\n'
               b'{"class":"TPV","mode":3,"lat":12,"lon":34,"epx":3,"epy":7}\n'
               b'{"class":"TPV","mode":3,"lat":13}\n')
        ready.set()
        disconnect.wait(2)
        yield b'{"class":"DEVICES","devices":[]}\n'

    stream.recv.side_effect = chunks()
    tracker = GpsTracker(lambda port: ())
    tracker.update(sentence(GGA), "A")
    settings = {"gps": {"gpsd_host": "receiver.test", "gpsd_port": 4321}}
    hub = FieldHub()
    service = position.build(SimpleNamespace(gps_tracker=tracker, hub=hub,
                                             load_settings=lambda: settings))
    try:
        assert ready.wait(2)
        connect.assert_called_once_with(("receiver.test", 4321), timeout=1.0)
        stream.sendall.assert_called_once_with(b'?WATCH={"enable":true,"json":true};\n')
        fix = service.current()
        assert (fix.source, fix.lat, fix.accuracy_m, fix.satellites) == ("gpsd", 12, 7, 1)
        assert service.status()["device"] == "gps"
        now += 6
        assert service.status()["sources"]["gpsd"]["state"] == "stale"
        hub.subscribe("status", lambda event: fallback.set() if event["source"] == "nmea:A" else None)
        disconnect.set()
        assert fallback.wait(2)
        assert service.current().source == "nmea:A"
        assert service.status()["sources"]["gpsd"]["state"] == "missing"
    finally:
        disconnect.set()
        service.close()
    stream.close.assert_called_once()


def test_gpsd_rejects_invalid_reports_and_ends_an_overlong_watch(monkeypatch):
    stream = Mock()
    monkeypatch.setattr(gpsd.socket, "create_connection", Mock(return_value=stream))
    stream.recv.side_effect = [b'{"class":"TPV","mode":2.0,"lat":1,"lon":2}\n'
                               b'{"class":"TPV","mode":2,"lat":91,"lon":2}\n',
                               *([b"x" * 8192] * 8), b"x"]
    reports = []
    gpsd.watch(("localhost", 2947), threading.Event(), lambda fix, info: reports.append(fix))
    assert reports == [None, None]
    stream.close.assert_called_once()
