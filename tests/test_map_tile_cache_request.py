"""Street tiles are fetched only for a confirmed view, through a fixed provider."""
import base64
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.config import settings
from src.core import map_tiles
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web import map_cache_api
from src.ui.web.app import create_app
from tests.support.gate_home import GateHome

URL = "/api/maps/tile-cache"
HEADERS = {"X-CSRF-Token": "test"}
VIEW = {"action": "review", "provider": "osm", "zoom": 4, "bounds": [0, 0, 7, 7], "missing": [[1, 2]]}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


@pytest.fixture
def tiles(monkeypatch, tmp_path):
    GateHome.make(tmp_path, monkeypatch)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network access"))
    https = Mock()
    response = https.return_value.getresponse.return_value
    response.status, response.length = 200, 0
    response.read.return_value = PNG
    monkeypatch.setattr(map_tiles, "HTTPSConnection", https)
    bus = EventBus()
    app, _ = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), host_shell_loopback=True)
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, csrf="test", cred_gen=app.extensions["cc_web_credentials"].generation)

        def post(body, **kwargs):
            return client.post(URL, headers=HEADERS, json=body, **kwargs)

        yield SimpleNamespace(client=client, post=post, https=https, response=response,
                              ctx=app.extensions["cc_field"])
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def confirmation(tiles, view=VIEW):
    reply = tiles.post(view)
    assert reply.status_code == 200
    data = reply.get_json()
    assert data["cap"] == 64 and data["count"] == len(view["missing"])
    assert data["provider"] == "osm" and data["attribution"] == map_tiles.PROVIDERS["osm"].attribution
    return {"action": "download", "review": data["review"], "count": data["count"], "confirm": True}


def test_opening_the_page_and_reading_the_cache_never_download(tiles):
    page = tiles.client.get("/reform")
    assert page.status_code == 200 and b'id="rt-download"' in page.data
    assert tiles.client.get("/api/maps/tile-providers").status_code == 200
    assert tiles.client.get("/api/map-tiles/osm/4/1/2.png").status_code == 204
    tiles.https.assert_not_called()
    assert not map_tiles.default_cache_root().exists()


@pytest.mark.skipif(not shutil.which("node"), reason="Node runs the map scripts")
def test_map_scripts_make_no_requests_on_load_or_mode_change():
    subprocess.run([shutil.which("node"), "-e", """
        const vm = require("node:vm"), assert = require("node:assert/strict");
        const scripts = require("./reform_views.cjs").scripts();
        const requests = [], elements = new Map();
        const element = () => ({options: [], appendChild() {}, setAttribute() {}, classList: {toggle() {}},
                                addEventListener(type, fn) { this[type] = fn; }});
        const document = Object.assign(element(), {createElement: element, querySelector: () => null,
          getElementById(id) {
            if (!elements.has(id)) elements.set(id, element());
            return elements.get(id);
          }});
        const page = vm.createContext({document, fetch(url) { requests.push(url); }});
        page.window = page;
        for (const name of ["map_outline.js", "map_raster.js", "map_raster_loader.js", "views/map-offline.js"])
          vm.runInContext(scripts.get(name), page);
        page.CCViews["map-offline"]({wireBtn(id, fn) { document.getElementById(id).click = fn; }});
        document.DOMContentLoaded();
        elements.get("mapo-mode-raster").click();
        setImmediate(() => assert.deepEqual(requests, []));
    """], cwd=Path(__file__).parent, check=True, timeout=15)


