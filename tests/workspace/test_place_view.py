"""Read authorized synthetic recordings through the installed map command."""

from src.core.geo.place_drive import DriveProjection
from src.core.geo.place_record import Clock, Geometry, Handling, Position
from src.ui.web.workspace.handlers.wire_place_view import Selection
from tests.test_place_links import Host, place
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_place_host import MAP, REMOTE, ROOT, scope, signed_request
from tests.workspace.test_wire_frames import offline


def records(count):
    for i in range(count):
        yield place(Host.LIBRARY, event=f"private-event-{i}", handling=Handling(scope="local"),
                    seen={"kind": "mesh" if i % 2 else "wifi"},
                    time=Clock(basis="gps", observedUtcMs=i, gapBefore=i == 2),
                    position=Position(role="receiver", state="placed", accuracyM=5,
                                      errorBasis="reported",
                                      geometry=Geometry.point(lat=1, lon=179 if i % 2 else -179)))
    yield place(Host.LIBRARY, event="private-gap", handling=Handling(scope="local"),
                position=Position(role="receiver", state="no_fix"))
    yield place(Host.LIBRARY, event="private-blocked", handling=Handling(scope="private"))


def event(client, boot):
    book = client.get(COMMANDS, headers=scope(boot)).json
    assert "places.view" not in book["disabled"]
    assert boot["capabilities"]["placeRead.places.view"]
    assert not boot["capabilities"].get("fixture")
    return dict(id="places.view", registryRevision=book["revision"],
                documentId=boot["documentId"], revision=boot["revision"])


def query(**fields):
    return dict(action="open", selection="", member="", offset=0, reveal=True,
                kind="", start=-1, end=-1, south=-85, west=170, north=85, east=-170,
                zoom=4) | fields


def test_installed_view_uses_projection_pages_and_denies_changed_authority():
    with offline() as (client, csrf):
        origin = bootstrap(client)[1]
        version = ["first"]
        with signed_request(client) as places:
            handle = places.reference(origin["documentId"], "run", Selection(tuple(records(405))),
                                      current=lambda: version[0])
        html, boot, _ = bootstrap(client, MAP + "?run=" + handle)
        assert "wire-place-view" in html
        headers = csrf | scope(boot)
        command = event(client, boot)

        def read(**fields):
            body = command | {"request": query(**fields)}
            reply = client.post(INVOKE, headers=headers, json=body)
            assert reply.status_code == 200, reply.data[:300]
            assert b"private-" not in reply.data
            return reply.json["result"]

        masked = read(reveal=False)
        assert masked["context"] == "masked" and "chunks" not in masked
        assert set(masked) == {"context", "count", "warning"}
        first = read()
        assert first["summary"]["total"] == 406 and first["summary"]["unplaced"] == 1
        assert first["index"]["count"] == 405
        token = first["summary"]["revision"]
        leases = first["chunks"]
        points = []
        for lease in leases:
            response = client.get(ROOT + "projection", headers=headers | {"X-Map-Lease": lease})
            assert response.status_code == 200 and b"private-" not in response.data
            for chunk in response.json["chunks"]:
                assert len(chunk["points"]) <= 200 and chunk["offset"] == len(points)
                points.extend(chunk["points"])
        assert len(points) == 405 and sum(p["gapBefore"] for p in points) == 1
        assert all(p["accuracyM"] == 5 for p in points)
        page = read(action="page", selection=token, offset=400)["page"]
        assert len(page["rows"]) == 6
        cell = first["index"]["cells"][0]
        group = read(action="cell", member=cell["id"], selection=token)["page"]
        assert group["total"] == cell["count"]
        keys = [points[i]["id"] for i in (304, 2, 80)]
        resolved = read(action="leaves", member=",".join(keys), selection=token)["page"]
        assert [row["id"] for row in resolved["rows"]] == keys
        assert read(action="locate", member=keys[0], selection=token)["page"]["offset"] >= 200
        assert read(action="view", selection=token, west=0, east=180)["index"]["count"] == 202
        second = read(kind="mesh", start=2, end=12)
        assert second["summary"]["points"] == 5
        body = command | {"request": query()}
        for changes in (dict(revision=boot["revision"] + 1), dict(request=query(action="write")),
                        dict(request=query(action="cell", selection=token, member=cell["id"]))):
            reply = client.post(INVOKE, json=body | changes, headers=headers)
            assert reply.status_code in (400, 403, 409)
        for denied in (scope(boot), headers | REMOTE):
            assert client.post(INVOKE, json=body, headers=denied).status_code == 403
        version[0] = "changed"
        assert client.post(INVOKE, json=body, headers=headers).status_code == 403
        assert client.get(ROOT + "projection",
                          headers=headers | {"X-Map-Lease": leases[0]}).status_code == 403


def test_reviewed_trail_keeps_its_date_line_geometry_without_file_metadata():
    page = DriveProjection(scope_key=b"synthetic", revision="private-revision").legacy_trail(
        b'{"type":"FeatureCollection","features":[{"geometry":{"type":"LineString",'
        b'"coordinates":[[179,1],[-179,2]]}}]}')
    with offline() as (client, csrf):
        origin = bootstrap(client)[1]
        with signed_request(client) as places:
            handle = places.reference(origin["documentId"], "file", page, current=lambda: "v1")
        boot = bootstrap(client, MAP + "?file=" + handle)[1]
        headers = scope(boot) | csrf
        body = event(client, boot) | {"request": query()}
        result = client.post(INVOKE, json=body, headers=headers).json["result"]
        assert result["summary"]["nonPoint"] == 1
        lease, = result["chunks"]
        response = client.get(ROOT + "projection", headers=headers | {"X-Map-Lease": lease})
        shape, = response.json["shapes"]
        assert shape["geometry"]["coordinates"] == [[179, 1], [-179, 2]]
        assert b"private-" not in response.data


def test_local_outline_fonts_and_revocation():
    with offline() as (client, csrf):
        origin = bootstrap(client)[1]
        with signed_request(client) as places:
            handle = places.reference(origin["documentId"], "file", Selection(tuple(records(2))),
                                      current=lambda: "file-v1")
        boot = bootstrap(client, MAP + "?file=" + handle)[1]
        headers = scope(boot) | csrf
        command = event(client, boot)
        response = client.get("/work/assets/pages/analyze/map/wire-place-view.js")
        assert response.status_code == 200
        policy = response.headers["Content-Security-Policy"]
        assert "script-src 'self'" in policy and "default-src 'self'" in policy
        assert "blob:" not in policy and "unsafe-eval" not in policy
        response.close()
        with client.get("/static/maps/fonts/noto-sans-regular/0-255.pbf") as response:
            assert response.status_code == 200 and len(response.data) == 76044
        assert client.get("/api/maps/world-outline").json["features"]
        response = client.post(INVOKE, json=command | {"request": query()}, headers=headers)
        selection = response.json["result"]["summary"]["revision"]
        assert client.post(ROOT + "close", headers=headers).status_code == 204
        body = command | {"request": query(action="page", selection=selection)}
        assert client.post(INVOKE, json=body, headers=headers).status_code == 403
