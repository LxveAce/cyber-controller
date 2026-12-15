"""Decoded stream text uses the same connection's retained gate fingerprints."""

from __future__ import annotations

import logging

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import GateWatch
from src.core.device_manager import DeviceManager
from src.models.device import Device
from tests.ports import identified
from tests.test_meshtastic_fidelity import InertConnection, text


def _password():
    return "made-up-pw"


def test_an_uncertain_gate_refuses_a_redaction_only_view():
    watch = GateWatch()
    watch.mask_failed()

    with pytest.raises(RuntimeError):
        watch.redact_text(_password())


def test_manager_view_requires_the_same_live_connection():
    dm = DeviceManager()
    conn = InertConnection()
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware="meshtastic"), conn, owner="inert")
    watch = dm._wires[conn.port].watch
    watch.feed("BOOTGATE enter password")
    watch.unlock(_password(), lambda _line: watch.feed("ordinary output"), timeout=0)

    old = InertConnection(conn.port)
    assert dm.redacted_text_for(conn.port, old, _password()) is None


def test_stream_debug_text_is_masked_and_dropped_when_the_view_fails(tmp_path, monkeypatch,
                                                                     caplog):
    dm = DeviceManager()
    hub = CrossCommHub(dm, captures_persist_path=str(tmp_path / "captures.json"))
    try:
        conn = InertConnection()
        identified(dm, conn.port, conn)
        dm.attach_connection(Device(conn.port, firmware="meshtastic"), conn, owner="inert")
        watch = dm._wires[conn.port].watch
        password = _password()
        watch.feed("BOOTGATE enter password")
        watch.unlock(password, lambda _line: watch.feed("ordinary output"), timeout=0)
        heard = []
        hub.bus.subscribe("mesh.log", lambda _topic, data: heard.append(data["line"]))

        conn.feed((password + "\n").encode())
        assert not any(password in line for line in heard)
        assert heard == ["[removed]"]
        decoded = []
        hub.bus.subscribe("mesh.text", lambda _topic, data: decoded.append(data["text"]))
        conn.feed(text())
        assert decoded == ["Inert"]

        def fails(_line):
            raise RuntimeError("private view failed: " + password)

        monkeypatch.setattr(watch, "redact_text", fails, raising=False)
        with caplog.at_level(logging.DEBUG):
            conn.feed((password + "\n").encode())
        assert len(heard) == 1
        assert not any(password in line for line in heard)
        assert heard == ["[removed]"]
        assert not any(password in place for place in (str(heard), caplog.text))

        old_callback = conn.bytes[0]
        replacement = InertConnection(conn.port)
        identified(dm, replacement.port, replacement)
        dm.attach_connection(Device(replacement.port, firmware="meshtastic"), replacement,
                             owner="inert")
        old_callback((password + "\n").encode())
        assert heard == ["[removed]"]
    finally:
        hub.close()
