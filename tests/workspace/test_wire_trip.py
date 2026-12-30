"""Saved board streams through the signed-in Drive workspace, without a live recording."""

import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.core.drive.front import Front
from src.core.field.geo import TrackPoint
from src.core.toolkit import fix_quality
from tests.test_board_road import board_rows
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import PAGE, opened

BASE = 1_700_000_000
TIMES = (0, 5, 11, 16, 21, 61, 62, 71, 76)
TRACK = ((0, 25), (10, 26), (20, 4), (60, 3), (70, None), (75, 6))


def recording(store, name, times, track, *, state="stopped", loss=False):
    saved = store.create("live", name)
    with board_rows(saved.id) as (inputs, observations):
        for index, offset in enumerate(times):
            data = dict(bssid="02:01:02:03:04:05", ssid="private-name")
            inputs.publish("ap_found", data, f"USB-{index % 2}", wall=BASE + offset)
    rows = [replace(obs, seq=i, lat=52, lon=23, accuracy_m=1).to_json()
            for i, obs in enumerate(observations, 1)]
    if loss:
        rows.extend([dict(rows[0], session_id="another"), {"broken": True}])
    store.append(saved.id, "observations", rows)
    store.append(saved.id, "track", track)
    store.save(replace(saved, state=state, row_policy="full",
                       counts={"rows": len(rows), "dropped": 2 if loss else 0}))
    return saved.id


def point(offset, accuracy):
    return TrackPoint(BASE + offset, 10 + offset / 100, 15, None, None, accuracy).to_json()


@contextmanager
def workspace(root):
    with opened(root) as (client, headers, field, ingestor):
        store = field.service("drive_store")
        field._services["survey"] = Front(store, None, "")
        track = [point(t, radius) if radius is not None else
                 dict(time_utc=BASE + t, quality="none") for t, radius in TRACK]
        record = recording(store, "River crossing", TIMES, track, loss=True)
        other = recording(store, "Return leg", (0, 1), [point(0, 2)])
        interrupted = recording(store, "Interrupted drive", (2, 3), [], state="incomplete")
        with (patch.object(field.service("drive"), "start", side_effect=AssertionError) as start,
              patch.object(fix_quality, "join_samples", wraps=fix_quality.join_samples) as joins):
            yield client, headers, field, joins, (record, other, interrupted)
            start.assert_not_called()
            ingestor.feed.on.assert_not_called()


def submit(client, headers, record, *, scope="", **changes):
    boot = bootstrap(client, PAGE + scope)[1]
    event = dict(id="drive.positions", documentId=boot["documentId"], revision=boot["revision"],
                 registryRevision=client.get(COMMANDS).json["revision"], request={"record": record})
    return client.post(INVOKE, headers=headers, json=event | changes)


def compare_engine(result):
    fixes = tuple(fix_quality.TimedFix(BASE + t, "track", 10 + t / 100 if radius else None,
                                      15 if radius else None, str(i), "2d" if radius else "none",
                                      radius) for i, (t, radius) in enumerate(TRACK, 1))
    samples = tuple(fix_quality.SurveySample(BASE + t, "track") for t in TIMES)
    expected = fix_quality.join_samples(samples, fixes, offset_s=0, max_accuracy_m=25)
    for row, match in zip(result["rows"], expected, strict=True):
        assert (row["reason"], row["age"], row["lat"], row["lon"], row["accuracy"]) == (
            match.reason, match.age_s, match.lat, match.lon, match.fix.accuracy_m)
    assert (result["dropped"], result["withheld"], result["damaged"]) == (2, 1, 1)


