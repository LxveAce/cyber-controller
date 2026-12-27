import io
import json
from functools import wraps
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, request

from src.core.aircraft import files
from src.core.drive.store import SessionStore
from src.ui.web import activity_words, qm_import_api
from src.ui.web.workspace.kit import bindings, routes

BASE = "/api/qm/import/archive/"
STEM = files.STEM.partition("[")[0] + "20240101-000000"
PART = f".{STEM}.aircraft.json.part"
CSV = STEM + ".aircraft.csv"
GZ = STEM + ".aircraft.json.gz"
NOW = 1704067200
ROW = ["abc123", "=A", "", "", NOW, NOW, -7, -8, 800, None, None]
DATA = json.dumps({"name": GZ, "now": NOW, "aircraft": [ROW, [], None]}).encode()


def test_archive_discovered_only_through_library():
    script = "pages/capture/library/archive.js"
    book = bindings.catalogue(routes.ROOT)
    hosts = [m for m in routes.described(routes.ROOT, book.modules, book.declared) if script in m["extensions"]]
    assert [m["slug"] for m in hosts] == ["library"]
    assert [panel["title"] for panel in hosts[0]["panels"] if panel.get("described")
            and panel["name"] == "archive"] == ["Aircraft recovery"]
    commands = book.registry._commands
    assert "library.saveCompanions" not in commands
    assert commands["library.archivePreview"]["dangerClass"] == ["READ"]
    assert commands["library.archiveRecover"]["dangerClass"] == ["WRITES"]
    assert commands["library.archiveRecover"]["confirmation"] == "required"


@pytest.fixture
def archive(tmp_path):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    store = SessionStore(tmp_path / "drive")
    events = []

    def require(header, code):
        def decorate(fn):
            @wraps(fn)
            def checked(*args, **kwargs):
                if not request.headers.get(header):
                    return {}, code
                return fn(*args, **kwargs)
            return checked
        return decorate

    ctx = SimpleNamespace(
        requires_auth=require("Signed-In", 401), requires_csrf=require("Form", 403),
        requires_csrf_header=require("X-CSRF-Token", 403), local_only=True, behind_proxy=False,
        service=lambda name: store, audit=lambda *args, **kwargs: events.append((args, kwargs)),
    )
    qm_import_api.register(app, ctx)
    client = app.test_client()

    def send(selection, action="preview", **headers):
        return client.post(
            BASE + action,
            headers={"Signed-In": "yes", "X-CSRF-Token": "test", **headers},
            data={"files": [(io.BytesIO(data), name) for name, data in selection]},
        )

    def commit(selection, preview, confirm="true"):
        return send(selection, "commit", **{"X-Review": preview["revision"], "X-Confirm": confirm})

    def running():
        response = client.get("/api/qm/import/state", headers={"Signed-In": "yes"})
        return response.get_json()["running"]

    return SimpleNamespace(send=send, commit=commit, store=store, events=events, ctx=ctx,
                           running=running)


def test_import_status_tracks_recovery_until_publication(archive, monkeypatch):
    selection = [(PART, DATA)]
    preview = archive.send(selection).get_json()
    assert not archive.running()
    create = archive.store.create

    def create_session(*args):
        assert archive.running()
        return create(*args)

    monkeypatch.setattr(archive.store, "create", create_session)
    assert archive.commit(selection, preview).status_code == 200
    assert not archive.running()


def test_preview_and_cancel_leave_sources_and_exports_intact(archive, tmp_path):
    source = tmp_path / PART
    source.write_bytes(DATA)
    previous = archive.store.create("live", "Existing")
    archive.store.write_export(previous.id, GZ, b"saved export")
    export = archive.store.session_dir(previous.id) / "exports" / GZ
    selection = [(PART, source.read_bytes()), (CSV, b"existing"), ("bad.part", b"{")]
    preview = archive.send(selection).get_json()
    assert preview["missing"] == [GZ] and preview["present"] == [CSV]
    assert preview["accepted"] == 1
    assert any("2" in reason and "3" in reason for reason in preview["rejected"])
    assert any("File 3" in reason for reason in preview["rejected"])
    assert archive.commit(selection, preview, "false").status_code == 409
    assert archive.store.list() == [previous] and not archive.events

    response = archive.commit(selection, preview)
    assert response.status_code == 200
    saved = archive.store.load(response.get_json()["id"])
    assert saved.id != previous.id and saved.origin == "import" and saved.state == "stopped"
    assert [f.name for f in saved.files] == [GZ]
    snapshot = archive.store.read_file(saved.id, "originals", GZ)
    assert files.read_aircraft_gz(snapshot)[0].alt_baro_ft == 800
    assert archive.store.read(saved.id, "aircraft", 0, 2).rows[0]["icao"] == "ABC123"
    assert archive.commit(selection, preview).status_code == 409
    again = archive.send(selection).get_json()
    assert again["missing"] == []
    assert archive.commit(selection, again).status_code == 409
    assert archive.store.read_file(saved.id, "originals", GZ) == snapshot
    assert len(archive.store.list()) == 2 and len(archive.events) == 1
    (action,), details = archive.events[0]
    assert details == {"files": 1, "rows": 1}
    words = activity_words.load(Path(activity_words.__file__).parent / "static" / "activity_words")
    assert words[action] == "Missing aircraft files were recovered in a new local session."
    assert export.read_bytes() == b"saved export" and source.read_bytes() == DATA


