"""The real Finder, Bluetooth scanner and position service in an app that builds no service.

The radio alone is simulated: `Radio.detect` stands for an advertisement the system hands over.
"""

import socket
import sys
from contextlib import ExitStack, contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from src.core.alerts import finder
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.geo.position import PositionService
from src.core.hostradio import ble_host

TAG = "A4:C1:38:0B:22:7F"
OTHER = "A4:C1:38:0B:22:80"
SHUT = ("socket.getaddrinfo", "subprocess.Popen", "serial.Serial.open")
BOARDS = tuple("src.core.device_manager.DeviceManager." + name
               for name in ("open_connection", "send_text", "send_bytes"))


@contextmanager
def nothing_opens(shut=SHUT + BOARDS):
    """No port, process or outside socket. asyncio on Windows makes its loop over loopback."""
    connect = socket.socket.connect

    def loopback(self, address):
        assert address[0] in ("127.0.0.1", "::1"), address
        return connect(self, address)

    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in shut]
        stack.enter_context(patch.object(socket.socket, "connect", loopback))
        yield
        for boundary in blocked:
            boundary.assert_not_called()


class Radio:
    ready = Event()
    detect = None

    def __init__(self, detection_callback):
        Radio.detect = staticmethod(detection_callback)

    async def start(self):
        Radio.ready.set()

    async def stop(self):
        pass


@contextmanager
def simulated_radio():
    with patch.dict(sys.modules, bleak=SimpleNamespace(BleakScanner=Radio)):
        yield


def begin_scan(field):
    Radio.ready.clear()
    assert field._services["host_ble"].start()["ok"]
    assert Radio.ready.wait(5)


def advertise(address=TAG, rssi=-60, name="Beacon", type="random", payload=b"\x01", maker=76):
    Radio.detect(SimpleNamespace(address=address, details={"props": {"AddressType": type}}),
                 SimpleNamespace(local_name=name, rssi=rssi, manufacturer_data={maker: payload}))


def seat(field):
    """Put the services in. The position service reads no receiver: another asks a GPS daemon."""
    tracker = SimpleNamespace(readings=lambda: {}, subscribe=lambda fn: lambda: None)
    field._services["position"] = PositionService(
        tracker, lambda: {"gps": {"source": "nmea:demo"}}, field.hub)
    field._services["host_ble"] = ble_host.build(field)
    field._services["finder"] = finder.build(field)


def access_point(now, rssi=-60, address="00:0C:42:01:02:03", name="Shed", channel=6, source=("host_wifi", "wlan0")):
    return Observation.wifi(
        address=address, name=name, security=SecurityLabel.of(""), channel=channel, frequency_mhz=None,
        band="2.4", rssi=rssi, heard_at=now, received_at=now, source=SourceRef(*source))
