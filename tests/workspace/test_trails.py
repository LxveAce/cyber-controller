import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from math import sin
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import pytest

from src.core import kept_files, map_trails
from src.core.storage import paths
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_drivefiles import PAGE, READ, opened, result


def fix(t, lat=48.25, lon=2.5, **extra):
    return dict(time_utc=t, lat=lat, lon=lon, **extra)


@contextmanager
def recording(folder, points=None):
    with opened(folder) as desk, patch.object(paths, "kept", side_effect=lambda key: folder / key):
        store = desk.store
        store.save(replace(store.load(desk.key), state="running"))
        if points is None:
            points = [fix(1), fix(2, lon=2.6), fix(40, lon=2.7)]
        store.append(desk.key, "track", points)
        desk.bench = Bench(desk.client, "library")
        desk.track = store.session_dir(desk.key) / "track.jsonl"
        desk.folder = folder / "trails"
        yield desk


def snapshot(desk):
    return result(desk.bench, "library.snapshot", session=desk.key)


def test_save_reviewed_prefix(tmp_path):
    with recording(tmp_path) as desk:
        bench = desk.bench
        row = next(r for r in result(bench, READ)["recordings"]["rows"] if r["id"] == desk.key)
        assert row["snapshot"]["$offer"] == "library.snapshot"
        assert "Stop the recording first" not in row["warnings"]
        assert not result(bench, "library.list")["rows"]
        view = result(bench, row["snapshot"])
        assert [p["segment"] for p in view["map"]["batches"][0]] == [1, 1, 2]
        save = view["save"]
        args = dict(name="Hill walk", replace=False)
        assert bench.send(save, confirm=False, **args).status == 428
        assert not desk.folder.exists()
        desk.store.append(desk.key, "track", [fix(42)])
        answer = bench.send(save, **args)
        assert answer.state == "done", answer
        assert "3 displayed GPS points" in answer.review and "private locations" in answer.review
        assert answer.result["name"] == "Hill_walk.geojson"
        data = json.loads((desk.folder / "Hill_walk.geojson").read_text())
        assert [f["geometry"]["coordinates"] for f in data["features"]] == [
            [[2.5, 48.25], [2.6, 48.25]], [[2.7, 48.25]]]
        item, = result(bench, "library.list")["rows"]
        assert result(bench, item["open"])["map"] == view["map"]
        assert snapshot(desk)["count"] == 4
        audit = str(desk.field.audit.call_args_list)
        assert "Hill" not in audit and "48.25" not in audit


def test_reader_does_not_block_appends(tmp_path):
    from src.ui.web.workspace import trails

    with recording(tmp_path) as desk, ThreadPoolExecutor(max_workers=2) as workers:
        entered, release = Event(), Event()
        decode = trails._decode_line

        def held(line):
            entered.set()
            assert release.wait(15)
            return decode(line)

        with patch.object(trails, "_decode_line", held):
            reading = workers.submit(snapshot, desk)
            try:
                assert entered.wait(10)
                writing = workers.submit(desk.store.append, desk.key, "track", [fix(41)])
                assert writing.result(timeout=3) == 1
            finally:
                release.set()
            assert reading.result(timeout=10)["count"] == 3
        assert snapshot(desk)["count"] == 4


def test_local_viewer_proxy_and_subset(tmp_path):
    with recording(tmp_path) as desk:
        bench = desk.bench
        save = snapshot(desk)["save"]
        result(bench, save, name="Track", replace=False)
        open_file = result(bench, "library.list")["rows"][0]["open"]
        with patch.object(desk.field, "local_only", False):
            assert not snapshot(desk)["save"]
            assert not result(bench, open_file)["save"]
            assert bench.send(save, name="Other", replace=False).state == "refused"
        post = desk.client.post

        def forwarded(url, **kwargs):
            kwargs["headers"]["X-Forwarded-For"] = "192.0.2.1"
            return post(url, **kwargs)

        for gate in (patch.object(desk.field, "behind_proxy", True),
                     patch.object(desk.client, "post", forwarded)):
            with (gate, patch.object(desk.store, "track_path", side_effect=AssertionError),
                  patch.object(map_trails, "known", side_effect=AssertionError)):
                assert bench.send("library.list").state == "refused"
                assert bench.send("library.snapshot", session=desk.key).state == "refused"
                assert bench.send(open_file).state == "refused"
                assert bench.send(save, name="Other", replace=False).state == "refused"
        _, bench.boot, _ = bootstrap(desk.client, PAGE + "?run=" + desk.other)
        bench.document = bench.boot["documentId"]
        with patch.object(desk.store, "track_path", side_effect=AssertionError):
            assert bench.send("library.snapshot", session=desk.key).state == "refused"
            assert bench.send(save, name="Other", replace=False).state == "refused"


