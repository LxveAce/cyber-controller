import gzip
import io
import json
import sys
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import pytest

from src.core import log_import
from src.core.aircraft.captures import TRACK_HEADER
from src.core.aircraft.files import read_aircraft_gz, write_drive_files
from src.core.drive import summary_csv
from src.core.lora.files import write_mesh_files
from src.security import win_acl
from tests.test_archive_workspace import CSV, DATA, GZ, PART
from tests.test_qm_import import LOG, NAME, STAMP, STEM, Importer
from tests.workspace.test_drivefiles import opened, result
from tests.workspace.test_filefield import STAGE, headers

CHOOSE = "library.choose"
FOLDER = "library.folder"


@contextmanager
def library(root):
    with opened(root) as state, patch.object(
        win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)
    ):
        yield state


@pytest.fixture
def desk(tmp_path):
    with library(tmp_path) as state:
        yield state


def upload(bench, items, command=CHOOSE):
    keys = []
    for name, data in items:
        values = headers(bench, command, name) | {"X-Stage-Field": "files"}
        if keys:
            values["X-Stage-First"] = keys[0]
        reply = bench.client.post(STAGE, headers=values, data=data, content_type="application/octet-stream")
        assert reply.status_code == 200, reply.status_code
        keys.append(reply.json["key"])
    return keys


def test_review_and_save(desk):
    bench = desk.bench
    before = desk.store.list()
    keys = upload(bench, [(NAME, LOG + b"broken\n"), (STEM + "-1.wigle.csv", LOG),
                          (STEM + "-2.wigle.csv", LOG), ("other.csv", b"bad")])
    preview = result(bench, CHOOSE, files=keys)
    rows = preview["files"]
    assert [row["eligible"] for row in rows] == [True, True, False, False]
    assert rows[0]["bad"] == 1 and "original only" in rows[0]["reason"]
    assert "Duplicate" in rows[2]["reason"] and "Unsupported" in rows[3]["reason"]
    fields = dict(name="Summer", include=[1, 2], changed=False)
    assert bench.send(preview["save"], **(fields | dict(include=[3]))).state == "refused"
    cancel = bench.send(preview["save"], confirm=False, **fields)
    assert cancel.status == 428 and "2 files" in cancel.review
    assert desk.store.list() == before
    saved = result(bench, preview["save"], **fields)
    item = desk.store.load(saved["id"])
    assert item.origin == "import" and item.state == "stopped" and item.row_policy == "full"
    assert all(file.origin == "upload" for file in item.files)
    assert item.counts["rows"] == 2 and len(item.files) == len(item.parts) == 2
    assert desk.store.read_file(item.id, "originals", NAME) == LOG + b"broken\n"
    assert all(s in desk.store.list() for s in before)
    assert not desk.client.application.extensions["cc_staged"].copies
    audit = str(desk.field.audit.call_args_list)
    assert all(word not in audit for word in [*keys, NAME, "Summer", item.files[0].sha256])


def test_finished_logs_keep_all_originals_and_report_stream_counts(desk):
    now = 1800000000
    planes = read_aircraft_gz(gzip.compress(json.dumps(
        dict(now=now, aircraft=[{"hex": "abc123", "seen": 1}])).encode()))
    peers = [dict(network="meshtastic", node_id="1234abcd", public_key="", name="", short_name="",
                  role="", first_seen=now, last_seen=now, heard=1, origin="import", via_mqtt=False)]
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wave_file:
        wave_file.setparams((1, 2, 12000, 1, "NONE", ""))
        wave_file.writeframes(bytes(2))
    evidence = dict(time=now, transport="wifi", address="device", category="other",
                    confidence="low", alert=True)
    inputs = {
        NAME: LOG,
        STEM + ".summary.csv": summary_csv.write([]).encode(),
        STEM + ".track.csv": TRACK_HEADER.encode(),
        STEM + ".frames.avr": b"*0123456789ABCD;\n",
        STEM + "_121.500MHz_AM.wav": audio.getvalue(),
        "recon_" + STAMP + ".jsonl": json.dumps(evidence).encode(),
        **write_drive_files(planes, STEM),
        **write_mesh_files(peers, [], STEM),
    }
    bench = desk.bench
    view = result(bench, CHOOSE, files=upload(bench, inputs.items()))
    rows = view["files"]
    assert len(rows) == 10 and all(row["eligible"] for row in rows)
    assert sum("Original only" in row["reason"] for row in rows) == 3
    saved = result(bench, view["save"], include=list(range(1, 11)), changed=False, name="Trip")
    assert [saved[field] for field in ("files", "observations", "alerts", "aircraft", "mesh")] == [10, 1, 1, 1, 1]
    for name, data in inputs.items():
        assert desk.store.read_file(saved["id"], "originals", name) == data


