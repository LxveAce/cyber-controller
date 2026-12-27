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
