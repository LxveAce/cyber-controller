"""A Flipper port is only certain after its own probe answered on this connection."""

from types import SimpleNamespace

from src.core.gps_tracker import GpsTracker
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol
from tests.test_prints_from_air_by_port import _Conn, _Devices, _Pool


def test_a_manual_flipper_mark_does_not_certify_a_network_name_as_gps():
    port = "TEST-PORT"
    device = Device(port=port, firmware="flipper", firmware_forced=True)
    ingestor = TargetIngestor(pool=_Pool(), devices=_Devices(device))
    ingestor.attach(_Conn(port), get_protocol("flipper"))
    tracker = GpsTracker(ingestor.prints_from_air, clock=lambda: 0.0)

    tracker.update("$GPRMC,,A,1000,N,1000,E*01", port)

    fix = tracker.snapshot()
    assert fix["has_fix"] is True
    assert fix["sure"] is False


def test_a_flipper_needs_an_answer_on_the_current_connection():
    port = "TEST-PORT"

    class Devices(_Devices):
        def __init__(self):
            super().__init__(Device(port=port, firmware="flipper"))
            self.wire = SimpleNamespace(answered_on=None, epoch=2)

        def bind(self, _port):
            return SimpleNamespace(wire=self.wire, epoch=2)

    devices = Devices()
    ingestor = TargetIngestor(pool=_Pool(), devices=devices)
    ingestor.attach(_Conn(port), get_protocol("flipper"))
    devices.bind = lambda _port: (_ for _ in ()).throw(AssertionError("queried after attach"))
    devices.get_device = lambda _port: (_ for _ in ()).throw(AssertionError("queried after attach"))
    assert ingestor.prints_from_air(port) is None

    devices.wire.answered_on = 1
    assert ingestor.prints_from_air(port) is None

    devices.wire.answered_on = 2
    assert ingestor.prints_from_air(port) == ()

    devices.wire.epoch = 3
    assert ingestor.prints_from_air(port) is None
