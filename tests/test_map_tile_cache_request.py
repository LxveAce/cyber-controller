"""The offline map reads saved tiles without contacting a provider."""
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import map_tiles
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.support.gate_home import GateHome

URL = "/api/maps/tile-cache"
HEADERS = {"X-CSRF-Token": "test"}
VIEW = {"action": "review", "provider": "osm", "zoom": 4, "bounds": [0, 0, 7, 7], "missing": [[1, 2]]}


@pytest.fixture
def tiles(monkeypatch, data_root, tmp_path):
    GateHome.make(tmp_path, monkeypatch)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network access"))
    https = Mock()
    monkeypatch.setattr(map_tiles, "HTTPSConnection", https)
    bus = EventBus()
    app, _ = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), host_shell_loopback=True)
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, csrf="test", cred_gen=app.extensions["cc_web_credentials"].generation)

        def post(body, **kwargs):
            return client.post(URL, headers=HEADERS, json=body, **kwargs)

        yield SimpleNamespace(client=client, post=post, https=https,
                              ctx=app.extensions["cc_field"])
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_tile_saving_is_off_for_every_provider_and_body(tiles):
    providers = set(map_tiles.PROVIDERS)
    assert providers == {"carto-dark", "carto-light", "carto-voyager", "osm", "osm-de"}
    bodies = []
    for provider in sorted(providers):
        bodies.append(VIEW | {"provider": provider})
        bodies.append({"action": "download", "review": provider, "count": 1, "confirm": True})
    bodies.extend([[], {"padding": "x" * 9000}])

    for body in bodies:
        reply = tiles.post(body)
        assert reply.status_code == 410
        assert reply.get_json() == {
            "error": "off",
            "message": (
                "Saving street tiles is turned off: the map providers' terms do not allow keeping "
                "areas for offline use. Tiles already saved on this computer still show."
            ),
        }
    assert "maps" not in tiles.ctx.load_settings()
    tiles.https.assert_not_called()
    assert not map_tiles.default_cache_root().exists()


def test_opening_the_page_and_reading_the_cache_never_download(tiles):
    page = tiles.client.get("/reform")
    assert page.status_code == 200
    raster = page.data.split(b'class="mapo-pane" data-mode="raster"', 1)[1]
    pane = raster.split(b'class="mapo-pane"', 1)[0]
    assert b'id="rt-show"' in pane
    assert b"rt-download" not in pane
    assert b"rt-review" not in pane
    assert b"Download" not in pane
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
        assert.equal(document.DOMContentLoaded, undefined);
        elements.get("mapo-mode-raster").click();
        setImmediate(() => assert.deepEqual(requests, []));
    """], cwd=Path(__file__).parent, check=True, timeout=15)


def test_tile_cache_still_requires_a_local_authenticated_post(tiles):
    assert tiles.client.get(URL).status_code == 405
    assert tiles.client.application.test_client().post(URL, json=VIEW).status_code == 401
    assert tiles.client.post(URL, json=VIEW).status_code == 403
    assert tiles.post(VIEW, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert tiles.post(VIEW, environ_overrides={"HTTP_X_FORWARDED_FOR": "127.0.0.1"}).status_code == 403
    tiles.ctx.local_only = False
    assert tiles.post(VIEW).get_json()["error"] == "not_here"
    assert "maps" not in tiles.ctx.load_settings()
    tiles.https.assert_not_called()
