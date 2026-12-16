from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, render_template

from src.core.drive.store import SessionStore
from src.ui.web import drive_api, sdr_api


@pytest.fixture
def app(tmp_path):
    store = SessionStore(tmp_path, app_version="test")
    session = store.create("recovered", "Test drive")
    store.save(replace(session, state="incomplete"))
    store.append(session.id, "observations", [{"sample": 1}])
    services = {"drive_store": store}
    ctx = SimpleNamespace(
        service=services.get, local_only=False,
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
    )
    templates = Path(drive_api.__file__).parent / "templates"
    app = Flask(__name__, template_folder=str(templates))
    app.testing = True
    drive_api.register(app, ctx)
    sdr_api.register(app, ctx)
    return app


@pytest.mark.parametrize(("ui", "heading"), [("desktop", "Desktop startup"), ("web", "Workspace startup")])
def test_home_renders_before_service_checks(app, ui, heading):
    with app.test_request_context():
        page = render_template("views/device-dash-home.html", ui=ui)
    assert heading in page
    assert "Opening Home" in page
    assert 'id="home-checks"' in page
    assert 'id="home-recovery-panel"' in page
    assert 'type="button" id="home-dismiss"' in page
    assert 'type="button" id="home-files"' in page


def test_unavailable_radio_leaves_interrupted_drive_readable_and_unchanged(app, tmp_path):
    def snapshot():
        return {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    before = snapshot()
    client = app.test_client()
    assert client.get("/api/sdr/state").json["available"] is False
    page = client.get("/api/drive/sessions?cursor=0&limit=21").json
    drive, = page["rows"]
    assert (drive["origin"], drive["state"]) == ("recovered", "incomplete")
    assert client.get("/api/drive/sessions/" + drive["id"]).json == drive
    assert snapshot() == before
