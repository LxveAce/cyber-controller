"""The Rayhunter routes act only on a device address on a local network. An address of this
computer, of nowhere, of a group, or on the internet is refused with its reason before
anything is fetched or any installer is started."""
from __future__ import annotations

import pytest

from src.core import rayhunter_monitor
from src.core.backends import adb_backend
from tests.test_web_send_gate import _creds, rig, settings  # noqa: F401

REFUSED = {
    "127.0.0.1": "this computer",
    "0.0.0.0": "no address",
    "224.0.0.1": "a group",
    "8.8.8.8": "not on a local network",
    "192.0.2.1": "not on a local network",
    "192.168.1.01": "IPv4",
    "orbic.local": "IPv4",
}
ACCEPTED = ["192.168.1.1", "10.20.30.40", "172.16.0.9", "169.254.10.1"]


@pytest.fixture
def web(rig, monkeypatch):  # noqa: F811
    fetched, installed = [], []

    def get(url, **_kwargs):
        fetched.append(url)
        raise OSError("no network in a test")
    monkeypatch.setattr(adb_backend.requests, "get", get)
    monkeypatch.setattr(adb_backend, "install_orbic_network",
                        lambda *a, **k: installed.append(k.get("admin_ip")))
    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    monkeypatch.setattr(adb_backend, "find_installer", lambda: None)
    rig.start()
    rig.fetched, rig.installed = fetched, installed
    return rig


@pytest.mark.parametrize("address", REFUSED)
@pytest.mark.parametrize("route", ["/api/rayhunter", "/api/rayhunter/snapshot",
                                   "/api/rayhunter/report", "/api/rayhunter/export"])
def test_a_read_route_refuses_an_address_that_is_not_a_local_device(web, route, address):
    answer = web.client.get(route, query_string={"admin_ip": address, "name": "1700000000"})

    assert answer.status_code == 400
    assert REFUSED[address] in answer.get_json()["error"]
    assert web.fetched == []


@pytest.mark.parametrize("address", REFUSED)
def test_the_install_refuses_an_address_that_is_not_a_local_device(web, address):
    answer = web.post("/api/rayhunter/install",
                      {"admin_password": "a-password-of-a-test", "admin_ip": address})

    assert answer.status_code == 400
    assert REFUSED[address] in answer.get_json()["error"]
    assert web.installed == []


@pytest.mark.parametrize("address", ACCEPTED)
def test_a_local_device_address_is_accepted(address):
    assert rayhunter_monitor.address_refusal(address) is None


def test_the_fetch_itself_refuses_this_computer():
    asked = []
    assert rayhunter_monitor.fetch_json("127.0.0.1", "/api/system-stats",
                                        getter=lambda url, **k: asked.append(url)) is None
    assert asked == []
