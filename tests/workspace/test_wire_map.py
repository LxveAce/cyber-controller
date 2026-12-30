"""Saved paths and reviewed records through the installed Map command."""

import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.geo import TrackPoint
from src.core.geo.place_drive import DriveProjection
from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit import coverage_grid, fix_quality
from src.ui.web.workspace.handlers.wire_place_view import Selection
from tests.test_board_road import board_rows
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_place_host import MAP, REMOTE, scope, signed_request
from tests.workspace.test_wire_frames import offline

COMMAND = "map.coverage"
BASE = 1_700_000_000


def generate(store, gap):
    saved = store.create("live", "Private recording")
    times = (0, 1, 42, 50) if gap else (0, 2, 4)
    fixes = (0, 42) if gap else times
    track = [TrackPoint(BASE + t, 10.0002 + i / 100, 15.0002, None, None, 4).to_json()
             for i, t in enumerate(fixes)]
    with board_rows(saved.id) as (inputs, observations):
        for i, t in enumerate(times):
            data = dict(bssid="02:00:00:00:00:01", ssid="private-name",
                        channel=6, band="2.4", rssi=-40 - i)
            inputs.publish("ap_found", data, "USB-A", wall=BASE + t)
    rows = [obs.to_json() for obs in observations]
    if gap:
        rows.insert(3, dict(rows[2], rssi=None))
        rows.extend([dict(rows[-1], withheld=True), {"invalid": True}])
    store.append(saved.id, "track", track)
    store.append(saved.id, "observations", rows)
    store.save(replace(saved, state="stopped", row_policy="full",
                       counts={"rows": len(rows) + (1 if gap else 0), "dropped": 2 if gap else 0}))
    return saved.id


@contextmanager
def opened(root):
    with offline() as (client, csrf):
        store = SessionStore(root)
        client.application.extensions["cc_field"]._services.update(
            drive_store=store, survey=Front(store, None, ""))
        paths = (generate(store, False), generate(store, True))
        with (patch.object(coverage_grid, "build_grid", wraps=coverage_grid.build_grid) as grid,
              patch.object(fix_quality, "join_samples", wraps=fix_quality.join_samples) as join):
            yield client, csrf, paths, grid, join


def command(client, address=MAP):
    html, boot, _ = bootstrap(client, address)
    book = client.get(COMMANDS, headers=scope(boot)).json
    assert "wire-map" in html and not boot["capabilities"].get("fixture")
    item, = [c for c in book["commands"] if c["id"] == COMMAND]
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert COMMAND not in book["disabled"]
    return scope(boot), dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                             registryRevision=book["revision"])


def compare(result, record, gap):
    signals = (-40, -42) if gap else (-40, -41, -42)
    stamps = (0, 42) if gap else (0, 2, 4)
    samples = tuple(coverage_grid.CoverageSample(record, "survey", BASE + stamp,
                    10.0002 + i / 100, 15.0002, 6, "dBm", signal)
                    for i, (stamp, signal) in enumerate(zip(stamps, signals, strict=True)))
    expected = coverage_grid.build_grid(samples, resolution_deg=0.001)
    assert result["record"] == record and result["grid"]["resolutionDeg"] == expected.resolution_deg
    assert result["grid"]["cells"] == [
        dict(layer="wifi", band="2.4", channel=c.channel, scale=c.scale, samples=c.samples,
             visits=c.visits, meanSignal=c.mean_signal, coveredBuckets=c.covered_buckets)
        for c in expected.cells]
    assert result["samples"] == len(signals)
    assert result["skipped"] == (dict(gap=1, stale=1, missing_signal=1) if gap else {})
    assert [result[k] for k in ("gaps", "dropped", "missing", "damaged", "withheld")] == (
        [1, 2, 1, 1, 1] if gap else [0, 0, 0, 0, 0])
    for hidden in ("private-name", "02:00:", "USB-A", "lat_index", "lon_index", "10.0002"):
        assert hidden not in json.dumps(result)


def test_changed_recording_changes_coverage_without_filling_gaps(tmp_path):
    with opened(tmp_path) as (client, csrf, paths, grid, join):
        headers, event = command(client)
        for gap, record in enumerate(paths):
            before = grid.call_count
            response = client.post(INVOKE, json=event | {"request": {"record": record}},
                                   headers=headers | csrf)
            assert response.status_code == 200, response.json
            assert grid.call_count == before + 1 and join.call_count == gap + 1
            compare(response.json["result"], record, gap)


