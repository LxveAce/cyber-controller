"""Regression: parser scan ordinals reset in the COMMAND SINK on a device list-clear, NOT on the UI
pool clear (hub 1.7.3 audit §A correction, owner-reported Bug A follow-up).

`MarauderProtocol.reset_scan_index()` (and the new GhostESP/Esp32Div equivalents) had zero production
callers, so `_ap_indices` went stale and a later `select -a {index}` (Deauth-AP) bound to the WRONG
AP after a device `clearlist -a`. The fix wires the reset into `CrossCommHub.send_to_port` — and
crucially NOT onto the UI `target.cleared` event, which sends no device command (resetting there
would desync the ordinals from the still-populated device list).
"""
from __future__ import annotations

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.models.device import Device
from src.protocols.esp32_div import Esp32DivProtocol
from src.protocols.ghost_esp import GhostESPProtocol
from src.protocols.marauder import MarauderProtocol
from tests.marauder_lines import start_scanall
from tests.ports import identified


class _FakeConn:
    is_connected = True

    def __init__(self, port):
        self.port = port
        self._cbs = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def feed(self, *lines):
        for ln in lines:
            for cb in list(self._cbs):
                cb(ln)

    def write(self, text):
        pass


def _ap(essid, bssid):
    """A scanall row of a network the board listed (WiFiScan.cpp:7580-7678 at v1.20.0)."""
    return (f"-50 Ch: 6 {bssid} ESSID: {essid} 31 04",)


def _hub_with_marauder(_monkeypatch, port="COM_X"):
    """A hub with a Marauder parser attached to *port* and a fake live connection registered for
    it, so a routed command reaches the scan-reset without real serial."""
    hub = CrossCommHub(DeviceManager())
    conn = _FakeConn(port)
    proto = start_scanall(MarauderProtocol())
    hub.ingestor.attach(conn, proto)
    hub.dm.add_device(Device(port=port, firmware="marauder"))
    hub.dm._connections[port] = conn
    identified(hub.dm, port)  # the routed sink sends only to an identified board
    return hub, conn, proto, port


def test_clearlist_a_via_send_to_port_restarts_index_at_zero(monkeypatch):
    hub, conn, proto, port = _hub_with_marauder(monkeypatch)

    conn.feed(*_ap("HomeNet", "aa:bb:cc:11:22:33"))
    conn.feed(*_ap("CoffeeShop", "dd:ee:ff:44:55:66"))
    assert proto._ap_indices == {"aa:bb:cc:11:22:33": 0, "dd:ee:ff:44:55:66": 1}

    # The device's AP list is cleared through the routed command sink.
    hub.send_to_port(port, "clearlist -a")
    assert proto._ap_indices == {}

    # A cleared list has no numbers until the board is seen to start a scan again.
    start_scanall(proto)
    # The next scan's first AP must be ordinal 0 again — a Deauth-AP {index} binds to the right row.
    conn.feed(*_ap("NewNet", "99:88:77:66:55:44"))
    assert proto._ap_indices == {"99:88:77:66:55:44": 0}


def test_ui_pool_clear_does_NOT_reset_parser(monkeypatch):
    """The audit's critical correction: a UI Clear All (`TargetPool.clear` → target.cleared) sends no
    device command, so the parser must KEEP its ordinals — else they desync from the device list."""
    hub, conn, proto, _port = _hub_with_marauder(monkeypatch)

    conn.feed(*_ap("HomeNet", "aa:bb:cc:11:22:33"))
    conn.feed(*_ap("CoffeeShop", "dd:ee:ff:44:55:66"))

    hub.pool.clear()  # publishes target.cleared

    # A re-observation must keep its original ordinal (device list unchanged), NOT restart at 0.
    conn.feed(*_ap("ThirdNet", "12:34:56:78:9a:bc"))
    assert proto._ap_indices["12:34:56:78:9a:bc"] == 2


def test_reboot_resets_marauder_index(monkeypatch):
    hub, conn, proto, port = _hub_with_marauder(monkeypatch)
    conn.feed(*_ap("HomeNet", "aa:bb:cc:11:22:33"))
    hub.send_to_port(port, "reboot")
    assert proto._ap_indices == {}


def test_note_command_sent_resets_only_on_clear_or_reboot(monkeypatch):
    """The shared reset lives on TargetIngestor.note_command_sent so EVERY send door (the routed
    sink AND the Devices-tab terminal) can call it. It must reset on `clearlist -a`/`-s`/`reboot`
    and be a no-op for ordinary commands — never touching a parser not cleared on the device."""
    hub, conn, proto, port = _hub_with_marauder(monkeypatch)
    conn.feed(*_ap("HomeNet", "aa:bb:cc:11:22:33"))
    assert proto._ap_indices == {"aa:bb:cc:11:22:33": 0}

    hub.ingestor.note_command_sent(port, "scanap")   # ordinary command -> no reset
    assert proto._ap_indices == {"aa:bb:cc:11:22:33": 0}

    hub.ingestor.note_command_sent(port, "  ClearList  -A  ")  # case/space-insensitive match
    assert proto._ap_indices == {}


def test_note_command_sent_unknown_port_is_safe():
    """A command for a port with no attached parser is a silent no-op (never raises).
    note_command_sent only reads self._parsers, so no pool/bus is needed."""
    from src.core.target_ingest import TargetIngestor
    TargetIngestor(pool=None).note_command_sent("COM_NONE", "clearlist -a")  # must not raise


def test_ghostesp_and_esp32div_expose_resets():
    g = GhostESPProtocol()
    for line in ("[5] SSID: Net,", "BSSID: AA:BB:CC:DD:EE:FF,", "RSSI: -40,", "Channel: 6,"):
        g.parse_line(line)
    g.reset_scan_index()
    station = ("[0] Station MAC: 11:22:33:44:55:66,", "Station Vendor: Apple,",
               "Associated AP: Net,", "AP BSSID: AA:BB:CC:DD:EE:FF,", "AP Vendor: Cisco")
    client = [g.parse_line(line) for line in station][-1]
    assert "index" not in client.data

    d = Esp32DivProtocol()
    d._ap_indices["x"] = 1
    d._sta_indices["y"] = 2
    d._ap_index = 3
    d._sta_index = 4
    d.reset_scan_index()
    assert d._ap_indices == {} and d._ap_index == 0
    assert d._sta_indices == {"y": 2}  # station list untouched by an AP clear
    d.reset_station_index()
    assert d._sta_indices == {} and d._sta_index == 0
