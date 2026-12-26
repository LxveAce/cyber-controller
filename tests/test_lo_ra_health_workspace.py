from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core.field.hub import FieldHub
from src.core.lora import sender, session
from src.core.lora.ch341 import RadioTransportError
from src.core.lora.sx1262 import RxFrame, Sx1262
from src.core.sdr.owner import ReceiverOwner
from src.ui.web import lora_api
from src.ui.web.workspace.kit.routes import discover

REQUEST = {"country": "US", "networks": ["longfast"], "radio_id": "lora:1-4"}
DEVICE = {"port": "1-2", "bus": 1, "address": 4, "product": "Test",
          "kind": "generic", "serial": "sample-a"}


def test_health_panel_discovered_only_on_devices_lora():
    script = "pages/devices/lora/lo-ra-health.js"
    host, = [module for module in discover() if script in module["extensions"]]
    assert host["page"] == host["slug"] == "lora"
    assert host["script"] == "pages/devices/lora.js"
    assert {"name": "lo-ra-health", "title": "Radio health"} in host["panels"]


@pytest.fixture
def rig(monkeypatch):
    services = {}
    owner = ReceiverOwner()
    settings = {"lora": {"country": "US", "sending": True}}
    ctx = SimpleNamespace(
        admit=lambda: lambda: False,
        hub=FieldHub(), event_bus=Mock(), service=services.get, load_settings=lambda: settings,
        requires_auth=lambda fn: fn, requires_csrf=lambda fn: fn, starting=lambda: nullcontext(True),
        limited=lambda: False, audit=Mock(), local_only=True, behind_proxy=False, patch_settings=Mock(),
    )
    listener = session.LoraService(owner, None, ctx)
    outgoing = sender.Sender(listener, ctx)
    services.update(lora=listener, lora_sender=outgoing)
    profile = {"meshtastic": {"node": "12345678", "long_name": "Sample", "short_name": "S"}}
    monkeypatch.setattr(outgoing, "_identity", lambda opts: (profile, False))
    monkeypatch.setattr(sender.frames_out, "build_mt_nodeinfo", lambda *args: b"sample")
    monkeypatch.setattr(sender.frames_out, "build_mt_text", lambda *args: b"sample")
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test")
    lora_api.register(app, ctx)
    client = app.test_client()
    with client.session_transaction() as signed:
        signed["user"] = "sample"

    devices, handles, delays = [dict(DEVICE)], [], []
    drop, paused, resume, offered = Event(), Event(), Event(), Event()
    monkeypatch.setattr(session.radios, "list_radios", lambda: list(devices))

    def wait(delay):
        delays.append(delay)
        paused.set()
        assert resume.wait(3)
        return listener._stop.is_set()

    monkeypatch.setattr(listener._stop, "wait", wait)

    def open_radio(info, reservation):
        claim = reservation.claim("lora-usb:" + info["port"], "lora-listener")
        radio = Mock()
        radio.close.side_effect = lambda: reservation.release(claim)
        first = not handles
        handles.append(radio)
        radio.counters.return_value = {"crc_errors": 2 if first else 1, "header_errors": 0}

        def receive(timeout):
            if first:
                if radio.receive.call_count == 1:
                    return RxFrame(b"sample", -81, 0)
                assert drop.wait(3)
                raise RadioTransportError("disconnected")
            if radio.receive.call_count == 1:
                return None
            offered.set()
            Event.wait(listener._stop, timeout)
            return None

        radio.receive.side_effect = receive
        return radio

    monkeypatch.setattr(session.radios, "open_radio", open_radio)
    try:
        yield SimpleNamespace(listener=listener, client=client, devices=devices, handles=handles,
                              delays=delays, owner=owner, outgoing=outgoing, drop=drop, paused=paused,
                              resume=resume, offered=offered)
    finally:
        drop.set()
        resume.set()
        listener.close()
        outgoing.close()


def test_reconnect_keeps_totals_and_does_not_resend(rig):
    client = rig.client
    assert client.post("/api/lora/listen", json=REQUEST).json["running"]
    message = {"network": "meshtastic", "text": "sample", "confirm": True}
    assert client.post("/api/lora/chat", json=message).json["state"] == "queued"
    rig.drop.set()
    assert rig.paused.wait(2)
    state = client.get("/api/lora/state").json
    health = state["health"]
    assert health["phase"] == "paused" and "selected radio" in state["reason"]
    assert state["current"] is None and state["running"]
    assert health["rssi_dbm"] == -81 and health["snr_db"] == 0
    assert health["counters"]["crc_errors"] == 2 and health["counters"]["header_errors"] == 0
    assert health["counters"]["rx_timeouts"] is None
    assert DEVICE["serial"] not in str(state)
    assert rig.owner.owner_of("lora-usb:1-2") == "lora-listener"
    assert rig.listener.radio() is None
    assert client.post("/api/lora/chat", json=message).status_code == 409
    assert client.post("/api/lora/listen", json=REQUEST).status_code == 409
    assert rig.outgoing.messages()[0].detail == "stopped"
    rig.devices[:] = [dict(DEVICE, port="1-3", serial="sample-b"), dict(DEVICE, address=9)]
    rig.resume.set()
    assert rig.offered.wait(2)
    state = client.get("/api/lora/state").json
    health = state["health"]
    assert state["radio_id"] == "lora:1-9" and state["packets"] == 1
    assert health["phase"] == "listening" and health["losses"] == health["resumes"] == 1
    assert health["counters"]["crc_errors"] == 3
    assert health["counters"]["rx_timeouts"] is None
    assert rig.delays == [1] and len(rig.handles) == 2
    assert rig.handles[0].configure.call_args == rig.handles[1].configure.call_args
    assert client.post("/api/lora/listen/stop").json["ok"]
    for handle in rig.handles:
        handle.transmit.assert_not_called()
        handle.close.assert_called_once()
    assert rig.owner.owner_of("lora-usb:1-2") is None