def test_only_a_local_authenticated_post_can_save_a_source(tiles):
    assert tiles.client.get(URL).status_code == 405
    assert tiles.client.application.test_client().post(URL, json=VIEW).status_code == 401
    assert tiles.client.post(URL, json=VIEW).status_code == 403
    assert tiles.post(VIEW, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert tiles.post(VIEW, environ_overrides={"HTTP_X_FORWARDED_FOR": "127.0.0.1"}).status_code == 403
    tiles.ctx.local_only = False
    assert tiles.post(VIEW).get_json()["error"] == "not_here"
    assert "maps" not in tiles.ctx.load_settings()
    tiles.https.assert_not_called()


def test_review_rejects_custom_sources_and_invalid_or_excess_tiles(tiles):
    for changes in (
        {"provider": "https://example.invalid"}, {"provider": []}, {"url": "https://example.invalid"},
        {"zoom": True}, {"zoom": 20}, {"bounds": [0, 0, 16, 0]}, {"bounds": [0, 2, 1, 0]},
        {"bounds": [0, 0, 8, 7]}, {"missing": []}, {"missing": [[1, 2], [1, 2]]},
        {"missing": [[0, 8]]}, {"missing": [[1, False]]}, {"missing": [[0, 0]] * 65},
    ):
        assert tiles.post(VIEW | changes).status_code == 400, changes
    assert tiles.post([]).status_code == 400
    assert tiles.post({"padding": "x" * 8192}).status_code == 400
    assert "maps" not in tiles.ctx.load_settings()
    tiles.https.assert_not_called()


def test_all_64_tiles_can_be_confirmed_once_and_cache_hits_stay_offline(tiles, monkeypatch):
    points = [[x, y] for x in range(8) for y in range(8)]
    view = VIEW | {"missing": points}
    monkeypatch.setattr(map_cache_api, "time", SimpleNamespace(monotonic=lambda: 1))
    order = confirmation(tiles, view)
    assert tiles.ctx.load_settings()["maps"]["tile_provider"] == "osm"
    tiles.https.assert_not_called()
    assert tiles.post(order).get_json() == {"saved": 64, "cached": 0, "failed": 0}
    assert tiles.client.get("/api/map-tiles/osm/4/1/2.png").data == PNG
    assert tiles.post(order).status_code == 409
    assert tiles.post(confirmation(tiles, view)).get_json()["cached"] == 64
    assert [call.args[0] for call in tiles.https.call_args_list] == ["tile.openstreetmap.org"] * 64
    assert [call.args for call in tiles.https.return_value.request.call_args_list] == [
        ("GET", f"/4/{x}/{y}.png") for x, y in points]


def test_confirmation_must_match_the_current_unexpired_review_and_saved_source(tiles, monkeypatch):
    order = confirmation(tiles)
    for change in ({"confirm": 1}, {"confirm": False}, {"count": True}, {"provider": "osm-de"}):
        assert tiles.post(order | change).status_code == 400
    assert tiles.post(order | {"count": 2}).status_code == 409
    newer = confirmation(tiles)
    assert tiles.post(order).status_code == 409
    tiles.ctx.patch_settings({"maps": {"tile_provider": "osm-de"}})
    assert tiles.post(newer).get_json()["error"] == "stale"
    clock = Mock()
    monkeypatch.setattr(map_cache_api, "time", clock)
    clock.monotonic.return_value = 0
    order = confirmation(tiles)
    clock.monotonic.return_value = 301
    assert tiles.post(order).get_json()["error"] == "stale"
    tiles.https.assert_not_called()


def test_failed_settings_and_storage_checks_prevent_downloads(tiles, monkeypatch, tmp_path):
    with monkeypatch.context() as patch:
        patch.setattr(settings, "last_change_written", lambda: False)
        assert tiles.post(VIEW).status_code == 503
    order = confirmation(tiles)
    monkeypatch.setenv("CC_MAP_TILE_DIR", str(tmp_path / "elsewhere"))
    for body in (order, VIEW):
        assert tiles.post(body).get_json()["error"] == "storage"
    tiles.https.assert_not_called()


def test_a_second_request_is_refused_during_a_download(tiles):
    order = confirmation(tiles)

    def read(limit):
        assert limit == 1024 * 1024 + 1
        assert tiles.post(VIEW).get_json()["error"] == "busy"
        return PNG

    tiles.response.read.side_effect = read
    assert tiles.post(order).get_json()["saved"] == 1
    tiles.https.assert_called_once()


def test_oversize_non_image_and_redirect_responses_are_never_saved(tiles):
    oversized = PNG.ljust(1024 * 1024 + 1, b"x")
    for status, data in [(200, oversized), (200, b"<html>error</html>"), (302, PNG)]:
        tiles.response.status = status
        tiles.response.read.return_value = data
        assert tiles.post(confirmation(tiles)).get_json() == {"failed": 1, "saved": 0, "cached": 0}
        assert not map_tiles.TileCache("osm").path_for(1, 2, 4).exists()
    assert tiles.https.call_count == 3
    assert tiles.response.read.call_count == 2
