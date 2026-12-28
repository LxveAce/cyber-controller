import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.workspace.test_dispatch import factory, sign_in

PATH = "/api/work/status"
ROOT = Path(__file__).resolve().parents[2]


def test_status_uses_workspace_access_and_only_replies_to_the_requester():
    with factory() as app:
        client, headers = sign_in(app)
        socket = app.extensions["socketio"]
        auth = {"csrf": headers["X-CSRF-Token"]}
        peer = socket.test_client(app, flask_test_client=client, auth=auth)
        other = socket.test_client(app, flask_test_client=client, auth=auth)
        app.config["WORKSPACE_ENABLED"] = False
        assert client.get(PATH).status_code == 404
        peer.emit("watch_workspace_status")
        assert not peer.get_received()
        app.config["WORKSPACE_ENABLED"] = True
        assert app.test_client().get(PATH).status_code == 401
        socket.start_background_task = Mock()
        response = client.get(PATH)
        assert response.status_code == 200 and response.cache_control.no_store
        assert "sure" in response.json["safety"]["value"]
        peer.emit("watch_workspace_status")
        event, = peer.get_received()
        assert event["name"] == "workspace_status"
        assert event["args"][0]["safety"]["value"] == response.json["safety"]["value"]
        assert event["args"][0]["instance"] == response.json["instance"]
        watch, = socket.start_background_task.call_args.args
        app.extensions["cc_safety_state"] = lambda: {"armed_rules": ["changed"]}
        watch(wait=Mock(side_effect=[False, True]))
        update, = peer.get_received()
        assert update["args"][0]["safety"]["value"]["armed_rules"] == ["changed"]
        app.config["WORKSPACE_ENABLED"] = False
        watch(wait=Mock(return_value=False))
        assert not peer.get_received()
        assert not other.get_received()
        peer.disconnect()
        other.disconnect()


def test_status_logs_and_revises_only_on_failure_transitions(monkeypatch, caplog):
    import logging
    from dataclasses import asdict

    from src.core import diagnostics
    from src.ui.web.workspace.kit import status

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "get_ring_handler", lambda: ring)
    caplog.set_level(logging.INFO, logger=status.logger.name)
    status.logger.addHandler(ring)
    try:
        for log in (status._log_tail, tuple):
            caplog.clear()
            listen = Mock(running=lambda: False, active_recordings=lambda: ())
            lookup = Mock(return_value=listen)
            sources = status.Sources(
                safety=lambda: dict(still_running=[], sure=True, not_known=[]),
                service=lambda name: lookup() if name == "listen" else None,
                work=tuple, macro=lambda: False, log=log,
            )
            initial = status.snapshot(sources)
            lookup.side_effect = OSError("private cause A")
            failures = [status.snapshot(sources) for _ in range(20)]
            assert len(caplog.records) == 1
            assert caplog.records[0].exc_info and "listen" in caplog.records[0].message
            assert {s.revision for s in failures} == {initial.revision + 1}
            lookup.side_effect = OSError("private cause B")
            changed = status.snapshot(sources)
            assert len(caplog.records) == 2 and caplog.records[-1].exc_info
            assert changed.revision == initial.revision + 2
            assert "private cause" not in str(asdict(changed))
            lookup.side_effect = None
            recovered = status.snapshot(sources)
            assert not recovered.failures and recovered.revision == initial.revision + 3
            assert status.snapshot(sources).revision == recovered.revision
            assert len(caplog.records) == 3
            assert "listen" in caplog.records[-1].message and not caplog.records[-1].exc_info
    finally:
        status.logger.removeHandler(ring)


def test_revisions_change_only_for_new_evidence():
    from src.ui.web.workspace.kit.status import Sources, snapshot

    clock = Mock(return_value=100)
    read = Mock(return_value={"armed": False, "sure": True})
    sources = Sources(safety=read, clock=clock)
    first = snapshot(sources)
    clock.return_value += 1
    same = snapshot(sources)
    assert same.revision == first.revision
    assert same.at == same.safety.at == 101
    read.side_effect = ValueError("private")
    failed = snapshot(sources)
    assert failed.revision > first.revision
    assert failed.safety.value is None and failed.safety.unknown_because
    assert failed.failures[0].name == "safety" and "private" not in str(failed)
    read.side_effect = None
    renewed = snapshot(sources)
    assert renewed.revision > failed.revision
    clock.return_value += 15
    latest = snapshot(sources)
    assert latest.safety.at > renewed.safety.at and latest.revision == renewed.revision


