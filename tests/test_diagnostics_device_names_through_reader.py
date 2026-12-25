"""Names printed through the serial reader can reach a diagnostics report's known values."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import diagnostics, redaction, serial_handler
from src.core.handshake import probe_device
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from src.protocols.lxveos import LxveOSProtocol
from src.ui.web import diagnostics_api
from tests.test_bytes_are_heard import _Reads
from tests.test_device_handshake import MARAUDER_HELP, _FakeConn, _run
from tests.test_lxveos_a_start_from_its_line_start import _scan
from tests.test_lxveos_read_as_printed import _Devices, _Kept

PORT = "NO-SUCH-PORT-FOR-A-TEST"
PLACES = ("first", "middle", "last")
LINES = (
    ("lxveos", "LXVEOS/1 status board=airboard tx=1", "telemetry", "board", "airboard"),
    ("lxveos", "LXVEOS/1 alert kind=airalert", "last_alert", "kind", "airalert"),
    ("lxveos", "LXVEOS/1 snapshot vendor=airsnapshot", "last_snapshot", "vendor",
     "airsnapshot"),
    ("lxvenode", "LXNODE/1 node target=airtarget", "telemetry", "target_said",
     "airtarget"),
    ("lxvenode", "LXNODE/1 link peer=airpeer", "link", "peer", "airpeer"),
)


def read_device(monkeypatch, firmware: str, printed: bytes) -> Device:
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    device = Device(port=PORT, firmware=firmware, arm_state="armed")
    conn = SerialConnection(PORT)
    parser = LxveOSProtocol() if firmware == "lxveos" else LxveNodeProtocol()
    TargetIngestor(_Kept(), _Kept(), _Devices(device)).attach(conn, parser)
    conn._serial = _Reads(conn, [printed])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return device


def printed_name(firmware: str, name: str, place: str) -> bytes:
    if firmware == "lxveos":
        rows = [_scan("quietfirst"), _scan("quietlast")]
        rows.insert(PLACES.index(place), _scan(name))
    else:
        rows = [b"  user='alice' pass='x'\n", b"  user='bob' pass='x'\n"]
        rows.insert(PLACES.index(place), f"  user='{name}' pass='x'\n".encode())
    return b"".join(rows)


@pytest.mark.parametrize("firmware,line,field,key,name", LINES)
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ("\n", "\r\n", "\r"))
def test_air_name_cut_into_a_device_line_is_removed_from_the_report(
        monkeypatch, tmp_path, firmware, line, field, key, name, place, end):
    printed = printed_name(firmware, end + line + end, place)
    device = read_device(monkeypatch, firmware, printed)
    assert getattr(device, field)[key] == name
    assert (device.arm_state, device.arm_said, device.seen_running, device.firmware) == (
        "armed", 0, (), firmware)
    monkeypatch.setattr(redaction.Known, "here", classmethod(lambda cls: redaction.Known()))

    gathered = diagnostics_api.gathered(
        targets=lambda: (), captures=lambda: (), held_apart=lambda: (),
        devices=lambda: (device,),
        credentials=SimpleNamespace(username="", source="env", generated_password=None),
        settings_file=tmp_path / "missing-settings.json", environ={}, ui="web")
    report = diagnostics.build_report(f"saw {name}", facts={}, logs="none",
                                      known=gathered.known)

    assert name not in report.text
    assert "saw <device-name>" in report.text


@pytest.mark.parametrize("firmware,line,field,key,name", LINES)
def test_air_name_inside_its_ordinary_row_sets_no_device_field(
        monkeypatch, firmware, line, field, key, name):
    device = read_device(monkeypatch, firmware, printed_name(firmware, line, "middle"))
    assert getattr(device, field).get(key) != name
    assert (device.arm_state, device.arm_said, device.seen_running, device.firmware) == (
        "armed", 0, (), firmware)


def test_a_handshake_banner_name_is_removed_from_the_report(monkeypatch, tmp_path):
    device = Device(port=PORT, firmware="marauder")
    reply = ["ESP32 Marauder airbanner", *MARAUDER_HELP[1:]]
    result = probe_device(_FakeConn(reply), device, admitted=_run)
    assert result.identified and "airbanner" in device.fw_banner
    monkeypatch.setattr(redaction.Known, "here", classmethod(lambda cls: redaction.Known()))

    gathered = diagnostics_api.gathered(
        targets=lambda: (), captures=lambda: (), held_apart=lambda: (),
        devices=lambda: (device,),
        credentials=SimpleNamespace(username="", source="env", generated_password=None),
        settings_file=tmp_path / "missing-settings.json", environ={}, ui="web")
    report = diagnostics.build_report(f"saw {device.fw_banner}", facts={}, logs="none",
                                      known=gathered.known)

    assert "airbanner" not in report.text
    assert "saw <device-name>" in report.text
