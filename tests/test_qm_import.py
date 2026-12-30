import gzip
import io
import json
import wave
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from flask import Flask

from src.core.aircraft.captures import TRACK_HEADER
from src.core.drive import exports, summary_csv
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.files import atomic_write
from src.core.wardrive import WIGLE_HEADER
from src.core.wardrive_import import read_wigle_file
from src.integrations.quartermaster.importer import Importer, ReviewRequired
from src.ui.web import qm_import_api

WHEN = datetime.fromtimestamp(1800000000, UTC)
STAMP = WHEN.strftime("%Y%m%d-%H%M%S")
TIME = WHEN.strftime("%Y-%m-%d %H:%M:%S")
STEM = "quartermaster_" + STAMP
NAME = STEM + ".wigle.csv"
HEADER = "WigleWifi-1.6,model=Test\n" + WIGLE_HEADER + "\n"
WIFI = f'00:11:22:33:44:55,"One, two",[ESS],{TIME},1,2412,-55,1,2,3,4,ABC,,WIFI\n'
LOG = (HEADER + WIFI).encode()


@pytest.fixture
def importer(tmp_path):
    return Importer(SessionStore(tmp_path / "drive"), tmp_path / "imports")


def test_failed_import_never_appears_in_library(importer, monkeypatch):
    item = importer.stage(NAME, LOG)

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(importer.store, "write_snapshot", fail)
    with pytest.raises(OSError):
        importer.commit([item["id"]], {})
    assert importer.store.catalogue() == ([], {})
    assert importer.history() == []


def test_group_preserves_parts_types_bands_and_originals(importer):
    first = importer.stage(NAME, LOG)
    second = importer.stage(STEM + "-1.wigle.csv", (
        HEADER + WIFI.replace("2412", "5955") +
        f"00:11:22:33:44:66,Tag,,{TIME},0,,-50,1,2,,,,76,BLE\n"
        f"00:11:22:33:44:77,Radio,,{TIME},0,,-51,1,2,,,,,BT\nbroken\n"
    ).encode())
    summary = importer.stage(STEM + ".summary.csv", summary_csv.write([]).encode())
    copy = importer.stage("renamed.csv", LOG)
    ids = [file["id"] for file in (first, second, summary, copy)]
    assert importer.preview(ids)["duplicates"] == 1
    assert second["rows_bad"] == 1
    assert importer.store.list() == []
    saved = importer.commit(ids, {"name": "Trip"})
    assert importer.store.load(saved.id) == saved
    assert [part.rows for part in saved.parts] == [1, 3]
    assert len(saved.files) == 3 and saved.files[0].preamble == {"model": "Test"}
    assert (importer.store.session_dir(saved.id) / "originals" / NAME).read_bytes() == LOG
    rows = importer.store.read(saved.id, "observations", 0, 10).rows
    assert [row["band"] for row in rows] == ["2.4", "6", "", ""]
    assert [row["seq"] for row in rows] == [1, 2, 3, 4]
    front = Front(importer.store, None, "")
    exported = read_wigle_file(exports.export(front, saved.id, "wigle")[1].decode())
    assert [row["Type"] for row in exported.rows] == ["WIFI", "WIFI", "BLE", "BT"]
    assert exported.rows[0]["SSID"] == "One, two" and exported.rows[2]["MfgrId"] == "76"


def test_state_during_commit_keeps_last_completed_counts(importer, monkeypatch):
    first = importer.commit([importer.stage(NAME, LOG)["id"]], {})
    second = importer.stage(STEM + "-1.wigle.csv", LOG + WIFI.encode())
    save = importer.store.save

    def check_before_save(session):
        state = importer.state()
        assert state["running"] is True
        assert state["last_counts"] == first.counts
        save(session)

    monkeypatch.setattr(importer.store, "save", check_before_save)
    importer.commit([second["id"]], {})
    assert importer.state()["last_counts"]["rows"] == 2


def test_changed_file_requires_review_and_repeat_never_creates_a_session(importer):
    first = importer.stage(NAME, LOG)
    importer.commit([first["id"]], {})
    duplicate = importer.stage(STEM + "-2.wigle.csv", LOG)
    assert duplicate["duplicate"]
    with pytest.raises(ReviewRequired):
        importer.commit([duplicate["id"]], {})
    changed = importer.stage(NAME, LOG.replace(b"2412", b"5955"))
    assert changed["changed"]
    with pytest.raises(ReviewRequired):
        importer.commit([changed["id"]], {"confirm_changed": "false"})
    importer.commit([changed["id"]], {"confirm_changed": True})
    assert len(importer.history()) == 2


