import json
import secrets
import sys
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest

from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap, factory, sign_in

PAGE = "/work/capture/library"
READ = "library.recordings"
INSPECT = "library.recording"
NAME = "North & west #1.csv"
FORMATS = ["wigle", "summary", "csv", "geojson", "kml", "gpx", "json", "aircraft", "mesh", "wigle:1"]


def save(store, name):
    session = store.create("live", name)
    original = store.add_original(session.id, NAME, b"original")
    data = b"sample"
    part = DrivePart(1, "part.csv", FileKind.WIGLE, 0, len(data), sha256(data).hexdigest(), "complete", 10)
    (store.session_dir(session.id) / part.filename).write_bytes(data)
    store.save(replace(session, state="stopped", parts=(part,), files=(original,), counts={"rows": 0}))
    store.write_snapshot(session.id, "aircraft", [dict(
        icao="ABC123", callsign="Test", category="", first_seen=10, last_seen=10,
        messages=1, position_valid=False, source="import")])
    store.write_snapshot(session.id, "mesh_nodes", [dict(
        network="meshtastic", node_id="abcdef12", public_key="", name="Peer", short_name="",
        role="", first_seen=10, last_seen=10, heard=1, origin="import", via_mqtt=False)])
    return session.id


@contextmanager
def opened(root):
    store = SessionStore(root)
    first = save(store, "River walk")
    second = save(store, "password=private-text")
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("socket.getaddrinfo", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        drive = SimpleNamespace(_lock=RLock(), _active=None)
        field._services.update(drive_store=store, drive=drive, uploads=SimpleNamespace(
            outcomes=lambda digest: {"sample": {"state": "done"}}))
        field.audit = Mock()
        client, headers = sign_in(app)
        yield SimpleNamespace(bench=Bench(client, "library"), client=client, store=store,
                              key=first, other=second, field=field, headers=headers, drive=drive)


@pytest.fixture
def saved(tmp_path):
    with opened(tmp_path) as state:
        yield state


def result(bench, command, **fields):
    sent = bench.send(command, **fields)
    assert sent.state == "done", sent
    return sent.result


def rows(bench):
    return result(bench, READ)["recordings"]["rows"]


def test_recordings_and_files(saved):
    bench = saved.bench
    other, first = rows(bench)
    assert other["id"] == saved.other and first["name"] == "River walk"
    assert "private-text" not in str(other)
    details = result(bench, first["inspect"])
    assert [row["id"] for row in details["exports"]] == FORMATS
    base = f"/api/drive/sessions/{saved.key}"
    for row in details["files"]["rows"]:
        name, group = row["name"], row["group"]
        data = saved.store.read_file(saved.key, group, name)
        digest = sha256(data).hexdigest()
        ref = sha256(f"{saved.key}/{group}/{name}/{digest}".encode()).hexdigest()
        assert row["id"] == ref and row["sent"] == "sample · done"
        answer = bench.send(row["save"])
        assert name in answer.review and f"{len(data)} bytes" in answer.review
        url = answer.result["address"]
        assert url == base + "/files/" + group + "/" + quote(name)
        response = saved.client.get(url)
        assert response.data == data and name in response.headers["Content-Disposition"]
        assert name not in str(saved.field.audit.call_args_list)
    for row in details["exports"]:
        answer = bench.send(row["download"])
        assert row["format"] in answer.review and "places and network names" in answer.review
        url = answer.result["address"]
        expected = base + "/export?format=" + row["id"].replace(":", "&part=")
        assert url == expected
        reply = saved.client.get(url)
        assert reply.status_code == 200 and reply.headers["Content-Disposition"].startswith("attachment")


def test_export_head_for_clean_damaged_and_part(saved):
    url = f"/api/drive/sessions/{saved.key}/export?format="
    head = saved.client.head
    assert head(url + "gpx").headers["X-Drive-Damaged-Rows"] == "0"
    assert "X-Drive-Damaged-Rows" not in head(url + "wigle&part=1").headers
    saved.store.append(saved.key, "track", [{"missing": "point"}])
    assert head(url + "gpx").status_code == 409


def test_viewer_and_subset(saved):
    bench = saved.bench
    own = result(bench, INSPECT, session=saved.key)
    foreign = result(bench, INSPECT, session=saved.other)
    _, boot, _ = bootstrap(saved.client, PAGE + "?run=" + saved.key)
    bench.boot = boot
    bench.document = boot["documentId"]
    assert [r["id"] for r in rows(bench)] == [saved.key]
    for command, fields in [(INSPECT, {"session": saved.other}),
                            ("library.file", {"session": saved.key, "ref": foreign["files"]["rows"][0]["id"]}),
                            ("library.download", {"session": saved.other, "format": "csv"})]:
        assert bench.send(command, **fields).state == "refused"
    with patch.object(saved.field, "local_only", False):
        record, = rows(bench)
        files = result(bench, record["inspect"])
        assert not files["exports"] and "$offer" not in str(files)
        assert bench.send(own["files"]["rows"][0]["save"]).state == "refused"


def test_unreadable_library_only(saved):
    key, store = saved.key, saved.store
    held = store.hold("live", "Unpublished")
    old = saved.bench.boot["revision"]
    (store.session_dir(key) / "session.json").write_bytes(b"{")
    sessions, problems = store.catalogue()
    assert problems == {key: "damaged"} and held.id not in problems
    assert store.list() == sessions and [s.id for s in sessions] == [saved.other]
    bench = Bench(saved.client, "library")
    assert bench.boot["revision"] != old
    assert saved.client.get("/work/capture/drive?run=" + key).status_code != 200
    _, boot, _ = bootstrap(saved.client, PAGE + "?run=" + key)
    bench.boot = boot
    bench.document = boot["documentId"]
    row, = rows(bench)
    assert row["state"] == "unreadable" and row["name"] == key and not row["inspect"]
    assert "cannot be read" in row["warnings"]
    index = result(bench, "library.index", selection=0, source="", name="", data="")
    assert index["sessions"] == [{"id": key, "state": "unreadable"}] and index["partial"]
    requests = {
        INSPECT: dict(session=key),
        "library.download": dict(session=key, format="csv"),
        "library.file": dict(session=key, ref="0" * 64),
        "library.previewRadio": dict(recording=key, selection=1, copies=""),
        **{"library." + name: dict(selection="0" * 64, proof="1" * 64)
           for name in ("saveSummary", "quarantineLog", "restoreLog")},
        "library.careList": {},
        "library.carePreview": dict(selection="0" * 64, copies=""),
    }
    for command, fields in requests.items():
        reply = bench.send(command, **fields)
        assert 400 <= reply.status < 500 and reply.reason, (command, reply)


def test_running_and_active_parts(saved):
    session = saved.store.load(saved.key)
    part = replace(session.parts[0], state="active")
    saved.store.save(replace(session, parts=(part,), state="running"))
    bench = Bench(saved.client, "library")
    contents = result(bench, INSPECT, session=session.id)
    original, active = contents["files"]["rows"]
    assert not active["save"] and original["save"]["blocked"] == "Stop the recording first."
    assert len(contents["exports"]) == len(FORMATS) - 1
    for offer in (original["save"], contents["exports"][0]["download"]):
        assert bench.send(offer).reason == "Stop the recording first."
    saved.store.save(replace(session, parts=(part,)))
    assert bench.send("library.file", session=session.id, ref=active["id"]).state == "refused"


def test_temporary_failure(saved):
    original = saved.store.load

    def busy(key):
        if key == saved.key:
            raise PermissionError
        return original(key)

    with patch.object(saved.store, "load", busy):
        assert saved.store.catalogue()[1] == {saved.key: "not opened now"}
        row = next(r for r in rows(Bench(saved.client, "library")) if r["id"] == saved.key)
        assert "Close programs" in row["warnings"] and not row["inspect"]


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as state:
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