def test_missing_sources_never_prove_zero_and_other_readings_survive():
    from src.ui.web.workspace.kit.status import Count, Sources, snapshot

    safe = {"sure": True, "still_running": [{"port": "A"}, {"port": "A"}], "not_known": []}
    drive = Mock()
    drive.running.return_value = False
    sender = Mock()
    sender.running.side_effect = OSError("private")
    services = {"drive": drive, "lora_sender": sender,
                "listen": Mock(active_recordings=Mock(side_effect=OSError("private")),
                               running=lambda: False)}
    sources = Sources(lambda: safe, service=services.get, work=lambda: (), macro=lambda: True)
    partial = snapshot(sources)
    assert partial.transmitting.value == Count(1, False)
    assert partial.recordings.value == Count(1, False)
    assert partial.drive.value.active is False
    assert partial.safety.value == safe
    assert "lora_sender" in [failure.name for failure in partial.failures]
    assert "private" not in str(partial)
    sender.running.side_effect = None
    sender.running.return_value = False
    assert snapshot(sources).transmitting.value == Count(1, True)
    sources.safety = lambda: {"sure": False, "not_known": [{}], "still_running": []}
    assert snapshot(sources).transmitting.value == Count(0, False)
    drive.running.side_effect = OSError("private")
    broken = snapshot(sources)
    assert broken.drive.value is None and "drive" in broken.drive.unknown_because
    assert broken.jobs.value is not None and broken.safety.value is not None


def test_job_sources_log_and_alerts_fail_independently():
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    work = TrackedWork("private", True, "flash", "private")
    services = {"qm_hub": Mock(running=lambda: True),
                "alert_watch": Mock(running=lambda: False,
                                    notices=Mock(side_effect=OSError("private")))}
    sources = Sources(lambda: None, service=services.get, work=lambda: (work,),
                      log=lambda: ("App ready",))
    status = snapshot(sources)
    assert status.log.value == ("App ready",)
    assert status.alerts.value == () and not status.alerts.complete
    assert "alert_watch" in {row.name for row in status.failures}
    flash, partners = status.jobs.value
    assert flash.must_finish and flash.stop is None and flash.kind == "flash"
    assert partners.stop.id == "partners.stop" and partners.stop.request == {}
    assert "private" not in str(status)


