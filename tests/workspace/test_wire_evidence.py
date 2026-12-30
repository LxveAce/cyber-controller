"""Offline evidence through the authenticated application and its local recording store."""

import json
import os
import sys
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.alerts.dragon import DragonLink
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog
from src.core.alerts.recon import Plan, ReconMode
from src.core.drive.board_feed import _detector
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder, drive_evidence
from src.core.field.alert import Alert
from src.core.field.mesh import MeshPacket
from src.core.field.observation import FrameEvent
from src.core.field.source import SourceRef
from src.core.toolkit.event_review import build_event_review
from src.core.toolkit.reference_index import ReferenceIndex
from src.protocols.dragon_detector import DragonDetectorProtocol
from src.protocols.drone_mesh import DroneMeshProtocol
from src.ui.web.workspace.handlers import wire_evidence
from src.ui.web.workspace.kit import dispatch
from tests.survey_rig import Feed
from tests.test_alert_classify import observation
from tests.test_board_road import HEARD
from tests.test_drone_mesh_protocol import _FULL
from tests.test_field_scaffold import assert_owner_only
from tests.test_log_files import _a_link_to_a_folder
from tests.workspace import finder_rig
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import opened

PAGE = "/work/analyze/evidence"
COMMAND = "evidence.history"
DESCRIBE = "/api/work/describe"
EXPORT = "evidence.exportHistory"
BASE = 1_735_689_600
BOARD = SourceRef("board", "private-board", via="", hops=None, air=False)
DRAGON = SourceRef("dragon", "private-port", via="", hops=None, air=False)


def detector(when, signal, category):
    return Alert("private-id", when, category, "private-label", "medium", ("private-text",),
                 "dragon", "private-key", "private-name", "private-maker", signal, 1, when, when,
                 (DRAGON,), {"lat": 1, "lon": 2}, 2, "new", "", None)


def seed(store, second):
    saved = store.create("live", "private-trip")
    log = drive_evidence(Front(store, None, ""), saved.id)
    a = detector(BASE + 10, -35, "camera")
    b = detector(BASE + second, -60, "ring")
    assert log.append(replace(a, session_id=saved.id))
    with log.path.open("ab") as stream:
        stream.write(b'{"torn":')
    assert log.append(replace(b, session_id=saved.id))
    assert log.append(replace(a, session_id="different"))
    assert log.append(replace(a, session_id=saved.id, category="unrecognized"))
    ref = dict(kind="board", name="private-board", description="Board notes",
               source_url="https://example.invalid/private-board")
    refs = [ref, dict(ref, source_url="file:///private"), dict(ref, kind="tool", evidence_date="2024-01-01")]
    original = store.add_original(saved.id, "references.json", json.dumps(refs).encode())
    wifi = observation(name="private-network", heard_at=BASE, received_at=BASE + 2,
                       channel=6, frequency_mhz=2437, rssi=-70, session_id=saved.id)
    unknown = replace(wifi, address="02:25:DF:12:34:56", rssi=None, received_at=BASE)
    partial = replace(unknown, kind="ble", mfgr_id=0x09C8, address_type="random")
    ambiguous = replace(wifi, name="Flock Camera", received_at=BASE)
    store.append(saved.id, "observations", [obs.to_json() for obs in (wifi, unknown, partial, ambiguous)]
                 + [dict(wifi.to_json(), withheld=True)])
    store.save(replace(saved, state="stopped", started_at=BASE + 100 - second,
                       files=(original,), counts={"dropped": 3}))
    return saved.id


@contextmanager
def workspace(root):
    with opened(root) as (client, headers, field, ingestor):
        store = field.service("drive_store")
        front = field._services["survey"] = Front(store, None, "")
        watch = DriveWatch(field.hub, lambda: {}, root, front=front)
        survey = ReconMode(field)
        field._services.update(alert_watch=watch, recon=survey)
        first, second = seed(store, 20), seed(store, 5)
        with (patch.object(wire_evidence, "build_event_review", wraps=build_event_review) as engine,
              patch.object(watch, "start", side_effect=AssertionError),
              patch.object(survey, "start", side_effect=AssertionError)):
            try:
                yield client, headers, field, engine, (first, second)
            finally:
                survey.close()
            ingestor.add_event_observer.assert_not_called()


