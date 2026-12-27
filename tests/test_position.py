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


def test_forced_source_never_borrows_another_ports_fix(monkeypatch):
    monkeypatch.setattr(gpsd.socket, "create_connection", Mock(side_effect=ConnectionRefusedError))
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
    service.close()


def test_state_does_no_work_and_close_does_not_wait_for_connect(monkeypatch):
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    stream = Mock()
    stream.close.side_effect = closed.set

    def connect(address, timeout):
        entered.set()
        release.wait(3)
        return stream

    monkeypatch.setattr(gpsd.socket, "create_connection", connect)
    settings = Mock(return_value={})
    service = position.build(SimpleNamespace(gps_tracker=None, hub=FieldHub(), load_settings=settings))
    try:
        assert not service.status()["usable"]
        settings.assert_not_called()
        assert not entered.is_set()
        assert service.current() is None
        assert entered.wait(1)
        service.status()
        settings.assert_called_once_with()
        before = time.monotonic()
        service.close()
        assert time.monotonic() - before < 1
    finally:
        release.set()
        service.close()
    assert closed.wait(1)
    stream.sendall.assert_not_called()
    assert service.current() is None
    settings.assert_called_once_with()


def test_first_observation_starts_gps_and_close_interrupts_receive(monkeypatch):
    reading, closed = threading.Event(), threading.Event()
    stream = Mock()

    def receive(size):
        reading.set()
        closed.wait(3)
        return b""

    stream.recv.side_effect = receive
    stream.close.side_effect = closed.set
    monkeypatch.setattr(gpsd.socket, "create_connection", Mock(return_value=stream))
    service = position.PositionService(None, lambda: {}, FieldHub())
    try:
        assert service.nearest(time.time()) is None
        assert reading.wait(1)
        service.close()
        assert closed.is_set()
        stream.close.assert_called_once()
    finally:
        closed.set()
        service.close()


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
        service.start()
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
    gpsd.Watch().run(("localhost", 2947), lambda fix, info: reports.append(fix))
    assert reports == [None, None]
    stream.close.assert_called_once()


def test_automatic_holds_the_board_in_use(monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(gpsd.socket, "create_connection", Mock(side_effect=ConnectionRefusedError))
    tracker = GpsTracker(lambda port: (), clock=lambda: now)
    service = position.PositionService(tracker, lambda: {}, FieldHub())
    try:
        service.start()
        first = now
        for port in "BABABABA":
            tracker.update(sentence(GGA), port)
            assert service.current().source == "nmea:B"
            assert service.status()["source"] == "nmea:B"
            now += 0.5
        assert service.nearest(first).source == "nmea:B"
    finally:
        service.close()


def test_link_numbers_split_pairs_and_ignore_late_lines_and_closes():
    tracker = GpsTracker(lambda port: ())
    old = tracker.begin_link("A")
    tracker.update(sentence("BDRMC,235959,A,4807.038,N,01131.000,E,10,84,311225,,"), "A", token=old)
    new = tracker.begin_link("A")
    assert tracker.readings() == {} and not tracker.snapshot()["has_fix"]
    tracker.update(sentence(GGA), "A", token=old)
    assert tracker.readings() == {} and not tracker.snapshot()["has_fix"]
    tracker.update(sentence(GGA), "A", token=new)
    tracker.forget("A", token=old)
    fix, details = tracker.readings()["A"]
    assert fix.speed_mps is None and details["link"] == new and details["air"] == ()
    tracker.forget("A", token=new)
    assert tracker.readings() == {} and not tracker.snapshot()["has_fix"]


def test_gpsd_receipt_and_device_clocks(monkeypatch):
    now = time.time()
    clock = 123.0
    monkeypatch.setattr(time, "monotonic", lambda: clock)
    monkeypatch.setattr(time, "time", lambda: now)
    receiver = gpsd._Receiver()
    row = dict(mode=2, lat=12, lon=34, device="private")
    row["class"] = "TPV"
    receiver.update(row)
    assert receiver.details["utc"] is None
    clock += 6
    receiver.update({"class": "SKY", "hdop": 1})
    receiver.update({"class": "DEVICE", "path": "private"})
    assert receiver.details["at"] == 123
    assert receiver.details["received"] == now
    reading = position._reading(None, (receiver.fix, receiver.details), now, 0)
    assert not reading.source.usable and reading.source.reason == "stale"
    receiver.update(dict(row, time="bad date"))
    assert position._health(receiver.fix, receiver.details, now, 0)["reason"] == "invalid_time"
    receiver.update(dict(row, mode=1))
    assert "at" not in receiver.details
    receiver.update(row)
    receiver.update({"class": "DEVICE", "path": "different"})
    assert "received" not in receiver.details and receiver.fix is None


def test_inspection_never_applies_a_loss_or_recovery(monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    tracker = GpsTracker(lambda port: (), clock=lambda: now)
    settings = Mock(return_value={"gps": {"source": "A"}})
    service = position.PositionService(tracker, settings, FieldHub())
    tracker.update(sentence(GGA), "A")
    assert service.inspect().mode == "idle"
    assert not service.status()["usable"] and not tracker._listeners
    assert service._first is None
    settings.assert_not_called()
    first = service.current()
    start = service.inspect().changed
    now += 5
    assert service.inspect().expires == 0 and service.inspect().active
    now += 0.001
    assert not service.inspect().active and not service.status()["usable"]
    assert service.inspect().changed == start
    assert service.current() is None and service.inspect().changed == now
    now += 1
    tracker.update(sentence(GGA), "A")
    assert service.nearest(first.time_utc) == first
    service.close()


def test_sentence_pair_needs_the_same_air_answer():
    answers = iter([("running",), None])
    tracker = GpsTracker(lambda port: next(answers))
    tracker.update(sentence("BDRMC,235959,A,4807.038,N,01131.000,E,10,84,311225,,"), "A")
    tracker.update(sentence(GGA), "A")
    fix, details = tracker.readings()["A"]
    assert details["air"] is None and fix.speed_mps is None and not fix.sure


def test_negative_receipt_age_and_old_receiver_time_cannot_be_used():
    tracker = GpsTracker(lambda port: ())
    tracker.update(sentence(GGA), "A")
    fix, details = tracker.readings()["A"]
    for age in (-1, float("nan"), float("inf")):
        assert not position._health(fix, dict(details, age=age), fix.time_utc, 0)["usable"]
    assert position._health(fix, dict(details, utc=123), fix.time_utc, 0)["reason"] == "invalid_time"
