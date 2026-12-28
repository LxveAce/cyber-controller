"""Without a validated map the controller must refuse to send. Check the arming gate and
STOP priority with mock transports only. No Qt or hardware.
"""

from __future__ import annotations

import pytest

from src.core.bluejammer_control import (
    ARM_TITLE,
    ATTESTATION,
    BlueJammerController,
    ControlMap,
    ControlUnavailable,
    HttpTransport,
    Mode,
    UartTransport,
    arm_question,
)


def _uart_capture():
    sent = []
    return UartTransport(sent.append, name="uart"), sent


def test_refuses_to_send_without_validated_map():
    t, sent = _uart_capture()
    ctrl = BlueJammerController(t, ControlMap())
    with pytest.raises(ControlUnavailable):
        ctrl.stop()
    assert sent == []
    assert ctrl.available is False


def test_stop_sends_idle_frame_when_validated():
    t, sent = _uart_capture()
    cmap = ControlMap(uart_frames={Mode.IDLE: b"\x02IDLE\x03"}, validated=True)
    ctrl = BlueJammerController(t, cmap)
    assert ctrl.available is True
    ctrl.stop()
    assert sent == [b"\x02IDLE\x03"]


def test_arming_requires_confirmation():
    t, sent = _uart_capture()
    cmap = ControlMap(uart_frames={Mode.WIFI: b"\x02WIFI\x03"}, validated=True)
    ctrl = BlueJammerController(t, cmap)
    with pytest.raises(PermissionError):
        ctrl.set_mode(Mode.WIFI)
    assert sent == []
    ctrl.set_mode(Mode.WIFI, confirm_unsafe=True)
    assert sent == [b"\x02WIFI\x03"]


def test_the_arm_question_names_the_law_the_enclosure_and_stop():
    assert ATTESTATION == ("I confirm an authorized, RF-shielded enclosure on hardware I own "
                           "(enables arming)")
    assert ARM_TITLE == "Confirm arm — illegal outside an authorized RF-shielded lab"
    assert arm_question(Mode.WIFI) == (
        "Arm BlueJammer in WiFi mode?\n\nOperating an RF jammer is illegal outside an "
        "authorized, RF-shielded enclosure (47 U.S.C. §333), on hardware you own. "
        "STOP is always available.")
    for mode in (m for m in Mode if m.is_jamming):
        assert arm_question(mode).startswith(f"Arm BlueJammer in {mode.value} mode?")


def test_stop_is_never_gated():
    t, sent = _uart_capture()
    cmap = ControlMap(uart_frames={Mode.IDLE: b"idle"}, validated=True)
    ctrl = BlueJammerController(t, cmap)
    ctrl.stop()
    assert sent == [b"idle"]


def test_missing_frame_for_mode_raises():
    t, sent = _uart_capture()
    cmap = ControlMap(uart_frames={Mode.IDLE: b"idle"}, validated=True)
    ctrl = BlueJammerController(t, cmap)
    with pytest.raises(ControlUnavailable):
        ctrl.set_mode(Mode.WIFI, confirm_unsafe=True)
    assert sent == []


def test_uart_ack_failure_surfaces():
    cmap = ControlMap(uart_frames={Mode.IDLE: b"idle"}, validated=True)
    t = UartTransport(lambda b: None, ack_fn=lambda: False)  # device never acks
    ctrl = BlueJammerController(t, cmap)
    with pytest.raises(ControlUnavailable):
        ctrl.stop()


def test_http_transport_option():
    calls = []
    def req(method, url, body):
        calls.append((method, url, body))
        return 200
    cmap = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    ctrl = BlueJammerController(HttpTransport(req), cmap)
    ctrl.stop()
    assert calls == [("POST", "http://192.168.1.1/mode", "idle")]


def test_http_non_2xx_raises():
    cmap = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    ctrl = BlueJammerController(HttpTransport(lambda m, u, b: 500), cmap)
    with pytest.raises(ControlUnavailable):
        ctrl.stop()


def test_mode_helpers():
    assert Mode.IDLE.is_stop and not Mode.IDLE.is_jamming
    assert Mode.WIFI.is_jamming and not Mode.WIFI.is_stop


def test_on_event_callback():
    events = []
    cmap = ControlMap(uart_frames={Mode.IDLE: b"idle"}, validated=True)
    t, _ = _uart_capture()
    ctrl = BlueJammerController(t, cmap, on_event=lambda *a: events.append(a))
    ctrl.stop()
    assert events and events[0][0] == "sent" and events[0][1] is Mode.IDLE