def test_stale_and_denied_requests_stop_before_placement(tmp_path):
    with opened(tmp_path) as (client, csrf, paths, grid, join):
        headers, event = command(client)
        event["request"] = dict(record=paths[0])
        for changes, auth, status in [
            (dict(revision=event["revision"] + 1), csrf, 409),
            (dict(registryRevision="expired"), csrf, 409),
            (dict(request=dict(record="../other")), csrf, 400),
            (dict(request=dict(record="reviewed")), csrf, 403),
            ({}, {}, 403), ({}, csrf | REMOTE, 403)
        ]:
            reply = client.post(INVOKE, headers=headers | auth, json=event | changes)
            assert reply.status_code == status, reply.data[:200]
        grid.assert_not_called()
        join.assert_not_called()


def point(i, t, lat=None, state="no_fix"):
    track = lat is not None
    position = Position(role="receiver", state=state) if not track else Position(
        role="receiver", state="placed", quality="3d", sure=True, accuracyM=4,
        errorBasis="reported", geometry=Geometry.point(lat=lat, lon=1))
    return Place(scope_key=b"local", event=f"private-{i}", links=Links(session="visit"),
                 source=Source(family="drive", stream="track" if track else "observations",
                               ordinal=i, revision="v1", receiver="receiver"),
                 position=position, time=Clock(basis="gps", segment="leg", observedUtcMs=t * 1000),
                 handling=Handling(scope="local"), seen={"kind": "track"} if track else
                 {"kind": "wifi", "band": "5", "signal": -45, "unit": "dBm", "channel": 36})


def test_reviewed_selection_uses_only_its_own_retained_trail_and_current_rights():
    with offline() as (client, csrf):
        origin = bootstrap(client)[1]
        records = (point(1, 0, 1), point(2, 41, 2), point(3, 0), point(4, 1), point(5, 42))
        version = ["one"]
        with signed_request(client) as host:
            handle = host.reference(origin["documentId"], "run", Selection(records),
                                    current=lambda: version[0])
        headers, event = command(client, MAP + "?run=" + handle)
        event["request"] = {"record": "reviewed"}
        reply = client.post(INVOKE, headers=headers | csrf, json=event)
        assert reply.status_code == 200 and b"private-" not in reply.data
        report = reply.json["result"]
        assert len(report["grid"]["cells"]) == 2 and report["skipped"] == {"gap": 1}
        with patch.object(coverage_grid, "build_grid", wraps=coverage_grid.build_grid) as grid:
            other = event | {"request": {"record": "20260101-000000"}}
            assert client.post(INVOKE, headers=headers | csrf, json=other).status_code == 403
            version[0] = "two"
            assert client.post(INVOKE, headers=headers | csrf, json=event).status_code == 403
            grid.assert_not_called()


def test_unplaced_withheld_and_undated_lines_never_create_cells():
    trail = DriveProjection(scope_key=b"local", revision="v1").legacy_trail(
        b'{"type":"FeatureCollection","features":[{"geometry":{"type":"LineString",'
        b'"coordinates":[[12,1],[13,2]]}}]}')
    with offline() as (client, csrf):
        origin = bootstrap(client)[1]
        selection = Selection((point(1, 0, 3), point(2, 1, state="withheld"), point(3, 2)),
                              excluded=("private-1",), dropped=2)
        for source in (trail, selection):
            with signed_request(client) as host:
                ref = host.reference(origin["documentId"], "file", source, current=lambda: "v1")
            headers, event = command(client, MAP + "?file=" + ref)
            reply = client.post(INVOKE, headers=headers | csrf,
                                json=event | {"request": {"record": "reviewed"}})
            assert reply.status_code == 200
            report = reply.json["result"]
            assert report["grid"]["cells"] == [] and report["samples"] == 0
            if source is trail:
                assert report["references"] == 1
            else:
                assert report["dropped"] == 2 and report["withheld"] == 1
                assert report["skipped"] == {"no_fix": 1}


def serve(root):
    with opened(root) as (client, _, paths, grid, join):
        print(json.dumps(paths), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in {MAP, COMMANDS, INVOKE, "/api/maps/world-outline"} or path.startswith(
                ("/work/assets/", "/api/work/maps/assets/"))
            if message["method"] == "POST":
                assert path == INVOKE and json.loads(message["data"])["id"] == COMMAND
            before = grid.call_count, join.call_count
            response = client.open(**message)
            if path == INVOKE:
                if response.status_code == 200 and response.json["result"]["kind"] == "localCoverage":
                    record = json.loads(message["data"])["request"]["record"]
                    assert (grid.call_count, join.call_count) == (before[0] + 1, before[1] + 1)
                    compare(response.json["result"], record, paths.index(record))
                else:
                    assert (grid.call_count, join.call_count) == before
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
            response.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
