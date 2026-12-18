"""Exercise private map delivery through the signed-in desktop application."""

import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest
from flask import current_app, session
from werkzeug.exceptions import BadRequest, Forbidden

from src.core.geo.place_links import Host, PlaceLink
from src.ui.web.workspace.kit import bindings, place_resources, providers
from src.ui.web.workspace.kit.registry import Registry
from tests.test_place_links import place
from tests.test_place_vector import _feature, _geometry, _layer
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_registry import command
from tests.workspace.test_wire_frames import offline

MAP = "/work/analyze/map"
ROOT = "/api/work/maps/"
REMOTE = {"X-Forwarded-For": "192.0.2.2"}
PNG = b"\x89PNG\r\n\x1a\n" + b"local"
MVT = _layer("roads", _feature(2, _geometry(2, [(1, 1), (5, 5)])))


@contextmanager
def signed_request(client):
    with client.session_transaction() as signed:
        identity = dict(signed)
    with client.application.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
        session.update(identity)
        yield current_app.extensions["cc_places"]


def scope(boot):
    return {"X-Workspace-Document": boot["documentId"], "X-Workspace-Revision": str(boot["revision"])}


def test_private_sources_are_pinned_to_login_kind_revision_and_expiry():
    with offline() as (client, _):
        _, origin, _ = bootstrap(client)
        live = {"first": "a", "second": "b"}
        with signed_request(client) as places:
            places.clock = Mock(return_value=100)
            first = places.reference(origin["documentId"], "run", "private-one",
                                     current=lambda: live["first"])
            second = places.reference(origin["documentId"], "file", "private-two",
                                      current=lambda: live["second"])
        html, a, _ = bootstrap(client, MAP + "?run=" + first)
        _, b, _ = bootstrap(client, MAP + "?file=" + second)
        assert a["revision"] != b["revision"] and b["readOnly"]
        assert "private-one" not in html and a["context"] == "map"
        assert client.get(MAP + "?file=" + first).status_code == 404
        assert client.get(MAP + "?run=unknown").status_code == 404
        assert client.get(MAP + "?run=" + first, headers=REMOTE).status_code == 404
        with client.session_transaction() as s:
            user, s["user"] = s["user"], "foreign"
        assert client.get(MAP + "?run=" + first).status_code == 404
        with client.session_transaction() as s:
            s["user"] = user
            old, s["csrf"] = s["csrf"], "different-login"
        assert client.get(MAP + "?run=" + first).status_code == 404
        with client.session_transaction() as s:
            s["csrf"] = old
        live["first"] = "c"
        assert client.get(COMMANDS, headers=scope(a)).status_code == 403
        assert client.get(MAP + "?run=" + first).status_code == 404
        assert client.get(COMMANDS, headers=scope(b)).status_code == 200
        places.clock.return_value += 300
        assert client.get(MAP + "?file=" + second).status_code == 404


def test_context_link_uses_fresh_authorized_relation_and_only_public_destination():
    with offline() as (client, _):
        key = bootstrap(client, MAP)[1]["documentId"]
        with signed_request(client) as places:
            host = Host.LIBRARY
            record = place(host)
            link = PlaceLink(host=host, access=places.access(key), place=record)
            result = places.link(key, host, link, authorized={(host, link.handle): record})
            assert result == dict(host="library", href="/work/capture/library", handle=link.handle)
            assert "reason" in places.link(key, host, link, authorized={})
            assert "reason" in places.link(key, host, link, authorized={
                (host, link.handle): place(host, source=replace(record.source, revision="changed"))
            })


@pytest.mark.parametrize("kind, data, mime", [
    ("raster", PNG, "image/png"), ("raster", b"\xff\xd8\xff\xdb", "image/jpeg"),
    ("vector", MVT, place_resources.MVT), ("projection", {"count": 2}, "application/json"),
])
def test_lease_is_opaque_scoped_and_private(kind, data, mime):
    with offline() as (client, csrf):
        boot = bootstrap(client, MAP)[1]
        other = bootstrap(client, MAP)[1]
        permitted = Mock(return_value=True)
        with signed_request(client) as places:
            places.clock = Mock(return_value=10)
            access = places.access(boot["documentId"])
            token = places.lease(access, kind, data, permitted=permitted)
        path = ROOT + kind
        headers = scope(boot) | {"X-Map-Lease": token}
        response = client.get(path, headers=headers)
        assert response.status_code == 200 and response.mimetype == mime
        assert (response.json if kind == "projection" else response.data) == data
        assert response.cache_control.no_store
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]
        assert client.application.test_client().get(path, headers=headers).status_code == 401
        wrong_kind = "vector" if kind == "raster" else "raster"
        assert client.get(ROOT + wrong_kind, headers=headers).status_code == 403
        assert client.get(path + "?x=1", headers=headers).status_code == 404
        for change in (REMOTE, scope(other), {"X-Map-Lease": "bogus"}, {"X-Workspace-Revision": "0"}):
            assert client.get(path, headers=headers | change).status_code == 403
        permitted.return_value = False
        assert client.get(path, headers=headers).status_code == 403
        permitted.return_value = True
        places.clock.return_value += 30
        assert client.get(path, headers=headers).status_code == 403
        assert client.post(ROOT + "close", headers=scope(boot)).status_code == 403
        assert client.post(ROOT + "close", headers=scope(boot) | csrf).status_code == 204


