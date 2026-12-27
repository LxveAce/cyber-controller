import csv
import io
import json
import secrets
import sys
from base64 import b64encode
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core.aircraft.files import read_aircraft_gz
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind
from src.core.uploads.ledger import DONE, Ledger
from tests.test_aircraft_files import START, STEM
from tests.test_qm_import import HEADER, WIFI, Importer
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in


PAGE = "/work/capture/library"
LIST = "library.careList"
PREVIEW = "library.carePreview"
SUMMARY = "library.saveSummary"
HOLD = "library.quarantineLog"
UNDO = "library.restoreLog"
RECOVER = "library.saveCompanions"


def journal(index):
    stem = f"{STEM}-{index}"
    row = ["abc123", "AC", "", "", START, START, -7, -8, 800, None, None]
    raw = json.dumps({"now": START, "aircraft": [row]}).encode()
    return "." + stem + ".aircraft.json.part", raw


def copies(*items):
    return json.dumps([[name, b64encode(raw).decode()] for name, raw in items])


def seed(root):
    store = SessionStore(root / "drive")
    importer = Importer(store, root)
    ledger = Ledger(root / "history.json")
    sessions = []
    for index in (1, 2):
        first = WIFI.replace("One, two", f"Route {index}")
        second = first.replace("-55", "-32")
        if index == 2:
            second += first.replace("44:55", "44:77").replace("Route 2", "=1+1")
        staged = [importer.stage(f"{STEM}-{index}{number}.wigle.csv", (HEADER + text).encode())
                  for number, text in enumerate((first, second), 1)]
        saved = importer.commit([item["id"] for item in staged], {"name": f"Route {index}"})
        sessions.append(saved)
        for item in saved.files:
            ledger.set(item.name, "example", DONE, "Received", "receipt-" + item.name,
                       sha256=item.sha256)
    return store, sessions


@contextmanager
def workspace(root):
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        store, saved = seed(root)
        app.extensions["cc_field"]._services["drive_store"] = store
        client, headers = sign_in(app)
        yield client, headers, store, saved
    for boundary in (network, dns, port, process):
        boundary.assert_not_called()


@pytest.fixture
def opened(tmp_path, request):
    with workspace(tmp_path) as (client, headers, store, saved):
        if getattr(request, "param", None) == "recorded":
            saved.append(recorded_session(store, saved[0]))
        def reopen():
            _, boot, _ = bootstrap(client, PAGE)
            commands = client.get(COMMANDS).json
            assert boot["context"] == "grid" and "fixture" not in boot["capabilities"]
            return dict(documentId=boot["documentId"], revision=boot["revision"],
                        registryRevision=commands["revision"])

        document = reopen()

        def invoke(action, data=None, decision=None, **extra):
            event = dict(id=action, request=data or {}, **document)
            hdr = headers.copy()
            if decision:
                hdr.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
            return client.post(INVOKE, headers=hdr, json=event | extra)

        invoke.reopen = lambda: document.update(reopen())
        yield invoke, store, saved


def selection(invoke, action, label):
    rows = invoke(LIST).json["result"]["choices"]
    return next(row["selection"] for row in rows
                if row["action"] == action and label in row["label"].split(" · "))


def preview(invoke, choice, data=""):
    reply = invoke(PREVIEW, dict(selection=choice, copies=data))
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    body = dict(selection=choice, proof=result["proof"])
    if data:
        body["copies"] = data
    return result, body


def review(invoke, action, body):
    reply = invoke(action, body)
    assert reply.status_code == 428, reply.json
    assert reply.json["consequences"]
    return reply.json["decision"]


def commit(invoke, action, body):
    token = review(invoke, action, body)
    reply = invoke(action, body, token)
    assert reply.status_code == 200 and not reply.json["result"].get("interrupted"), reply.json
    return reply.json["result"]


def test_summary_across_parts_matches_preview(opened):
    invoke, store, saved = opened
    for index, session in enumerate(saved, 1):
        choice = selection(invoke, SUMMARY, session.id)
        plan, body = preview(invoke, choice)
        assert plan["parts"] == 2 and plan["total"] == index
        assert plan["rows"][0]["Sightings"] == "2"
        assert plan["rows"][0]["StrongestRSSI"] == "-32"
        if index == 2:
            assert plan["rows"][1]["Name"].startswith("'")
        dest = store.session_dir(session.id) / "exports" / plan["filename"]
        assert not dest.exists()
        commit(invoke, SUMMARY, body)
        content = dest.read_bytes()
        assert sha256(content).hexdigest() == plan["sha256"]
        rows = csv.DictReader(io.StringIO(content.decode()))
        assert rows.fieldnames == plan["fields"] and list(rows) == plan["rows"]
        assert invoke(SUMMARY, body).status_code == 409
        assert dest.read_bytes() == content


