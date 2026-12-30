from contextlib import nullcontext
from functools import wraps
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, request

from src.core.sdr.audio import TuneResult
from src.ui.web import sdr_listen_api as api

LISTEN = "/api/sdr/listen"
LIBRARY = "/api/sdr/recordings"
START = dict(receiver_id="rtlsdr:index0", freq_hz=118000000, mode="am", acknowledged=True)


def guard(header, status):
    def decorate(view):
        @wraps(view)
        def wrapped(**kwargs):
            if header not in request.headers:
                return {}, status
            return view(**kwargs)
        return wrapped
    return decorate


@pytest.fixture
def panel():
    app = Flask(__name__)
    app.testing = True
    service = Mock()
    service.start.return_value = "job"
    ctx = SimpleNamespace(
        admit=lambda: service.stopped,
        requires_auth=guard("X-Signed-In", 401), requires_csrf=guard("X-CSRF-Token", 403),
        service={"listen": service}.get, local_only=True, behind_proxy=False,
        load_settings=dict, starting=lambda: nullcontext(True),
    )
    api.register(app, ctx)
    client = app.test_client()
    client.environ_base.update(HTTP_X_SIGNED_IN="yes", HTTP_X_CSRF_TOKEN="yes")
    return client, service, ctx


def test_start_checks_access_notice_and_receiver(panel):
    client, service, ctx = panel
    assert client.application.test_client().post(LISTEN, json=START).status_code == 401
    assert client.application.test_client().post(
        LISTEN, headers={"X-Signed-In": "yes"}, json=START).status_code == 403
    assert client.post(LISTEN, json=START, headers={"Forwarded": "for=proxy"}).status_code == 403
    assert client.post(LISTEN, json=dict(START, acknowledged=1)).status_code == 403
    assert client.post(LISTEN, json=dict(START, receiver_id="bad")).status_code == 400
    ctx.starting = lambda: nullcontext(False)
    assert client.post(LISTEN, json=START).status_code == 503
    service.start.assert_not_called()


def test_listen_tune_read_and_record(panel):
    client, service, _ = panel
    assert client.post(LISTEN, json=START).json["id"] == "job"
    service.start.assert_called_once_with("rtlsdr:index0", 118000000, "am", 0, "auto",
                                          stopped=service.stopped)
    url = LISTEN + "/job"
    service.tune.return_value = TuneResult("tuned", 118025000, None, "")
    tune = {"freq_hz": 118025000, "squelch": 3, "acknowledged": True}
    assert client.post(url + "/tune", json=tune).status_code == 200
    service.tune.assert_called_once_with("job", 118025000)
    service.set_squelch.assert_called_once_with("job", 3)
    service.pcm.return_value = (b"\xff\x00", 6, 0.5, True)
    assert client.get(url + "/pcm?cursor=3").status_code == 400
    pcm = client.get(url + "/pcm?cursor=4")
    service.pcm.assert_called_once_with("job", 4, 48000)
    assert pcm.data == b"\xff\x00"
    assert [pcm.headers["X-" + key] for key in ("Next-Cursor", "Level", "Gate")] == ["6", "0.5", "1"]
    assert client.post(url + "/record", json={"on": "false"}).status_code == 400
    service.record.return_value = "a" * 32
    started = client.post(url + "/record", json={"on": True, "acknowledged": True})
    assert started.status_code == 200 and started.json["record"] == service.record.return_value
    service.record.assert_called_once_with("job", True, stopped=service.stopped)
    service.status.return_value = {"released": True}
    assert client.post(url + "/stop").status_code == 200
    service.stop.assert_called_once_with("job")


UNACKNOWLEDGED = ({}, {"acknowledged": False}, {"acknowledged": 1}, {"acknowledged": "true"})


@pytest.mark.parametrize("missing", UNACKNOWLEDGED)
def test_every_start_tune_and_recording_without_the_notice_is_refused(panel, missing):
    client, service, _ = panel
    service.status.return_value = dict(freq_hz=118025000, mode="am")
    url = LISTEN + "/job"
    for path, body in (("/tune", {"freq_hz": 118050000}),
                       ("/tune", {"freq_hz": 118050000, "squelch": 2}),
                       ("/record", {"on": True})):
        reply = client.post(url + path, json=body | missing)
        assert reply.status_code == 403, path
        assert reply.json["message"].startswith(
            "Acknowledge the listening and recording notice for 118")
    start = {key: value for key, value in START.items() if key != "acknowledged"} | missing
    refused = client.post(LISTEN, json=start)
    assert refused.status_code == 403
    assert refused.json["message"] == (
        "Acknowledge the listening and recording notice for 118000000 Hz AM first.")
    service.start.assert_not_called()
    service.tune.assert_not_called()
    service.set_squelch.assert_not_called()
    service.record.assert_not_called()


def test_squelch_and_finishing_a_recording_need_no_notice(panel):
    client, service, _ = panel
    url = LISTEN + "/job"
    assert client.post(url + "/tune", json={"squelch": 4}).status_code == 200
    service.set_squelch.assert_called_once_with("job", 4)
    assert client.post(url + "/record", json={"on": False}).status_code == 200
    service.record.assert_called_once_with("job", False)
    service.status.return_value = {"released": True}
    assert client.post(url + "/stop").status_code == 200


def test_dial_wraps_presets_and_keeps_exact_thirds(panel):
    client, _, _ = panel

    def step(hz, band, direction, spacing=0):
        query = dict(freq_hz=hz, band=band, direction=direction, step_hz=spacing)
        return client.get(LISTEN + "/state", query_string=query).json["freq_hz"]

    assert step(87900001, "fm", -1) == 107900000
    assert step(118008333, "air", 1, 8333) == 118016667
    assert step(24000000, "", -1, 5000) == 24000000
    frs = next(p for p in api.bands.presets("US") if p["key"] == "frs")
    assert step(frs["channels_hz"][0], "frs", -1) == frs["channels_hz"][-1]


def test_recording_access_requires_a_finished_file_and_confirmation(panel, monkeypatch, tmp_path):
    client, _, _ = panel
    monkeypatch.setattr(api.recordings, "list", lambda: [{"name": "one.wav"}, {"name": "two.wav"}])
    monkeypatch.setattr(api.install, "sdr_dir", lambda: tmp_path)
    monkeypatch.setattr(api.recordings, "validate", lambda path: {"valid": True})
    remove = Mock()
    monkeypatch.setattr(api.files, "remove_file", remove)
    assert client.get(LIBRARY + "?cursor=1&limit=1").json["rows"] == [{"name": "two.wav"}]
    assert client.get(LIBRARY + "/one.part").status_code == 404
    assert client.delete(LIBRARY + "/one.part", json={"confirm": True}).status_code == 404
    assert client.delete(LIBRARY + "/one.wav", json={"confirm": 1}).status_code == 409
    remove.assert_not_called()
    assert client.delete(LIBRARY + "/one.wav", json={"confirm": True}).status_code == 200
    assert remove.call_args.args == (tmp_path / "recordings" / "one.wav",)
