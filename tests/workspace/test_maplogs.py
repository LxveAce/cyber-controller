import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from math import sin
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import pytest

from src.core import map_logs, wardrive, wardrive_import
from src.core.storage import paths
from src.ui.web.workspace.kit import bindings, routes
from tests.test_map_file_fuzz import DB_ROW, DIV_SEED, XML_SEED, _database
from tests.test_web_map_files import CSV
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_drivefiles import INSPECT, PAGE, opened, result


@contextmanager
def recordings(folder, data=CSV.encode()):
    kept = patch.object(paths, "kept", side_effect=lambda name: folder / name)
    with opened(folder) as desk, kept:
        store = desk.store
        store.save(replace(store.load(desk.other), name="Ridge trail"))
        session = store.load(desk.key)
        part, = session.parts
        desk.path = store.session_dir(session.id) / part.filename
        desk.path.write_bytes(data)
        part = replace(part, bytes=len(data), sha256=sha256(data).hexdigest())
        pair = CSV.replace("-122.3", "179.5")
        pair += CSV.splitlines(True)[-1].replace("EE:01", "EE:02").replace("-122.3", "-179.5")
        original = store.add_original(session.id, "valley.csv", pair.encode())
        store.save(replace(session, parts=(part,), files=(original,)))
        desk.bench = Bench(desk.client, "library")
        rows = result(desk.bench, INSPECT, session=desk.key)["files"]["rows"]
        desk.original, desk.part = [row["open"] for row in rows]
        yield desk


def test_recording_panel_owns_log_commands():
    book = bindings.catalogue(routes.ROOT)
    expected = {"library.open", "library.analyze", "library.saveGPX",
                "library.saveKML", "library.saveGeoJSON"}
    commands = {cmd.id: cmd.panel for cmd in book.declared["drivefiles"]}
    assert all(commands[key] is commands["library.recording"] for key in expected)


@pytest.mark.parametrize("stage", ["open", "analyze", "save"])
def test_recording_continues_while_reading(tmp_path, stage):
    with recordings(tmp_path) as desk, ThreadPoolExecutor(max_workers=2) as workers:
        running = replace(desk.store.load(desk.other), state="running")
        desk.store.save(running)
        desk.bench = Bench(desk.client, "library")
        offer = desk.part
        if stage != "open":
            offer = result(desk.bench, offer)["analyze"]
        if stage == "save":
            offer = result(desk.bench, offer)["gpx"]
        owner, name = ((wardrive_import, "import_file") if stage == "open" else
                       (map_logs, "_save_export" if stage == "save" else "_convert_file"))
        read = getattr(owner, name)
        entered, release = Event(), Event()

        def held(*args, **kwargs):
            entered.set()
            assert release.wait(15)
            return read(*args, **kwargs)

        with patch.object(owner, name, held):
            reading = workers.submit(result, desk.bench, offer)
            try:
                if not entered.wait(10):
                    reading.result(timeout=1)
                    pytest.fail("The reader did not run")
                writing = workers.submit(desk.store.append, running.id, "observations", [{"seq": 1}])
                assert writing.result(timeout=3) == 1
            finally:
                release.set()
            reading.result(timeout=10)


def compare_preview(desk, kind):
    preview = result(desk.bench, desk.part)
    legacy = desk.client.post("/api/maps/import-file", json={"path": str(desk.path)},
                              headers=desk.headers)
    assert legacy.status_code == 200 and legacy.cache_control.no_store
    assert legacy.json["format"] == kind
    assert legacy.json["count"] == preview["count"]
    assert legacy.json.get("rejected_rows", []) == preview["rejectedRows"]
    assert [row[:2] for row in legacy.json["points"]] == [
        [p["lat"], p["lon"]] for batch in preview["map"]["batches"] for p in batch]
    return preview


def test_conversion(tmp_path):
    with recordings(tmp_path, CSV.encode() + b"bad,row\n") as desk:
        bench = desk.bench
        preview = compare_preview(desk, "wigle")
        assert preview["count"] == 1 and preview["rejectedRows"] == [2]
        assert preview["map"]["batches"][0][0]["lat"] == 47.6
        assert "Home" not in str(preview) and "AA:BB" not in str(preview)
        assert bench.send(preview["analyze"], nodes=0).state == "refused"
        report = result(bench, preview["analyze"], nodes=2)
        assert report["summary"]["networks"] == 1 and "2 node" in report["plan"]
        for kind in ("kml", "gpx", "geojson"):
            offer = report[kind]
            assert bench.send(offer, confirm=False).status == 428
            folder = tmp_path / "map-exports"
            assert not list(folder.glob("*." + kind))
            answer = bench.send(offer)
            assert answer.state == "done", answer
            assert "network names, addresses and locations" in answer.review
            assert "part.csv" in answer.review and kind in answer.review.lower()
            assert str(tmp_path) not in str(answer)
            saved = folder / answer.result["name"]
            assert saved.read_bytes() == getattr(wardrive, "wigle_csv_to_" + kind)(CSV).encode()
        assert "part.csv" not in str(desk.field.audit.call_args_list)
        assert result(bench, desk.original)["name"] == "valley.csv"


def test_no_fix(tmp_path):
    with recordings(tmp_path, CSV.replace("47.6,-122.3", "0,0").encode()) as desk:
        preview = result(desk.bench, desk.part)
        assert preview["count"] == 0 and "No mappable" in preview["note"]
        report = result(desk.bench, preview["analyze"])
        assert not report["kml"] and "valid location" in report["note"]