def _services_a_stop_can_name():
    """A STOP ALL reply names a field service that stops and says whether it is running."""
    from src.ui.web.field_wiring import SERVICE_MODULES

    def source(module):
        return (ROOT / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8")

    return {name for name, module in SERVICE_MODULES.items()
            if "def cancel_all(" in source(module) and "def running(" in source(module)}


@pytest.mark.parametrize("script", ["activity_log.js", "stop_all.js"])
def test_every_place_names_work_a_stop_all_reply_can_list_alike(script):
    from src.ui.web.workspace.kit.status import JOB_LABELS

    text = (ROOT / "src/ui/web/static" / script).read_text(encoding="utf-8")
    table = text.split("const APP_WORK = new Map([", 1)[1].split(";", 1)[0]
    named = dict(re.findall(r'\["(\w+)", "([^"]+)"\]', table))
    stoppable = _services_a_stop_can_name()
    assert {"uploads", "qm_hub", "live_capture"} <= stoppable
    assert stoppable | {"macro"} == set(named)
    assert {name: JOB_LABELS.get(name) for name in named} == named


def test_only_exact_stop_requests_and_no_private_work_labels():
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    rows = (TrackedWork("private", False, "scan", "abc"),
            TrackedWork("private", True, "flash", "board"))
    audio = Mock(active_recordings=lambda: (("run", "record"), ("old", None)),
                 running=lambda: True)
    services = {"listen": audio}
    sources = Sources(lambda: None, service=services.get, work=lambda: rows,
                      surveys=lambda: {"abc": "wifi"}, stoppable=lambda: {"board": "1234abcd"})
    status = snapshot(sources)
    assert [job.stop.id for job in status.jobs.value if job.stop] == [
        "wifi.stop", "firmware-jobs.stop", "listen.finishAudio"]
    assert status.recordings.value.n == 2
    assert "private" not in str(status)


def test_inventory_reads_the_same_status_and_keeps_details_local(tmp_path):
    from tests.workspace.test_parity_home_status import desktop, read

    with desktop(tmp_path) as desk:
        app = desk.client.application
        sources = app.extensions["cc_workspace_status"]
        desk.owner.claim("rtlsdr:private", "test")
        result = read(desk)
        status = sources.last
        assert result["freeBytes"] == status.free_bytes.value
        assert result["receivers"][0]["leases"] == 1
        assert result["faults"][0]["times"] == [status.faults.value[0]["at"]]
        assert result["uploads"] == status.uploads.value
        assert result["jobs"][0]["kind"] == status.jobs.value[0].kind
        assert result["drive"] == {"active": status.drive.value.active}
        response = desk.client.get(PATH)
        assert b"private" not in response.data
        assert {"free_bytes", "receivers", "faults"}.isdisjoint(response.json)
        assert response.json["uploads"]["value"] == {"waiting": 0}
        sources.work = lambda: ()
        assert read(desk)["jobs"] == []


def test_drive_watch_and_log_details_use_only_approved_fields():
    from unittest.mock import patch

    from src.core.alerts.notices import Notice, WatchNotices
    from src.ui.web.workspace.kit.status import Sources, _log_tail, snapshot

    drive = Mock(running=lambda: True, state=lambda: {
        "active": True, "state": "waiting", "session": {"id": "record", "started_at": 1},
        "counts": {"stored": 10}, "position": {"age_seconds": 20},
        "warnings": [{"code": "storage", "acknowledged": False, "text": "private"}],
    })
    notice = Notice("a" * 32, "detection", "notice", "new", "Notice", "other", "low",
                    0, (), 1, 1, 1, 1, None)
    alerts = Mock(running=lambda: False, notices=lambda saved: WatchNotices((notice,)))
    ring = Mock(records=lambda: ["2026-01-01 01:01:01,000 INFO src.example: private"])
    services = {"drive": drive, "alert_watch": alerts}
    sources = Sources(lambda: None, service=services.get, work=lambda: (), log=_log_tail)
    with patch("src.core.diagnostics.get_ring_handler", return_value=ring):
        status = snapshot(sources)
    assert "private" not in str(status)
    assert status.alerts.value == (notice,)
    assert status.drive.value.stored == 10 and status.recordings.value.n == 1
    assert status.log.value == ("2026-01-01 01:01:01,000 INFO src.example",)
    assert any(row.message == "Drive storage" for row in status.warnings.value)


def test_idle_services_and_failed_build_are_distinct(caplog):
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        fresh = client.get(PATH).json
        assert fresh["failures"] == []
        assert fresh["transmitting"]["value"] == {"n": 0, "complete": True}
        assert fresh["recordings"]["value"] == {"n": 0, "complete": True}
        assert fresh["jobs"]["complete"] and fresh["alerts"]["value"] == []
        app.extensions["cc_field"]._failed["lora_sender"] = (100, "build failed")
        failed = client.get(PATH).json
        assert not failed["transmitting"]["value"]["complete"]
        assert not failed["jobs"]["complete"]
        assert any("lora_sender" in row.message and row.exc_info for row in caplog.records)


@pytest.mark.parametrize("name, reading", [
    ("drive_store", "free_bytes"), ("receiver_owner", "receivers"), ("uploads", "uploads"),
])
def test_feed_and_inventory_share_one_build_failure(tmp_path, caplog, name, reading):
    from src.ui.web.workspace.kit.status import Sources, snapshot
    from tests.workspace.test_parity_home_status import desktop

    with desktop(tmp_path) as desk:
        desk.field._services.pop(name)
        desk.field._failed[name] = (float("inf"), "Build failed")
        sources = Sources(
            safety=lambda: dict(still_running=[], sure=True, not_known=[]),
            service=desk.field.loaded_service, load=desk.field.service,
            work=tuple, macro=lambda: False, log=tuple, leases=lambda owner: (),
        )
        caplog.clear()
        samples = [snapshot(sources, home=bool(i % 2)) for i in range(20)]
        assert len(caplog.records) == 1
        assert name in caplog.records[0].message and caplog.records[0].exc_info
        assert {sample.revision for sample in samples} == {1}
        assert {getattr(s, reading).unknown_because for s in samples} == {f"{name} read failed"}


def test_bad_job_does_not_hide_storage_or_other_readings(tmp_path, caplog):
    from tests.workspace.test_parity_home_status import desktop, read

    with desktop(tmp_path) as desk:
        sources = desk.client.application.extensions["cc_workspace_status"]
        sources.work = Mock(side_effect=OSError("private-detail"))
        result = read(desk)
        assert result["jobs"] is None and result["freeBytes"] == desk.usage.free
        assert any("runtime" in row.message and row.exc_info for row in caplog.records)


def test_job_kinds_and_partial_list_ignore_display_text():
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    rows = (TrackedWork("scan private", False, "sdr", "private"),)
    sources = Sources(lambda: None, work=lambda: rows,
                      images=Mock(side_effect=ValueError("private")))
    status = snapshot(sources)
    assert not status.jobs.complete
    job, = status.jobs.value
    assert job.kind == "sdr" and "SDR" in job.label
    assert "private" not in str(status)
    assert snapshot(Sources(lambda: None)).instance != status.instance


def test_viewer_payload_withholds_actions_alerts_and_log():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        sources = app.extensions["cc_workspace_status"]
        sources.log = lambda: ("local",)
        app.extensions["cc_field"]._services["qm_hub"] = Mock(running=lambda: True)
        local = client.get(PATH).json
        assert local["jobs"]["value"][0]["stop"]["id"] == "partners.stop"
        remote = client.get(PATH, headers={"Forwarded": "for=192.0.2.1"}).json
        assert local["operator"] and not remote["operator"]
        assert remote["jobs"]["value"][0]["stop"] is None
        assert remote["log"]["value"] is None and remote["alerts"]["value"] is None


WIFI_RUN, OTHER_RUN = "20261227-104500-ab12", "20261227-104733-ab12"


def _tasks(*rows, surveys=None, stoppable=None, **options):
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    sources = Sources(lambda: None, work=lambda: [TrackedWork(*row) for row in rows],
                      surveys=lambda: surveys or {}, stoppable=lambda: stoppable or {})
    return snapshot(sources, **options).jobs


@pytest.mark.parametrize("kind, title, named", [
    ("flash", "Firmware flash", "Firmware flash on COM5"),
    ("backup", "Backup", "Backup of COM5"),
    ("restore", "Restore", "Restore to COM5"),
    ("erase", "Erase", "Erase on COM5"),
    ("flash-file", "Firmware file write", "Firmware file write on COM5"),
    ("cyd-detect", "CYD panel detection", "CYD panel detection on COM5"),
])
def test_board_work_names_what_it_does_and_its_port_only_in_detail(kind, title, named):
    plain, = _tasks(("private", True, kind, "com5")).value
    detailed, = _tasks(("private", True, kind, "com5"), details=True).value
    assert (plain.label, plain.page, plain.must_finish) == (title, "firmware", True)
    assert (detailed.label, detailed.page, detailed.kind) == (named, "firmware", kind)
    for target in ("", "COM0", "COM05", "COM123456", "COM5\n", "COM5 private", "COM\u0665",
                   "/dev/ttyUSB0", "private"):
        line, = _tasks(("private", True, kind, target), details=True).value
        assert line.label == title


@pytest.mark.parametrize("kind, title, page", [
    ("sd-image", "SD card write", "os-images"), ("crack", "Password recovery", "recovery"),
    ("tool-enable", "Bundled tool setup", "recovery"),
    ("tool-install", "Tool installation", "recovery"), ("scan", "Scan", None),
    ("work", "Background work", None), ("macro", "Macro being played", None),
    ("sdr", "SDR jobs", None), ("qFlipper install", "qFlipper install", "accessories"),
    ("qFlipper update", "qFlipper update", "accessories"),
    ("qFlipper backup", "qFlipper backup", "accessories"),
    ("qFlipper restore", "qFlipper restore", "accessories"),
    ("qFlipper wipe", "qFlipper wipe", "accessories"),
    ("Rayhunter install", "Rayhunter install", "accessories"),
])
def test_other_work_reads_the_same_with_and_without_detail(kind, title, page):
    for details in (False, True):
        line, = _tasks(("private install", False, kind, "COM5"), details=details).value
        assert (line.kind, line.label, line.page) == (kind, title, page)


def test_work_of_an_unknown_kind_is_background_work():
    for kind in ("", "private", "FLASH", "flash ", "qFlipper private", None):
        line, = _tasks(("aircrack-ng install", False, kind, "COM5"), details=True).value
        assert (line.kind, line.label, line.page) == ("work", "Background work", None)


def test_a_flipper_erase_is_told_from_a_board_erase_by_its_exact_label():
    rows = (("qFlipper erase", True, "erase", "the Flipper over USB"),
            ("qFlipper erase private", True, "erase", "COM5"),
            ("erase on COM12", True, "erase", "COM12"))
    detailed = _tasks(*rows, details=True).value
    assert [(line.kind, line.label, line.page) for line in detailed] == [
        ("erase", "qFlipper erase", "accessories"), ("erase", "Erase on COM5", "firmware"),
        ("erase", "Erase on COM12", "firmware")]
    assert [line.label for line in _tasks(*rows).value] == ["qFlipper erase", "Erase", "Erase"]


def test_each_survey_is_named_by_the_run_its_stop_asks_for():
    from src.ui.web.workspace.kit.status import Stop

    rows = [("private", False, "scan", "private")] * 4
    surveys = {WIFI_RUN: "wifi", OTHER_RUN: "wifi", "20261227-104733-cd34": "bluetooth"}
    for order in (list(surveys), list(reversed(surveys))):
        lines = _tasks(*rows, surveys={key: surveys[key] for key in order}, details=True).value
        for key, line in zip(order, lines, strict=False):
            wifi = surveys[key] == "wifi"
            assert line.label == ("Wi-Fi survey " if wifi else "Bluetooth survey ") + key
            assert line.page == ("wifi" if wifi else "ble")
            assert line.stop == Stop("wifi.stop" if wifi else "ble.stopSurvey", {"runId": key})
        assert (lines[3].label, lines[3].page, lines[3].stop) == ("Scan", None, None)
    plain = _tasks(*rows, surveys=surveys).value
    assert [line.label for line in plain] == ["Wi-Fi survey"] * 2 + ["Bluetooth survey", "Scan"]
    assert [line.stop for line in plain] == [
        Stop("wifi.stop", {"runId": WIFI_RUN}), Stop("wifi.stop", {"runId": OTHER_RUN}),
        Stop("ble.stopSurvey", {"runId": "20261227-104733-cd34"}), None]
    odd, = _tasks(rows[0], surveys={WIFI_RUN + "\nprivate": "wifi"}, details=True).value
    assert odd.label == "Wi-Fi survey"


def test_two_boards_keep_their_names_in_a_partial_list(caplog):
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    rows = (TrackedWork("private", True, "backup", "COM5"),
            TrackedWork("private", True, "flash", "COM12"),
            TrackedWork("private", False, "scan", "private"))
    failed = Mock(side_effect=OSError("private"))
    status = snapshot(Sources(lambda: None, work=lambda: rows, surveys=failed, images=failed,
                              stoppable=lambda: {"COM12": "1234abcd"}), details=True)
    assert not status.jobs.complete
    assert [(line.label, line.stop and line.stop.request) for line in status.jobs.value] == [
        ("Backup of COM5", None), ("Firmware flash on COM12", {"port": "COM12", "work": "1234abcd"}),
        ("Scan", None)]
    assert "private" not in str(status)


def test_readers_with_and_without_detail_share_one_revision():
    from src.ui.web.server_lifecycle import TrackedWork
    from src.ui.web.workspace.kit.status import Sources, snapshot

    rows = [TrackedWork("private", True, "backup", "COM5"),
            TrackedWork("qFlipper erase", True, "erase", "the Flipper over USB")]
    sources = Sources(lambda: None, work=lambda: rows)
    seen = [snapshot(sources, details=details, home=not details) for details in (True, False) * 3]
    assert {status.revision for status in seen} == {1}
    assert [line.label for line in seen[-1].jobs.value] == ["Backup", "qFlipper erase"]
    rows[0] = TrackedWork("private", True, "backup", "COM6")
    assert snapshot(sources, details=True).revision == 2


def test_stop_all_receipts_keep_their_words():
    from src.ui.web.workspace.kit.status import JOB_LABELS

    assert {kind: JOB_LABELS[kind] for kind in (
        "handheld_logs", "macro", "drive", "boards", "sdr", "listen", "aircraft", "capture_library", "lora",
        "lora_sender", "hostradio", "host_ble", "deepscan", "scanners", "alert_watch", "recon",
        "finder", "uploads", "qm_hub", "live_capture", "audio", "image", "work")} == {
        "handheld_logs": "the handheld log link",
        "macro": "the macro being played", "drive": "the Drive session",
        "boards": "the boards' feed to Drive", "sdr": "the SDR jobs", "listen": "Listen",
        "aircraft": "the aircraft receiver", "capture_library": "the aircraft recording",
        "lora": "LoRa listening", "lora_sender": "the LoRa message being sent",
        "hostradio": "this computer's radios", "host_ble": "this computer's Bluetooth LE scan",
        "deepscan": "the deep scan", "scanners": "the scanner nodes",
        "alert_watch": "the Drive alert watch", "recon": "the field survey",
        "finder": "the signal finder", "uploads": "the upload queue",
        "qm_hub": "the partner session", "live_capture": "the live capture",
        "audio": "Audio recording", "image": "OS image", "work": "Background work"}


def test_every_task_page_is_in_the_catalogue():
    import json

    from src.ui.web.workspace.kit.status import JOB_WORDS

    routes = json.loads((ROOT / "src/ui/web/workspace/kit/routes.json").read_text(encoding="utf-8"))
    pages = {page["slug"] for stage in routes["stages"] for page in stage["pages"]}
    assert {words.page for words in JOB_WORDS.values()} - {None} <= pages


def test_only_the_operator_reads_which_board_and_which_run():
    from src.ui.web.server_lifecycle import TrackedWork

    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        sources = app.extensions["cc_workspace_status"]
        sources.surveys = lambda: {WIFI_RUN: "wifi"}
        sources.work = lambda: (TrackedWork("private", True, "backup", "COM5"),
                                TrackedWork("private", False, "scan", "private"))
        labels = lambda reply: [row["label"] for row in reply["jobs"]["value"]]  # noqa: E731
        plain = ["Backup", "Wi-Fi survey"]
        local = client.get(PATH).json
        assert labels(local) == ["Backup of COM5", "Wi-Fi survey " + WIFI_RUN]
        remote = client.get(PATH, headers={"Forwarded": "for=192.0.2.1"})
        assert labels(remote.json) == plain
        assert all(row["stop"] is None for row in remote.json["jobs"]["value"])
        assert b"COM5" not in remote.data and WIFI_RUN.encode() not in remote.data
        assert remote.json["revision"] == local["revision"]

        socket = app.extensions["socketio"]
        peer = socket.test_client(app, flask_test_client=client,
                                  auth={"csrf": headers["X-CSRF-Token"]})
        socket.start_background_task = Mock()
        peer.emit("watch_workspace_status")
        assert labels(peer.get_received()[0]["args"][0]) == [
            "Backup of COM5", "Wi-Fi survey " + WIFI_RUN]
        watch, = socket.start_background_task.call_args.args
        app.extensions["cc_field"].local_only = False
        watch(wait=Mock(side_effect=[False, True]))
        pushed = peer.get_received()[0]["args"][0]
        assert not pushed["operator"] and labels(pushed) == plain
        assert "COM5" not in str(pushed) and WIFI_RUN not in str(pushed)
        assert labels(client.get(PATH).json) == plain
        peer.disconnect()


@pytest.mark.parametrize("source", ["work", "log"])
def test_a_gate_that_locks_during_a_read_withholds_what_was_read(monkeypatch, source):
    from src.ui.web import gate_api
    from src.ui.web.server_lifecycle import TrackedWork

    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        sources = app.extensions["cc_workspace_status"]
        opened = gate_api.state()
        gate = Mock(return_value=opened)
        monkeypatch.setattr(gate_api, "state", gate)
        reads = dict(work=(TrackedWork("private", True, "backup", "COM5"),
                           TrackedWork("private", False, "scan", "private")),
                     log=("private line",))
        sources.surveys = lambda: {WIFI_RUN: "wifi"}
        sources.stoppable = lambda: {"COM5": "1234abcd"}
        for name, value in reads.items():
            setattr(sources, name, Mock(return_value=value))
        socket = app.extensions["socketio"]
        socket.start_background_task = Mock()
        peer = socket.test_client(app, flask_test_client=client,
                                  auth={"csrf": headers["X-CSRF-Token"]})
        peer.emit("watch_workspace_status")
        before = peer.get_received()[0]["args"][0]
        assert before["operator"] and [row["stop"] for row in before["jobs"]["value"]] == [
            {"id": "firmware-jobs.stop", "request": {"port": "COM5", "work": "1234abcd"}},
            {"id": "wifi.stop", "request": {"runId": WIFI_RUN}}]
        watch, = socket.start_background_task.call_args.args

        def lock():
            gate.return_value = {**opened, "locked": True}
            return reads[source]

        getattr(sources, source).side_effect = lock
        got = client.get(PATH).json
        gate.return_value = opened
        watch(wait=Mock(side_effect=[False, True]))
        pushed = peer.get_received()[0]["args"][0]
        for reply in (got, pushed):
            assert reply["operator"] is False
            assert [(row["label"], row["stop"]) for row in reply["jobs"]["value"]] == [
                ("Backup", None), ("Wi-Fi survey", None)]
            assert reply["log"]["value"] is None and reply["alerts"]["value"] is None
            for private in ("COM5", WIFI_RUN, "1234abcd", "private"):
                assert private not in str(reply)
        peer.disconnect()


@pytest.mark.parametrize("route, data, kind, title", [
    ("/api/crack/run", {"capture_key": "saved"}, "crack", "Password recovery"),
    ("/api/crack/file", {}, "crack", "Password recovery"),
    ("/api/crack/enable-bundled/async", {"pack": "ac"}, "tool-enable", "Bundled tool setup"),
    ("/api/crack/install-tool/async", {"tool": "aircrack-ng"}, "tool-install", "Tool installation"),
])
def test_cracks_and_tool_jobs_say_what_they_are_from_the_start(monkeypatch, tmp_path, route, data,
                                                             kind, title):
    from functools import partial
    from types import SimpleNamespace

    from src.core import crack_pipeline, tool_bundle, tool_installer, tool_jobs
    from tests.workspace import test_dispatch

    words = tmp_path / "private.txt"
    words.write_text("private\n", encoding="utf-8")
    kept, left = [], Mock()
    monkeypatch.setattr(crack_pipeline, "validate_crack_input", lambda *_args: None)
    monkeypatch.setattr(crack_pipeline, "hashline_from_capture", lambda _record: "private")
    monkeypatch.setattr(crack_pipeline, "write_hc22000", lambda *_args: None)
    monkeypatch.setattr(tool_bundle, "list_packs",
                        lambda: [SimpleNamespace(name="ac", tool="private")])
    monkeypatch.setattr(tool_bundle, "acquire_destination", lambda dest: dest)
    monkeypatch.setattr(tool_bundle, "release_destination", left)
    monkeypatch.setattr(tool_installer, "installable_tools", lambda: ["aircrack-ng"])
    monkeypatch.setattr(tool_installer, "spec_for",
                        lambda _tool: Mock(tool="private", archive="zip"))

    def start(_registry, _tool, _dest, _owner, _worker, *, on_finish, ownership):
        ownership.registered = True
        kept.append(on_finish)
        return "0" * 32

    monkeypatch.setattr(tool_jobs.JobRegistry, "start", start)
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *_args, **_options:
                        crack_pipeline.CrackResult(detail="stopped"))
    record = Mock(ssid="private", bssid="private")
    monkeypatch.setattr(test_dispatch, "create_app", partial(
        test_dispatch.create_app, capture_store=Mock(get=lambda _key: record)))
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        socket = app.extensions["socketio"]
        monkeypatch.setattr(socket, "start_background_task", kept.append)
        work = app.extensions["cc_runtime_work"]
        reply = client.post(route, headers=headers,
                            json={"consent": True, "path": str(words), "wordlist": str(words), **data})
        assert reply.status_code == 202, reply.json
        entries, shown = work.snapshot(), client.get(PATH)
        # The app's close waits for what is still reserved, so it ends before anything is asserted.
        end, = kept
        end()
        assert work.snapshot() == ()
        entry, = entries
        assert (entry.kind, entry.must_finish, entry.relation) == (kind, False, "on")
        assert entry.label == {"crack": "crack", "tool-enable": "private enable",
                               "tool-install": "private install"}[kind]
        line, = shown.json["jobs"]["value"]
        assert line == {"kind": kind, "label": title, "must_finish": False, "progress": None,
                        "stop": None, "page": "recovery"}
        assert b"private" not in shown.data
        assert left.call_count == (1 if kind.startswith("tool-") else 0)