def test_bad_files_have_reasons_beside_good_ones(desk):
    keys = upload(desk.bench, [(NAME, b"<html>unfinished"), (STEM + "-1.wigle.csv", LOG),
                               (STEM + "-2.wigle.csv", LOG[:-3])])
    rows = result(desk.bench, CHOOSE, files=keys)["files"]
    assert [row["eligible"] for row in rows] == [False, True, False]
    assert "Invalid header" in rows[0]["reason"]
    assert rows[2]["bad"] == 1 and "No complete rows" in rows[2]["reason"]


def test_live_append_during_preview_and_import(desk):
    desk.store.save(replace(desk.store.load(desk.key), state="running"))
    bench = type(desk.bench)(desk.client, "library")
    keys = upload(bench, [(NAME, LOG)])
    entered, release = Event(), Event()
    inspect = log_import.inspect_file

    def pause(*args):
        entered.set()
        assert release.wait(15)
        return inspect(*args)

    with patch.object(log_import, "inspect_file", pause), ThreadPoolExecutor(max_workers=2) as workers:
        pending = workers.submit(result, bench, CHOOSE, files=keys)
        try:
            assert entered.wait(10)
            assert workers.submit(desk.store.append, desk.key, "track", [{"time": 1}]).result(timeout=5) == 1
        finally:
            release.set()
        view = pending.result(timeout=10)
    saved = result(bench, view["save"], include=[1], changed=False, name="Separate")
    assert saved["id"] != desk.key and desk.store.load(desk.key).state == "running"
    assert desk.store.read(desk.key, "track", 0, 2).rows == [{"time": 1}]
    assert not desk.store.read(desk.key, "observations", 0, 2).rows


def test_legacy_save_after_review_cannot_shrink_the_selection(desk, tmp_path):
    keys = upload(desk.bench, [(NAME, LOG), (STEM + "-1.wigle.csv", LOG * 2)])
    view = result(desk.bench, CHOOSE, files=keys)
    importer = Importer(desk.store, tmp_path / "legacy")
    other = importer.stage(NAME, LOG)
    commit = log_import.commit

    def compete(*args):
        importer.commit([other["id"]], {"name": "First"})
        return commit(*args)

    with patch.object(log_import, "commit", compete):
        reply = desk.bench.send(view["save"], include=[1, 2], name="Second", changed=False)
    assert reply.review and reply.state == "refused"
    assert [item.name for item in importer.history()] == ["First"]


def test_replacement_clear_and_gates(desk):
    bench = desk.bench
    initial = upload(bench, [(NAME, LOG)])
    offer = result(bench, CHOOSE, files=initial)["save"]
    with patch.object(desk.field, "local_only", False):
        assert bench.send(CHOOSE, files=initial).state == "refused"
        assert bench.send(offer, include=[1], name="Copy", changed=False).state == "refused"
    with patch.object(desk.field, "behind_proxy", True):
        assert bench.send("library.clear").state == "refused"
    new = upload(bench, [(NAME, LOG)])
    assert bench.send(CHOOSE, files=initial).state == "refused"
    assert bench.send(FOLDER, files=new).state == "refused"
    assert bench.send(CHOOSE, files=new * 2).state == "refused"
    result(bench, "library.clear")
    assert not desk.client.application.extensions["cc_staged"].copies