def test_gaps_torn_tail_and_skips(tmp_path):
    points = [fix(0), fix(30), fix(61), fix(62, withheld=True), fix(63), fix(62),
              fix(65, sure=False), fix(67), fix(68, quality="none"), fix(69),
              fix(70, 0, 0), fix(71), fix(72, receiver="b"), fix(73, receiver="b", gapBefore=True),
              fix(None), fix(80), fix(81, lat=999)]
    with recording(tmp_path, points) as desk:
        with desk.track.open("ab") as stream:
            stream.write(b"x" * (1024 * 1024 + 1) + b"\nbroken\n")
            stream.write(json.dumps(fix(90)).encode() + b"\nunfinished")
        view = snapshot(desk)
        segments = [p["segment"] for p in view["map"]["batches"][0]]
        assert segments == [1, *range(1, 13)] and view["skipped"] == 7
        saved = result(desk.bench, view["save"], name="broken", replace=False)
        assert len(map_trails.load(saved["name"])) == view["count"]


def test_sampled_track(tmp_path):
    with recording(tmp_path, [fix(i, lon=i / 1000, gap_before=i == 1) for i in range(5002)]) as desk:
        view = snapshot(desk)
        assert view["count"] < view["total"] == 5002 and "Sampled track" in view["note"]
        assert [p["segment"] for p in view["map"]["batches"][0][:2]] == [1, 2]
        points = [(p["lat"], p["lon"]) for batch in view["map"]["batches"] for p in batch]
        assert points[0][1] == 0 and points[-1][1] == 5.001
        saved = result(desk.bench, view["save"], name="Sample", replace=False)
        assert map_trails.load(saved["name"]) == points
        assert result(desk.bench, result(desk.bench, "library.list")["rows"][0]["open"])["map"] == view["map"]


def test_old_file_limits_and_copy(tmp_path):
    with recording(tmp_path, []) as desk:
        bench = desk.bench
        assert "no GPS track" in bench.send("library.snapshot", session=desk.key).reason
        name = map_trails.save("Past", [[2, 3]] * 5000)
        path = desk.folder / name
        offer = result(bench, "library.list")["rows"][0]["open"]
        assert len(result(bench, offer)["map"]["batches"]) == 10
        for data, words in [(b"bad", "GeoJSON"), (b"x" * (1024 ** 2 + 1), "larger"),
                            (json.dumps(map_trails.to_geojson([[2, 3]] * 5001)).encode(), "5000")]:
            path.write_bytes(data)
            assert words in bench.send(offer).reason
        data = map_trails.to_geojson([[1, 2], [999, 2], [7, 8], [9, 10]], breaks=[3])
        path.write_text(json.dumps(data))
        view = result(bench, offer)
        assert [p["segment"] for p in view["map"]["batches"][0]] == [1, 2, 3]
        result(bench, view["save"], name="Copy", replace=False)
        path.write_text(json.dumps(data) + " ")
        assert bench.send(view["save"], name="Again", replace=False).state == "refused"


@pytest.mark.parametrize("change", ["source", "destination", "locked", "none"])
def test_replacement(tmp_path, change):
    with recording(tmp_path) as desk:
        bench = desk.bench
        save = snapshot(desk)["save"]
        target = desk.folder / map_trails.save("Hill walk", [[10, 20]])
        old = target.read_bytes()
        assert "taken" in bench.send(save, name="Hill_walk.geojson", replace=False).reason
        post = desk.client.post

        def confirm(url, **kwargs):
            if "X-Workspace-Decision" in kwargs["headers"]:
                if change == "source":
                    desk.track.write_bytes(desk.track.read_bytes().replace(b"48.25", b"48.75"))
                if change == "destination":
                    target.write_bytes(old + b" ")
            return post(url, **kwargs)

        lock = kept_files.names_locked

        @contextmanager
        def locked(folder):
            with lock(folder):
                if change == "locked":
                    target.write_bytes(old.replace(b"20", b"30"))
                yield

        with patch.object(desk.client, "post", confirm), patch.object(kept_files, "names_locked", locked):
            reply = bench.send(save, name="Hill walk", replace=True)
        assert "Replace Hill_walk.geojson" in reply.review and "will be lost" in reply.review
        if change == "none":
            assert reply.state == "done" and len(map_trails.load(target.name)) == 3
        else:
            assert reply.state == "refused", reply
            assert map_trails.load(target.name) == [(10, 30 if change == "locked" else 20)]


def test_write_failure_and_concurrent_saves(tmp_path):
    with recording(tmp_path) as desk:
        save = snapshot(desk)["save"]
        with patch("src.core.map_trails.os.replace", side_effect=OSError("private")):
            answer = desk.bench.send(save, name="Trip", replace=False)
        assert answer.reason == "The trail was not saved."
        assert not list(desk.folder.glob("*.part"))

        def write(value):
            try:
                return map_trails.save("Trip", [[value, 0]], expected_digest="")
            except map_trails.NameTaken:
                return "taken"

        with ThreadPoolExecutor(max_workers=2) as workers:
            assert sorted(workers.map(write, [1, 2])) == ["Trip.geojson", "taken"]


if __name__ == "__main__":
    sample = [fix(i, 65 + i / 180 + sin(i / 50) + 0.1 * sin(i / 8), 170 + i / 50)
              for i in range(501)]
    sample.extend([fix(503, 67.3, -179.6), fix(550, 67.6, -178.9), fix(553, 68.4, -177.4)])
    with TemporaryDirectory() as folder, recording(Path(folder), sample) as desk:
        map_trails.save("Old path", [[4, 8], [5, 8]])
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = desk.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
