"""Exercise Evidence using local app services and simulated input reports."""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.alerts.dragon import DragonLink
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.recon import ReconMode
from src.core.drive.board_feed import BoardSource
from src.core.drive.service import DriveService
from src.core.drive.store import SessionStore
from src.core.field.geo import Fix
from src.core.geo.position import PositionService
from src.core.observe.bridge import typed
from src.core.observe.feed import Heard, Link
from src.core.target_ingest import TargetIngestor
from src.protocols.dragon_detector import NAME, DragonDetectorProtocol
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/evidence"


@contextmanager
def opened(root):
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError),
          patch("subprocess.Popen", side_effect=AssertionError),
          patch.dict(os.environ, CC_ALERTS_DIR=str(root / "alerts")),
          factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        field.health = lambda: {}
        prefs = {"_disclaimer_ack": True,
                 "alerts": {"recon_categories": ["camera", "axon"], "survey_audio": True},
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
        field._services.update(
            drive_store=store, position=position, drive=DriveService(field),
            boards=BoardSource(inputs, field.hub, field.device_manager),
            dragon=DragonLink(inputs, None, field.hub), recon=ReconMode(field),
            alert_watch=DriveWatch(field.hub, field.load_settings, root / "alerts", store=store))
        client, headers = sign_in(app)
        with patch.object(field.device_manager, "send_text", side_effect=AssertionError) as send:
            yield SimpleNamespace(client=client, headers=headers, field=field, inputs=inputs,
                                  readings=readings, prefs=prefs, store=store,
                                  engine=field.service("recon"), drive=field.service("drive"),
                                  boards=field.service("boards"))
            send.assert_not_called()
            assert field.hub.callback_errors == 0


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as app:
        def reopen():
            app.boot = bootstrap(app.client, PAGE)[1]
            app.revision = app.client.get(COMMANDS).json["revision"]

        def invoke(action="check", record=None, decision=None, **extra):
            headers = app.headers | extra
            if decision:
                headers.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
            event = dict(id="surveySession." + action, documentId=app.boot["documentId"],
                         revision=app.boot["revision"], registryRevision=app.revision,
                         request={} if record is None else {"record": record})
            return app.client.post(INVOKE, json=event, headers=headers)

        app.invoke = invoke
        app.reopen = reopen
        reopen()
        yield app


def check(app):
    reply = app.invoke()
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def approve(app, action="start"):
    record = check(app)["check"]
    review = app.invoke(action, record)
    assert review.status_code == 428, review.json
    reply = app.invoke(action, record, review.json["decision"])
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def support(app):
    app.field.device_manager.get_device("USB-B").connected = True
    app.inputs._parsers["USB-B"] = DragonDetectorProtocol()


def report(app, number, flagged=True):
    event = typed("ble_found", dict(
        mac=f"02:00:00:00:{number // 256:02X}:{number % 256:02X}",
        address_type="random", name="Bodyworn private" if flagged else "",
        rssi=-50))
    heard = Heard(session=1, seq=number + 1, port="USB-A", firmware="demo",
                  link=Link.WIRED, at=0, wall=time())
    app.inputs.feed.publish(event, heard, "")
    assert app.inputs.feed.idle(5)


def detector(app, line):
    app.inputs._notify_observers(app.inputs.parser_for("USB-B").parse_line(line), "USB-B")


def change_inputs(app):
    app.readings["demo"] = (Fix(time(), 1.5, 2.5, None, None, None, None, 3, "3d", 6,
                                "nmea:demo", True), {})
    app.prefs["alerts"].update(survey_audio=False, recon_alert_min="high")


def drive(app):
    return app.drive.start({"sources": ["boards"], "boards": {"ports": ["USB-A"]}}).id


def test_detector_connection_support_receipt_and_current_access(desk):
    device = desk.field.device_manager.get_device("USB-B")
    device.connected = True
    view = check(desk)
    assert view["connected"] == 1 and view["supported"] == view["pastReports"] == 0
    support(desk)
    assert check(desk)["supported"] == 1
    detector(desk, "BADGE_INFO demo")
    assert check(desk)["versionReplies"] == 1
    assert not check(desk)["pastReports"]
    detector(desk, "ALERT Camera vendor: private / -45 dBm / example")
    assert check(desk)["pastReports"] == 1
    device.connected = False
    view = check(desk)
    assert not view["supported"] and not view["versionReplies"] and view["pastReports"] == 1
    assert desk.invoke("start", view["check"], Forwarded="for=192.0.2.1").status_code == 403
    assert not desk.engine.running()


def test_review_bound_to_policy_position_and_sound(desk):
    view = check(desk)
    assert not view["position"] and view["tones"] and view["boards"] == 1
    assert "Camera" in view["categories"] and view["notice"] == "medium"
    choice = desk.invoke("start", view["check"]).json["decision"]
    assert not desk.boards.running()
    change_inputs(desk)
    assert desk.invoke("start", view["check"], choice).status_code == 409
    changed = check(desk)
    assert changed["position"] and changed["sure"] and not changed["tones"]
    assert changed["notice"] == "high" and changed["check"] != view["check"]
    assert not desk.engine.running() and not desk.boards.running()


def test_off_page_reports_stop_receipt_and_shutdown(desk):
    support(desk)
    desk.reopen()
    run = approve(desk)
    assert run["running"] and run["observers"] == run["links"] == 1
    assert desk.boards.running()
    bootstrap(desk.client, "/work/devices/inventory")
    detector(desk, "ALERT Camera vendor: private / -45 dBm / example")
    report(desk, 1)
    desk.engine._pending.join()
    assert check(desk)["reports"] == 1 and check(desk)["observations"] == 2
    assert desk.invoke("stop", "wrong").status_code == 409 and desk.engine.running()
    receipt = desk.invoke("stop", run["record"]).json["result"]
    assert receipt["stopped"] and receipt["logged"] == 2 and not desk.boards.running()
    assert desk.invoke("stop", run["record"]).status_code == 409
    assert approve(desk)["record"] != run["record"]
    desk.field.close_all()
    assert not desk.engine.running() and not desk.boards.running()


def test_distinct_after_retirement_and_separate_limit(desk):
    limit = approve(desk)["limit"]
    assert limit == 10_000
    for number in range(3001):
        report(desk, number, False)
    desk.engine._pending.join()
    view = check(desk)
    assert view["distinct"] == 3001 and view["retired"] == 1
    report(desk, 0, False)
    desk.engine._pending.join()
    view = check(desk)
    assert view["distinct"] == 3001 and view["retired"] == 2 and not view["limited"]
    for number in range(3001, limit + 1):
        report(desk, number, False)
        if number % 1000 == 0:
            desk.engine._pending.join()
    view = check(desk)
    assert view["distinct"] == view["limit"] == limit and view["limited"]
    assert not view["issues"]
    assert "02:00" not in str(view)


def test_separate_redacted_log_and_missed_writes(desk, tmp_path):
    run = approve(desk)
    report(desk, 1)
    desk.engine._pending.join()
    with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
        report(desk, 2)
        desk.engine._pending.join()
    with patch("os.fsync", side_effect=OSError):
        report(desk, 3)
        desk.engine._pending.join()
    view = check(desk)
    assert view["logged"] == view["low"] == view["errors"] == 1
    path = tmp_path / "alerts" / "recon" / run["record"]
    content = path.read_text(encoding="utf-8")
    assert "02:00" not in content and "private" not in content and "USB-A" not in content
    assert next(desk.engine._log.entries()).category == "axon"
    assert not desk.store.list()


def test_conflict_checkpoint_failure_and_confirmed_switch(desk):
    record = drive(desk)
    report(desk, 1, False)
    view = check(desk)
    assert view["drive"] == record
    assert desk.invoke("start", view["check"]).status_code == 409
    review = desk.invoke("switch", view["check"])
    assert review.status_code == 428 and record in review.json["consequences"]
    assert desk.drive.running() and not desk.engine.running()
    desk.prefs["uploads"] = {"auto_upload": True}
    assert desk.invoke("switch", view["check"], review.json["decision"]).status_code == 409
    desk.prefs["uploads"]["auto_upload"] = False
    original = os.replace

    def refuse_save(source, destination):
        if Path(destination).name == "session.json":
            raise OSError("No space")
        original(source, destination)

    with patch("os.replace", refuse_save):
        failed = approve(desk, "switch")
    assert failed["drive"] == record and "failed" in failed["message"]
    assert desk.drive.running() and desk.boards.running() and not desk.engine.running()
    report(desk, 2, False)
    switched = approve(desk, "switch")
    saved = desk.store.load(record)
    assert saved.state == "stopped" and saved.counts["ble"] == 2
    assert switched["running"] and not switched["drive"] and not desk.drive.running()
    assert not desk.drive.preflight({"sources": ["boards"]})["ok"]


def test_late_save_failure_restores_the_same_drive(desk):
    record = drive(desk)
    report(desk, 1, False)
    original = os.replace

    def refuse_final(source, destination):
        if (Path(destination).name == "session.json"
                and json.loads(Path(source).read_bytes())["state"] == "stopped"):
            raise OSError("Interrupted save")
        original(source, destination)

    with patch("os.replace", refuse_final):
        failed = approve(desk, "switch")
    assert failed["drive"] == record and "resumed" in failed["message"]
    assert desk.boards.running() and not desk.engine.running()
    report(desk, 2, False)
    assert desk.drive.state()["counts"]["ble"] == 2


def test_detector_only_and_external_feed_ownership(desk):
    desk.field.device_manager.get_device("USB-A").connected = False
    assert check(desk)["reason"]
    support(desk)
    desk.reopen()
    assert approve(desk)["running"] and not desk.boards.running()
    detector(desk, "ALERT Camera vendor: private / -45 dBm / example")
    desk.engine._pending.join()
    assert check(desk)["logged"] == 1 and check(desk)["distinct"] == 0
    desk.field.stop_all()
    assert check(desk)["stopped"]


def test_foreign_observer_is_neither_claimed_nor_stopped(desk):
    desk.boards.start("other", {"ports": ["USB-A"]})
    view = check(desk)
    assert "owns" in view["reason"]
    assert desk.invoke("start", view["check"]).status_code == 409
    assert desk.boards.status()["session_id"] == "other"
    desk.boards.stop()
    run = approve(desk)
    desk.boards.stop()
    desk.boards.start("another", {"ports": ["USB-A"]})
    assert check(desk)["feedLost"]
    assert desk.invoke("stop", run["record"]).json["result"]["stopped"]
    assert desk.boards.status()["session_id"] == "another"


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as app:
        support(app)
        for line in sys.stdin:
            message = json.loads(line)
            if "input" in message:
                action = message["input"]
                if action == "position":
                    change_inputs(app)
                elif action == "drive":
                    drive(app)
                elif action == "stopAll":
                    app.field.stop_all()
                elif action in ("automatic", "local"):
                    app.prefs["uploads"] = {"auto_upload": action == "automatic"}
                elif action == "reports":
                    report(app, 1)
                    detector(app, "ALERT Camera vendor: private / -45 dBm / example")
                    app.engine._pending.join()
                elif action == "low":
                    with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
                        report(app, 2)
                        app.engine._pending.join()
                else:
                    raise AssertionError(action)
                result = dict(survey=app.engine.running(), drive=app.drive.running())
            else:
                assert message["path"].startswith("/work/assets/") or message["path"] in {
                    PAGE, COMMANDS, INVOKE, "/work/devices/inventory", "/api/work/query"}
                reply = app.client.open(**message)
                result = dict(status=reply.status_code, contentType=reply.content_type,
                              body=reply.get_data(as_text=True))
            print(json.dumps(result), flush=True)
