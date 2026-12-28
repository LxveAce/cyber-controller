"""Capture lifecycle through the authenticated workspace with replayed receiver inputs."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from datetime import datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import install
from src.core.aircraft import avr, captures, feed
from src.core.field.aircraft import AircraftPoint
from src.ui.web.workspace.handlers.parity_aircraft_captures import (
    FINISH,
    LIST,
    RECOVER,
    REMOVE,
    START,
    UNDO,
)
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_parity_receiver_handoff import desktop, receiver
from tests.workspace.test_wire_drive_live import opened

PAGE = "/work/scan/aircraft"
FRAME = "8D40621D58C382D690C8AC2863A7"
NEXT = "8D40621D58C386435CC412692AD6"


def seed(library, stamp):
    point = AircraftPoint(stamp, 52, 4, 800, 140, 20, 0, "1200", None, None, False)
    stem = library.start([("40621D", "FLY", point)], [(stamp, FRAME)])
    library.stop()
    for kind, tail in (("track", b"2025-"), ("avr", b"@123")):
        library._part(stem, kind).write_bytes(library.read(stem, kind) + tail)
    return stem


def route(d):
    _, boot, _ = bootstrap(d.client, PAGE)
    event = dict(documentId=boot["documentId"], revision=boot["revision"],
                 registryRevision=d.client.get(COMMANDS).json["revision"])

    def send(command, data, token=None, **changes):
        extra = {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"} if token else {}
        return d.client.post(INVOKE, headers=d.headers | extra,
                             json=event | dict(id=command, request=data) | changes)

    def apply(command, data):
        ask = send(command, data)
        assert ask.status_code == 428, ask.json
        return result(send(command, data, ask.json["decision"]))

    d.send = send
    d.apply = apply
    d.read = lambda: result(send(LIST, {"order": "newest"}))
    return d


def result(reply):
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def selection(d, state):
    return dict(record=next(i["key"] for i in d.read()["items"] if i["state"] == state))


@pytest.fixture
def offline(tmp_path):
    with opened(tmp_path) as (client, headers, field, _), patch.object(
            install, "aircraft_dir", return_value=tmp_path):
        library = captures.CaptureLibrary(tmp_path / "captures")
        stem = seed(library, 1735689600)
        yield route(SimpleNamespace(client=client, headers=headers, field=field,
                                    library=library, stem=stem))


def test_offline_review(offline):
    d = offline
    before = sorted(d.library.root.iterdir())
    data = d.read()
    assert not data["input"]["session"]
    assert {item["state"] for item in data["items"]} == {"saved", "interrupted"}
    for item in data["items"]:
        assert item["time"] == 1735689600
        assert len(item["files"]) == 2
        for file in item["files"]:
            path = (d.library._part if item["state"] == "interrupted" else d.library._final)(
                d.stem, file["type"])
            assert file["bytes"] == path.stat().st_size
    assert not {"aircraft", "capture_library"} & d.field._services.keys()
    assert sorted(d.library.root.iterdir()) == before
    assert d.send(LIST, dict(order="oldest"), revision=-1).status_code == 409
    assert d.send(START, dict(session="0" * 64)).status_code == 409
    assert d.send(REMOVE, dict(record="../outside")).status_code == 400
    assert d.client.post(INVOKE, json={}).status_code == 403


def test_recovery_keeps_completed_pair(offline):
    d = offline
    library = d.library
    original = {k: library.read(d.stem, k) for k in ("track", "avr")}
    selected = selection(d, "interrupted")
    report = d.apply(RECOVER, selected)
    assert sorted((r["rows"], r["lost"]) for r in report["recovered"]) == [(1, 4), (1, 5)]
    assert [i["state"] for i in report["items"]] == ["saved", "saved"]
    restored, = [i["stem"] for i in library.list() if i["stem"] != d.stem]
    for kind, before in original.items():
        assert library.read(d.stem, kind) == library.read(restored, kind) == before
        part, = (library.root / ".interrupted").glob("*/" + library._part(d.stem, kind).name)
        assert part.read_bytes().startswith(before) and part.stat().st_size > len(before)
    assert d.send(RECOVER, selected).status_code == 409


def test_review_rechecks_each_file_and_undo_refuses_collisions(offline):
    d = offline
    selected = selection(d, "saved")
    ask = d.send(REMOVE, selected)
    assert ask.status_code == 428
    assert all(ext in ask.json["consequences"] for ext in (".track.csv", ".frames.avr"))
    path = d.library._final(d.stem, "avr")
    changed = avr.format(0, NEXT).encode()
    path.write_bytes(changed)
    assert d.send(REMOVE, selected, ask.json["decision"]).status_code in (403, 409)
    assert path.read_bytes() == changed
    d.apply(RECOVER, selection(d, "interrupted"))
    target = next(row for row in d.read()["items"]
                  if any(file["name"] == path.name.split("_", 1)[1] for file in row["files"]))
    d.apply(REMOVE, dict(record=target["key"]))
    assert not path.exists()
    undo = selection(d, "removed")
    path.write_bytes(b"occupied")
    review = d.send(UNDO, undo)
    assert d.send(UNDO, undo, review.json["decision"]).status_code == 409
    assert path.read_bytes() == b"occupied"
    assert selection(d, "removed") == undo


def test_reversible_removal(offline):
    d = offline
    d.apply(RECOVER, selection(d, "interrupted"))
    before = {p.name: p.read_bytes() for p in d.library.root.iterdir() if p.is_file()}
    selected = selection(d, "saved")
    ask = d.send(REMOVE, selected)
    token = ask.json["decision"]
    result(d.send(REMOVE, selected, token))
    assert d.send(REMOVE, selected, token).status_code in (403, 409)
    assert len(d.library.list()) == 1
    route(d)
    d.apply(UNDO, selection(d, "removed"))
    assert {p.name: p.read_bytes() for p in d.library.root.iterdir() if p.is_file()} == before


@contextmanager
def simulated(root):
    with desktop(root) as d:
        d.library = d.field.service("capture_library")
        d.library._position = d.field.service("position")
        d.shift = None
        d.elapsed = 0
        d.now = int(time()) + 2
        d.library._position.status = lambda: dict(usable=d.shift is not None,
                                                 utc=d.now + (d.shift or 0),
                                                 utc_monotonic=d.elapsed)
        clock = SimpleNamespace(time=lambda: d.now, monotonic=lambda: d.elapsed)
        doc = dict(now=time(), aircraft=[dict(hex="40621D", flight="LOCAL", lat=52, lon=4)])
        with patch.object(captures, "time", clock), patch.object(feed, "read_json", return_value=doc):
            seed(d.library, 1735689600)
            seed(d.library, 1735776000)
            yield d


def batch(d, frame, flight):
    d.now += 1
    d.elapsed += 1
    d.aircraft._batch("rtl_adsb", d.now,
                      [dict(hex="40621D", flight=flight, lat=52, lon=4, alt_baro=500)], [frame])


def change(d, action):
    if action == "file":
        received = Event()
        unsubscribe = d.field.hub.subscribe("aircraft", lambda plane: received.set())
        d.aircraft.start_viewer("file")
        assert received.wait(3)
        unsubscribe()
    elif action == "off":
        d.aircraft.stop_viewer()
    elif action == "listen":
        d.radios.append(receiver(0))
        d.run = d.drive.start({"sources": ["aircraft"], "aircraft": {"source": "rtl_adsb"}})
        assert d.decoded.wait(3)
        batch(d, FRAME, "BEFORE")
    elif action == "live":
        batch(d, NEXT, "AFTER")
    elif action == "correct":
        d.shift = 90
        d.elapsed += 6
        batch(d, NEXT, "SHIFT")
    elif action == "low":
        d.elapsed += 6
        with patch.object(captures.shutil, "disk_usage", return_value=SimpleNamespace(free=1024)):
            batch(d, FRAME, "LOW")
    elif action == "close":
        d.aircraft.stop_viewer()
        assert d.drive.running() and d.owner.owner_of(receiver(0).id) == "aircraft"
        batch(d, NEXT, "LATER")
    elif action == "stale":
        d.field.device_manager.get_device("USB-A").connected = False
    else:
        assert not action


@pytest.fixture
def desk(tmp_path):
    with simulated(tmp_path) as d:
        change(d, "listen")
        yield route(d)


def start(d):
    return d.apply(START, dict(session=d.read()["input"]["session"]))["progress"]


def test_history_live_clock_and_viewer_close(desk):
    d = desk
    take = start(d)
    assert take["retained"] == {"points": 1, "frames": 3}
    assert take["clock"].startswith("Provisional")
    change(d, "live")
    change(d, "correct")
    active = d.read()["progress"]
    assert active["added"] == {"points": 2, "frames": 2}
    assert active["time"] == take["time"] + 90
    assert active["record"] == take["record"]
    assert active["clock"] == "GPS corrected +90 s"
    change(d, "close")
    closed = d.read()["progress"]
    assert not closed["active"] and closed["reason"] == "Viewer closed"
    stem = d.library.list()[0]["stem"]
    rows = d.library.read(stem, "track").decode().splitlines()[1:]
    assert [row.split(",")[2] for row in rows] == ["BEFORE", "AFTER", "SHIFT"]
    assert datetime.fromisoformat(rows[0].split(",")[0]).timestamp() == d.now - 3 + 90
    frames = [avr.parse(line) for line in d.library.read(stem, "avr").splitlines()]
    assert [frame for _, frame in frames[2:]] == [FRAME, NEXT, NEXT]
    assert frames[-1][0] - frames[-2][0] == 12_000_000
    d.drive.stop(d.run.id, keep=True)
    assert any(row["callsign"] == "LATER" for row in d.store.read(d.run.id, "aircraft", 0, 100).rows)


def test_low_space_keeps_partial_files(desk):
    d = desk
    start(d)
    change(d, "live")
    change(d, "low")
    progress = d.read()["progress"]
    assert not progress["active"] and "16 MiB" in progress["reason"]
    assert progress["added"] == dict(points=2, frames=1)
    stem = d.library.list()[0]["stem"]
    assert b"LOW" in d.library.read(stem, "track")
    assert len(d.library.read(stem, "avr").splitlines()) == 4
    assert d.drive.running()


def test_stale_session_and_record_refused(desk):
    d = desk
    selection = dict(session=d.read()["input"]["session"])
    ask = d.send(START, selection)
    d.aircraft.start_viewer("rtl_adsb")
    assert d.send(START, selection, ask.json["decision"]).status_code == 409
    assert not d.library.running()
    first = start(d)
    result(d.send(FINISH, dict(record=first["record"])))
    assert d.aircraft.status()["viewer"]
    second = start(d)
    assert second["record"] != first["record"]
    assert d.send(FINISH, dict(record=first["record"])).status_code == 409
    assert d.library.running()
    change(d, "close")


if __name__ == "__main__":
    # Keep the temporary desktop's first-run details out of the browser log.
    with TemporaryDirectory() as folder, redirect_stderr(StringIO()), simulated(Path(folder)) as desk:
        print(json.dumps(PAGE), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            change(desk, message.pop("change", ""))
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
            reply = desk.client.open(**message)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
