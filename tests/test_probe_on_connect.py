"""DeviceTab uses a fake handshake connection so the probe can run synchronously without a
board.
"""

import pytest

pytest.importorskip("PyQt5")

from test_device_handshake import (  # pythonpath includes "tests" (pyproject)
    MARAUDER_HELP,
    _FakeConn,
)

from src.core.device_manager import DeviceManager
from src.models.device import Device


@pytest.fixture(scope="module")
def _qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _tab_with_live_fake(port: str, firmware: str, reply, identify_on_connect: bool = True):
    from src.ui.qt.device_tab import DeviceTab

    dm = DeviceManager(identify_on_connect=lambda: identify_on_connect)
    dev = Device(port=port, firmware=firmware, connected=True)
    dm.add_device(dev)
    conn = _FakeConn(reply)
    dm._connections[port] = conn
    tab = DeviceTab(dm)
    tab._active_port = port
    return tab, dev, conn


def test_probe_worker_populates_health_and_banner(_qapp):
    tab, dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    tab._probe_worker("C_M")
    assert dev.health == "alive"
    assert dev.fw_banner


def test_the_connect_probe_writes_nothing_unless_the_person_turned_it_on(_qapp):
    # The probe types into the board. A board that printed its Dead Man's Switch prompt before
    # the port opened is silent, and a typed line can count as a wrong password there.
    tab, dev, conn = _tab_with_live_fake(
        "C_M", "marauder", MARAUDER_HELP, identify_on_connect=False)
    tab._probe_worker("C_M")
    assert conn.writes == []
    assert dev.health == "unknown" and not dev.fw_banner


def test_probe_done_surfaces_health_in_the_label(_qapp):
    tab, _dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    tab._probe_worker("C_M")
    tab._on_probe_done("C_M")
    assert "alive" in tab._health_label.text().lower()


def test_stream_node_marked_no_cli_without_writing(_qapp):
    # Stream and controlmap nodes have no text CLI. Probing them would write to the wrong
    # protocol.
    tab, dev, conn = _tab_with_live_fake("C_BJ", "bluejammer", ())
    tab._probe_worker("C_BJ")
    assert dev.health == "no-cli"
    assert conn.writes == []


def test_disconnect_clears_stale_health(_qapp):
    tab, dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    tab._probe_worker("C_M")
    tab._on_probe_done("C_M")
    assert tab._health_label.text()
    dev.connected = False
    tab._update_health_label()
    assert tab._health_label.text() == ""


def test_probe_skipped_for_dms_gated_port(_qapp):
    # Once the gate appears, even an unsolicited help command can consume an unlock attempt and
    # risk a wipe.
    tab, _dev, _conn = _tab_with_live_fake("C_DMS", "marauder", MARAUDER_HELP)
    assert tab._should_probe("C_DMS") is True
    tab._dms_seen.add("C_DMS")
    assert tab._should_probe("C_DMS") is False


def test_should_probe_false_when_link_closed(_qapp):
    # The link can close while a deferred probe waits.
    tab, dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    dev.connected = False
    assert tab._should_probe("C_M") is False


def test_probe_done_only_updates_the_selected_port(_qapp):
    # The selected port may change before a probe returns.
    tab, _dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    tab._probe_worker("C_M")
    tab._active_port = "C_OTHER"          # selection moved away before the result arrived
    tab._health_label.setText("")
    tab._on_probe_done("C_M")             # stale result for the previously-connected port
    assert tab._health_label.text() == ""


def test_unprobed_connected_device_renders_blank_not_probing(_qapp):
    tab, dev, _conn = _tab_with_live_fake("C_M", "marauder", MARAUDER_HELP)
    assert dev.health == "unknown"
    tab._update_health_label()
    assert tab._health_label.text() == ""
