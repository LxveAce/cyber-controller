import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from src.core.aircraft import avr, feed
from src.core.aircraft.captures import CaptureLibrary
from src.core.aircraft.service import AircraftService
from src.core.aircraft.tracker import AircraftTracker
from src.core.field.aircraft import Aircraft
from src.core.field.files import atomic_write
from src.core.field.hub import FieldHub
from src.core.sdr.owner import ReceiverOwner


def test_file_precedes_http_and_rejects_stale_invalid_and_oversize(tmp_path, monkeypatch):
    monkeypatch.setattr(feed, "_FOLDERS", ())
    requests = []
    monkeypatch.setattr(feed, "_loopback", lambda *args: requests.append(args) or doc)
    path = tmp_path / "aircraft.json"
    now = time.time()
    for stamp in (True, float("nan"), now - 31):
        atomic_write(path, json.dumps(dict(now=stamp, aircraft=[])).encode())
        assert feed.read_json(tmp_path) is None
    monkeypatch.setattr(feed, "_LIMIT", 128)
    atomic_write(path, json.dumps(dict(now=now, aircraft=[])).encode() + b" " * 128)
    assert feed.read_json(tmp_path) is None

    rows = [{"hex": "abcdef", "flight": "TEST"}]
    doc = dict(now=now, aircraft=rows)
    atomic_write(path, json.dumps(doc).encode())
    stop = threading.Event()
    batches = []

    def receive(*batch):
        batches.append(batch)
        stop.set()

    stream = feed.Feed(None, None, {"json_dir": tmp_path}, stop, receive, lambda *_: None)
    stream.run("auto", "", lambda: False)
    stream._accept("external", feed.read_json(tmp_path))
    assert batches == [("external", now, rows, [])]
    assert not requests
    stop.clear()
    feed.Feed(None, None, {}, stop, receive, lambda *_: None).run("auto", "", lambda: False)
    assert requests == [(8080, "/data/aircraft.json")]


def test_track_extremes_and_position_gaps():
    tracker = AircraftTracker()
    fix = SimpleNamespace(lat=50, lon=4)
    report = dict(hex="abc123", flight=" TEST ", squawk="1238", category="A0", lon=4)
    assert tracker.update(dict(report, hex="~abc123")) is None
    first = tracker.update(dict(report, lat=50.2, rssi=-14), now=100)
    assert first.closest.distance_km is None
    assert not first.squawk and not first.category
    for at, lat in ((101, 51), (102, 50.5), (170, 52)):
        plane = tracker.update(dict(report, lat=lat, rssi=-9), now=at, fix=fix)
    assert tracker.snapshot() == [Aircraft.from_json(plane.to_json())]
    assert (plane.closest.lat, plane.furthest.lat) == (50.5, 52)
    assert (plane.rssi_weakest, plane.rssi_strongest) == (-14, -9)
    tracker.update(dict(report, lat=52, seen_pos=1), now=171)
    tracker.update(dict(report, lat=True), now=172)
    assert [p.gap_before for p in tracker.route("ABC123")] == [False, False, False, True]
    assert tracker.get("ABC123").placements == 4


def test_airspeed_prefers_true_speed_and_preserves_zero():
    tracker = AircraftTracker()
    row = dict(hex="ABC123", gs=110)
    first = tracker.update(dict(row, tas=True, ias=-1), now=100)
    assert first.airspeed_kt is None and first.placements == 0
    assert tracker.update(dict(row, ias=90), now=101).airspeed_kt == 90
    assert tracker.update(dict(row, tas=0, ias=95), now=102).airspeed_kt == 0
    assert tracker.update(row, now=103).airspeed_kt == 0
    assert tracker.update(row, now=404).airspeed_kt is None


def test_placement_total_outlasts_the_route_buffer():
    tracker = AircraftTracker()
    for tick in range(2001):
        tracker.update(dict(hex="123ABC", lat=50, lon=4), now=100 + tick)
    assert len(tracker.route("123ABC")) == 2000
    assert tracker.get("123ABC").placements == 2001


def test_raw_counter_survives_a_decoder_restart():
    tracker = AircraftTracker()
    row = dict(hex="ABC123", messages=2, seen=0.1, alt_baro=3000, geom_delta=125, tas=135)
    plane = tracker.update(row, now=100, source="rtl_adsb")
    assert plane.alt_geom_ft == 3125 and plane.airspeed_kt == 135
    assert tracker.update(dict(row, seen=0.2), now=100.14, source="rtl_adsb") is None
    tracker.new_decoder()
    new = tracker.update(dict(hex="ABC123", messages=2), now=102, source="rtl_adsb")
    assert new.messages == 4 and new.alt_baro_ft is None and new.airspeed_kt is None


def _service(tmp_path, monkeypatch):
    owner = ReceiverOwner()
    library = CaptureLibrary(tmp_path)
    position = SimpleNamespace(fix=None, current=lambda: position.fix,
                               status=lambda: dict(usable=position.fix is not None))
    ctx = SimpleNamespace(hub=FieldHub(), load_settings=lambda: {})
    changes = []
    ctx.hub.subscribe("aircraft", changes.append)
    receiver = SimpleNamespace(kind="rtlsdr", id="rtlsdr:index2", index=2)
    monkeypatch.setattr(feed.discovery, "list_receivers", lambda: [receiver])
    monkeypatch.setattr(feed.programs, "find", lambda name: SimpleNamespace(name=name, path=name))
    return AircraftService(owner, position, library, ctx), owner, library, position, changes


