"""Invalid JSON follows the same rules at the session, token and view boundaries."""

import itertools
import re
from unittest.mock import Mock

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web import app as webapp
from tests.support.web_inputs import web_inputs as web_inputs

# These can start an install, an update, a restart or a close without reading JSON.
_STARTS = {
    "/api/qflipper/install", "/api/firmware-updates", "/api/updates/check",
    "/api/updates/install", "/api/updates/install/restart", "/api/updates/install/go-back",
    "/api/desktop-close/request", "/api/desktop-close/when-safe", "/api/desktop-close/end-now",
    "/api/crack/defender-exclusion",
}

# Views which can act with no fields, or take an empty change.
_OTHER = {
    "POST /api/ruview/config": 200,
    "POST /api/crack/stop": 200,
    "POST /api/settings": 200,
    "POST /api/first-run": 200,
    "DELETE /api/qm/link": 200,
    "POST /api/lora/listen/stop": 200,
    "POST /api/lora/chat/stop": 200,
    "POST /api/ble-observations/clear": 200,
    "POST /api/targets/clear": 200,
    "POST /api/macros/stop": 200,
    # Missing consent, same-origin headers or the current password.
    "POST /api/crack/run": 403,
    "POST /api/crack/file": 403,
    "POST /api/work/maps/interactive": 403,
    "POST /api/web-password": 403,
    # No such object, retained activity log or desktop window.
    "POST /api/recon/scans/<scan_id>/cancel": 404,
    "POST /api/recon/scans/<scan_id>/save": 404,
    "DELETE /api/recon/scans/<scan_id>": 404,
    "DELETE /api/firmware-files/<name>": 404,
    "DELETE /api/downloads/<name>": 404,
    "DELETE /api/backups/<name>": 404,
    "POST /api/activity-log/check": 404,
    "POST /api/activity-log/export": 404,
    "POST /api/activity-log/clear": 404,
    "DELETE /api/activity-log/files/<name>": 404,
    "DELETE /api/logs/<name>": 404,
    "POST /api/crack/job/<job_id>/cancel": 404,
    "DELETE /api/wordlists/<name>": 404,
    "DELETE /api/captures/<path:key>": 404,
    "DELETE /api/alerts/sounds/<name>": 404,
    "DELETE /api/targets/<path:key>": 404,
    "DELETE /api/ble-observations/<observation_id>": 404,
    "PUT /api/macros/<entry_id>": 404,
    "DELETE /api/macros/<entry_id>": 404,
    "POST /api/desktop-close/status": 404,
    "POST /api/desktop-close/dismiss": 404,
    # No server, history, listener or recording to act on.
    "POST /api/ruview/calibration/start": 409,
    "POST /api/ruview/calibration/stop": 409,
    "POST /api/ruview/recording/start": 409,
    "POST /api/ruview/recording/stop": 409,
    "POST /api/ble-history/clear": 409,
    "POST /api/sdr/listen/<id>/stop": 409,
    "POST /api/macros/record/stop": 409,
    "POST /api/sd/write": 409,  # No confirmation.
    "POST /api/sign-out": 409,  # The app's own window has none.
    "POST /api/work/invoke": 409,  # Its own reader reports an invalid command.
    # Turned off, whatever is asked.
    "POST /api/maps/tile-cache": 410,
    # These uploads do not accept JSON.
    "POST /api/firmware-files": 415,
    "POST /api/incidents/import": 415,
    "POST /api/offline-metadata/summarize": 415,
    # The service or storage is unavailable before any fields are needed.
    "DELETE /api/ble-history/segments": 503,
    "POST /api/drive/sessions/<id>/resume": 503,
    "DELETE /api/scanners/nodes/<node_id>": 503,
    "POST /api/qm/import/archive/preview": 503,
    "POST /api/qm/import/archive/commit": 503,
    "POST /api/qm/import/commit": 503,
    "POST /api/sdr/receivers/<receiver_id>/check": 503,
    "POST /api/sdr/receivers/<receiver_id>/calibrate": 503,
    "POST /api/sdr/jobs/<job_id>/stop": 503,
    "DELETE /api/sdr/jobs/<job_id>": 503,
    "POST /api/aircraft/viewer/stop": 503,
    "POST /api/alerts/<id>/dismiss": 503,
    "POST /api/uploads/test": 503,
    "POST /api/uploads/queue": 503,
    "POST /api/uploads/retry": 503,
    "POST /api/uploads/stats/refresh": 503,
    "POST /api/uploads/stats/sign-in": 503,
    "POST /api/uploads/stats/sign-out": 503,
    "POST /api/rules": 503,
    "POST /api/rules/remove": 503,
    "POST /api/rules/toggle": 503,
}


def test_a_deep_body_on_every_changing_route(tmp_path, monkeypatch, web_inputs):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(webapp.app_settings, "patch_settings",
                        lambda change: webapp.app_settings.load_settings())
    devices = DeviceManager()
    monkeypatch.setattr(devices, "scan_ports", devices.list_devices)
    scans = Mock()
    scans.import_xml.side_effect = ValueError("Not XML")
    scans.exists.return_value = False
    scans.save_again.return_value = None
    radio = Mock()
    radio.status.return_value = {}
    radio.stop.return_value = {"ok": True}
    bus = EventBus()
    app, _ = webapp.create_app(
        devices, FlashEngine(), bus, TargetPool(bus), host_shell_loopback=True,
        clock=itertools.count(step=120).__next__, recon=lambda _: scans)
    app.config["WORKSPACE_ENABLED"] = True
    field = app.extensions["cc_field"]
    monkeypatch.setattr(field, "service", {"lora_sender": radio, "lora": radio}.get)
    stranger = app.test_client()
    page = app.test_client()
    with page.session_transaction() as session:
        # The app's own window, so that no sign-out ends this session on the way.
        session.update(authenticated=True, user="admin", csrf="token", desktop=True,
                       cred_gen=app.extensions["cc_web_credentials"].generation)

    def unintended(*args, **kwargs):
        raise AssertionError("Unexpected external operation")

    monkeypatch.setattr("subprocess.Popen", unintended)
    monkeypatch.setattr("socket.socket.connect", unintended)
    errors = []
    asked = set()
    try:
        for rule in app.url_map.iter_rules():
            path = re.sub("<[^>]+>", "missing", rule.rule)
            for method in sorted(rule.methods - {"GET", "HEAD", "OPTIONS"}):
                key = f"{method} {rule.rule}"
                asked.add(key)
                for client, token, expected in (
                    (stranger, False, 401), (page, False, 403),
                    (page, True, _OTHER.get(key, 400)),
                ):
                    if token and rule.rule in _STARTS:
                        continue
                    response = client.open(
                        path, method=method, data=b"[" * 50_000, content_type="application/json",
                        headers={"X-CSRF-Token": "token"} if token else {})
                    if response.status_code != expected:
                        errors.append((method, rule.rule, expected, response.status_code, token))
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
    assert _OTHER.keys() <= asked
    assert not errors
