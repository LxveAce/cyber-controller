"""Replay saved adapter checks through the signed-in Receivers workspace."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.hostradio import deepscan, service, wifi_inventory
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import HOME, blocked

COMMAND = "receivers.listenerStatus"
USB = dict(interface="wifi1", phy="phy1", external=True, type="managed", driver="mt7921u",
           bands=["2.4"], monitor=True, mac="private-address", serial="private-serial")
INTERNAL = dict(USB, interface="wifi0", phy="phy0", external=False)


@contextmanager
def desktop():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(wifi_inventory, "wifi_adapters", blocked),
        patch.object(service, "_owners", ReceiverOwner()),
        patch.object(deepscan, "shutil", SimpleNamespace(which=blocked)),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        host = field._services["hostradio"] = service.build(field)
        deep = field._services["deepscan"] = deepscan.build(field)
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, field=field, host=host, deep=deep)
        assert not host.running() and not deep.running() and not deep.status()["requested"]
        assert not service._owners._claims


def record(desk, *, missing=False, adapters=(USB, INTERNAL)):
    def which(name):
        return None if missing else "/offline/" + name

    with (
        patch.object(wifi_inventory, "wifi_adapters", return_value=list(adapters)),
        patch.object(deepscan, "sys", SimpleNamespace(platform="linux")),
        patch.object(deepscan.shutil, "which", which),
        patch.object(deepscan, "_default_route", return_value=set()),
        patch.object(deepscan, "_capability", return_value=True),
    ):
        response = desk.client.post("/api/hostradio/refresh", headers=desk.headers)
        assert response.status_code == 200, response.json
        assert response.json["count"] == len(adapters)


@pytest.fixture
def desk():
    with desktop() as current:
        _, boot, _ = bootstrap(current.client, HOME)
        registry = current.client.get(COMMANDS).json
        command, = (row for row in registry["commands"] if row["id"] == COMMAND)
        assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
        assert COMMAND not in registry["disabled"] and "fixture" not in boot["capabilities"]
        current.event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                             registryRevision=registry["revision"])
        yield current


def read(desk, role="deep", status=200, **changes):
    event = dict(desk.event, request={"role": role}) | changes
    response = desk.client.post(INVOKE, headers=desk.headers, json=event)
    assert response.status_code == status, response.json
    assert b"private-" not in response.data
    if status == 200:
        return response.json["result"]
    assert response.json["refused"]


def test_same_radio_changes_role_without_starting_a_reader(desk):
    record(desk)
    usb, internal = read(desk)["inputs"]
    assert usb["state"] == "Available"
    assert internal["state"] == "Rejected" and "Built-in" in internal["reason"]
    for job, held, other in (("drive", "sweep", "deep"), ("deepscan", "deep", "sweep")):
        claim = service._owners.claim("phy1", job)
        try:
            assert read(desk, held)["inputs"][0]["state"] == "Held"
            service._owners.cancel_all()
            row = read(desk, other)["inputs"][0]
            assert row["state"] == "Conflict" and job in row["reason"].lower().replace(" ", "")
            assert service._owners.owner_of("phy1") == job
        finally:
            service._owners.release(claim)
    assert read(desk)["inputs"][0]["state"] == "Available"


def test_missing_tools_and_disabled_adapter_have_different_reasons(desk):
    record(desk, missing=True, adapters=[USB, dict(INTERNAL, reason="Wi-Fi radio is off.")])
    row = read(desk)["inputs"][0]
    assert row["state"] == "Rejected" and "tshark is unavailable" in row["reason"]
    result = read(desk, "sweep")
    assert "No local radio service configured" in result["helper"]
    usb, internal = result["inputs"]
    assert usb["state"] == "Available"
    assert internal["state"] == "Rejected" and "radio is off" in internal["reason"]


@pytest.mark.parametrize("other", [
    [], [dict(INTERNAL, phy=USB["phy"])], [dict(INTERNAL, bands=["5"])],
])
def test_only_radio_covering_a_band_cannot_be_spared(desk, other):
    record(desk, adapters=[USB, *other])
    row = read(desk)["inputs"][0]
    assert row["state"] == "Conflict" and "bands" in row["reason"]


def test_helper_failure_is_replayed_without_contacting_it_again(desk):
    def missing():
        raise FileNotFoundError("private-helper")

    helper = SimpleNamespace(describe=missing, sweep=blocked)
    desk.host._backend = service.negotiate(helper)
    helper.describe = blocked
    record(desk)
    result = read(desk, "sweep")
    assert "Local radio service unavailable" in result["helper"]
    assert result["inputs"][0]["state"] == "Available"


def test_saved_reader_counts_and_unconfirmed_release(desk):
    record(desk)
    previous = deepscan._Listener(USB, [], frames=11, dropped=3)
    previous.stop.set()
    previous.claim = service._owners.claim("phy1", "deepscan")
    desk.deep._completed = [previous]
    try:
        result = read(desk)
        assert result["active"] == 0 and result["limit"] == desk.deep.status()["cap"]
        assert result["readers"][0]["dropped"] == 3
        assert result["readers"][0]["frames"] == 11
        for role in ("deep", "sweep"):
            assert "restoration" in read(desk, role)["inputs"][0]["reason"].lower()
    finally:
        previous.release("verified")
    assert read(desk)["inputs"][0]["state"] == "Available"


def test_no_saved_check_is_unknown_and_changed_inventory_loses_its_check(desk):
    assert "No saved" in read(desk)["notice"]
    record(desk, adapters=[])
    assert "No adapters" in read(desk)["notice"]
    record(desk)
    desk.host._adapters = [dict(USB, mac="private-changed")]
    assert read(desk)["inputs"][0]["state"] == "Unknown"
    desk.field._services["deepscan"] = None
    assert read(desk)["inputs"][0]["state"] == "Unavailable"
    desk.field._services["hostradio"] = None
    assert "unavailable" in read(desk)["notice"]


def test_refuse_foreign_invalid_and_stale_requests(desk):
    event = dict(desk.event, request={"role": "deep"})
    assert desk.client.post(INVOKE, json=event).status_code == 403
    foreign = desk.headers | {"Forwarded": "for=192.0.2.1"}
    assert desk.client.post(INVOKE, headers=foreign, json=event).status_code == 403
    read(desk, "start", 400)
    read(desk, status=409, request={"role": "deep", "start": True})
    read(desk, status=409, revision=event["revision"] + 1)
    read(desk, status=409, registryRevision="expired")


def browser(desk):
    record(desk)
    previous = deepscan._Listener(USB, [], frames=7, dropped=2)
    previous.stop.set()
    desk.deep._completed = [previous]
    for line in sys.stdin:
        req = json.loads(line)
        path = req["path"]
        if path == INVOKE:
            assert json.loads(req["body"])["id"] == COMMAND
            stage = req["stage"]
            if stage == "missing":
                record(desk, missing=True)
            if stage == "expired":
                for _ in range(4):
                    bootstrap(desk.client)
            claim = service._owners.claim("phy1", "drive") if stage == "drive" else None
            try:
                response = desk.client.post(path, headers=req["headers"], data=req["body"])
                assert b"private-" not in response.data
            finally:
                if claim:
                    service._owners.release(claim)
        else:
            assert path in (HOME, COMMANDS) or path.startswith("/work/assets/")
            response = desk.client.get(path, headers=req["headers"])
        with response:
            print(json.dumps(dict(status=response.status_code, body=response.get_data(as_text=True),
                                  contentType=response.content_type)), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), desktop() as session:
        browser(session)