def test_same_name_and_changed_file(desk):
    bench = desk.bench
    copy = LOG.replace(b"2412", b"5955")
    fields = dict(include=[1], name="Walk", changed=False)
    keys = upload(bench, [(NAME, LOG), (NAME, copy)], FOLDER)
    preview = result(bench, FOLDER, files=keys)
    assert "separate" in bench.send(preview["save"], **(fields | dict(include=[1, 2]))).reason
    saved = result(bench, preview["save"], **fields)
    assert desk.store.load(saved["id"]).files[0].origin == "folder"
    bench = type(bench)(desk.client, "library")
    preview = result(bench, CHOOSE, files=upload(bench, [(NAME, copy)]))
    assert "Changed" in preview["files"][0]["reason"]
    assert "confirm" in bench.send(preview["save"], **fields).reason
    result(bench, preview["save"], **(fields | dict(changed=True)))
    assert len([s for s in desk.store.list() if s.origin == "import"]) == 2


@pytest.mark.parametrize("change", ["bytes", "history", "expiry", "failed"])
def test_changed_at_confirmation(desk, change):
    bench = desk.bench
    staged = desk.client.application.extensions["cc_staged"]
    keys = upload(bench, [(NAME, LOG)])
    offer = result(bench, CHOOSE, files=keys)["save"]
    post = desk.client.post

    def confirm(url, **values):
        if "X-Workspace-Decision" in values["headers"]:
            if change == "bytes":
                handle = staged.copies[keys[0]].handle
                handle.seek(0)
                handle.write(b"x")
            elif change == "expiry":
                staged.clock = lambda: float("inf")
            elif change == "history":
                desk.store.create("live", "New recording")
            elif change == "failed":
                with patch.object(desk.store, "write_snapshot", side_effect=OSError("private")):
                    return post(url, **values)
        return post(url, **values)

    with patch.object(desk.client, "post", confirm):
        reply = bench.send(offer, name="Morning", include=[1], changed=False)
    assert reply.review and reply.state == "refused", reply.state
    assert "private" not in reply.reason
    assert not [s for s in desk.store.list() if s.origin == "import"]


ARCHIVE = "library.archivePreview"


def test_recover_only_missing_companions(desk):
    bench = desk.bench
    before = desk.store.list()
    files = [(PART, DATA), (CSV, b"complete"), ("wrong.part", b"{")]
    keys = upload(bench, files, ARCHIVE)
    view = result(bench, ARCHIVE, files=keys)
    assert view["missing"] == [GZ] and view["present"] == [CSV] and view["accepted"] == 1
    assert "2, 3" in view["rejected"][0] and "File 3" in view["rejected"][1]
    assert [item["index"] for item in view["inputs"]] == [1, 2, 3]
    assert view["inputs"][0]["bytes"] == len(DATA)
    cancel = bench.send(view["save"], confirm=False)
    assert cancel.status == 428 and "1 missing file" in cancel.review
    assert desk.store.list() == before
    create = desk.store.create

    def publish(*args):
        assert Importer(desk.store).state()["running"]
        return create(*args)

    with patch.object(desk.store, "create", publish):
        saved = result(bench, view["save"])
    item = desk.store.load(saved["id"])
    assert [f.name for f in item.files] == [GZ] and item.state == "stopped"
    assert read_aircraft_gz(desk.store.read_file(item.id, "originals", GZ))[0].icao == "ABC123"
    assert bench.send(view["save"]).state == "refused"
    bench = type(bench)(desk.client, "library")
    again = result(bench, ARCHIVE, files=upload(bench, files, ARCHIVE))
    assert not again.get("save") and not again["missing"]
    (desk.store.session_dir(item.id) / "originals" / GZ).write_bytes(b"changed")
    assert bench.send(ARCHIVE, files=upload(bench, files, ARCHIVE)).state == "refused"
    assert all(word not in str(desk.field.audit.call_args_list) for word in [*keys, PART, GZ])