def event(client, record, order="recent", flagged=False):
    boot = bootstrap(client, PAGE)[1]
    snapshot = client.get(COMMANDS).json
    commands = {item["id"]: item for item in snapshot["commands"] if item["page"] == "evidence"}
    assert commands[COMMAND]["dangerClass"] == ["READ"]
    assert commands[EXPORT]["dangerClass"] == ["SHARES", "WRITES"]
    assert commands[EXPORT]["confirmation"] == "required"
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"],
                request=dict(record=record, order=order, flagged=flagged))


def read(client, headers, record, **options):
    reply = client.post(INVOKE, headers=headers, json=event(client, record, **options))
    assert reply.status_code == 200, reply.json
    assert "private" not in reply.text and "25:DF" not in reply.text and "0025DF" not in reply.text
    return reply.json["result"]


def compare_saved(store, result):
    saved = result["recording"]
    originals = [a for a in drive_evidence(Front(store, None, ""), saved).entries()
                 if a.session_id == saved and a.category in ("camera", "ring")]
    review = build_event_review(dragon_alerts=originals)
    rows = result["history"]["rows"]
    assert sorted(row["time"] for row in rows if row["kind"] == "Dragon report") == sorted(
        item.time_utc.timestamp() for item in review.events)
    loss = result["gaps"]
    assert (loss["dropped"], loss["delayed"], loss["damaged"], loss["withheld"],
            loss["unknownReports"], loss["brokenReferences"]) == (3, None, 1, 2, 1, 1)
    refs = result["history"]["references"]
    assert [r["kind"] for r in refs] == ["board", "tool"]
    assert "unverified_revision" in refs[0]["issues"] and "stale_evidence" in refs[1]["issues"]


