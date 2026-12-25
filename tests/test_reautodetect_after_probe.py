"""Auto-detection selects a provisional parser before the handshake returns. Only a recognized
firmware reply can replace it. An explicit selection always wins.
"""
import pytest

pytest.importorskip("PyQt5")

from test_device_handshake import (  # pythonpath includes "tests"
    GHOST_HELP,
    MARAUDER_HELP,
    _FakeConn,
)

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.models.device import Device
from src.protocols import PROTOCOL_DISPLAY_NAMES, get_protocol

_MARAUDER = get_protocol("marauder").protocol_name
_GHOST = get_protocol("ghost-esp").protocol_name


@pytest.fixture(scope="module")
def _qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _tab(port, reply, *, provisional="marauder"):
    from src.ui.qt.device_tab import DeviceTab

    dm = DeviceManager(identify_on_connect=lambda: True)  # the person turned the connect probe on
    dev = Device(port=port, firmware=provisional, connected=True)
    dm.add_device(dev)
    conn = _FakeConn(reply)
    dm._connections[port] = conn
    tab = DeviceTab(dm, TargetPool(EventBus()), None)
    tab._active_port = port
    tab._ingest_proto[port] = get_protocol(provisional).protocol_name
    return tab, dev, conn


def test_reautodetect_swaps_parser_to_probed_firmware(_qapp):
    tab, dev, _conn = _tab("C_G", GHOST_HELP)
    dev.fw_banner = "GhostESP v1.0.0"
    assert tab._ingest_proto["C_G"] == _MARAUDER  # started on the Marauder default

    tab._reautodetect_after_probe("C_G")

    assert tab._ingest_proto["C_G"] == _GHOST
    assert dev.firmware == _GHOST


def test_explicit_firmware_pick_is_not_overridden(_qapp):
    tab, dev, _conn = _tab("C_G", GHOST_HELP)
    dev.fw_banner = "GhostESP v1.0.0"
    tab._firmware_combo.setCurrentText(PROTOCOL_DISPLAY_NAMES["bruce"])
    assert tab._firmware_combo.currentText() != "Auto-detect"
    before = tab._ingest_proto["C_G"]

    tab._reautodetect_after_probe("C_G")

    assert tab._ingest_proto["C_G"] == before


def test_no_swap_when_banner_matches_current_parser(_qapp):
    tab, dev, _conn = _tab("C_M", MARAUDER_HELP)
    dev.fw_banner = "ESP32 Marauder v1.12.3"
    tab._reautodetect_after_probe("C_M")
    assert tab._ingest_proto["C_M"] == _MARAUDER


def test_no_swap_on_unrecognised_banner(_qapp):
    tab, dev, _conn = _tab("C_M", MARAUDER_HELP)
    dev.fw_banner = "boot ok, heap 200000"      # no firmware signature
    tab._reautodetect_after_probe("C_M")
    assert tab._ingest_proto["C_M"] == _MARAUDER


def test_end_to_end_probe_then_swap(_qapp):
    tab, dev, _conn = _tab("C_E", GHOST_HELP)
    tab._probe_worker("C_E")
    assert dev.fw_banner
    tab._on_probe_done("C_E")
    assert tab._ingest_proto["C_E"] == _GHOST


def test_reautodetect_relabels_auto_item_with_detected_firmware(_qapp):
    tab, dev, _conn = _tab("C_G", GHOST_HELP)
    dev.fw_banner = "GhostESP v1.0.0"
    assert tab._firmware_combo.itemText(0) == "Auto-detect"

    tab._reautodetect_after_probe("C_G")

    assert tab._firmware_combo.itemText(0) == f"Auto-detect (detected: {PROTOCOL_DISPLAY_NAMES[_GHOST]})"
    assert tab._is_auto_selected()


def test_auto_item_stays_plain_without_a_real_banner(_qapp):
    tab, dev, _conn = _tab("C_M", MARAUDER_HELP)
    dev.fw_banner = ""
    tab._reautodetect_after_probe("C_M")
    assert tab._firmware_combo.itemText(0) == "Auto-detect"


def test_auto_item_stays_plain_when_banner_does_not_identify_the_firmware(_qapp):
    # fw_banner can contain just the first reply line. Showing the default firmware as detected
    # would be misleading.
    tab, dev, _conn = _tab("C_M", MARAUDER_HELP, provisional="marauder")
    dev.fw_banner = "Commands:"                          # a reply line that identifies nothing
    tab._set_auto_detect_label(dev)
    assert tab._firmware_combo.itemText(0) == "Auto-detect"
    dev.fw_banner = "ESP32 Marauder v1.2.3"
    tab._set_auto_detect_label(dev)
    disp = PROTOCOL_DISPLAY_NAMES["marauder"]
    assert tab._firmware_combo.itemText(0) == f"Auto-detect (detected: {disp})"