def test_rejects_mismatched_headers_partial_files_and_paths(importer):
    for name, data in [
        ("extra-" + NAME, LOG), (NAME, summary_csv.write([]).encode()),
        (NAME, LOG.replace(b"MfgrId", b"Other")), (NAME, LOG[:len(LOG) - 5]),
    ]:
        file = importer.stage(name, data)
        assert file["kind"] == "unknown"
        with pytest.raises(ReviewRequired):
            importer.commit([file["id"]], {})
    with pytest.raises(ValueError):
        importer.stage("../" + NAME, LOG)
    with pytest.raises(ValueError):
        importer.preview([".."])
    assert not importer.history()


def test_companions_and_evidence_stay_out_of_observations(importer):
    evidence = dict(time=WHEN.timestamp(), transport="wifi", address="device", category="other",
                    confidence="low", alert=True)
    planes = dict(now=WHEN.timestamp(), aircraft=[{"hex": "abc123", "seen": 1}, {}])
    peer = dict(network="meshtastic", node_id="1234abcd", heard=1,
                first_seen=WHEN.timestamp(), last_seen=WHEN.timestamp())
    mesh = dict(now=WHEN.timestamp(), format="quartermaster-mesh-1", nodes=[peer])
    audio = io.BytesIO()
    with wave.open(audio, "wb") as out:
        out.setparams((1, 2, 12000, 1, "NONE", ""))
        out.writeframes(b"\x00\x00")
    inputs = {
        "recon_" + STAMP + ".jsonl": (json.dumps(evidence) + "\nbad\n").encode(),
        STEM + ".aircraft.json.gz": gzip.compress(json.dumps(planes).encode()),
        STEM + ".track.csv": TRACK_HEADER.encode(),
        STEM + ".frames.avr": b"*0123456789ABCD;\n",
        STEM + "_121.500MHz_AM.wav": audio.getvalue(),
        STEM + ".mesh.json.gz": gzip.compress(json.dumps(mesh).encode()),
    }
    staged = [importer.stage(name, data) for name, data in inputs.items()]
    assert [file["rows_bad"] for file in staged] == [1, 1, 0, 0, 0, 0]
    saved = importer.commit([file["id"] for file in staged], {})
    assert saved.counts["aircraft"] == saved.counts["alerts"] == saved.counts["mesh"] == 1
    assert saved.counts["rows"] == 0 and len(saved.files) == len(inputs)
    for stream in ("track", "observations"):
        assert not importer.store.read(saved.id, stream, 0, 10).rows


def test_local_folder_gate_and_file_transfer(tmp_path, importer, monkeypatch):
    monkeypatch.setenv("CC_QM_IMPORT_DIR", str(tmp_path / "imports"))
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          requires_csrf_header=lambda f: f, local_only=True, behind_proxy=False,
                          service=lambda name: importer.store, audit=lambda *args, **kwargs: None)
    qm_import_api.register(app, ctx)
    client = app.test_client()
    base = "/api/qm/import/"
    state = client.get(base + "state").get_json()
    assert state["running"] is False and state["last_counts"] is None
    assert {"wigle", "summary", "mesh_gz", "aircraft_csv", "recon"} <= set(state["formats"])
    assert set(state["original_only"]) == {"track", "avr", "wav"}
    atomic_write(tmp_path / NAME, LOG)
    body = {"path": str(tmp_path)}
    assert client.post(base + "folder", json=body, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
    file = client.post(base + "folder", json=body).get_json()["files"][0]
    assert file["origin"] == "folder"
    assert client.get(base + "staged/" + file["id"]).get_json() == file
    headers = {"X-Filename": NAME}
    assert client.post(base + "files", headers=headers, data=b"<html>Sign in").status_code == 400
    assert client.post(base + "files", headers=headers, data=LOG,
                       environ_overrides={"CONTENT_LENGTH": str(len(LOG) + 1)}).status_code == 400
    result = client.post(base + "files", headers=headers, data=LOG + b"x" * 300000)
    assert result.get_json()["rows_bad"] == 1
    response = client.post(base + "commit", json={"staged_ids": [file["id"]], "grouping": {}})
    assert client.get(base + "history").get_json()["rows"][0]["id"] == response.get_json()["id"]
    state = client.get(base + "state").get_json()
    assert state["running"] is False and state["last_counts"] == response.get_json()["counts"]
