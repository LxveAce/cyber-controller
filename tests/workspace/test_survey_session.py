"""Start, watch and stop a survey on Evidence, over the app's own services and simulated inputs.

Run as a module it serves the signed-in page over pipes, for survey-session.test.cjs.
"""

import json
import os
import re
import socket
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.alerts import evidence_log
from src.core.alerts import recon as engine
from src.core.alerts.dragon import DragonLink
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.recon import ReconMode
from src.core.drive.board_feed import BoardSource
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder
from src.core.drive.service import DriveService
from src.core.drive.store import SessionStore
from src.core.field.geo import Fix
from src.core.geo.position import PositionService
from src.core.observe.bridge import typed
from src.core.observe.feed import Heard, Link
from src.core.qmnode.run import ScannerRun
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.dragon_detector import NAME, DragonDetectorProtocol
from src.protocols.drone_mesh import DroneMeshProtocol
from src.ui.web import gate_api
from src.ui.web.workspace.kit.decisions import Decisions
from tests.survey_rig import NODE, OTHER_NODE, SPARE, NodeLinks, Radios, until
from tests.test_drone_mesh_protocol import _FULL
from tests.test_qm_run import Ticket, real_registry
from tests.workspace import bench
from tests.workspace.test_dispatch import INVOKE, factory, sign_in

START, STOP = "surveySession.start", "surveySession.stop"
RADIOS, STATE = "surveySession.radios", "surveySession.state"
REMOTE = {"Forwarded": "for=192.0.2.1"}