def test_event_order_recovery_references_and_withholding(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        store = field.service("drive_store")
        for record, signals in zip(records, ([-60, -35], [-35, -60]), strict=True):
            result = read(client, headers, record)
            compare_saved(store, result)
            assert [r["signal"] for r in result["history"]["rows"][:2]] == signals
        assert engine.call_count == 2
        saved = store.load(records[0])
        store.save(replace(saved, state="incomplete", files=(replace(saved.files[0], sha256="0" * 64),)))
        result = read(client, headers, saved.id)
        assert result["gaps"]["interrupted"] and result["gaps"]["brokenReferences"] == 1
        assert result["history"]["references"] == []


def test_only_manifest_references_are_read(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        store = field.service("drive_store")
        saved = store.create("live", "No catalogue")
        store.add_original(saved.id, "references.json", b"unlisted")
        store.save(replace(saved, state="stopped"))
        with patch.object(store, "read_file", side_effect=AssertionError) as opened_file:
            result = read(client, headers, saved.id)
            opened_file.assert_not_called()
        assert result["history"]["references"] == []
        assert result["gaps"]["brokenReferences"] == 0
        assert "error" not in result


def test_refusal_before_storage_or_indexing(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        message = event(client, records[0])
        store = field.service("drive_store")
        with (patch.object(store, "read", wraps=store.read) as reads,
              patch.object(wire_evidence, "drive_evidence", wraps=drive_evidence) as logs,
              patch.object(wire_evidence, "ReferenceIndex", wraps=ReferenceIndex) as refs):
            for changes, status in [({"revision": 0}, 409), ({"registryRevision": "expired"}, 409),
                                    ({"request": dict(message["request"], record="../other")}, 403),
                                    ({"request": dict(message["request"], order="bad")}, 400)]:
                reply = client.post(INVOKE, headers=headers, json=message | changes)
                assert reply.status_code == status and reply.json["refused"]
            for denied in ({}, headers | {"Forwarded": "for=192.0.2.1"}):
                assert client.post(INVOKE, headers=denied, json=message).status_code == 403
            with client.session_transaction() as signed:
                signed["user"] = "different"
            assert client.post(INVOKE, headers=headers, json=message).status_code == 403
            for spy in (reads, logs, refs, engine):
                spy.assert_not_called()


def test_wifi_bluetooth_maker_and_order(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        result = read(client, headers, records[0], order="priority")
        rows = result["history"]["rows"]
        assert [r["priority"] for r in rows] == sorted((r["priority"] for r in rows), reverse=True)
        known, unknown, conflict = [r for r in rows if r["kind"] == "Network"]
        assert {known["assessment"], unknown["assessment"], conflict["assessment"]} == {
            "Possible match", "Unknown", "Ambiguous"}
        maker = next(r for r in rows if r.get("assessment") == "Possible match")
        assert maker["grade"] == "medium" and "IEEE registration" in maker["maker"]
        assert maker["channel"] == 6 and maker["frequency"] == 2437
        assert next(r for r in rows if r.get("assessment") == "Unknown")["maker"] == "unknown"
        ble = next(r for r in rows if r["kind"] == "Bluetooth")
        assert "Partial" in ble["assessment"] and "shared" in ble["reason"]
        filtered = read(client, headers, records[0], flagged=True, order="signal")
        assert filtered["shown"] == result["total"] - 1
        assert all(r["flagged"] for r in filtered["history"]["rows"])


def recording(field):
    store = field.service("drive_store")
    saved = store.create("live", "private")
    watch = field.service("alert_watch")
    watch._session = saved.id
    watch._evidence = drive_evidence(Front(store, None, ""), saved.id)
    watch._settings = {"min": "low", "categories": [
        "lorawan", "camera", "ring", "eviltwin", "deauth", "hacker", "axon"]}
    store.save(replace(saved, state="stopped", started_at=BASE))
    return watch, saved.id


def test_urgent_reserve_and_missed_writes(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        watch, record = recording(field)
        plain = observation()
        for _ in range(257):
            watch._offer("observation", plain)
        for _ in range(241):
            watch._offer("observation", replace(plain, name="private"))
        watch._offer("detector", detector(BASE, -30, "camera"))
        assert watch._inbox.qsize() == 497 and watch._evidence.saved == 0
        assert not field.service("drive_store").read(record, "observations", 0, 1).rows
        with patch("src.core.alerts.evidence_log.append_private_lines", side_effect=OSError):
            watch._process("detector", detector(BASE, -30, "camera"))
        result = read(client, headers, "recent")
        assert result["gaps"]["candidateDrops"] == 2 and result["gaps"]["missedWrites"] == 1
        assert result["gaps"]["delayed"] == 0
        assert not read(client, headers, record)["history"]["rows"]


def combine(watch):
    a = observation(name="Axon-private", heard_at=BASE, rssi=-69, source=BOARD)
    b = replace(a, source=SourceRef("host_wifi", "private-other", via="", hops=None, air=False),
                heard_at=BASE + 1, rssi=-28)
    for item in (a, b):
        watch._process("observation", item)
    frame = FrameEvent("deauth", a.address, None, 1, 2412, -63, 4, {}, BASE + 2, BOARD)
    for rule in ("deauth", "clash"):
        for delta in (2, 3):
            watch._process("frame", replace(frame, rule=rule, heard_at=BASE + delta))
    packet = MeshPacket(1, BASE + 4, "lorawan", 868000000, 7, 125000, -70, 5, 14, None,
                        "uplink", {"net_id": "000013", "operator": "private"}, None)
    watch._process("mesh_packet", packet)
    watch._process("mesh_packet", replace(packet, time_utc=BASE + 5))


def test_merge_incidents_frames_and_allocation(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        watch, record = recording(field)
        combine(watch)
        store = field.service("drive_store")
        store.append(record, "alerts", watch.feed().rows)
        result = read(client, headers, record)
        rows = result["history"]["rows"]
        notices = [r for r in rows if r["kind"].startswith("Notice")]
        assert len(notices) == 4 and len(rows) - len(notices) == 8
        merged = next(r for r in notices if r["signal"] == -28)
        assert merged["count"] == 2 and merged["sources"] == ["board", "host_wifi"]
        frames = [r for r in notices if "Frame" in r["kind"]]
        assert len(frames) == 2 and all("Payload unavailable" in r["reason"] for r in frames)
        assert {r["category"] for r in frames} == {"Possible network conflict", "Disconnect frames"}
        allocation = [r for r in rows if r["radio"] == "lora"]
        assert len(allocation) == 3 and all("Network 1 · Estimated" in r["reason"] for r in allocation)
        assert "000013" not in str(result)


def burst(watch):
    for n in range(13):
        watch._process("observation", observation("ble", f"02:00:00:01:01:{n:02X}",
                                                  mfgr_id=0x08C3, heard_at=BASE + n / 10))
    for n in range(18):
        watch._process("observation", observation("ble", f"02:00:00:02:01:{n:02X}",
                                                  name="Flipper", heard_at=BASE + 100 + n))


def test_burst_and_category_summary(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        watch, record = recording(field)
        burst(watch)
        recent = read(client, headers, "recent")
        notices = recent["history"]["rows"]
        assert sum("burst" in r["category"] for r in notices) == 1
        assert sum(r["kind"] == "Category summary" for r in notices) == 1
        assert len(notices) == 17 and recent["gaps"]["candidateDrops"] == 0
        assert recent["gaps"]["suppressed"] == 4
        assert len(read(client, headers, record)["history"]["rows"]) == 20


def measured(field, saved=None):
    store = field.service("drive_store")
    if saved is None:
        saved = replace(store.create("live", "Counters"), started_at=BASE + 1)
    settings = {"alerts": {"categories": ["hacker"], "min": "low"}}
    watch = DriveWatch(field.hub, lambda: settings, store.root, front=Front(store, None, ""))
    # Drive the actual queue synchronously so the test controls every wait.
    with (patch("threading.Thread.start"), patch("threading.Thread.join"),
          patch("src.core.alerts.drive_watch.monotonic", return_value=10) as clock,
          patch("src.core.alerts.drive_watch._lower_thread_priority", return_value=True)):
        recorder = DriveRecorder(store, saved, None, {}, None)
        unsubscribe = field.hub.subscribe("alert", recorder.on_alert)
        assert watch.start(saved.id)["ok"]
        plain = observation(address="02:00:00:00:00:01")
        for _ in range(257):
            field.hub.publish("observation", plain)
        clock.return_value = 11
        for n in range(18):
            field.hub.publish("observation", observation("ble", f"02:00:00:02:01:{n:02X}",
                                                        name="Flipper", heard_at=BASE + n))
        clock.return_value = 12
        watch.stop()
        watch._run()
        unsubscribe()
        recorder.checkpoint()
        counts = store.load(saved.id).counts
        assert recorder.finish(keep=True).counts == counts
    assert not field.hub.callback_errors
    return store.load(saved.id)


def test_saved_watch_totals_survive_checkpoint_and_resume(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        old = read(client, headers, records[0])["gaps"]
        assert old["candidateDrops"] is old["suppressed"] is old["delayed"] is None
        saved = None
        for run in (1, 2):
            saved = measured(field, saved)
            gaps = read(client, headers, saved.id)["gaps"]
            assert (gaps["delayed"], gaps["candidateDrops"], gaps["suppressed"]) == (
                256 * run, run, 3 * run)
            assert gaps["dropped"] == 0


def travel(field, root):
    survey = field.service("recon")
    field._services["boards"] = Feed("COM7")
    with (patch.dict(os.environ, CC_ALERTS_DIR=str(root)),
          patch.object(survey, "_drive_running", return_value=False)):
        assert survey.settled(survey.admit(Plan(boards=("COM7",)))["id"])["ok"]
    for i in range(3):
        survey._process(survey._survey, "observation", observation(
            name="Axon-private", lat=1 + i / 100, lon=2, heard_at=BASE + i * 305))


def test_detector_and_tentative_travel(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        watch, record = recording(field)
        parser = DragonDetectorProtocol()
        link = DragonLink(None, None, field.hub)
        link._ingestor = SimpleNamespace(parser_for=lambda port: parser)
        unsubscribe = field.hub.subscribe("detector", lambda item: watch._process("detector", item))
        for title in ("Camera vendor", "Unsupported"):
            link._on_event(parser.parse_line(f"ALERT {title}: private / -52 dBm / private"), "private-port")
        unsubscribe()
        assert link.status()["unknown"] == 1
        report, = read(client, headers, record)["history"]["rows"]
        assert report["kind"] == "Dragon report" and report["sources"] == ["dragon"]
        travel(field, tmp_path)
        history = read(client, headers, "survey")["history"]["rows"]
        assert len(history) == 2 and history[0]["reason"] == "Possible co-travel · Identity and intent unknown"
        assert "receiver" not in str(history)


def detector_pair(field):
    store = field.service("drive_store")
    saved = store.create("live", "Two detectors")
    heard = replace(HEARD, firmware="drone-mesh", port=BOARD.id, wall=BASE + 12)
    report = _detector(DroneMeshProtocol().parse_line(_FULL), heard, saved.id)
    log = drive_evidence(Front(store, None, ""), saved.id)
    assert log.append(report)
    assert log.append(replace(detector(BASE + 8, -52, "drone"), session_id=saved.id))
    store.save(replace(saved, state="stopped", started_at=BASE - 10))
    return report


def test_both_detector_reports_survive_review_and_redacted_export(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        report = detector_pair(field)
        result = read(client, headers, report.session_id)
        assert result == read(client, headers, report.session_id)
        board, dragon = result["history"]["rows"]
        assert (board["kind"], board["sources"], board["time"]) == (
            "Drone detector report", ["board"], BASE + 12)
        assert (dragon["kind"], dragon["sources"], dragon["time"]) == (
            "Dragon report", ["dragon"], BASE + 8)
        assert [r.transport for r in engine.call_args.kwargs["dragon_alerts"]] == ["dragon"]
        message = export_event(client, headers, report.session_id)
        decision = client.post(INVOKE, headers=headers, json=message).json["decision"]
        confirm = headers | {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"}
        reply = client.post(INVOKE, headers=confirm, json=message)
        assert reply.status_code == 200
        saved = check_export(tmp_path, reply.json["result"])
        assert [row["kind"] for row in saved["rows"]] == [board["kind"], dragon["kind"]]
        for marker in ("aa:bb", "1581F5", "37.77", "122.42", report.key, report.id):
            assert marker not in json.dumps([saved, result])


def check_export(root, receipt):
    assert receipt["kind"] == "evidenceExport" and receipt["folder"] == "evidence-exports"
    assert receipt["file"] == "evidence-" + receipt["sha256"][:20] + ".json"
    path = root / receipt["folder"] / receipt["file"]
    assert_owner_only(path)
    data = path.read_bytes()
    assert sha256(data).hexdigest() == receipt["sha256"] and len(data) == receipt["bytes"]
    assert b"private" not in data and b"25:DF" not in data and b"0025DF" not in data
    assert b"example.invalid" not in data
    saved = json.loads(data)
    assert saved.keys() == {"version", "rows", "total", "gaps", "flaggedOnly", "order", "withheld", "uncertainty"}
    assert len(saved["rows"]) == receipt["rows"]
    common = {"kind", "radio", "category", "grade", "signal", "sources", "time", "count", "priority", "flagged"}
    for row in saved["rows"]:
        observation = row["kind"] in ("Network", "Bluetooth")
        assert row.keys() == common | ({"estimated", "assessment"} if observation else {"first", "state"})
    return saved


def export_event(client, headers, record):
    message = event(client, record)
    view = client.post(INVOKE, headers=headers, json=message).json["result"]
    return dict(message, id=EXPORT, request={**message["request"], "proof": view["proof"]})


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_history_failure_logs_where_it_failed_and_a_reference(tmp_path, caplog, error):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        message = event(client, records[0])
        failure = error(f"Read failed for {records[0]} password=private-value")
        with patch.object(EvidenceLog, "_size", side_effect=failure):
            reply = client.post(INVOKE, headers=headers, json=message)
        assert reply.status_code == 503
        reference = reply.json["reference"]
        logged = "".join(record.getMessage() for record in caplog.records
                         if record.name == dispatch.__name__)
        assert reference in reply.json["error"] and reference in logged and COMMAND in logged
        assert f"\n{error.__name__}\n" in logged and f"  {wire_evidence.__name__}:" in logged
        assert "Read failed" not in reply.text and "Read failed" not in logged
        for value in (records[0], "private-value"):
            assert value not in caplog.text and value not in reply.text


def test_export_collision_discards_only_the_staged_file(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        message = export_event(client, headers, records[0])
        decision = client.post(INVOKE, headers=headers, json=message).json["decision"]
        confirm = headers | {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"}
        promote = wire_evidence.files.promote

        def occupied(stage, target):
            target.write_bytes(b"existing")
            promote(stage, target)

        with patch.object(wire_evidence.files, "promote", side_effect=occupied):
            reply = client.post(INVOKE, headers=confirm, json=message)
        assert reply.status_code == 409 and "occupied" in reply.json["error"]
        folder = tmp_path / "evidence-exports"
        assert not list(folder.glob("*.part"))
        target, = folder.iterdir()
        assert target.suffix == ".json" and target.read_bytes() == b"existing"


def test_export_refuses_linked_folder(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        message = export_event(client, headers, records[0])
        elsewhere = tmp_path / "elsewhere"
        _a_link_to_a_folder(tmp_path / "evidence-exports", elsewhere)
        reply = client.post(INVOKE, headers=headers, json=message)
        assert reply.status_code == 409 and reply.json["refused"]
        assert "without links" in reply.json["error"]
        assert not list(elsewhere.iterdir())


def test_export_review_binds_source_and_bytes(tmp_path):
    with workspace(tmp_path) as (client, headers, field, engine, records):
        folder = tmp_path / "evidence-exports"
        message = export_event(client, headers, records[0])

        def send(token=None, payload=message, **extra):
            decision = {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"} if token else {}
            return client.post(INVOKE, json=payload, headers=headers | decision | extra)

        assert send(Forwarded="for=192.0.2.1").status_code == 403
        assert send(payload=dict(message, revision=0)).status_code == 409
        assert engine.call_count == 1
        review = send()
        assert review.status_code == 428 and "evidence-exports/" in review.json["consequences"]
        changed = dict(message, request=dict(message["request"], flagged=True))
        assert send(review.json["decision"], changed).status_code == 409
        assert send(review.json["decision"]).status_code == 403
        token = send().json["decision"]
        store = field.service("drive_store")
        log = drive_evidence(Front(store, None, ""), records[0])
        assert log.append(replace(detector(BASE + 45, -72, "camera"), session_id=records[0]))
        assert send(token).status_code == 409
        assert not folder.exists()

        fresh = event(client, records[1], flagged=True, order="signal")
        selected = client.post(INVOKE, headers=headers, json=fresh).json["result"]
        message.update(fresh, id=EXPORT, request={**fresh["request"], "proof": selected["proof"]})
        token = send().json["decision"]
        assert not folder.exists()
        reply = send(token)
        assert reply.status_code == 200, reply.json
        saved = check_export(tmp_path, reply.json["result"])
        assert saved["gaps"] == selected["gaps"]
        assert [r["signal"] for r in saved["rows"]] == [r["signal"] for r in selected["history"]["rows"]]
        assert all(r["flagged"] for r in saved["rows"]) and len(saved["rows"]) == 5
        assert all(record not in str(saved) for record in records)
        assert send(token).status_code != 200
        assert send().status_code == 409
        assert len(list(folder.iterdir())) == 1


# The page's other panels read by themselves.
BESIDE = ("reconHistory.refresh", "surveySession.state", "finder.read")


def serve(root):
    with (patch.dict(os.environ, CC_ALERTS_DIR=str(root)),
          workspace(root) as (client, headers, field, engine, records)):
        finder_rig.seat(field)
        measured(field)
        watch, _ = recording(field)
        combine(watch)
        burst(watch)
        travel(field, root)
        report = detector_pair(field)
        watch._settings["categories"].append("drone")
        watch._process("detector", replace(report, session_id=watch._session))
        survey = field.service("recon")
        survey._process(survey._survey, "detector", replace(
            report, session_id=survey._survey.id, sources=(replace(BOARD, id="COM7"),),
            key="COM7:drone"))
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path.partition("?")[0] in {
                PAGE, COMMANDS, DESCRIBE, INVOKE}
            before = engine.call_count
            if path == INVOKE:
                command = json.loads(message["data"])["id"]
                assert command in (COMMAND, EXPORT, *BESIDE)
            response = client.open(**message)
            if path == INVOKE and command in BESIDE:
                assert response.status_code == 200 and engine.call_count == before
            elif path == INVOKE and command == EXPORT:
                if response.status_code == 200:
                    check_export(root, response.json["result"])
                elif response.status_code == 403:
                    assert engine.call_count == before
            elif path == INVOKE:
                assert engine.call_count - before == int(response.status_code == 200)
                if response.status_code == 200:
                    result = response.json["result"]
                    if result["recording"] in records:
                        compare_saved(field.service("drive_store"), result)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        serve(Path(folder))
