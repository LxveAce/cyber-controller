"""Only the world outline handler runs here, with temporary resources or the bundled map.
Authentication, startup and frozen builds are outside this test."""
from __future__ import annotations

import hashlib
import json

from flask import Flask

from src.ui.web import app as webapp

_ASSET = "world_110m.geojson"


def _client(maps_dir):
    app = Flask(__name__)
    app.add_url_rule(
        "/api/maps/world-outline", "world_outline",
        lambda: webapp._world_outline_response(maps_dir),
    )
    return app.test_client()


def test_serves_geojson_from_a_temp_fixture(tmp_path):
    data = b'{"type":"FeatureCollection","features":[]}'
    (tmp_path / _ASSET).write_bytes(data)
    resp = _client(tmp_path).get("/api/maps/world-outline")
    assert resp.status_code == 200
    assert resp.mimetype == "application/geo+json"
    assert resp.data == data


def test_missing_asset_is_recoverable_unavailable(tmp_path):
    resp = _client(tmp_path).get("/api/maps/world-outline")
    assert resp.status_code == 503
    assert resp.mimetype == "application/json"
    assert resp.get_json().get("error")
    assert resp.status_code != 200


def test_serves_the_actual_bundled_world_outline():
    resp = _client(None).get("/api/maps/world-outline")
    assert resp.status_code == 200
    assert resp.mimetype == "application/geo+json"
    on_disk = (webapp._MAPS_DIR / _ASSET).read_bytes()
    assert resp.data == on_disk
    assert hashlib.sha256(resp.data).hexdigest() == (
        "e6d80e0d1b3095271ebbdc6d6b89098d5c54e1c676a524619667ca8eb9391016"
    )
    # Natural Earth 1:110m admin-0 contains 177 country features.
    doc = json.loads(resp.data)
    assert doc["type"] == "FeatureCollection"
    assert len(doc["features"]) == 177


def test_conditional_get_returns_304(tmp_path):
    (tmp_path / _ASSET).write_bytes(b'{"type":"FeatureCollection","features":[]}')
    client = _client(tmp_path)
    first = client.get("/api/maps/world-outline")
    etag = first.headers.get("ETag")
    assert etag, "send_from_directory should set an ETag for conditional caching"
    again = client.get("/api/maps/world-outline", headers={"If-None-Match": etag})
    assert again.status_code == 304


def test_no_user_supplied_path_reaches_the_route(tmp_path):
    # The outline is a fixed asset. Query parameters must never select a file or provider.
    (tmp_path / _ASSET).write_bytes(b'{"type":"FeatureCollection","features":[]}')
    resp = _client(tmp_path).get("/api/maps/world-outline?path=/etc/passwd&provider=x")
    assert resp.status_code == 200
    assert resp.mimetype == "application/geo+json"
