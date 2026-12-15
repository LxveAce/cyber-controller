"""Signed-in requests to a network listener with a stand-in engine."""
from unittest.mock import Mock

import pytest

from src.core.recon.nmap_command import PROFILES
from tests import test_web_recon_api as routes

_creds, settings = routes._creds, routes.settings
REMOTE = {"REMOTE_ADDR": "198.51.100.7"}
SCAN = {"engine": "nmap", "targets": "192.0.2.1"}


@pytest.fixture
def rig(tmp_path, settings):
    app = routes.Rig(tmp_path, local=False)
    yield app
    app.engine.release.set()
    app.close()


@pytest.mark.parametrize("command", ["", "nmap", *(" ".join(p.args) for p in PROFILES)])
def test_a_network_session_can_preview_and_start_an_unchanged_profile_or_no_options(rig, command):
    body = {**SCAN, "command": command}
    preview = rig.post("/api/recon/check", body, environ_overrides=REMOTE)
    assert preview.status_code == 200
    started = rig.post("/api/recon/scans", {**body, "confirm": True}, environ_overrides=REMOTE)
    assert started.status_code == 202
    args = [] if command in ("", "nmap") else command.split()
    assert rig.first_call()["command"].args == (*args, SCAN["targets"])
    rig.finish(started.get_json()["scan"]["id"])


@pytest.mark.parametrize("command", [
    "-iL private.txt", "-sn -iL private.txt", "-p- -sT", "-sn -sn", "-sv",
    "--script-args private.txt",
])
def test_a_network_command_of_ones_own_is_refused_before_preview_or_lookup(rig, monkeypatch, command):
    lookup = Mock(return_value=None)
    monkeypatch.setattr(rig.service, "nmap", lookup)
    body = {**SCAN, "command": command}
    for path, sent in (("check", body), ("scans", body), ("scans", {**body, "confirm": True})):
        response = rig.post(f"/api/recon/{path}", sent, environ_overrides=REMOTE)
        assert response.status_code == 403
        refusal = response.get_json()
        assert (refusal["error"], refusal["field"]) == ("not_here", "command")
        assert "this computer" in refusal["message"] and "profile" in refusal["message"]
        assert "argv" not in refusal and b"private.txt" not in response.data
    lookup.assert_not_called()
    assert rig.engine.calls == []
    assert rig.service.list() == []
    assert "recon_start" not in rig.audit.actions()


def test_a_local_request_can_still_use_a_custom_command_on_a_network_listener(rig):
    body = {**SCAN, "command": "-iL private.txt"}
    assert rig.post("/api/recon/check", body).status_code == 200
    scan = rig.start({**body, "confirm": True})["scan"]
    assert rig.first_call()["command"].args == ("-iL", "private.txt", SCAN["targets"])
    rig.finish(scan["id"])


def test_only_the_original_xml_requires_a_local_request(rig):
    data = routes.ONE_HOST_XML.replace(b"nmap -sn", b"nmap --script-args test=synthetic-marker")
    assert b"synthetic-marker" in data
    scan_id = routes.upload(rig, data).get_json()["scan"]["id"]
    export = f"/api/recon/scans/{scan_id}/export?format="

    for method, headers in (("GET", {}), ("GET", {"Range": "bytes=0-9999"}), ("HEAD", {})):
        response = rig.client.open(export + "xml", method=method, headers=headers,
                                   environ_overrides=REMOTE)
        assert response.status_code == 403
        assert b"synthetic-marker" not in response.data
        if method == "GET":
            assert response.get_json()["error"] == "not_here"
            assert "this computer" in response.get_json()["message"]

    with rig.get(export + "xml") as original:
        assert original.status_code == 200 and original.data == data
        assert original.cache_control.no_store

    for kind in ("json", "csv"):
        remote = rig.client.get(export + kind, environ_overrides=REMOTE)
        assert remote.status_code == 200 and remote.data == rig.get(export + kind).data
        assert b"10.0.0.5" in remote.data and b"synthetic-marker" not in remote.data
        assert remote.cache_control.no_store
