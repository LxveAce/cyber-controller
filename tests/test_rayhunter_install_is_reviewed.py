"""The older page's install answers to the same gate as the workspace panel. No tool is started."""
from __future__ import annotations

from base64 import b64encode

import pytest

from src.core import tool_process
from src.core.backends import adb_backend
from src.ui.web import gate_api
from tests.support.orbic import CLEAR, ORBIC, ROUTE, confirmed, stand_in
from tests.test_web_send_gate import HDR, _creds, rig, settings  # noqa: F401

PASSWORD = "Pass word/42+x"
BODY = {"admin_password": PASSWORD, "admin_ip": "192.168.1.1"}


@pytest.fixture
def orbic(rig, monkeypatch):  # noqa: F811
    stand_in(monkeypatch)
    started, provisioned = [], []
    monkeypatch.setattr(adb_backend, "find_installer", lambda: "C:/tools/installer.exe")
    monkeypatch.setattr(adb_backend, "provision_installer", lambda on_line: provisioned.append(1))
    monkeypatch.setattr(tool_process, "run",
                        lambda argv, on_line, **how: started.append(list(argv)) or 0)
    rig.start(host_shell_loopback=True)
    rig.started, rig.provisioned = started, provisioned
    return rig


def test_only_an_operator_at_this_computer_installs(orbic, monkeypatch):
    away = orbic.client.post(ROUTE, json=BODY, headers=HDR,
                             environ_base={"REMOTE_ADDR": "192.168.1.77"})
    assert away.status_code == 403
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: False)
    locked = orbic.post(ROUTE, BODY)
    assert locked.status_code == 403
    assert orbic.started == orbic.provisioned == []
    assert "rayhunter_install" not in orbic.audit.actions()


def test_an_install_waits_for_the_review_it_confirms(orbic, monkeypatch):
    asked = orbic.post(ROUTE, BODY)
    review = asked.get_json()
    assert asked.status_code == 428 and PASSWORD not in str(review)
    for words in ("RC400L", "192.168.1.1", ORBIC.mac, "Wi-Fi", "restarts it", "process argument"):
        assert words in review["review"]
    for wrong in (True, "", "0" * 64, ["x"]):
        assert orbic.post(ROUTE, {**BODY, "confirm": wrong}).status_code == 428
    assert orbic.started == [] and "rayhunter_install" not in orbic.audit.actions()

    done = orbic.post(ROUTE, {**BODY, "confirm": review["confirm"]})
    assert done.status_code == 200 and done.get_json()["ok"] and len(orbic.started) == 1

    monkeypatch.setattr(adb_backend, "orbic_device",
                        lambda address: ORBIC._replace(mac="02:00:00:00:00:02"), raising=False)
    moved = orbic.post(ROUTE, {**BODY, "confirm": review["confirm"]})
    assert moved.status_code == 428 and len(orbic.started) == 1
    monkeypatch.setattr(adb_backend, "orbic_device", lambda address: None, raising=False)
    gone = orbic.post(ROUTE, BODY)
    assert gone.status_code == 409 and "192.168.1.1" in gone.get_json()["error"]
    monkeypatch.setattr(adb_backend.platform, "system", lambda: "Darwin")
    assert "rayhunter's own installer" in orbic.post(ROUTE, BODY).get_json()["error"]


@pytest.mark.parametrize("body", [b"", b"[" * 50_000, b"{", b"null", b"[]", b'"192.168.1.1"'],
                         ids=["none", "too deep", "cut off", "null", "a list", "text"])
def test_a_body_that_is_no_object_is_refused_before_the_network_is_read(orbic, monkeypatch, body):
    looked = []
    for name in ("orbic_networks", "orbic_device", "find_installer"):
        monkeypatch.setattr(adb_backend, name, lambda *args, name=name: looked.append(name))

    answer = orbic.client.post(ROUTE, data=body, content_type="application/json", headers=HDR)

    assert answer.status_code == 400 and "did not start" in answer.get_json()["error"]
    assert looked == orbic.started == orbic.provisioned == []


def test_a_review_is_asked_for_with_an_empty_object(orbic):
    """The older page asks so, before the password is needed."""
    asked = orbic.post(ROUTE, {})
    assert asked.status_code == 428 and ORBIC.mac in asked.get_json()["review"]


def test_a_device_changed_during_the_download_gets_no_password(orbic, monkeypatch):
    here = {"installer": None, "device": ORBIC}
    monkeypatch.setattr(adb_backend, "find_installer", lambda: here["installer"])
    monkeypatch.setattr(adb_backend, "orbic_device", lambda address: here["device"], raising=False)

    def download(on_line):
        here.update(installer="C:/tools/new.exe", device=ORBIC._replace(adapter="Ethernet"))
        return here["installer"]

    monkeypatch.setattr(adb_backend, "provision_installer", download)
    answer = confirmed(orbic.post, BODY)
    assert answer.status_code == 409 and "did not start" in answer.get_json()["error"]
    assert orbic.started == []
    assert orbic.app.extensions["cc_runtime_work"].snapshot() == ()


def test_the_answer_never_holds_the_password(orbic, monkeypatch):
    def run(argv, on_line, *, echo, **how):
        on_line(tool_process.CommandEcho(echo))
        for line in ("Connecting", f"login {PASSWORD}", PASSWORD.upper(), "x Pass%20word%2F42%2Bx",
                     b64encode(PASSWORD.encode()).decode(),
                     b64encode(f"admin:{PASSWORD}".encode()).decode(), "Rebooting"):
            on_line(line)
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    log = confirmed(orbic.post, BODY).get_json()["log"]
    assert log[0].startswith("$ ") and "--admin-password ***" in log[0]
    assert log[1:] == ["Connecting", "Rebooting"]
    assert PASSWORD not in str(orbic.audit.records)


def test_a_conflict_is_reviewed_and_still_reported(orbic, monkeypatch):
    both = dict(CLEAR, conflict=True, orbic_iface="Remote NDIS Device", other_ifaces=["Home Ethernet"])
    monkeypatch.setattr(adb_backend, "orbic_networks", lambda address: both)
    assert "Conflict. Home Ethernet" in orbic.post(ROUTE, BODY).get_json()["review"]
    body = confirmed(orbic.post, BODY).get_json()
    assert body["conflict"] == both and body["log"][0].startswith("[warn] ")


def test_adapters_listed_in_another_order_are_no_change(orbic, monkeypatch):
    names = ["Wi-Fi", "Home Ethernet"]

    def networks(address):
        names.reverse()
        return dict(CLEAR, other_ifaces=list(names))

    monkeypatch.setattr(adb_backend, "orbic_networks", networks)
    assert confirmed(orbic.post, BODY).status_code == 200 and len(orbic.started) == 1