def test_owned_decoder_respects_busy_receiver_and_reads_final_json(tmp_path, monkeypatch):
    _, owner, _, position, batches = _service(tmp_path, monkeypatch)
    stop = threading.Event()
    stream = feed.Feed(owner, position, {}, stop, lambda *b: batches.append(b), lambda *_: None)
    monkeypatch.setattr(feed.install, "sdr_dir", lambda: tmp_path)
    receiver = "rtlsdr:index2"

    def run(argv, **kwargs):
        assert owner.owner_of(receiver) == "aircraft"
        assert argv[0] == "readsb" and argv[argv.index("--device") + 1] == "2"
        folder = Path(argv[argv.index("--write-json") + 1])
        assert folder.parent == tmp_path
        doc = dict(now=time.time(), aircraft=[dict(hex="123ABC")])
        atomic_write(folder / "aircraft.json", json.dumps(doc).encode())
        stop.set()
        return SimpleNamespace(seen_gone=True)

    monkeypatch.setattr(feed.runner, "run_program", run)
    other = owner.claim(receiver, "listen")
    assert stream._receive("auto", receiver) == "busy"
    assert owner.owner_of(receiver) == "listen"
    owner.release(other)
    stream.run("readsb", receiver, lambda: False)
    assert owner.owner_of(receiver) is None
    assert batches[0][0] == "readsb" and batches[0][2] == [{"hex": "123ABC"}]


def test_drive_joins_raw_viewer_and_capture_keeps_frames_before_parity(tmp_path, monkeypatch):
    service, owner, library, position, changes = _service(tmp_path, monkeypatch)
    ready = threading.Event()
    streams = []

    def run(argv, *, on_bytes, should_cancel, **kwargs):
        streams.append((argv, on_bytes))
        ready.set()
        while not should_cancel():
            time.sleep(0.01)
        return SimpleNamespace(seen_gone=True)

    monkeypatch.setattr(feed.runner, "run_program", run)
    try:
        assert not service.capture(True)["ok"]
        assert not service.start_viewer("https://example.com", "")["ok"]
        assert service.start_viewer("rtl_adsb", "rtlsdr:index2")["ok"]
        assert ready.wait(3)
        (argv, send), = streams
        assert argv == ["rtl_adsb", "-d", "2", "-S"]
        send(b"*00000000000000;\n")
        stem = service.capture(True)["stem"]
        assert service.start("drive", {})["shared"]
        assert service.start("drive", {})["shared"]
        send(b"*8D4840D6202CC371C32CE0576098;\n" * 2)
        assert service.detail("4840d6")["callsign"] == "KLM1023"
        assert not changes
        position.fix = SimpleNamespace(lat=52, lon=4)
        send(b"*8D40621D58C382D690C8AC2863A7;\n" + b"*8D40621D58C386435CC412692AD6;\n" * 2)
        assert changes[-1].icao == "40621D" and changes[-1].closest.distance_km > 0
        assert len(service.route("40621d")) == 1
        page = service.list()
        assert page.rows[0]["icao"] == "40621D"
        assert not service.list(page.next_cursor).rows
        assert service.stop()["viewer"]
        assert len(streams) == 1 and owner.owner_of("rtlsdr:index2") == "aircraft"
        assert service.stop_viewer()["state"] == "off"
        assert owner.owner_of("rtlsdr:index2") is None
        assert b"40621D" in library.read(stem, "track")
        raw = library.read(stem, "avr").splitlines()
        assert len(raw) == 6 and raw[0].endswith(b"00000000000000;")
        assert avr.parse(raw[0])[0] <= avr.parse(raw[-1])[0] < 120_000_000
    finally:
        service.close()


def test_drive_keeps_counting_after_fix_loss_and_viewer_detach(tmp_path, monkeypatch):
    service, _, _, position, changes = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(feed.Feed, "run", lambda stream, *args: stream.stop.wait())
    try:
        assert service.start("drive", {})["ok"]
        assert service.start_viewer()["shared"]
        assert service.stop_viewer()["drive"]
        row = dict(hex="112233", lat=50.1, lon=4, tas=134, ias=120)
        service._batch("external", time.time(), [row], [])
        assert not changes
        position.fix = SimpleNamespace(lat=50, lon=4)
        now = time.time() + 1
        service._batch("external", now, [dict(row, seen=30), dict(row, lat=60)], [])
        assert len(changes) == 1 and changes[0].closest is None
        service._batch("external", now + 2, [row], [])
        position.fix = None
        service._batch("external", now + 4, [dict(row, lat=51)], [])
        assert changes[-1].messages == 3
        assert [plane.placements for plane in changes] == [0, 1, 2]
        assert changes[-1].airspeed_kt == service.detail("112233")["airspeed_kt"] == 134
        assert service.list().rows[0]["placements"] == 4
        assert changes[-1].closest == changes[-1].furthest == changes[-2].closest
    finally:
        service.close()


def test_live_frames_follow_the_offset_the_recording_started_with(tmp_path, monkeypatch):
    service, _, library, position, _ = _service(tmp_path, monkeypatch)
    library._position = position
    monkeypatch.setattr(feed.Feed, "run", lambda stream, *args: stream.stop.wait())
    frame = "8D40621D58C382D690C8AC2863A7"
    position.status = lambda: dict(
        usable=True, utc=time.time() + 90, utc_monotonic=time.monotonic())
    try:
        assert service.start_viewer()["ok"]
        now = time.time()
        service._batch("rtl_adsb", now, [], [frame])
        assert service.capture(True)["ok"] and service.capture(False)["ok"]
        position.status = lambda: dict(usable=False)
        stem = service.capture(True)["stem"]
        service._batch("rtl_adsb", now + 2, [], [frame])
        service.stop_viewer()
        first, last = (avr.parse(line)[0] for line in library.read(stem, "avr").splitlines())
        assert abs(last - first - 24_000_000) < 120
    finally:
        service.close()