class Desk:
    """The page as one signed-in person has it."""

    def __init__(self, app, field, client, prefs, radios, links, readings):
        self.app, self.field, self.client = app, field, client
        self.prefs, self.radios, self.links, self.readings = prefs, radios, links, readings
        self.inputs = field.ingestor
        self.bench = bench.Bench(client, "evidence")

    @property
    def engine(self):
        return self.field._services["recon"]

    @property
    def boards(self):
        return self.field._services["boards"]

    @property
    def drive(self):
        return self.field._services["drive"]

    def ask(self, command, request=None, decision=None, headers=(), revision=None):
        """One post, without the confirmation that Bench.send adds."""
        desk = self.bench
        known = desk.snapshot()
        event = dict(id=command, registryRevision=known["revision"], documentId=desk.document,
                     revision=desk.boot["revision"] if revision is None else revision,
                     request=request or {})
        sent = {"X-CSRF-Token": desk.csrf, **dict(headers)}
        if decision:
            sent |= {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"}
        return self.client.post(INVOKE, json=event, headers=sent)

    def review(self, **ticks):
        reply = self.ask(START, form(**ticks))
        assert reply.status_code == 428, reply.json
        return reply.json["consequences"], reply.json["decision"]

    def refusal(self, **ticks):
        reply = self.ask(START, form(**ticks))
        assert reply.json["refused"], reply.json
        return reply.json["code"], reply.json["error"], reply.json.get("field")

    def start(self, **ticks):
        done = self.bench.send(START, **form(**ticks))
        assert done.state == "done", done
        return done

    def stop(self):
        done = self.bench.send(STOP)
        assert done.state == "done", done
        return done.result

    def read(self):
        done = self.bench.send(STATE)
        assert done.state == "done", done
        assert (done.again, done.expires) == (2, 10)
        return done.result

    def rows(self):
        return {row["id"]: row for row in self.read()["inputs"]}

    def reaches(self, id, state):
        return until(lambda: (row := self.rows().get(id)) and row["state"] == state and row, every=0.1)

    def plug(self, port="USB-C", firmware="demo"):
        devices = self.field.device_manager
        devices._devices[port] = Device(port, firmware=firmware, connected=True)
        self.inputs._parsers[port] = (DragonDetectorProtocol() if firmware == NAME else
                                      SimpleNamespace(protocol_name=firmware))
        self.reopen()

    def reopen(self):
        """The page again: a document names the boards that were there when it opened."""
        self.bench = bench.Bench(self.client, "evidence")

    def pull(self, port="USB-A"):
        self.field.device_manager._devices[port].connected = False

    def back(self, port="USB-A"):
        self.field.device_manager._devices[port].connected = True

    def nodes(self, *idents):
        registry = real_registry(*idents)
        self.field._services.update(node_registry=registry, qm_links=self.links,
                                    scanners=ScannerRun(self.links, registry, self.field))

    def hear(self, number=1, port="USB-A", name="Bodyworn private"):
        heard = Heard(session=1, seq=number + 1, port=port, firmware="demo", link=Link.WIRED,
                      at=0, wall=time())
        self.inputs.feed.publish(typed("ble_found", dict(
            mac=f"02:00:00:00:{number // 256:02X}:{number % 256:02X}", address_type="random",
            name=name, rssi=-50)), heard, "")
        assert self.inputs.feed.idle(5)

    def detect(self, port="USB-B", line="ALERT Camera vendor: private / -45 dBm / example"):
        self.inputs._notify_observers(self.inputs.parser_for(port).parse_line(line), port)

    def heard(self, reports):
        until(lambda: self.engine.state()["observations"] == reports)

    def drives(self):
        return self.drive.start({"sources": ["boards"], "boards": {"ports": ["USB-A"]}}).id


def form(**ticks):
    empty = dict(wifi=False, bluetooth=False, deepScan=False, boards=[], scanners=False,
                 minutes=None, fullLog=False, saveDrive=False)
    assert not ticks.keys() - empty.keys()
    return empty | ticks


BOARD = dict(boards=["USB-A"])


CONNECT = socket.socket.connect


def near(self, address):
    # Bluetooth's event loop on Windows talks to itself over a loopback pair.
    assert address[0] in ("127.0.0.1", "::1"), address
    return CONNECT(self, address)


@contextmanager
def opened(root, changes):
    """The app with one board, one detector that is off, this computer's radios and no node."""
    with (patch("socket.socket.connect", near),
          patch("serial.Serial.open", side_effect=AssertionError),
          patch("subprocess.Popen", side_effect=AssertionError),
          patch.dict(os.environ, CC_ALERTS_DIR=str(root / "alerts")),
          factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        field.health = lambda: {}
        prefs = {"_disclaimer_ack": True,
                 "alerts": {"recon_categories": ["camera", "axon"], "survey_audio": True,
                            "recon_alert_min": "low"},
                 "gps": {"source": "nmea:demo"}}
        field.load_settings = lambda: prefs
        field.ingestor = inputs = TargetIngestor(None)
        inputs.feed.open(1)
        inputs._parsers["USB-A"] = SimpleNamespace(protocol_name="demo")
        field.device_manager.get_device("USB-B").firmware = NAME
        readings = {}
        tracker = SimpleNamespace(readings=lambda: readings, subscribe=lambda fn: lambda: None)
        position = PositionService(tracker, field.load_settings, field.hub)
        position.start()
        store = SessionStore(root / "drive")
        radios, links = Radios(changes), NodeLinks()
        field._services.update(radios.services(field))
        field._services.update(
            drive_store=store, position=position, drive=DriveService(field),
            boards=BoardSource(inputs, field.hub, field.device_manager),
            dragon=DragonLink(inputs, None, field.hub), recon=ReconMode(field),
            alert_watch=DriveWatch(field.hub, field.load_settings, root / "alerts", front=Front(store, None, "")))
        client, _ = sign_in(app)
        with patch.object(field.device_manager, "send_text", side_effect=AssertionError) as send:
            desk = Desk(app, field, client, prefs, radios, links, readings)
            desk.store = store
            desk.folder = root / "alerts" / "recon"
            try:
                yield desk
            finally:
                radios.lookup.set()
                desk.engine.close()
            send.assert_not_called()
            assert field.hub.callback_errors == 0


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "LOOK_SECONDS", 0.05)
    with opened(tmp_path, monkeypatch) as app:
        yield app


def logged(desk):
    path, = desk.folder.glob("*.jsonl")
    return path.read_text(encoding="utf-8")


# The nine claims of the page before this one.


def test_detector_connection_support_receipt_and_current_access(desk):
    desk.pull("USB-A")
    detector = desk.field.device_manager.get_device("USB-B")
    detector.connected = True
    desk.reopen()
    row = desk.rows()["detector:USB-B"]
    assert row["state"] == "Not ready" and "not read" in row["note"]
    desk.inputs._parsers["USB-B"] = DragonDetectorProtocol()
    assert desk.rows()["detector:USB-B"]["state"] == "Ready"
    desk.start(boards=["USB-B"])
    desk.detect()
    desk.heard(1)
    row = desk.rows()["detector:USB-B"]
    assert (row["state"], row["reports"]) == ("Listening", 1)
    detector.connected = False
    desk.reaches("detector:USB-B", "Lost")
    desk.stop()
    refused = desk.ask(START, form(**BOARD), headers=REMOTE)
    assert refused.status_code == 403
    assert not desk.engine.running()


def test_review_bound_to_policy_position_and_sound(desk):
    rules = desk.read()["rules"]
    assert rules["position"] == "Not usable" and rules["sound"] == "On, volume medium"
    assert "Camera" in rules["categories"] and rules["lowestAlert"] == "Low"
    _, decision = desk.review(**BOARD)
    assert not desk.boards.running()
    fix(desk)
    desk.prefs["alerts"].update(survey_audio=False, recon_alert_min="high")
    reply = desk.ask(START, form(**BOARD), decision)
    assert (reply.status_code, reply.json["error"]) == (403, "Decision expired or changed.")
    changed = desk.read()["rules"]
    assert changed["position"] == "Usable" and changed["sound"] == "Off"
    assert changed["lowestAlert"] == "High"
    assert not desk.engine.running() and not desk.boards.running()


def fix(desk):
    desk.readings["demo"] = (Fix(time(), 1.5, 2.5, None, None, None, None, 3, "3d", 6,
                                 "nmea:demo", True), {})


def test_off_page_reports_stop_receipt_and_shutdown(desk):
    desk.plug("USB-B", NAME)
    desk.start(boards=["USB-A", "USB-B"])
    desk.reaches("board:USB-A", "Running")
    first = desk.engine.state()["id"]
    assert desk.boards.running()
    bench.Bench(desk.client, "inventory")
    desk.detect()
    desk.hear(1)
    desk.heard(2)
    rows = desk.rows()
    assert rows["detector:USB-B"]["reports"] == rows["board:USB-A"]["reports"] == 1
    assert desk.read()["counts"]["reports"] == 2
    done = desk.stop()
    assert done["says"] == "Survey stopped."
    assert done["inputs"] == ["USB-B: Released.", "USB-A: Released."]
    assert not desk.boards.running()
    assert desk.read()["log"]["written"] == 2
    again = desk.bench.send(STOP)
    assert (again.code, again.reason) == ("missing", "No survey is running.")
    desk.start(**BOARD)
    assert desk.engine.state()["id"] != first
    desk.field.close_all()
    assert not desk.engine.running() and not desk.boards.running()


@pytest.mark.parametrize("mixed", [False, True])
def test_drone_board_reports_belong_to_the_selected_survey(desk, mixed):
    desk.prefs["alerts"].pop("recon_categories")
    desk.plug("USB-A", "drone-mesh")
    desk.plug("USB-C", "drone-mesh")
    if mixed:
        desk.plug("USB-B", NAME)
    fix(desk)
    desk.start(boards=["USB-A", "USB-B"] if mixed else ["USB-A"])
    desk.reaches("board:USB-A", "Running")
    seen = []
    desk.field.hub.subscribe("detector", seen.append)
    parser = DroneMeshProtocol()
    stamp = Heard(session=1, seq=1, port="USB-A", firmware="drone-mesh",
                  link=Link.WIRED, at=0, wall=time())
    feed = desk.inputs.feed
    feed.publish(parser.parse_line(_FULL), replace(stamp, port="USB-C"), "")
    feed.publish(parser.parse_line(_FULL), replace(stamp, seq=2), "")
    assert feed.idle(10)
    report, = seen
    assert report.session_id == desk.engine.state()["id"]
    desk.field.hub.publish("detector", replace(report, session_id="earlier"))
    other = replace(report.sources[0], id="USB-C")
    desk.field.hub.publish("detector", replace(report, sources=(other,)))
    if mixed:
        desk.detect()
    drone = "Drone: aa:bb:cc:dd:ee:ff RSSI:-55"
    pilot = "Pilot: https://maps.google.com/?q=37.775100,-122.420000"
    for seq, line in enumerate((drone, pilot), 3):
        feed.publish(parser.parse_line(line), replace(stamp, seq=seq), "")
    assert feed.idle(10)
    desk.heard(2 + mixed)
    desk.stop()
    state = desk.engine.state()
    assert state["observations"] == 2 + mixed and state["distinct"] == {}
    assert state["alerts"] == state["logged"] == 1 + mixed
    assert state["lost"] == state["unread"] == 0
    assert desk.rows()["board:USB-A"]["reports"] == 2
    if mixed:
        assert desk.rows()["detector:USB-B"]["reports"] == 1
    rows = {r["transport"]: r for r in desk.engine.devices()}
    board = rows["drone-mesh"]
    assert board["address"] == "USB-A:drone" and board["count"] == 2
    assert all(r["receiver"] is None and not r["places"] for r in rows.values())
    reply = desk.read()
    labels = {r["transport"]: r["distinct"] for r in reply["transports"]}
    assert labels["Drone detector"] == "Not counted"
    if mixed:
        assert labels["Detector"] == "Not counted"
    for marker in ("aa:bb", "1581F5", "37.774929", "USB-A:drone", "private"):
        assert marker not in logged(desk) and marker not in json.dumps(reply)
    assert "USB-A" not in logged(desk)


def test_distinct_after_retirement_and_separate_limit(desk, monkeypatch):
    assert engine.DISTINCT_LIMIT == 10_000
    monkeypatch.setattr(engine, "DISTINCT_LIMIT", 3100)
    desk.start(**BOARD)

    def feed(first, last):
        for number in range(first, last):
            desk.hear(number, name="")
            if number % 1000 == 999:
                desk.heard(desk.sent + number - first + 1)
        desk.sent += last - first
        desk.heard(desk.sent)
        row, = desk.read()["transports"]
        return row, desk.read()["counts"]["retired"]

    desk.sent = 0
    row, retired = feed(0, 3001)
    assert (row["distinct"], row["listed"], retired) == ("3001", 3000, 1)
    row, retired = feed(0, 1)
    assert (row["distinct"], retired) == ("3001", 2)
    row, _ = feed(3001, 3110)
    assert row["distinct"] == "3100 or more"
    assert "02:00" not in json.dumps(desk.read())


def test_separate_redacted_log_and_missed_writes(desk):
    desk.start(**BOARD)
    desk.hear(1)
    desk.heard(1)
    until(lambda: desk.engine.state()["logged"] == 1)
    with patch.object(evidence_log, "free_bytes", return_value=0):
        desk.hear(2)
        until(lambda: desk.engine.state()["low_space"])
    with patch("os.fsync", side_effect=OSError(5, "Input/output error")):
        desk.hear(3)
        until(lambda: desk.engine.state()["log_errors"])
    log = desk.read()["log"]
    assert (log["written"], log["lowSpace"], log["writeErrors"]) == (1, 1, 1)
    assert log["lastError"] == "Input/output error" and log["kind"] == "Redacted"
    assert log["file"] == desk.engine.state()["id"] + ".jsonl" and log["folder"] == str(desk.folder)
    text = logged(desk)
    assert "02:00" not in text and "private" not in text and "USB-A" not in text
    assert next(desk.engine._survey.log.entries()).category == "axon"
    assert not desk.store.list()


def saving_fails(state=None):
    original = os.replace

    def refuse(source, destination):
        if Path(destination).name == "session.json" and (
                state is None or json.loads(Path(source).read_bytes())["state"] == state):
            raise OSError("No space")
        original(source, destination)

    return patch("os.replace", refuse)


SWITCH = dict(boards=["USB-A"], saveDrive=True)


def test_conflict_checkpoint_failure_and_confirmed_switch(desk):
    record = desk.drives()
    desk.hear(1, name="")
    assert desk.refusal(**BOARD) == ("conflict", (
        f"Drive {record} is recording. Stop it in Drive, or tick Save and stop the running drive "
        "first."), None)
    words, decision = desk.review(**SWITCH)
    assert f"Save and stop drive {record} first." in words
    assert desk.drive.running() and not desk.engine.running()
    desk.prefs["uploads"] = {"auto_upload": True}
    reply = desk.ask(START, form(**SWITCH), decision)
    assert reply.json["error"] == "Decision expired or changed." and not desk.engine.running()
    words, _ = desk.review(**SWITCH)
    assert (f"Save and stop drive {record} first.\nIts files stay on this computer and are not "
            "uploaded on their own.") in words
    with saving_fails():
        failed = desk.bench.send(START, **form(**SWITCH))
    assert failed.reason == "Drive save failed. Recording continues. Check local storage."
    assert desk.drive.running() and desk.boards.running() and not desk.engine.running()
    desk.hear(2, name="")
    desk.start(**SWITCH)
    saved = desk.store.load(record)
    assert saved.state == "stopped" and saved.counts["ble"] == 2
    assert desk.engine.running() and not desk.drive.running()
    assert not desk.drive.preflight({"sources": ["boards"]})["ok"]


def test_late_save_failure_restores_the_same_drive(desk):
    record = desk.drives()
    desk.hear(1, name="")
    with saving_fails("stopped"):
        failed = desk.bench.send(START, **form(**SWITCH))
    assert failed.reason == "Final save failed. Drive resumed. Check local storage."
    assert desk.drive.state()["session"]["id"] == record
    assert desk.boards.running() and not desk.engine.running()
    desk.hear(2, name="")
    until(lambda: desk.drive.state()["counts"]["ble"] == 2)


@contextmanager
def stop_all_in_the_save(desk):
    save = DriveRecorder.checkpoint

    def pressed(recorder):
        save(recorder)
        desk.field.ask_to_stop()

    with patch.object(DriveRecorder, "checkpoint", pressed):
        yield


def test_a_stop_all_during_the_drive_save_starts_no_survey(desk):
    record = desk.drives()
    desk.hear(1, name="")
    with stop_all_in_the_save(desk), patch.object(desk.engine, "admit") as admit:
        failed = desk.bench.send(START, **form(**SWITCH))
    assert failed.reason.startswith("STOP ALL was pressed before this survey could start.")
    admit.assert_not_called()
    assert desk.store.load(record).state == "stopped"
    until(lambda: not desk.drive.running() and not desk.boards.running())


def test_a_stop_all_between_the_save_and_the_admission_starts_no_survey(desk):
    desk.drives()
    admit = desk.engine.admit

    def pressed(*args):
        desk.field.ask_to_stop()
        return admit(*args)

    with patch.object(desk.engine, "admit", pressed):
        failed = desk.bench.send(START, **form(**SWITCH))
    assert failed.reason.startswith("STOP ALL was pressed before this survey could start.")
    assert not desk.engine.running() and not desk.boards.running()


def test_a_stop_all_during_a_save_that_fails_leaves_the_drive_stopped(desk):
    desk.drives()
    desk.hear(1, name="")
    with (stop_all_in_the_save(desk), saving_fails("stopped"),
          patch.object(desk.boards, "start", wraps=desk.boards.start) as started):
        failed = desk.bench.send(START, **form(**SWITCH))
    assert failed.reason == "Final save failed. Drive interrupted. Check recovery in Drive."
    started.assert_not_called()
    until(lambda: not desk.drive.running() and not desk.boards.running())
    assert not desk.engine.running()


def test_a_stop_all_while_the_drive_resumes_leaves_it_stopped(desk):
    desk.drives()
    desk.hear(1, name="")
    begin, earlier = desk.boards.start, Event()
    # A STOP ALL passes over a service whose earlier stop is at work and that says nothing runs.
    busy = Thread(target=earlier.wait, daemon=True)
    busy.start()

    def pressed(*args):
        begun = begin(*args)
        desk.field._stopping["drive"] = [busy]
        assert "drive" in desk.field.ask_to_stop()
        assert desk.drive._starting.wait(10)
        return begun

    with (patch.object(desk.boards, "start", pressed), saving_fails("stopped"),
          patch.object(desk.field.service("alert_watch"), "start") as watch):
        failed = desk.bench.send(START, **form(**SWITCH))
    earlier.set()
    assert failed.reason == "Final save failed. Drive interrupted. Check recovery in Drive."
    watch.assert_not_called()
    assert not desk.drive.running() and not desk.boards.running() and not desk.engine.running()


def test_a_drive_is_not_resumed_after_a_stop_all(desk):
    record = desk.drives()
    desk.drive.stop(record, keep=True)
    stopped = desk.field.admit()
    desk.field.ask_to_stop()
    with pytest.raises(ValueError, match="STOP ALL was pressed before this Drive could start"):
        desk.drive.resume(record, stopped=stopped)
    assert not desk.drive.running() and not desk.boards.running()
    assert desk.drive.resume(record, stopped=desk.field.admit()).id == record


def test_detector_only_and_external_feed_ownership(desk):
    desk.pull("USB-A")
    row = desk.rows()["none:board"]
    assert (row["state"], row["note"]) == (
        "None", "No board with a report feed is connected. Connect one in Inventory.")
    desk.plug("USB-B", NAME)
    desk.start(boards=["USB-B"])
    assert not desk.boards.running()
    desk.detect()
    until(lambda: desk.engine.state()["logged"] == 1)
    row, = desk.read()["transports"]
    assert (row["transport"], row["distinct"]) == ("Detector", "Not counted")
    desk.field.stop_all()
    assert desk.read()["says"].count("stopped by STOP ALL.") == 1


def test_foreign_observer_is_neither_claimed_nor_stopped(desk):
    desk.boards.start("other", {"ports": ["USB-A"]})
    assert desk.rows()["board:USB-A"]["state"] == "In use"
    assert desk.refusal(**BOARD) == ("conflict", "Another session owns the board feed.", None)
    assert desk.boards.status()["session_id"] == "other"
    desk.boards.stop()
    desk.start(**BOARD)
    desk.boards.stop()
    desk.boards.start("another", {"ports": ["USB-A"]})
    assert "stopped elsewhere" in desk.reaches("board:USB-A", "Lost")["note"]
    assert desk.stop()["says"] == "Survey stopped."
    assert desk.boards.status()["session_id"] == "another"


# The form and what refuses it.


def test_the_form_starts_clear_and_the_panel_uses_the_kit(desk):
    panel, = [p for p in desk.bench.description()["panels"] if p["name"] == "recon"]
    assert panel["note"] == ("This computer's radios start as one. If one refuses, none of them runs.")
    ids = [command["id"] for command in panel["commands"]]
    assert ids == [START, STOP, RADIOS, STATE]


@pytest.mark.parametrize("ticks, words", [
    ({}, ("invalid", "Choose at least one input.", None)),
    (dict(boards=["USB-B"]), ("missing", "Choose a connected board.", "boards.0")),
    (dict(boards=["USB-C"]), ("invalid", "USB-C has no report feed. Choose another board.", "boards")),
    (dict(scanners=True), ("missing", "No scanner node is ready. Open one in Scanner nodes.", "scanners")),
])
def test_a_start_is_refused_before_its_review(desk, ticks, words):
    desk.plug("USB-C", "quartermaster-node")
    assert desk.refusal(**ticks) == words
    assert not desk.engine.state()["id"]


def test_a_start_is_refused_while_a_survey_runs(desk):
    _, decision = desk.review(**BOARD)
    other = bench.Bench(desk.client, "evidence")
    assert other.send(START, **form(**BOARD)).state == "done"
    reply = desk.ask(START, form(**BOARD), decision)
    assert (reply.json["code"], reply.json["error"]) == ("conflict", "A survey is running or stopping.")
    first = desk.engine.state()["id"]
    assert desk.refusal(wifi=True)[:2] == ("conflict", "A survey is running or stopping.")
    assert desk.engine.state()["id"] == first
    for page in (desk.bench, other):
        assert page.send(STATE).result["says"].startswith("Running since ")


def test_a_start_is_refused_while_a_feed_drains(desk):
    with patch.object(desk.boards, "status", return_value=dict(
            ok=False, running=False, session_id=None, busy=True,
            reason="Board input is still stopping.")):
        assert desk.refusal(**BOARD)[:2] == ("conflict", "Board input is still stopping.")


def test_a_start_is_refused_beside_another_source_of_a_drive(desk):
    with patch.object(desk.drive, "state", return_value=dict(
            active=True, state="recording", position={},
            session={"id": "drive-1", "sources": [{"family": "host_wifi"}]})):
        assert desk.refusal(**SWITCH)[:2] == (
            "conflict", "Finish this drive in Drive. Only passive board drives can switch here.")


def test_a_start_is_refused_when_the_app_closes_or_a_service_is_missing(desk):
    @contextmanager
    def closing():
        yield False

    _, decision = desk.review(**BOARD)
    with patch.object(desk.field, "starting", closing):
        reply = desk.ask(START, form(**BOARD), decision)
    assert (reply.status_code, reply.json["error"]) == (503, "The application is closing.")
    drive = desk.field._services.pop("drive")
    words = ("unavailable", "Survey or drive service unavailable. Reopen Evidence.", None)
    assert desk.refusal(**BOARD) == words
    assert desk.bench.send(STATE).reason == words[1]
    desk.field._services["drive"] = drive


def test_an_app_that_closes_after_the_confirmation_starts_nothing(desk):
    answers = [True, False]

    @contextmanager
    def closing():
        yield answers.pop(0)

    _, decision = desk.review(**BOARD)
    with patch.object(desk.field, "starting", closing):
        reply = desk.ask(START, form(**BOARD), decision)
    assert (reply.status_code, reply.json["error"]) == (503, "The application is closing.")
    assert answers == [] and not desk.engine.running()


def test_the_local_need_is_told_in_its_words(desk):
    for command in (RADIOS, STATE):
        reply = desk.ask(command, headers=REMOTE)
        assert (reply.status_code, reply.json["error"]) == (
            403, "Open Evidence locally to check or start a survey.")
    assert desk.ask(START, form(**BOARD), headers=REMOTE).status_code == 403
    assert desk.ask(STOP, headers=REMOTE).json["error"] == "No survey is running."


SENTENCES = [
    ("Wi-Fi, this computer: sends scan requests.", dict(wifi=True)),
    ("Bluetooth, this computer: active scan, sends scan requests.", dict(bluetooth=True)),
    ("Deep scan: puts spare external Wi-Fi adapters in monitor mode until the survey ends.",
     dict(deepScan=True)),
    ("USB-A, demo: listens only.", BOARD),
    (f"Scanner node {NODE}: sends it a plan for US and a start.", dict(scanners=True)),
    ("Writes redacted alerts to alerts/recon.", BOARD),
    ("Writes alerts with addresses and names to alerts/recon.", BOARD | dict(fullLog=True)),
    ("Stops after 15 minutes.", BOARD | dict(minutes=15)),
    ("Runs until stopped, here or with STOP ALL.", BOARD),
    ("Anything connected later is not included.", BOARD),
]


@pytest.mark.parametrize("words, ticks", SENTENCES)
def test_the_review_says_what_a_start_does(desk, words, ticks):
    desk.nodes(NODE)
    review, _ = desk.review(**ticks)
    assert words in review
    others = [other for other, _ in SENTENCES[:5] if other != words and not words.startswith(
        ("Writes", "Stops", "Runs", "Anything"))]
    assert not any(other in review for other in others)
    listens = "boards" in ticks
    assert ("Nothing is sent: the chosen inputs only listen." in review) is listens
    assert "gpsd" not in review


def test_the_review_says_when_it_asks_gpsd(desk):
    position = desk.field._services["position"]
    with patch.object(position, "inspect", return_value=SimpleNamespace(mode="gpsd")):
        assert "Asks gpsd for the position." in desk.review(**BOARD)[0]
    with patch.object(position, "inspect", return_value=SimpleNamespace(mode="idle")):
        assert "gpsd" not in desk.review(**BOARD)[0]
        desk.prefs["gps"]["source"] = "auto"
        assert "Asks gpsd for the position." in desk.review(**BOARD)[0]


@pytest.mark.parametrize("change", ["board goes", "board comes back changed", "node comes", "node goes"])
def test_a_start_whose_inputs_changed_starts_nothing(desk, change):
    desk.nodes(NODE)
    ticks = dict(boards=["USB-A"], scanners=True)
    _, decision = desk.review(**ticks)
    if change == "board goes":
        desk.pull()
    elif change == "board comes back changed":
        desk.field.device_manager._firmware_generation["USB-A"] = 5
    elif change == "node comes":
        desk.nodes(NODE, OTHER_NODE)
    else:
        desk.links.unplugged.add(NODE)
    reply = desk.ask(START, form(**ticks), decision)
    assert reply.status_code in (403, 404, 409) and reply.json["refused"]
    assert not desk.engine.state()["id"] and not desk.boards.running()
    assert not desk.links.calls


def test_the_decision_is_bound_to_each_connection_and_node(desk):
    desk.nodes(NODE)
    issue, keys = Decisions.issue, []

    def issued(decisions, key):
        keys.append(json.loads(key))
        return issue(decisions, key)

    with patch.object(Decisions, "issue", issued):
        desk.review(boards=["USB-A"], scanners=True)
        desk.field.device_manager._firmware_generation["USB-A"] = 5
        desk.reopen()
        desk.review(boards=["USB-A"], scanners=True)
    before, after = ([subject for subject in key[7] if "USB-A" in subject] for key in keys)
    assert len(before) == len(after) == 1 and before != after
    assert all(any(NODE in subject for subject in key[7]) for key in keys)


def test_what_comes_after_the_start_does_not_join(desk):
    desk.start(**BOARD)
    desk.plug("USB-C")
    desk.nodes(NODE)
    rows = desk.rows()
    for id in ("board:USB-C", f"node:{NODE}"):
        assert rows[id]["state"] == "Ready"
        assert "Not in this survey. Stop it and start again to include it." in rows[id]["note"]
    desk.hear(1, "USB-C")
    desk.hear(2, "USB-A")
    desk.heard(1)
    assert desk.rows()["board:USB-C"]["reports"] == 0


# What stands in the tables.


ALONE = [("wifi", dict(wifi=True)), ("ble", dict(bluetooth=True)), ("deep_scan", dict(deepScan=True)),
         ("board:USB-A", BOARD), ("detector:USB-B", dict(boards=["USB-B"])),
         (f"node:{NODE}", dict(scanners=True))]


@pytest.mark.parametrize("id, ticks", ALONE)
def test_each_input_alone(desk, id, ticks):
    desk.nodes(NODE)
    desk.plug("USB-B", NAME)
    desk.start(**ticks)
    desk.reaches(id, "Listening" if id.startswith("detector") else "Running")
    assert desk.read()["says"].startswith("Running since ")
    done = desk.stop()
    assert done["says"] == "Survey stopped." and len(done["inputs"]) == 1
    row = desk.rows()[id]
    assert row["state"] == "Released" and "Now: " in row["note"]


def test_all_inputs_together(desk):
    desk.nodes(NODE)
    desk.plug("USB-B", NAME)
    desk.start(wifi=True, bluetooth=True, deepScan=True, boards=["USB-A", "USB-B"], scanners=True,
               minutes=30)
    until(lambda: all(row["state"] in ("Running", "Listening") for row in desk.rows().values()), every=0.1)
    rows = desk.rows()
    assert list(rows) == [id for id, _ in ALONE]
    assert "Built-in Wi-Fi (2.4 and 5 GHz)" in rows["wifi"]["note"]
    assert "usb1, balanced plan" in rows["deep_scan"]["note"]
    assert re.fullmatch(r"Running since \d\d:\d\d:\d\d UTC, 00:00:\d\d, stops at \d\d:\d\d:\d\d\. "
                        r"Read at \d\d:\d\d:\d\d UTC\.", desk.read()["says"])
    assert {row["sends"] for row in rows.values()} == {"Scan requests", "Nothing", "A plan and a start"}


def test_the_table_before_a_survey(desk):
    result = desk.read()
    assert re.fullmatch(r"No survey since the app started\.( Earlier ones are under Recon history\.)? "
                        r"Read at \d\d:\d\d:\d\d UTC\.", result["says"])
    rows = {row["id"]: row for row in result["inputs"]}
    assert rows["wifi"]["state"] == "Not checked" and rows["ble"]["state"] == "Ready"
    assert rows["deep_scan"]["state"] == "Not checked"
    assert rows["board:USB-A"]["state"] == "Ready"
    assert rows["none:detector"]["note"] == "No detector is connected."
    assert rows["none:node"]["note"] == "No scanner node is ready. Open one in Scanner nodes."
    assert desk.radios.lookups == desk.radios.captures == 0
    assert result["transports"] == [] and result["log"]["file"] is None


def test_a_board_at_its_prompt_and_a_node_that_is_not_there(desk):
    desk.nodes(NODE)
    desk.links.unplugged.add(NODE)
    with patch.object(desk.field.device_manager, "gate", return_value="prompt"):
        row = desk.rows()["board:USB-A"]
    assert row["state"] == "Not ready" and "Check the device prompt in Inventory." in row["note"]
    assert desk.rows()[f"node:{NODE}"]["state"] == "Not ready"


def test_a_service_that_did_not_build_names_its_fault(desk):
    real = desk.field.loaded_service

    def loaded(name):
        if name == "deepscan":
            raise RuntimeError("Service unavailable")
        return real(name)

    with (patch.object(desk.field, "loaded_service", loaded),
          patch.object(desk.field, "service_error", lambda name: name + " words")):
        row = desk.rows()["deep_scan"]
    assert (row["state"], row["note"].split(".")[0]) == ("Not ready", "deepscan words")


def test_check_radios_works_in_a_survey_and_never_starts_deep_scan(desk):
    said = desk.bench.send(RADIOS).result["says"]
    assert re.match(r"Checked at \d\d:\d\d:\d\d UTC\. Built-in Wi-Fi \(2\.4 and 5 GHz\): ready\.", said)
    row = desk.rows()["wifi"]
    assert row["state"] == "Ready" and "Checked at " in row["note"]
    desk.radios.adapters = desk.radios.adapters[:1]
    desk.start(wifi=True)
    until(lambda: "Built-in" in desk.rows()["wifi"]["note"], every=0.1)
    desk.radios.adapters = [*desk.radios.adapters, dict(SPARE, label="Desk adapter")]
    assert desk.bench.send(RADIOS).state == "done"
    until(lambda: "Desk adapter" in desk.rows()["wifi"]["note"], every=0.1)
    assert desk.rows()["wifi"]["state"] == "Running"
    assert desk.radios.captures == 0


def test_check_radios_says_when_there_is_no_adapter(desk):
    desk.radios.adapters = []
    assert desk.bench.send(RADIOS).result["says"].endswith("No Wi-Fi adapter found.")
    assert desk.rows()["wifi"]["state"] == "Not ready"


def test_bluetooth_refused_beside_wifi_and_a_board(desk):
    desk.radios.bluetooth = False
    started = desk.start(wifi=True, bluetooth=True, boards=["USB-A"])
    until(lambda: desk.rows()["ble"]["state"] == "Refused", every=0.1)
    rows = desk.rows()
    for id in ("wifi", "ble"):
        assert rows[id]["state"] == "Refused" and "Bluetooth LE is switched off." in rows[id]["note"]
    assert rows["board:USB-A"]["state"] == "Running"
    assert started.result["says"].startswith("Running since ")


def test_every_input_refused_brings_the_last_survey_back(desk):
    desk.start(**BOARD)
    desk.hear(1)
    desk.heard(1)
    desk.stop()
    before = desk.read()
    desk.radios.adapters = []
    refused = desk.bench.send(START, **form(wifi=True))
    assert refused.code == "unavailable"
    assert re.fullmatch(r"No input started at \d\d:\d\d:\d\d UTC\. Wi-Fi: No Wi-Fi adapter found\.",
                        refused.reason)
    after = desk.read()
    assert re.match(r"The start at \d\d:\d\d:\d\d UTC was refused\. Wi-Fi: No Wi-Fi adapter found\. "
                    r"No survey runs\. The last one, recon_", after["says"])
    for part in ("transports", "counts"):
        assert after[part] == before[part]


def test_a_node_that_rejects_its_plan_beside_one_that_runs(desk):
    desk.links.answers[OTHER_NODE, "PLAN"] = Ticket("err", "country")
    desk.nodes(NODE, OTHER_NODE)
    desk.start(scanners=True)
    desk.reaches(f"node:{NODE}", "Running")
    assert "The node refused its plan: country." in desk.reaches(f"node:{OTHER_NODE}", "Refused")["note"]


def test_a_detector_lost_while_a_board_stays(desk):
    desk.plug("USB-B", NAME)
    desk.start(boards=["USB-A", "USB-B"])
    desk.pull("USB-B")
    row = desk.reaches("detector:USB-B", "Lost")
    assert re.search(r"Lost at \d\d:\d\d:\d\d UTC\.", row["note"])
    assert desk.rows()["board:USB-A"]["state"] == "Running"
    desk.pull("USB-A")
    until(lambda: "Waiting for USB-B, USB-A to come back." in desk.read()["says"], every=0.1)
    desk.back("USB-B")
    assert re.search(r"Back at \d\d:\d\d:\d\d UTC\.", desk.reaches("detector:USB-B", "Listening")["note"])


def test_an_unconfirmed_stop_is_asked_again(desk):
    desk.radios.restores = False
    desk.start(deepScan=True, boards=["USB-A"])
    until(lambda: desk.rows()["deep_scan"]["state"] == "Running", every=0.1)
    done = desk.stop()
    assert done["says"] == "Stopped. Not every input has confirmed."
    row = desk.rows()["deep_scan"]
    assert row["state"] == "Not confirmed"
    assert "Deep scan did not confirm the stop. Press Stop survey to ask again." in row["note"]
    assert desk.rows()["board:USB-A"]["state"] == "Released"
    scan = desk.field._services["deepscan"]
    for worker in (*scan._listeners, *scan._completed):
        worker.release("verified")
    assert desk.stop()["says"] == "Survey stopped."
    assert desk.rows()["deep_scan"]["state"] == "Released"


def test_status_while_it_starts_and_stops(desk):
    desk.radios.lookup.clear()
    replies = []
    asking = Thread(target=lambda: replies.append(desk.start(wifi=True)))
    asking.start()
    until(lambda: desk.radios.lookups)
    assert status_of(desk) == "Starting. Waiting for Wi-Fi."
    ending = Thread(target=desk.engine.stop)
    ending.start()
    until(lambda: desk.engine.state()["state"] == "stopping")
    assert status_of(desk) == "Stopping. Waiting for Wi-Fi."
    desk.radios.lookup.set()
    ending.join(20)
    asking.join(20)
    assert re.fullmatch(r"No survey runs\. The last one, recon_[\d-]+, ended at \d\d:\d\d:\d\d UTC: "
                        r"stopped by a person\.", status_of(desk))


def status_of(desk):
    from src.ui.web.workspace.handlers import survey_session

    return survey_session._status(desk.engine.state())


@pytest.mark.parametrize("why, words", [
    ("limit", "the time limit was reached."), ("closed", "the app was closed."),
    ("no_input", "no input was left.")])
def test_status_says_how_a_survey_ended(desk, why, words):
    desk.start(**BOARD)
    desk.engine._end(why)
    assert status_of(desk).endswith(" UTC: " + words)


def test_status_when_the_engine_dies(desk):
    desk.start(**BOARD)
    with patch.object(desk.engine, "_hopeless", side_effect=RuntimeError):
        until(lambda: not desk.engine.running())
    assert re.fullmatch(r"Recon stopped by itself at \d\d:\d\d:\d\d UTC\. The inputs were released\.",
                        status_of(desk))
    desk.start(**BOARD)
    assert desk.engine.running()


def test_a_start_that_takes_over_ten_seconds_keeps_its_id(desk, monkeypatch):
    monkeypatch.setattr(engine, "WAIT_SECONDS", 0.2)
    desk.radios.lookup.clear()
    started = desk.start(wifi=True)
    assert started.result["says"] == "Starting. Waiting for Wi-Fi."
    first = desk.engine.state()["id"]
    desk.radios.lookup.set()
    until(lambda: desk.rows()["wifi"]["state"] == "Running", every=0.1)
    assert desk.engine.state()["id"] == first


# The stop.


def test_stop_works_from_a_stale_tab_and_tells_a_remote_viewer_little(desk):
    desk.start(**BOARD)
    survey = desk.engine.state()["id"]
    reply = desk.ask(STOP, headers=REMOTE)
    assert reply.status_code == 200
    assert reply.json["result"] == {"says": "Survey stopped.", "inputs": []}
    for word in ("USB-A", survey, "recon", "alerts", "\\\\", "board"):
        assert word not in json.dumps(reply.json["result"])
    desk.start(**BOARD)
    assert desk.ask(STOP, revision=99).status_code == 200
    assert not desk.engine.running()
    assert desk.ask(STOP).json["error"] == "No survey is running."


def test_a_locked_gate_shows_an_input_by_name_without_its_address_or_serial(desk, monkeypatch):
    desk.nodes(NODE, OTHER_NODE)
    desk.radios.adapters[1] = dict(SPARE, interface="wlx001122334455", label="")
    ports = ["/dev/cu.usbserial-SER12345", "/dev/cu.usbmodemSER67890"]
    for port in ports:
        desk.plug(port)
    desk.field.device_manager._devices[ports[1]].serial_number = "ser67890"
    desk.plug("/dev/cu.Feather-SER24680")
    desk.field.device_manager._devices["/dev/cu.Feather-SER24680"].serial_number = "SER24680"
    private = (NODE, OTHER_NODE, "001122334455", "SER12345", "SER67890", "SER24680")
    with monkeypatch.context() as locked:
        desk.start(deepScan=True, scanners=True, boards=["USB-A", *ports])
        until(lambda: desk.rows()["deep_scan"]["state"] == "Running", every=0.1)
        assert all(word in json.dumps(desk.read()) for word in private)
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        page = bench.Bench(desk.client, "evidence")
        for reply in (page.send(STATE), page.send(RADIOS), page.send(STOP), page.send(STATE)):
            assert reply.state == "done"
            assert not [word for word in private if word.lower() in json.dumps(reply.result).lower()]
            if "inputs" in reply.result and isinstance(reply.result["inputs"][0], dict):
                names = [row["input"] for row in reply.result["inputs"]]
                assert {"USB-A", "/dev/cu.usbserial-(hidden)", "/dev/cu.usbmodem(hidden)",
                        "scanner node 1", "scanner node 2"} <= set(names)
                ids = [row["id"] for row in reply.result["inputs"]]
                assert len(set(ids)) == len(ids)
    assert f"node:{NODE}" in desk.rows()


@pytest.mark.parametrize("port, serial, name", [
    ("/dev/cu.Feather-SER67890", "ser67890", "/dev/cu.Feather-(hidden)"),
    ("/dev/cu.Feather-00A1", "00a1", "/dev/cu.Feather-(hidden)"),
    ("/dev/cu.Feather-0", "0", "/dev/cu.Feather-(hidden)"),
    ("/dev/cu.usbmodemSER67890", "", "/dev/cu.usbmodem(hidden)"),
    ("/dev/cu.wchusbserialSER67890", "", "/dev/cu.wchusbserial(hidden)"),
    ("/dev/serial/by-id/usb-Lab_SER67890-if00", "", "/dev/serial/by-id/(hidden)")])
def test_a_locked_gate_shows_no_serial_of_a_board_that_left_the_app(desk, monkeypatch, port, serial, name):
    desk.plug(port)
    devices = desk.field.device_manager._devices
    devices[port].serial_number = serial
    desk.start(boards=["USB-A", port])
    del devices[port]
    desk.reaches(f"board:{port}", "Lost")
    with monkeypatch.context() as locked:
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        page = bench.Bench(desk.client, "evidence")
        for reply in (page.send(STATE), page.send(STOP), page.send(STATE)):
            assert port.lower() not in json.dumps(reply.result).lower()
            assert "(hidden)" in json.dumps(reply.result)
        # The serial may be one digit. The times and counts beside the port are left whole.
        assert re.search(r"Read at \d\d:\d\d:\d\d UTC\.$", reply.result["says"])
        assert name in [row["input"] for row in reply.result["inputs"]]


@pytest.mark.parametrize("serial", ["SER67890", "00A1"])
def test_a_locked_gate_shows_no_serial_of_a_board_whose_start_was_refused(desk, monkeypatch, serial):
    port = f"/dev/cu.Feather-{serial}"
    desk.plug(port)
    devices = desk.field.device_manager._devices
    devices[port].serial_number = serial.lower()
    with patch.object(desk.boards, "start",
                      lambda *args, stopped=None: {"reason": f"{port} is not connected."}):
        assert desk.bench.send(START, **form(boards=[port])).state == "refused"
    del devices[port]
    assert port in desk.read()["says"]
    with monkeypatch.context() as locked:
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        says = bench.Bench(desk.client, "evidence").send(STATE).result["says"]
    assert "/dev/cu.Feather-(hidden) is not connected." in says


def test_a_locked_gate_shows_no_folder(desk, monkeypatch):
    desk.start(**BOARD)
    assert desk.read()["log"]["folder"] == str(desk.folder)
    with monkeypatch.context() as locked:
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        reply = bench.Bench(desk.client, "evidence").send(STATE)
    log = reply.result["log"]
    assert log["folder"] is None and log["file"] == desk.engine.state()["id"] + ".jsonl"
    assert json.dumps(str(desk.folder.parent))[1:-1] not in json.dumps(reply.result)


def test_a_locked_gate_shows_no_address_in_the_status(desk, monkeypatch):
    desk.nodes(NODE, OTHER_NODE)
    desk.start(scanners=True)
    desk.links.unplugged.update((NODE, OTHER_NODE))
    until(lambda: f"Waiting for scanner node {NODE}, scanner node {OTHER_NODE} to" in desk.read()["says"],
          every=0.1)
    with monkeypatch.context() as locked:
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        says = bench.Bench(desk.client, "evidence").send(STATE).result["says"]
    assert "Waiting for scanner node 1, scanner node 2 to come back." in says


def test_a_transport_whose_devices_left_the_list_keeps_its_count(desk):
    desk.start(**BOARD)
    desk.hear(1)
    until(lambda: desk.engine.state()["devices"] == 1)
    desk.engine._survey.rows = engine.BoundedTable(2, engine._retire_first)
    row, = desk.read()["transports"]
    assert (row["transport"], row["distinct"], row["listed"]) == ("Bluetooth", "1", 0)


def test_stop_all_ends_a_survey_and_a_start_after_it_is_refused(desk):
    desk.start(**BOARD)
    desk.field.ask_to_stop()
    until(lambda: not desk.engine.running())
    assert status_of(desk).endswith("stopped by STOP ALL.")
    _, decision = desk.review(**BOARD)
    admit = desk.field.admit
    with patch.object(desk.field, "admit", lambda *args: (admit(*args), lambda: True)[1]):
        reply = desk.ask(START, form(**BOARD), decision)
    assert reply.json["error"].startswith("STOP ALL was pressed before this survey could start.")
    assert not desk.engine.running()


def tell(desk, action):
    """Move the stand-ins for the browser test."""
    name, _, value = action.partition(" ")
    if name == "pull":
        desk.pull(value)
    elif name == "back":
        desk.back(value)
    elif name == "plug":
        desk.plug(value)
    elif name == "hear":
        desk.hear(int(value))
    elif name == "wifi":
        desk.radios.networks = int(value)
    elif name == "drive":
        return bool(desk.drives())
    else:
        raise ValueError(action)
    return desk.engine.running()


def serve():
    with (TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as changes):
        changes.setattr(engine, "LOOK_SECONDS", 0.3)
        with opened(Path(folder), changes) as desk:
            for line in sys.stdin:
                message = json.loads(line)
                if "tell" in message:
                    answer = tell(desk, message["tell"])
                else:
                    method = desk.client.post if message["method"] == "POST" else desk.client.get
                    body = {"data": message["body"]} if message["method"] == "POST" else {}
                    with method(message["path"], headers=message["headers"], **body) as response:
                        answer = dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True))
                print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