def test_analysis_counts_every_security_group(tmp_path):
    kinds = ["[ESS]", *["[WPA2-PSK-CCMP][ESS]"] * 2, *["[WEP][ESS]"] * 3, *["[UNFAMILIAR][ESS]"] * 4]
    rows = [f"02:00:00:00:01:{i:02X},Sample,{kind},2020,6,-42,47.6,-122.3,1,2,WIFI" for i, kind in enumerate(kinds)]
    data = "\n".join([*CSV.splitlines()[:2], *rows, ""]).encode()
    with recordings(tmp_path, data) as desk:
        report = result(desk.bench, result(desk.bench, desk.part)["analyze"])
        assert [report["summary"][group] for group in ("open", "wpa", "wep", "other")] == [1, 2, 3, 4]


@pytest.mark.parametrize("kind", ["netxml", "div_native", "kismet"])
def test_open_other_formats(tmp_path, kind):
    if kind == "kismet":
        path = tmp_path / "closed.kismet"
        _database(path)
        data = path.read_bytes()
    else:
        data = (DIV_SEED if kind == "div_native" else XML_SEED).encode()
    with recordings(tmp_path, data) as desk:
        preview = compare_preview(desk, kind)
        assert preview["count"] == 1 and not preview["analyze"]
        if kind == "kismet":
            Path(str(desk.path) + "-wal").write_bytes(b"busy")
            assert "Close Kismet" in desk.bench.send(desk.part).reason


def test_closed_only(tmp_path):
    with recordings(tmp_path) as desk:
        session = desk.store.load(desk.key)
        active = replace(session.parts[0], state="active")
        desk.store.save(replace(session, parts=(active,), state="running"))
        rows = result(desk.bench, INSPECT, session=desk.key)["files"]["rows"]
        assert not rows[1]["open"] and rows[0]["open"]["blocked"]
        assert desk.bench.send(desk.original).reason == "Stop the recording first."
        desk.store.save(replace(session, parts=(active,)))
        assert desk.bench.send(desk.part).state == "refused"


def test_oversize_rejection(tmp_path):
    path = tmp_path / "large.kismet"
    _database(path, (*DB_ROW[:5], "x" * 65537))
    with recordings(tmp_path, path.read_bytes()) as desk:
        preview = result(desk.bench, desk.part)
        assert preview["skippedOversize"] == preview["rejected"] == 1
        assert preview["rejectedRows"] == [1] and not preview["analyze"]


@pytest.mark.parametrize("data,reason", [
    (b"", "Unsupported wardrive format"),
    (b"SQLite format 3\0broken", "could not be parsed"),
    (None, "16 MiB"),
])
def test_bad_inputs(tmp_path, data, reason):
    if data is None:
        data = b"x" * (16 * 1024 * 1024 + 1)
    with recordings(tmp_path, data) as desk:
        answer = desk.bench.send(desk.part)
        assert answer.state == "refused" and reason in answer.reason


def test_scope(tmp_path):
    with recordings(tmp_path) as desk:
        bench = desk.bench
        analyze = result(bench, desk.part)["analyze"]
        report = result(bench, analyze)
        post = desk.client.post

        def forwarded(url, **kwargs):
            kwargs["headers"]["X-Forwarded-For"] = "192.0.2.1"
            return post(url, **kwargs)

        for gate in (patch.object(desk.field, "local_only", False),
                     patch.object(desk.field, "behind_proxy", True),
                     patch.object(desk.client, "post", forwarded)):
            with gate, patch.object(desk.store, "_saved_file", side_effect=AssertionError):
                for offer in (desk.part, analyze, report["kml"], report["gpx"], report["geojson"]):
                    assert bench.send(offer).state == "refused"
        _, bench.boot, _ = bootstrap(desk.client, PAGE + "?run=" + desk.other)
        bench.document = bench.boot["documentId"]
        assert bench.send(desk.part).state == "refused"


def test_swapped_before_and_after_review(tmp_path):
    with recordings(tmp_path) as desk:
        bench = desk.bench
        preview = result(bench, desk.part)
        report = result(bench, preview["analyze"])
        swapped = CSV.replace("Home", "Away").encode()
        desk.path.write_bytes(swapped)
        assert bench.send(preview["analyze"]).state == "refused"
        assert bench.send(report["kml"]).state == "refused"
        desk.path.write_bytes(CSV.encode())
        post = desk.client.post

        def swap(url, **kwargs):
            if "X-Workspace-Decision" in kwargs["headers"]:
                desk.path.write_bytes(swapped)
            return post(url, **kwargs)

        with patch.object(desk.client, "post", swap):
            answer = bench.send(report["kml"])
            assert answer.review and answer.state == "refused"
        assert not (tmp_path / "map-exports").exists()
        desk.path.rename(tmp_path / "moved.csv")
        assert "not found" in bench.send(desk.part).reason


def test_failed_write(tmp_path):
    with recordings(tmp_path) as desk:
        report = result(desk.bench, result(desk.bench, desk.part)["analyze"])
        with patch("src.core.field.files.atomic_write_private", side_effect=OSError("private")):
            answer = desk.bench.send(report["geojson"])
        assert answer.state == "refused" and "Could not save" in answer.reason
        assert "private" not in answer.reason


def test_open_offer(tmp_path):
    with opened(tmp_path) as desk:
        rows = result(desk.bench, INSPECT, session=desk.key)["files"]["rows"]
        assert rows[1]["open"]["$offer"] == "library.open"


def many_points(count):
    text = CSV[:CSV.index("AA:BB")]
    return (text + "".join(
        f"02:00:00:00:{i // 256:02X}:{i % 256:02X},Sample,[ESS],2020,6,-42,"
        f"{48 + 2 * sin(i / 450) + 0.18 * sin(i / 7):.5f},"
        f"{1 + i / 315 + 0.18 * sin(i / 4):.5f},0,0,WIFI\n"
        for i in range(count))).encode()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, recordings(Path(folder), many_points(5000)) as desk:
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = desk.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