def test_saved_track_overrules_lamp_and_embedded_coordinates(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        store = field.service("drive_store")
        before = store.read(records[0], "observations", 0, 20)
        for usable in (True, False):
            field.service("position").status = lambda: dict(usable=usable, sure=usable)
            reply = submit(client, headers, records[0])
            assert reply.status_code == 200, reply.json
            result = reply.json["result"]
            compare_engine(result)
            assert result["boards"] == 2 and result["partial"] and result["gaps"] == 1
            assert result["placed"] == 5 and result["unplaced"] == 4
            assert [row["reason"] for row in result["rows"]] == [
                "placed", "placed", "poor_accuracy", "stale", "gap",
                "placed", "placed", "no_position", "placed"]
            assert [row["board"] for row in result["rows"]] == [1, 2, 1, 2, 1, 2, 1, 2, 1]
            assert "private-name" not in str(result) and "02:01" not in str(result)
        assert store.read(records[0], "observations", 0, 20) == before


def test_segment_breaks_no_future_unknown_accuracy_and_untrusted(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        record = recording(field.service("drive_store"), "West", (0, 2, 3, 5, 6, 7, 8), [
            point(2, 1), dict(point(5, 1), gap_before=True), point(6, None),
            dict(point(7, 1), sure=False), point(8, 1)])
        rows = submit(client, headers, record).json["result"]["rows"]
        assert [r["reason"] for r in rows] == [
            "future_fix", "placed", "gap", "placed", "poor_accuracy", "untrusted", "placed"]
        assert rows[1]["segment"] < rows[3]["segment"] < rows[-1]["segment"]
        assert all(r["lat"] is r["lon"] is None for r in rows if r["reason"] != "placed")


def test_denial_and_staleness_precede_track_read_and_join(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        store = field.service("drive_store")
        with patch.object(store, "read", wraps=store.read) as read:
            assert submit(client, headers, records[0], revision=0).status_code == 409
            assert submit(client, headers, records[0], registryRevision="old").status_code == 409
            assert submit(client, headers, records[0], scope="?run=" + records[1]).status_code == 403
            assert submit(client, headers, "../other").status_code == 403
            assert submit(client, {}, records[0]).status_code == 403
            remote = headers | {"Forwarded": "for=192.0.2.1"}
            assert submit(client, remote, records[0]).status_code == 403
            waiting = store.create("live", "Not saved")
            assert submit(client, headers, waiting.id).status_code == 409
            read.assert_not_called()
            joins.assert_not_called()


def test_unreadable_track_never_falls_back_to_observation_position(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        store = field.service("drive_store")
        store.append(records[1], "track", [{"damaged": True}])
        result = submit(client, headers, records[1]).json["result"]
        assert result["damagedTrack"] == 1 and result["unplaced"] == 2
        assert all(r["reason"] == "damaged_track" and r["lat"] is None for r in result["rows"])


def test_precise_but_stale_and_fresh_but_inaccurate(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        store = field.service("drive_store")
        record = recording(store, "Overpass", (6, 7, 5, 9), [
            point(0, 1), point(7, 26), point(9, 25)])
        store.save(replace(store.load(record), row_policy="representative"))
        rows = submit(client, headers, record).json["result"]["rows"]
        assert [(r["reason"], r["age"], r["accuracy"]) for r in rows] == [
            ("stale", 6, 1), ("poor_accuracy", 0, 26), ("placed", 5, 1), ("placed", 0, 25)]


def test_clock_reset_is_paired_per_board_without_reusing_old_positions(tmp_path):
    with workspace(tmp_path) as (client, headers, field, joins, records):
        store = field.service("drive_store")
        record = recording(store, "Restart", (11, 10, 2, 3, 1), [point(10, 1), point(2, 1)])
        rows = submit(client, headers, record).json["result"]["rows"]
        assert [r["segment"] for r in rows] == [1, 1, 2, 2, None]
        assert rows[-1]["reason"] == "no_fix"


def serve(root):
    with workspace(root) as (client, _, field, joins, records):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {
                PAGE, COMMANDS, INVOKE, "/api/work/query", "/api/drive/warnings"}
            command = json.loads(message["data"])["id"] if path == INVOKE else None
            if path == INVOKE:
                # Drive also reads power and recent observations after checking inputs.
                assert command in {"drive.monitor", "drive.preflight", "drive.power",
                                   "drive.recent", "drive.summary", "drive.positions"}
            before = joins.call_count
            response = client.open(**message)
            if command == "drive.positions":
                if response.status_code == 200:
                    result = response.json["result"]
                    assert joins.call_count - before == result["boards"]
                    if result["record"] == records[0]:
                        compare_engine(result)
                else:
                    assert joins.call_count == before
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        serve(Path(folder))