def test_assets_are_fixed_names_and_only_available_in_workspace(tmp_path):
    with offline() as (client, _):
        base = ROOT + "assets/"
        with patch.object(place_resources, "__file__", str(tmp_path / "workspace/kit/places.py")):
            for name, mime in place_resources.ASSETS.items():
                path = tmp_path / "static/maps" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"local asset")
                response = client.get(base + name)
                assert response.status_code == 200 and response.mimetype == mime
                assert response.headers["Referrer-Policy"] == "no-referrer"
            for name in ("../routes.js", "libre/unlisted.mjs", "https://invalid", "streets.json?host=x"):
                assert client.get(base + name).status_code == 404
            assert client.application.test_client().get(base + "streets.json").status_code == 401
            client.application.config["WORKSPACE_ENABLED"] = False
            assert client.get(base + "streets.json").status_code == 404
            assert client.get(ROOT + "raster").status_code == 404


def test_installed_map_assets_have_the_declared_types_and_workspace_policy():
    with offline() as (client, _):
        for name, mime in place_resources.ASSETS.items():
            with client.get(ROOT + "assets/" + name) as reply:
                assert reply.status_code == 200, name
                assert reply.mimetype == mime and reply.content_length > 0
                assert reply.headers["Referrer-Policy"] == "no-referrer"
                assert "script-src 'self'" in reply.headers["Content-Security-Policy"]


def test_wrong_payload_or_stale_access_cannot_create_a_lease():
    with offline() as (client, _):
        key = bootstrap(client, MAP)[1]["documentId"]
        with signed_request(client) as places:
            access = places.access(key)
            for kind, data in (("raster", b"<html>"), ("vector", b"broken"),
                               ("raster", PNG * 100000), ("projection", b"{}")):
                with pytest.raises((BadRequest, ValueError)):
                    places.lease(access, kind, data, permitted=lambda: True)
            with pytest.raises(Forbidden):
                places.lease(replace(access, revision=0), "raster", PNG, permitted=lambda: True)


@pytest.fixture
def streets(tmp_path):
    """Synthetic installed peers, actual registry, dispatcher, decision and route factory."""
    start = command(id="streets.start", handler="streets.start", page="map", prerequisites=[],
                    dangerClass=["SHARES", "WRITES"], requestSchema={}, shortcut=None)
    read = dict(start, id="places.view", handler="places.view", dangerClass=["READ"],
                menuPath=["View", "Local view"], confirmation="none", context=["global"])
    names = dict(pages={"map"}, roles={"operator"}, contexts={"document"},
                 capabilities=set(), handlers={start["handler"], read["handler"]})
    registry = Registry([dict(version=1, commands=[start, read])], **names)
    owner = {start["id"]: "map-files", read["id"]: "map"}
    folder = tmp_path / "handlers"
    folder.mkdir()
    for item, stem in [(start, "online"), (read, "view")]:
        binding = dict(scope=owner[item["id"]], id=item["id"], classes=item["dangerClass"])
        (folder / f"wire_place_{stem}.json").write_text(json.dumps({"bindings": [binding]}))
    active = Mock(return_value=True)
    tile = Mock(return_value=PNG)

    def issue(call):
        places = current_app.extensions["cc_places"]
        return places.grant(call, active=active, tile=tile, ttl=45, requests=3, byte_limit=4096)

    issue.subjects = lambda call: ("approved-source-v1",)
    book = bindings.Catalogue([], registry, {}, {}, owner, {})
    with (patch.object(providers, "ROOT", tmp_path),
          patch.object(bindings, "catalogue", return_value=book),
          patch.object(bindings.Catalogue, "bind", return_value={
              start["id"]: issue, read["id"]: lambda call: {"report": "private", "count": 1}
          }), offline() as (client, csrf)):
        places = client.application.extensions["cc_places"]
        places.clock = Mock(return_value=100)
        boot = bootstrap(client, MAP + "?pane=files")[1]
        assert boot["capabilities"]["placeRead.places.view"]
        assert "placeRead.streets.start" not in boot["capabilities"]
        headers = scope(boot) | csrf
        event = dict(id=start["id"], documentId=boot["documentId"], revision=boot["revision"],
                     request={}, registryRevision=client.get(COMMANDS).json["revision"])
        result = client.post(INVOKE, headers=headers, json=event | {"id": read["id"]})
        assert result.json["result"] == {"report": "[withheld]", "count": 1}
        challenge = client.post(INVOKE, headers=headers, json=event)
        assert challenge.status_code == 428
        confirm = headers | {"X-Workspace-Decision": challenge.json["decision"],
                             "X-Workspace-Confirm": "true"}
        grant = client.post(INVOKE, headers=confirm, json=event)
        assert grant.status_code == 200
        assert client.post(INVOKE, headers=confirm, json=event).status_code == 403
        batch = dict(grant=grant.json["result"], bounds=[1, 5, 10, 20], zoom=2,
                     keys=[[2, 2, 1]], view=1, manual=True, foreground=True)
        tile.assert_not_called()
        headers.update(Origin="http://localhost", Referer="http://localhost/")
        yield client, headers, batch, active, tile


