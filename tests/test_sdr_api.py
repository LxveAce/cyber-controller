from contextlib import nullcontext
from functools import wraps
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, request

from src.core.field.codec import Page
from src.core.field.sdr import DecoderJob, Receiver
from src.core.sdr import calibration, discovery, programs, runner, spectrum
from src.core.sdr.owner import ReceiverOwner
from src.core.sdr.service import SdrService
from src.ui.web import sdr_api


STICK = Receiver("rtlsdr:abc", "rtlsdr", 0, "abc", "RTL", "", "Stick", None, None, None, None)


@pytest.fixture
def radio(monkeypatch):
    def require(header, status):
        def decorate(view):
            @wraps(view)
            def wrapped(**kwargs):
                if not request.headers.get(header):
                    return {}, status
                return view(**kwargs)
            return wrapped
        return decorate

    owner = ReceiverOwner()
    sdr = Mock(spec=SdrService)
    sdr.jobs.return_value = []
    ctx = SimpleNamespace(
        requires_auth=require("Signed-In", 401), requires_csrf=require("X-CSRF-Token", 403),
        service={"sdr": sdr, "receiver_owner": owner}.get, starting=lambda: nullcontext(True),
        audit=Mock(), local_only=True, behind_proxy=False, load_settings=lambda: {},
        patch_settings=Mock(),
    )
    monkeypatch.setattr(discovery, "list_receivers", lambda: [STICK])
    monkeypatch.setattr(calibration, "applied_ppm", lambda key: 0)
    app = Flask(__name__)
    app.testing = True
    sdr_api.register(app, ctx)
    client = app.test_client()
    client.environ_base.update(HTTP_SIGNED_IN="yes", HTTP_X_CSRF_TOKEN="yes")
    return client, ctx, owner, sdr


def test_program_path_requires_local_verified_choice(radio, monkeypatch):
    client, ctx, _, _ = radio
    path = "/api/sdr/programs"
    data = {"name": "rtl_test", "path": "/tools/rtl_test"}
    verify = Mock(return_value=programs.ProgramInfo("rtl_test", data["path"], "help"))
    monkeypatch.setattr(programs, "verify", verify)
    assert client.application.test_client().get("/api/sdr/state").status_code == 401
    assert client.post(path, json=data, headers={"X-CSRF-Token": ""}).status_code == 403
    assert client.post(path, json=data, headers={"Forwarded": "for=localhost"}).status_code == 403
    assert client.post(path, json=dict(data, name="unknown")).status_code == 400
    verify.assert_not_called()
    assert client.post(path, json=data).status_code == 200
    verify.assert_called_once_with(data["path"], "rtl_test")
    ctx.patch_settings.assert_called_once_with({"sdr": {"program_paths": {"rtl_test": data["path"]}}})
    verify.side_effect = ValueError("Not the requested program.")
    assert client.post(path, json=data).status_code == 400
    ctx.patch_settings.assert_called_once()


def test_correction_is_a_separate_choice_on_an_idle_receiver(radio, monkeypatch):
    client, _, owner, _ = radio
    path = "/api/sdr/receivers/" + STICK.id
    apply = Mock()
    monkeypatch.setattr(calibration, "apply", apply)
    monkeypatch.setattr(calibration, "measure", lambda key, **kw: {"ok": True, "ppm_pending": -4})
    claim = owner.claim(STICK.id, "listen")
    assert client.post(path + "/calibrate").status_code == 409
    assert client.get("/api/sdr/receivers").json["rows"][0]["owner"] == "listen"
    owner.release(claim)
    assert client.post(path + "/calibrate").json["ppm_pending"] == -4
    row = client.get("/api/sdr/receivers").json["rows"][0]
    assert (row["ppm_applied"], row["ppm_pending"], row["owner"]) == (0, -4, None)
    assert client.post(path + "/correction", json={"ppm": 201}).status_code == 400
    apply.assert_not_called()
    assert client.post(path + "/correction", json={"ppm": -4}).status_code == 200
    apply.assert_called_once_with(STICK.id, -4)
    assert client.get("/api/sdr/receivers").json["rows"][0]["ppm_pending"] is None


def test_decoder_job_pages_and_export(radio):
    client, _, _, sdr = radio
    job = DecoderJob("one", "rtl_433", STICK.id, {}, "running", 10, None, "", 1, 0, "rtl_433")
    sdr.start.return_value = sdr.job.return_value = job
    sdr.jobs.return_value = [job]
    sdr.records.return_value = Page([{"seq": 1}], 1, 0)
    sdr.export.return_value = iter([b"seq\n", b"1\n"])
    path = "/api/sdr/jobs"
    result = client.post(path, json={"decoder": job.decoder, "receiver_id": STICK.id})
    assert result.status_code == 202 and result.json == client.get(path).json["rows"][0]
    sdr.start.assert_called_once_with(job.decoder, STICK.id, {})
    assert client.get(path + "/one/records?cursor=-1").status_code == 400
    assert client.get(path + "/one/records?limit=999").json["next_cursor"] == 1
    sdr.records.assert_called_once_with("one", 0, 500)
    assert client.get(path + "/one/export?format=csv").data == b"seq\n1\n"
    assert client.delete(path + "/one").status_code == 409


def test_sweep_stops_only_its_claim_and_reads_saved_result(radio, monkeypatch):
    client, _, owner, _ = radio
    other = owner.claim("rtlsdr:other", "another")
    saved = {}

    def run(argv, *, should_cancel, **kwargs):
        key = owner.owner_of(STICK.id)
        active = client.get("/api/sdr/state").json["operations"]
        assert active == [{"id": key, "kind": "spectrum", "receiver_id": STICK.id}]
        assert client.post(f"/api/sdr/jobs/{key}/stop").status_code == 200
        assert should_cancel() and not other.cancel.is_set()
        return runner.EndInfo(1, True, False, "Stopped", 0)

    monkeypatch.setattr(calibration, "select_receiver", lambda key: STICK)
    monkeypatch.setattr(programs, "find", lambda name: programs.ProgramInfo(name, name, "help"))
    monkeypatch.setattr(runner, "run_program", run)
    monkeypatch.setattr(spectrum, "save", lambda result: saved.update({result.id: result}))
    monkeypatch.setattr(spectrum, "load", saved.get)
    data = {"receiver_id": STICK.id, "start_hz": 88000000, "stop_hz": 108000000, "bin_hz": 200000}
    path = "/api/sdr/spectrum"
    assert client.post(path, json=dict(data, seconds=9)).status_code == 400
    result = client.post(path, json=data).json
    assert result["empty_reason"] and not result["rows"]
    assert owner.owner_of(STICK.id) is None
    assert client.get(path + "/" + result["id"]).json == result
    assert client.get(path + "/missing").status_code == 404