@pytest.mark.parametrize("change", ["replacement", "ambiguous", "anonymous", "absent"])
def test_selection_required_after_loss(rig, change):
    if change == "anonymous":
        rig.devices[0]["serial"] = ""
    assert rig.listener.start(None, dict(REQUEST, radio_id="auto"))["ok"]
    if change == "replacement":
        rig.devices[:] = [dict(DEVICE, serial="sample-b")]
    if change == "ambiguous":
        rig.devices.append(dict(DEVICE, port="1-3", address=5))
    if change == "absent":
        rig.devices.clear()
    rig.drop.set()
    rig.resume.set()
    rig.listener._thread.join(2)
    state = rig.listener.status()
    assert not state["running"] and state["health"]["phase"] == "selection"
    assert "Select a radio" in state["reason"]
    assert len(rig.handles) == 1 and rig.owner.owner_of("lora-usb:1-2") is None
    assert not rig.listener.start(None, {"country": "US"})["ok"]
    if change == "absent":
        assert rig.delays == [1, 2, 4]
        assert state["health"]["attempts"] == state["health"]["limit"] == 3
    if change == "replacement":
        assert rig.listener.start(None, REQUEST)["ok"]
        assert rig.offered.wait(2)
        assert rig.listener.status()["health"]["losses"] == 0


def test_changed_during_reopen_is_closed_before_configuration(rig, monkeypatch):
    assert rig.listener.start(None, REQUEST)["ok"]
    original = session.radios.open_radio

    def swapped(info, reservation):
        radio = original(info, reservation)
        rig.devices[:] = [dict(DEVICE, serial="sample-b")]
        return radio

    monkeypatch.setattr(session.radios, "open_radio", swapped)
    rig.drop.set()
    rig.resume.set()
    rig.listener._thread.join(2)
    assert rig.listener.status()["health"]["phase"] == "selection"
    assert rig.owner.owner_of("lora-usb:1-2") is None
    rig.handles[1].configure.assert_not_called()
    rig.handles[1].close.assert_called_once()


def test_failed_setup_retries_without_counting_an_extra_resume(rig, monkeypatch):
    assert rig.listener.start(None, REQUEST)["ok"]
    original = session.radios.open_radio
    rig.handles[0].counters.side_effect = NotImplementedError

    def interrupted(info, reservation):
        radio = original(info, reservation)
        if len(rig.handles) == 2:
            radio.configure.side_effect = OSError()
        return radio

    monkeypatch.setattr(session.radios, "open_radio", interrupted)
    rig.drop.set()
    rig.resume.set()
    assert rig.offered.wait(2)
    health = rig.listener.status()["health"]
    assert health["resumes"] == 1 and rig.delays == [1, 2]
    assert health["counters"]["crc_errors"] is None
    rig.handles[1].close.assert_called_once()
    assert rig.owner.owner_of("lora-usb:1-2") == "lora-listener"


def test_stop_wakes_backoff_and_releases_reservation(rig, monkeypatch):
    def wait(delay):
        rig.paused.set()
        return Event.wait(rig.listener._stop, 3)

    monkeypatch.setattr(rig.listener._stop, "wait", wait)
    assert rig.listener.start(None, REQUEST)["ok"]
    rig.drop.set()
    assert rig.paused.wait(2)
    assert rig.client.post("/api/lora/listen/stop").json["ok"]
    assert rig.owner.owner_of("lora-usb:1-2") is None
    assert len(rig.handles) == 1
    rig.handles[0].close.assert_called_once()


def test_receive_faults_count_hardware_events_only():
    bridge = Mock()
    bridge.dio1.side_effect = [False, True, True]
    bridge.spi.side_effect = lambda request: bytes(len(request) - 1) + bytes([request[0] == 0x11])
    radio = Sx1262(bridge)
    radio._configured = True
    radio._command = Mock(side_effect=[b"\x02\x60", b"", b"\x00\x02", b"", b"\x00\x00"])
    assert radio.receive(0) is None
    assert radio.counters()["rx_timeouts"] == 0
    assert radio.receive(0) is None and radio.receive(0) is None
    counts = radio.counters()
    for field in ("crc_errors", "header_errors", "rx_timeouts", "empty_buffers"):
        assert counts[field] == 1
    assert counts["received"] == 0