def test_interactive_requires_live_grant_exact_origin_csrf_and_visible_unique_keys(streets):
    client, headers, batch, active, tile = streets
    url = ROOT + "interactive"
    assert client.get(url, headers=headers).status_code == 405
    assert client.application.test_client().post(url, json=batch, headers=headers).status_code == 401
    other_origin = dict(Origin="http://localhost:8081", Referer="http://localhost:8081/")
    assert client.post(url, base_url="http://localhost:8081", headers=headers | other_origin,
                       json=batch).status_code == 403
    for change in ({"Origin": "https://foreign.invalid"}, {"Referer": "http://localhost/path"},
                   {"Referer": ""}, {"X-CSRF-Token": ""}, REMOTE, {"Sec-Fetch-Site": "cross-site"}):
        assert client.post(url, headers=headers | change, json=batch).status_code == 403
    for change in (dict(grant="unknown"), dict(host="elsewhere"), dict(keys=[[2, 1, 1]]),
                   dict(keys=batch["keys"] * 2), dict(keys=[[2, True, 1]]), dict(keys=[]),
                   dict(view=True), dict(manual=False), dict(foreground=False), dict(zoom=22)):
        assert client.post(url, headers=headers, json=batch | change).status_code in (400, 403)
    tile.assert_not_called()


def test_date_line_view_and_remaining_request_cap(streets):
    client, headers, batch, _, tile = streets
    url = ROOT + "interactive"
    batch.update(bounds=[170, 5, -170, 20], keys=[[2, 3, 1], [2, 0, 1]])
    assert client.post(url, headers=headers, json=batch).status_code == 200
    assert client.post(url, headers=headers, json=batch | {"view": 2}).status_code == 409
    assert tile.call_count == 2


def test_service_error_does_not_expose_location_or_retry(streets):
    client, headers, batch, _, tile = streets
    tile.side_effect = RuntimeError("private tile address")
    response = client.post(ROOT + "interactive", json=batch, headers=headers)
    assert response.status_code == 503 and b"private tile address" not in response.data
    assert tile.call_count == 1


def test_only_confirmed_post_fetches_and_supersession_revokes_tiles(streets):
    client, headers, batch, active, tile = streets
    url = ROOT + "interactive"
    result = client.post(url, json=batch, headers=headers)
    assert result.status_code == 200
    assert result.headers["Referrer-Policy"] == "no-referrer"
    assert tile.call_args.args[:2] == ((2, 2, 1), "http://localhost/")
    lease = headers | {"X-Map-Lease": result.json["tiles"][0]}
    assert client.get(ROOT + "raster", headers=lease).data == PNG
    assert client.post(url, json=batch, headers=headers).status_code == 409
    active.return_value = False
    assert client.post(url, json=batch | {"view": 2}, headers=headers).status_code == 403
    assert client.get(ROOT + "raster", headers=lease).status_code == 403
    assert tile.call_count == 1


@pytest.mark.parametrize("end", ["expiry", "close", "stop"])
def test_expiry_close_and_stop_prevent_continuations(streets, end):
    client, headers, batch, active, tile = streets
    places = client.application.extensions["cc_places"]
    if end == "expiry":
        places.clock.return_value += 45
    elif end == "close":
        assert client.post(ROOT + "close", headers=headers).status_code == 204
    else:
        with patch.dict(client.application.view_functions, api_broadcast_intent=lambda: {}):
            client.post("/api/broadcast/intent", headers=headers, json={"verb": "stop_all"})
    assert client.post(ROOT + "interactive", headers=headers, json=batch).status_code == 403
    tile.assert_not_called()


if __name__ == "__main__":
    from src.ui.web.workspace.handlers.wire_place_view import Selection
    from tests.workspace.test_place_view import records

    with offline() as (client, _):
        origin = bootstrap(client)[1]
        version = "original"
        with signed_request(client) as places:
            ref = places.reference(origin["documentId"], "run", Selection(tuple(records(7))),
                                   current=lambda: version)
        address = MAP + "?run=" + ref
        print(json.dumps(address), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            if request == "revise":
                version = "changed"
                print("true", flush=True)
                continue
            path = request["path"]
            if request["method"] == "GET":
                assert path.startswith(("/work/assets/", ROOT + "assets/")) or path in {
                    address, COMMANDS, "/api/work/boards", "/api/maps/world-outline",
                    ROOT + "projection", "/api/work/state",
                }, path
            else:
                assert request["method"] == "POST" and path in {INVOKE, ROOT + "close"}
                if path == INVOKE:
                    assert json.loads(request["data"])["id"] in {"places.view", "map.coverage"}
            with client.open(**request) as reply:
                headers = {key: reply.headers[key] for key in
                           ("Content-Type", "Content-Security-Policy", "Referrer-Policy")}
                print(json.dumps(dict(status=reply.status_code, headers=headers,
                                      body=reply.get_data(as_text=True))), flush=True)