def test_review_binds_every_staged_byte_and_rechecks_other_imports(archive):
    selection = [(PART, DATA)]
    preview = archive.send(selection).get_json()
    assert preview["missing"] == [CSV, GZ]
    for changed in [[(PART, DATA + b" ")], selection + [(GZ, b"already here")]]:
        assert archive.commit(changed, preview).status_code == 409
    assert not archive.store.root.exists()
    csv_only = selection + [(GZ, b"existing")]
    partial = archive.send(csv_only).get_json()
    saved = archive.commit(csv_only, partial).get_json()
    summary = archive.store.read_file(saved["id"], "originals", CSV)
    assert files.read_aircraft_csv(summary.decode())[0].callsign == "'=A"
    assert archive.commit(selection, preview).status_code == 409
    remaining = archive.send(selection).get_json()
    assert remaining["missing"] == [GZ]
    assert archive.commit(selection, remaining).status_code == 200
    assert archive.store.read_file(saved["id"], "originals", CSV) == summary
    assert len(archive.store.list()) == 2


def test_conflicts_block_the_entire_selection(archive):
    selection = [(PART, DATA), (PART, DATA + b" ")]
    preview = archive.send(selection).get_json()
    assert preview["conflicts"]
    assert archive.commit(selection, preview).status_code == 409
    assert not archive.store.root.exists()
    first = [(PART, DATA)]
    result = archive.commit(first, archive.send(first).get_json()).get_json()
    original = archive.store.read_file(result["id"], "originals", CSV)
    changed = [(PART, DATA.replace(b"abc123", b"abc456"))]
    conflict = archive.send(changed).get_json()
    assert CSV in conflict["conflicts"]
    assert archive.commit(changed, conflict).status_code == 409
    assert archive.store.read_file(result["id"], "originals", CSV) == original
    assert len(archive.store.list()) == 1


def test_complete_pair_has_source_digest_and_the_second_import_is_empty(archive):
    selection = [(PART, DATA)]
    preview = archive.send(selection).get_json()
    saved = archive.commit(selection, preview).get_json()
    session = archive.store.load(saved["id"])
    assert saved["files"] == [CSV, GZ]
    for source in session.files:
        assert source.rows_ok == 1
        assert sha256(DATA).hexdigest() in source.notes[0]
        data = archive.store.read_file(session.id, "originals", source.name)
        assert sha256(data).hexdigest() == source.sha256
    assert archive.send(selection).get_json()["present"] == [CSV, GZ]
    assert archive.commit(selection, preview).status_code == 409
    assert archive.store.list() == [session]


@pytest.mark.parametrize("raw", [
    b"{", b"{}", DATA.replace(GZ.encode(), b"../outside"),
    DATA.replace(b"abc123", b"broken"), DATA.replace(b"=A", b"\\ud800"),
])
def test_invalid_fragments_give_reasons_without_publication(archive, raw):
    selection = [(PART, raw)]
    preview = archive.send(selection).get_json()
    assert preview["rejected"] and not preview["missing"]
    assert archive.commit(selection, preview).status_code == 409
    assert not archive.store.root.exists()


@pytest.mark.parametrize("action", ["preview", "commit"])
def test_archive_access_and_upload_boundaries(archive, action):
    selection = [(PART, DATA)]
    for headers, status in [
        ({"Signed-In": ""}, 401), ({"X-CSRF-Token": ""}, 403),
        ({"X-Forwarded-For": "127.0.0.1"}, 403),
    ]:
        assert archive.send(selection, action, **headers).status_code == status
    assert archive.send([("../outside", DATA)], action).status_code == 400
    archive.ctx.service = lambda name: pytest.fail("Access check must precede storage")
    archive.ctx.local_only = False
    assert archive.send(selection, action).status_code == 403
    assert not archive.store.root.exists()


def test_larger_staged_copy_and_too_many_parts(archive):
    selection = [(PART, DATA + b" " * (256 * 1024))]
    assert archive.send(selection).get_json()["accepted"] == 1
    assert archive.send([(PART, DATA)] * 33).status_code == 413
    assert not archive.store.root.exists()
