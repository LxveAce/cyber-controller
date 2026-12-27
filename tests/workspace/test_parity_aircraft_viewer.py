"""Aircraft evidence through the signed-in desktop, using replayed receiver input."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

import pytest

from src.core import install
from src.core.aircraft.captures import CaptureLibrary
from src.ui.web.workspace.handlers import parity_aircraft_viewer as viewer
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_parity_receiver_handoff import desktop, receiver
from tests.workspace.test_wire_drive_live import opened

PAGE = "/work/scan/aircraft"
ID = "aircraft.inspect"
CONTACT = "ABC123"
IDENTITY = "8D4840D6202CC371C32CE0576098"
BAD = "8D4840D6202CC371C32CE0576099"
STATUS = "8D4840D6E12808000000003492B6"
EVEN = "8D40621D58C382D690C8AC2863A7"
ODD = "8D40621D58C386435CC412692AD6"
AIR = "8DA05F219B06B6AF189400CBC33F"
GROUND = "8D485020994409940838175B284F"


def batch(d, at, **report):
    d.aircraft._batch("readsb", at, [dict({"hex": CONTACT}, **report)], [])


def change(d, action):
    if action == "reorder":
        batch(d, d.now, hex="010000", flight="DELTA")
    elif action == "jump":
        batch(d, d.now, lat=-44, lon=110)
    elif action == "stale":
        d.now += 70
        batch(d, d.now, rssi=-5)
    elif action == "expire":
        d.now += 301
        batch(d, d.now, hex="010000")
    elif action == "noFix":
        d.field.service("position").current = lambda: None
    elif action == "revision":
        d.field.device_manager.get_device("USB-A").connected = False
    else:
        assert not action


@contextmanager
def replay(root):
    with desktop(root) as d, patch.object(viewer, "time", lambda: d.now):
        position = d.field.service("position")

        def location():
            fix = position.current()
            return dict(usable=bool(fix), age_seconds=0, fix=fix.to_json() if fix else None)

        position.status = location
        d.radios.append(receiver(0))
        d.run = d.drive.start({"sources": ["aircraft"], "aircraft": {"source": "rtl_adsb"}})
        assert d.decoded.wait(3)
        d.now = int(time()) + 10
        for i in range(10):
            batch(d, d.now - 25 + i, hex=f"{0x10000+i:06X}", lat=52.01 + i / 100, lon=4)
        for i in range(253):
            at = d.now - 330 + i + (75 if i >= 101 else 0)
            batch(d, at, flight="ZERO", lat=52.2, lon=4 + i / 10000, alt_baro=i,
                  mag_heading=0, track=91, gs=0, ias=0, baro_rate=0, rssi=0,
                  squawk="0000", category="A1")
        d.library = d.field.service("capture_library")
        points = d.aircraft._tracker.route(CONTACT)
        frames = [IDENTITY, BAD, STATUS, EVEN, AIR, AIR, GROUND, GROUND]
        frames.extend([IDENTITY] * 1995)
        d.library.start([(CONTACT, "ZERO", p) for p in points],
                        [(d.now - 5, frame) for frame in frames])
        d.library.stop()
        yield d


@pytest.fixture
def desk(tmp_path):
    with replay(tmp_path) as d:
        _, boot, _ = bootstrap(d.client, PAGE)
        event = dict(id=ID, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=d.client.get(COMMANDS).json["revision"])

        def send(source="current", selected=CONTACT, nearest=False, **changes):
            data = dict(source=source, selected=selected, nearest=nearest)
            return d.client.post(INVOKE, headers=d.headers, json=event | {"request": data} | changes)

        d.send = send
        yield d


def read(d, *args, **kwargs):
    reply = d.send(*args, **kwargs)
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def key(d, label):
    return next(s["key"] for s in read(d)["sources"] if s["label"] == label)


def chosen(result):
    return next(row for row in result["rows"] if row.get("detail"))


def test_parity_confirmation_and_overload(desk):
    data = read(desk, key(desk, "Mode S"), "4840D6")
    assert data["checked"] == 2000
    assert data["rejected"] == 1 and data["dropped"] == 3
    assert {r["icao"] for r in data["rows"]} == {"4840D6", "A05F21", "485020"}
    row = chosen(data)
    assert row["flight"] == "KLM1023" and row["detail"]["emergency"] == 1
    assert row["detail"]["squawk"] == "1200"
    assert "40621D" not in str(data)


def test_reported_vectors_and_corroborated_altitude(desk):
    source = key(desk, "Mode S")
    air = chosen(read(desk, source, "A05F21"))["detail"]
    assert (air["heading"], air["course"], air["airspeed"], air["climb"]) == (244, None, 375, -2304)
    ground = chosen(read(desk, source, "485020"))["detail"]
    assert (ground["heading"], ground["course"], ground["speed"]) == (None, 182.9, 159.2)
    desk.library.start([], [(desk.now + t, frame) for t, frame in
                            [(0, ODD), (0, EVEN), (11, EVEN), (72, "5D40621D4F94D0")]])
    desk.library.stop()
    report = read(desk, key(desk, "Mode S"), "40621D")
    assert chosen(report)["detail"]["baro"] == 38000
    assert chosen(report)["posAge"] == 61 and chosen(report)["stale"]
    assert report["trail"][0]["lat"] == pytest.approx(52.257202)


def test_jump_and_position_expiry(desk):
    original = read(desk)
    change(desk, "jump")
    jump = read(desk)
    assert jump["rejected"] == 1 and jump["trail"] == original["trail"]
    change(desk, "stale")
    row = chosen(read(desk))
    assert row["posAge"] == 73 and row["age"] == 0
    assert row["stale"] and row["range"] is row["bearing"] is None


def test_proximity_reorder_and_expiry(desk):
    assert read(desk)["rows"][0]["icao"] == CONTACT
    nearest = read(desk, nearest=True)
    assert nearest["rows"][0]["icao"] == "010000"
    assert chosen(nearest)["icao"] == CONTACT
    change(desk, "reorder")
    reordered = read(desk)
    assert reordered["rows"][0]["flight"] == "DELTA"
    assert chosen(reordered)["flight"] == "ZERO"
    change(desk, "expire")
    expired = read(desk)
    assert [r["icao"] for r in expired["rows"]] == ["010000"]
    assert not expired["trail"] and "detail" not in expired["rows"][0]


def test_zero_and_missing_details(desk):
    row = chosen(read(desk))
    assert row["bearing"] == "N" and row["range"] > 22
    detail = row["detail"]
    assert detail["first"] == desk.now - 330 and detail["last"] == desk.now - 3
    assert detail["course"] == 91 and detail["geometric"] is None
    assert detail["squawk"] == "0000"
    assert all(detail[k] == 0 for k in ("heading", "speed", "airspeed", "climb", "strongest", "weakest"))


def test_saved_track_breaks_and_missing_fix(desk):
    source = key(desk, "Track")
    track = read(desk, source)
    assert len(track["trail"]) == 253
    assert [i for i, point in enumerate(track["trail"]) if point["gap"]] == [101]
    assert track["trail"][0]["altitude"] == 0
    assert track["trail"][-1]["range"] > 22
    assert chosen(track)["detail"]["course"] == 91 and chosen(track)["detail"]["heading"] is None
    change(desk, "noFix")
    fallback = read(desk, source)
    assert fallback["origin"] is None and chosen(fallback)["range"] is None
    assert fallback["trail"][-1]["range"] is None


def test_recorder_retains_feed_and_saves_following_reports(desk):
    assert "Shared" in read(desk)["state"]
    assert desk.owner.owner_of(receiver(0).id) == "aircraft"
    assert not desk.aircraft.status()["viewer"]
    batch(desk, desk.now, flight="LATER")
    desk.drive.stop(desk.run.id, keep=True)
    assert desk.owner.owner_of(receiver(0).id) is None
    saved = read(desk, key(desk, "Drive"))
    assert chosen(saved)["flight"] == "LATER"


def test_stale_or_unlisted_reads_refused(desk):
    assert desk.send(source="../file").status_code == 400
    assert desk.send(selected="invalid").status_code == 400
    assert desk.send(source="0" * 64).status_code == 409
    assert desk.send(revision=-1).status_code == 409
    assert desk.send(registryRevision="old").status_code == 409
    assert desk.client.post(INVOKE, json={}).status_code == 403
    change(desk, "revision")
    assert desk.send().status_code == 409
    assert desk.drive.running()


def test_idle_read_leaves_receivers_and_unfinished_files_alone(tmp_path):
    with opened(tmp_path) as (client, headers, field, _), patch.object(
            install, "aircraft_dir", return_value=tmp_path):
        library = CaptureLibrary(tmp_path / "captures")
        library.start([], [(time(), IDENTITY), (time(), STATUS)])
        library.stop()
        library.start([], [(time(), IDENTITY)])
        before = sorted(library.root.iterdir())
        boot = bootstrap(client, PAGE)[1]
        event = dict(id=ID, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=client.get(COMMANDS).json["revision"],
                     request=dict(source="current", selected="", nearest=False))
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == 200
        assert [entry["label"] for entry in reply.json["result"]["sources"]] == ["Mode S"]
        assert sorted(library.root.iterdir()) == before
        assert not {"aircraft", "capture_library"} & field._services.keys()


if __name__ == "__main__":
    # Keep the temporary desktop's first-run details out of the browser log.
    with TemporaryDirectory() as folder, redirect_stderr(StringIO()), replay(Path(folder)) as desk:
        print(json.dumps(PAGE), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            change(desk, message.pop("change"))
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
            reply = desk.client.open(**message)
            if path == INVOKE:
                assert desk.owner.owner_of(receiver(0).id) == "aircraft"
                assert desk.drive.running() and not desk.aircraft.status()["viewer"]
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
        batch(desk, desk.now + 1, flight="AFTER")
        desk.drive.stop(desk.run.id, keep=True)
        rows = desk.store.read(desk.run.id, "aircraft", 0, 100).rows
        assert any(r["callsign"] == "AFTER" for r in rows)