@pytest.mark.parametrize("action", [SUMMARY, HOLD])
def test_changed_file_refused_after_review(opened, action):
    invoke, store, saved = opened
    session = saved[0]
    choice = selection(invoke, action, session.id)
    plan, body = preview(invoke, choice)
    token = review(invoke, action, body)
    folder = store.session_dir(session.id)
    path = folder / "originals" / session.files[0].name
    changed = path.read_bytes().replace(b"-55", b"-66")
    path.write_bytes(changed)
    assert invoke(action, body, token).status_code == 409
    assert path.read_bytes() == changed and store.load(session.id) == session
    assert not list((folder / "exports").iterdir()) and not (folder / "quarantine").exists()


def test_quarantine_and_undo_keep_history(opened, tmp_path):
    invoke, store, saved = opened
    history = tmp_path / "history.json"
    before = history.read_bytes()
    for session in saved:
        folder = store.session_dir(session.id)
        item = session.files[0]
        original = folder / "originals" / item.name
        data = original.read_bytes()
        plan, body = preview(invoke, selection(invoke, HOLD, item.name))
        assert "Remote copies" in plan["notice"]
        token = review(invoke, HOLD, body)
        assert original.read_bytes() == data
        assert invoke(HOLD, body, token).status_code == 200
        assert not original.exists() and item not in store.load(session.id).files
        assert history.read_bytes() == before
        assert invoke(HOLD, body, token).status_code != 200
        backup = folder / "quarantine" / (plan["receipt"] + ".log")
        assert backup.read_bytes() == data
        undo, body = preview(invoke, selection(invoke, UNDO, item.name))
        assert undo["receipt"] == plan["receipt"]
        commit(invoke, UNDO, body)
        assert original.read_bytes() == data and session == store.load(session.id)
        assert history.read_bytes() == before
        assert Ledger(history).outcomes(item.sha256)["example"]["ref"] == "receipt-" + item.name


def test_undo_will_not_overwrite_or_restore_changed_bytes(opened):
    invoke, store, saved = opened
    for number, session in enumerate(saved):
        item = session.files[0]
        plan, body = preview(invoke, selection(invoke, HOLD, item.name))
        commit(invoke, HOLD, body)
        _, body = preview(invoke, selection(invoke, UNDO, item.name))
        token = review(invoke, UNDO, body)
        folder = store.session_dir(session.id)
        path = (folder / "originals" / item.name if number else
                folder / "quarantine" / (plan["receipt"] + ".log"))
        path.write_bytes(b"new")
        assert invoke(UNDO, body, token).status_code == 409
        assert path.read_bytes() == b"new"


def test_interrupted_quarantine_or_restore_reconciles_one_copy(opened):
    invoke, store, saved = opened
    for index, session in enumerate(saved):
        item = session.files[0]
        path = store.session_dir(session.id) / "originals" / item.name
        data = path.read_bytes()
        _, body = preview(invoke, selection(invoke, HOLD, item.name))
        commit(invoke, HOLD, body)
        if index == 0:
            store.save(session)
        else:
            path.write_bytes(data)
            before = path.stat().st_mtime_ns
        _, undo = preview(invoke, selection(invoke, UNDO, item.name))
        commit(invoke, UNDO, undo)
        assert store.load(session.id) == session and path.read_bytes() == data
        if index == 1:
            assert path.stat().st_mtime_ns == before


