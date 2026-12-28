from contextlib import nullcontext
from functools import wraps
from unittest.mock import Mock

import pytest
from flask import Flask, request

from src.config import settings
from src.core.field.codec import Page
from src.core.field.sdr import Receiver
from src.core.sdr import calibration, discovery, programs, runner, service, spectrum
from src.ui.web import sdr_api
from src.ui.web.field_wiring import FieldContext

STICK = Receiver("rtlsdr:abc", "rtlsdr", 0, "abc", "RTL", "", "Stick", None, None, None, None)


@pytest.fixture
def radio(monkeypatch, tmp_path):
    def require(header, status):
        def decorate(view):
            @wraps(view)
            def wrapped(**kwargs):
                if not request.headers.get(header):
                    return {}, status
                return view(**kwargs)
            return wrapped
        return decorate

    store = Mock(spec=service.JobStore)
    store.load.return_value = []
    monkeypatch.setattr(service, "JobStore", lambda root: store)
    monkeypatch.setattr(service.install, "sdr_dir", lambda: tmp_path)
    ctx = FieldContext(
        requires_auth=require("Signed-In", 401), requires_csrf=require("X-CSRF-Token", 403),
        requires_csrf_header=Mock(), limited=Mock(), starting=lambda: nullcontext(True),
        audit=Mock(), local_only=True, behind_proxy=False, load_settings=lambda: {},
        patch_settings=Mock(), device_manager=None, event_bus=None, ingestor=None,
        gps_tracker=None, health=Mock(), vault=Mock(), work_dispatch=Mock(), app_version="test",
    )
    monkeypatch.setattr(programs, "find", lambda name: programs.ProgramInfo(name, name, "help"))
    monkeypatch.setattr(discovery, "list_receivers", lambda: [STICK])
    monkeypatch.setattr(calibration, "applied_ppm", lambda key: 0)
    app = Flask(__name__)
    app.testing = True
    sdr_api.register(app, ctx)
    client = app.test_client()
    client.environ_base.update(HTTP_SIGNED_IN="yes", HTTP_X_CSRF_TOKEN="yes")
    return client, ctx, ctx.service("receiver_owner"), store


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


def test_changing_or_clearing_a_program_keeps_the_other_paths(radio, monkeypatch, data_root):
    client, ctx, _, _ = radio
    ctx.patch_settings = settings.patch_settings
    ctx.load_settings = settings.load_settings
    monkeypatch.setattr(programs, "verify", lambda path, name: programs.ProgramInfo(name, path, ""))
    for name, path in [("rtl_test", "/first"), ("rtl_power", "/second"), ("rtl_power", "")]:
        result = client.post("/api/sdr/programs", json={"name": name, "path": path})
        assert result.status_code == 200
        paths = settings.load_settings()["sdr"]["program_paths"]
        assert paths["rtl_test"] == "/first"
        assert paths[name] == path


def test_program_save_keeps_a_path_added_just_before_commit(radio, data_root):
    client, ctx, _, _ = radio
    ctx.load_settings = settings.load_settings

    def interleaved(changes):
        settings.patch_map_entry("sdr", "program_paths", "rtl_test", "/first")
        return settings.patch_settings(changes)

    ctx.patch_settings = interleaved
    result = client.post("/api/sdr/programs", json={"name": "rtl_power", "path": ""})
    assert result.status_code == 200
    assert settings.load_settings()["sdr"]["program_paths"] == {"rtl_test": "/first", "rtl_power": ""}


def test_correction_is_a_separate_choice_on_an_idle_receiver(radio, monkeypatch):
    client, _, owner, _ = radio
    path = "/api/sdr/receivers/" + STICK.id
    apply = Mock()
    monkeypatch.setattr(calibration, "apply", apply)
    monkeypatch.setattr(calibration, "measure", lambda key, **kw: {
        "ok": True, "ppm_applied": 0, "ppm_pending": -4, "readings": 6, "detail": "Stable."})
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


def test_legacy_completion_does_not_resolve_services_under_settings_lock(radio, monkeypatch):
    client, ctx, owner, _ = radio
    service = ctx.service

    def resolve(name):
        assert not settings._WRITE_LOCK._is_owned()
        return service(name)

    monkeypatch.setattr(ctx, "service", resolve)
    monkeypatch.setattr(calibration, "measure", lambda *a, **kw: {
        "ok": False, "detail": "Short.", "ppm_pending": None})
    assert client.post("/api/sdr/receivers/" + STICK.id + "/calibrate").status_code == 200
    assert owner.owner_of(STICK.id) is None


def test_decoder_job_pages_and_export(radio):
    client, _, _, store = radio
    store.records.return_value = Page([{"seq": 1}], 1, 0)
    store.export.return_value = iter([b"seq\n", b"1\n"])
    path = "/api/sdr/jobs"
    result = client.post(path, json={"decoder": "rtl_433", "receiver_id": STICK.id})
    assert result.status_code == 202 and result.json == client.get(path).json["rows"][0]
    job = store.create.call_args.args[0]
    path += "/" + job.id
    assert client.get(path + "/records?cursor=-1").status_code == 400
    assert client.get(path + "/records?limit=999").json["next_cursor"] == 1
    store.records.assert_called_once_with(job, 0, 500)
    assert client.get(path + "/export?format=csv").data == b"seq\n1\n"
    assert client.delete(path).status_code == 409
    store.delete.assert_not_called()


@pytest.mark.parametrize("released", [False, True])
def test_decoder_uses_saved_correction_and_protects_busy_jobs(radio, monkeypatch, released):
    client, ctx, owner, store = radio
    monkeypatch.setattr(calibration, "applied_ppm", lambda key: -7)
    run = Mock(return_value=runner.EndInfo(1, released, False, "Decoder failed", 0))
    monkeypatch.setattr(runner, "run_program", run)
    path = "/api/sdr/jobs"
    job = client.post(path, json={"decoder": "rtl_433", "receiver_id": STICK.id}).json
    ctx.work_dispatch.call_args.args[1]()
    argv = run.call_args.args[0]
    assert argv[argv.index("-p") + 1] == "-7"
    url = path + "/" + job["id"]
    assert client.get(url).json["state"] == "failed"
    assert client.delete(url, headers={"X-CSRF-Token": ""}).status_code == 403
    store.delete.assert_not_called()
    if not released:
        assert owner.owner_of(STICK.id) == job["id"]
        assert client.delete(url).status_code == 409
        store.delete.assert_not_called()
        return
    assert client.get("/api/sdr/state").json["can_delete"]
    assert client.delete(url).json == {"deleted": True}
    assert client.get(path).json["rows"] == []
    assert client.delete(url).status_code == 404
    store.delete.assert_called_once_with(job["id"])
    ctx.audit.assert_called_with("sdr_delete")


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
