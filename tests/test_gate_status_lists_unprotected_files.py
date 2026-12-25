"""The gate's state says how many of the app's files could not be made owner-only. A request
made at this computer also reads what each one is and why; no path is shown to anyone."""
from __future__ import annotations

import pytest

from src.security import win_acl
from tests.support.gate_home import GateHome
from tests.test_web_gate_api import app_for


@pytest.fixture
def rig(tmp_path, monkeypatch):
    home = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setattr(win_acl, "_unprotected", {
        str(home.gate_file): "icacls refused to change the permissions",
        str(home.state / "vault.hdr.json"): "the file was not there to protect",
        str(home.state / "notes.bin"): "the owner-only ACL was not applied",
    })
    return app_for(home, monkeypatch), home


def test_a_request_made_here_reads_each_files_kind_and_reason(rig):
    web, home = rig

    answer = web.client.get("/api/gate-status", headers={"Host": "localhost"})

    shown = answer.get_json()["unprotected_files"]
    assert shown["count"] == 3
    assert sorted(shown["files"], key=lambda f: f["kind"]) == [
        {"kind": "another file of the app", "reason": "the owner-only ACL was not applied"},
        {"kind": "the access gate's settings",
         "reason": "icacls refused to change the permissions"},
        {"kind": "the vault header", "reason": "the file was not there to protect"},
    ]
    assert str(home.state) not in answer.get_data(as_text=True)


def test_a_request_from_the_network_reads_only_the_count(rig):
    web, home = rig

    answer = web.client.get("/api/gate-status", environ_base={"REMOTE_ADDR": "192.168.4.66"})

    assert answer.get_json()["unprotected_files"] == {"count": 3}
    assert str(home.state) not in answer.get_data(as_text=True)


def test_nothing_unprotected_reads_as_none(rig, monkeypatch):
    web, _home = rig
    monkeypatch.setattr(win_acl, "_unprotected", {})

    shown = web.client.get("/api/gate-status", headers={"Host": "localhost"}).get_json()

    assert shown["unprotected_files"] == {"count": 0, "files": []}
