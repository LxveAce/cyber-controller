from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from flask import Flask

from src.core.field.codec import Page
from src.core.stop_order import StopOrder
from src.ui.web import aircraft_api

BASE = "/api/aircraft"
STEM = "quartermaster_20000101-123456"


@pytest.fixture
def viewer():
    app = Flask(__name__)
    aircraft, library = Mock(), Mock()
    services = {"aircraft": aircraft, "capture_library": library, "position": None}
    ctx = SimpleNamespace(service=services.get, local_only=True, behind_proxy=False,
                          admit=StopOrder().admit,
                          requires_auth=lambda view: view, requires_csrf=lambda view: view)
    aircraft_api.register(app, ctx)
    return app.test_client(), aircraft, library, ctx


def test_viewer_and_capture_use_shared_service(viewer):
    client, aircraft, _, ctx = viewer
    aircraft.start_viewer.return_value = {"ok": True, "shared": True}
    aircraft.capture.return_value = {"ok": True, "active": True}
    aircraft.stop_viewer.return_value = {"viewer": False, "drive": True}
    data = {"source": "auto", "receiver_id": "radio"}
    ctx.behind_proxy = True
    assert client.post(BASE + "/viewer", json=data).status_code == 403
    aircraft.start_viewer.assert_not_called()
    ctx.behind_proxy = False
    assert client.post(BASE + "/viewer", json=data).json["shared"]
    aircraft.start_viewer.assert_called_once_with("auto", "radio", stopped=ANY)
    assert client.post(BASE + "/capture", json={"on": "false"}).status_code == 400
    assert client.post(BASE + "/capture", json={"on": True}).json["active"]
    aircraft.capture.assert_called_once_with(True, stopped=ANY)
    assert client.post(BASE + "/viewer/stop").json["drive"]


def test_cursor_and_retired_selection(viewer):
    client, aircraft, _, _ = viewer
    aircraft.list.return_value = Page([{"icao": "ABC123"}], 17, 3)
    assert client.get(BASE + "/list?cursor=10&limit=7").json == aircraft.list.return_value.to_json()
    aircraft.list.assert_called_once_with(10, 7)
    assert client.get(BASE + "/list?limit=501").status_code == 400
    aircraft.detail.return_value = None
    assert client.get(BASE + "/abc123").status_code == 404
    aircraft.detail.assert_called_once_with("ABC123")


def test_sample_preserves_break_and_endpoints(viewer):
    client, aircraft, _, _ = viewer
    aircraft.detail.return_value = {"icao": "ABC123", "airspeed_kt": 156, "placements": 2345}
    aircraft.route.return_value = [
        {"time_utc": i if i < 101 else i + 121, "gap_before": False} for i in range(244)
    ]
    detail = client.get(BASE + "/ABC123").json
    assert detail["airspeed_kt"] == 156
    assert detail["placements"] == 2345
    page = client.get(BASE + "/ABC123/route").json
    points = page["rows"]
    assert page["positions"] == 244
    assert points[0]["time_utc"] == 0 and points[-1]["time_utc"] == 364
    assert len(points) < 240
    assert [p["time_utc"] for p in points if p["gap_before"]] == [223]


def test_capture_download_and_confirmed_removal(viewer):
    client, _, library, _ = viewer
    library.list.return_value = [{"stem": STEM, "types": ["track"]}]
    library.read.return_value = b"track data"
    url = BASE + "/captures/" + STEM
    assert client.get(BASE + "/captures").json["rows"] == library.list.return_value
    response = client.get(url + "/track")
    assert response.data == b"track data"
    assert STEM + ".track.csv" in response.headers["Content-Disposition"]
    assert response.cache_control.no_store
    assert client.delete(url, json={"confirm": 1}).status_code == 400
    assert client.delete(BASE + "/captures/other", json={"confirm": True}).status_code == 400
    library.delete.assert_not_called()
    assert client.delete(url, json={"confirm": True}).json["ok"]
    library.delete.assert_called_once_with(STEM)