def test_companions_recovered_on_copy_and_rechecked(opened):
    invoke, store, saved = opened
    name, raw = journal(1)
    complete = f"{STEM}-1.aircraft.csv"
    data = copies((name, raw), (complete, b"finished"))
    plan, body = preview(invoke, "recovery", data)
    assert plan["present"] == [complete] and plan["missing"] == [f"{STEM}-1.aircraft.json.gz"]
    assert len(store.list()) == 2
    token = review(invoke, RECOVER, body)
    changed = dict(body, copies=copies(journal(2)))
    assert invoke(RECOVER, changed, token).status_code == 409
    assert len(store.list()) == 2
    commit(invoke, RECOVER, body)
    recovered, = [s for s in store.list() if s not in saved]
    file, = recovered.files
    assert file.name == plan["missing"][0]
    blob = store.read_file(recovered.id, "originals", file.name)
    assert read_aircraft_gz(blob)[0].icao == "ABC123"
    assert invoke(LIST).status_code == 409
    invoke.reopen()
    repeat, again = preview(invoke, "recovery", data)
    assert repeat["blocked"] and not repeat["missing"]
    assert invoke(RECOVER, again).status_code == 409
    assert store.read_file(recovered.id, "originals", file.name) == blob


def test_recovery_conflict_never_replaces_completed_file(opened):
    invoke, store, saved = opened
    copy = copies(journal(2))
    _, body = preview(invoke, "recovery", copy)
    token = review(invoke, RECOVER, body)
    item = store.add_original(saved[0].id, f"{STEM}-2.aircraft.csv", b"already saved")
    store.save(replace(saved[0], files=(*saved[0].files, item)))
    assert invoke(RECOVER, body, token).status_code == 409
    review_again, new_body = preview(invoke, "recovery", copy)
    assert review_again["conflicts"] == [item.name]
    assert invoke(RECOVER, new_body).status_code == 409
    assert store.read_file(saved[0].id, "originals", item.name) == b"already saved"
    assert len(store.list()) == 2


def test_document_selection_and_device_name_refusals(opened):
    invoke, store, saved = opened
    assert invoke(LIST, revision=0).status_code == 409
    assert invoke(PREVIEW, dict(selection="../file", copies="")).status_code == 403
    assert invoke(PREVIEW, dict(selection="0" * 64, copies="")).status_code == 409
    with patch("src.core.kept_files.is_device_name", return_value=True) as device:
        request = dict(selection="recovery", copies=copies(("CON.json", b"{}")))
        assert invoke(PREVIEW, request).status_code == 409
        device.assert_called_once_with("CON.json")


def recorded_session(store, source):
    session = store.create("live", "Recorded")
    rows = store.read(source.id, "observations", 0, 10).rows
    parts = []
    folder = store.session_dir(session.id)
    for i, row in enumerate(rows, 1):
        row["session_id"] = session.id
        name = f"part-{i:05d}.jsonl"
        data = (json.dumps(row) + "\n").encode()
        (folder / name).write_bytes(data)
        parts.append(DrivePart(i, name, FileKind.CC_JSON, 1, len(data), sha256(data).hexdigest(),
                               "complete", session.started_at))
    store.append(session.id, "observations", rows)
    store.save(replace(session, parts=tuple(parts), counts={"rows": 2}, state="incomplete"))
    return store.load(session.id)


@pytest.mark.parametrize("opened", ["recorded"], indirect=True)
def test_recorded_parts_and_occupied_summary(opened):
    invoke, store, saved = opened
    session = saved[-1]
    folder = store.session_dir(session.id)
    plan, body = preview(invoke, selection(invoke, SUMMARY, session.id))
    assert plan["total"] == 1 and plan["parts"] == 2
    dest = folder / "exports" / plan["filename"]
    token = review(invoke, SUMMARY, body)
    dest.write_bytes(b"keep")
    assert invoke(SUMMARY, body, token).status_code == 409
    assert dest.read_bytes() == b"keep"


def serve(root):
    with workspace(root) as (client, _, store, sessions):
        for line in sys.stdin:
            message = json.loads(line)
            if "journal" in message:
                name, data = journal(message["journal"])
                reply = dict(name=name, text=data.decode())
            elif "change" in message:
                session = sessions[message["change"]]
                path = store.session_dir(session.id) / "originals" / session.files[0].name
                path.write_bytes(path.read_bytes() + b"changed")
                reply = dict(changed=True)
            elif "occupy" in message:
                session = sessions[message["occupy"]]
                path = store.session_dir(session.id) / "originals" / session.files[0].name
                with path.open("xb") as target:
                    target.write(b"another log")
                reply = dict(occupied=True)
            else:
                path = message["path"]
                assert path in (PAGE, COMMANDS, INVOKE, "/api/work/query",
                                "/api/work/describe?page=library") or path.startswith("/work/assets/")
                response = client.open(path, method=message["method"], headers=message["headers"],
                                       data=message.get("data"))
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