def test_recovery_limits_conflicts_and_gates(desk):
    bench = desk.bench
    invalid = json.loads(DATA)
    invalid["aircraft"] += [[]] * 11
    batch = [(PART, json.dumps(invalid).encode()), (PART, DATA)]
    keys = upload(bench, batch + [(f"other-{i}", b"?") for i in range(30)], ARCHIVE)
    values = headers(bench, ARCHIVE, "another") | {"X-Stage-Field": "files", "X-Stage-First": keys[0]}
    assert bench.client.post(STAGE, headers=values, data=b"?", content_type="application/octet-stream").status_code == 400
    with patch.object(desk.field, "local_only", False):
        assert bench.send(ARCHIVE, files=keys).state == "refused"
    assert bench.send(CHOOSE, files=keys).state == "refused"
    first = desk.client.application.extensions["cc_staged"].copies[keys[0]]
    with patch.object(first, "ref", replace(first.ref, size=64 * 1024**2)):
        assert bench.send(ARCHIVE, files=keys).state == "refused"
    view = result(bench, ARCHIVE, files=keys)
    assert view["conflicts"] and not view.get("save") and "3 more" in view["rejected"][0]
    assert bench.send("library.archiveRecover", ref=keys[0]).state == "refused"
    bad = headers(bench, ARCHIVE, "CON.json") | {"X-Stage-Field": "files"}
    assert bench.client.post(STAGE, headers=bad, data=b"?", content_type="application/octet-stream").status_code == 400


@pytest.mark.parametrize("change", ["companion", "journal", "failed", "saved", "expired"])
def test_recovery_rechecks_before_publication(desk, change):
    bench = desk.bench
    staged = desk.client.application.extensions["cc_staged"]
    keys = upload(bench, [(PART, DATA), (CSV, b"complete")], ARCHIVE)
    offer = result(bench, ARCHIVE, files=keys)["save"]
    with patch.object(desk.field, "behind_proxy", True):
        assert bench.send(offer).state == "refused"
    post = desk.client.post

    def confirm(url, **values):
        if "X-Workspace-Decision" in values["headers"]:
            if change == "saved":
                session = desk.store.load(desk.key)
                item = desk.store.add_original(session.id, GZ, b"already saved")
                desk.store.save(replace(session, files=(*session.files, item)))
            elif change == "expired":
                staged.clock = lambda: float("inf")
            elif change == "failed":
                with patch.object(desk.store, "write_snapshot", side_effect=OSError("private")):
                    return post(url, **values)
            else:
                handle = staged.copies[keys[1 if change == "companion" else 0]].handle
                handle.seek(0)
                handle.write(b"x")
        return post(url, **values)

    with patch.object(desk.client, "post", confirm):
        reply = bench.send(offer)
    assert reply.review and reply.state == "refused"
    assert "private" not in reply.reason
    assert not [s for s in desk.store.list() if s.origin == "import"]
    if change == "saved":
        assert desk.store.read_file(desk.key, "originals", GZ) == b"already saved"
        bench = type(bench)(desk.client, "library")
        view = result(bench, ARCHIVE, files=upload(bench, [(PART, DATA)], ARCHIVE))
        assert view["conflicts"] == [GZ] and not view.get("save")


if __name__ == "__main__":
    with TemporaryDirectory() as folder, library(Path(folder)) as state:
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("tell") == "journal":
                print(json.dumps(dict(name=PART, text=DATA.decode(), csv=CSV, gz=GZ)), flush=True)
                continue
            message["data"] = message.pop("body")
            if message["headers"].get("origin") == "https://workspace.invalid":
                message["headers"]["origin"] = "http://localhost"
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
