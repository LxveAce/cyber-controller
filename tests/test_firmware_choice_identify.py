from src.core.device_manager import DeviceManager, Origin
from src.models.device import Device
from tests.test_device_handshake import MARAUDER_HELP, _FakeConn


def test_chosen_firmware_survives_another_firmwares_reply_with_conflict():
    dm = DeviceManager()
    device = Device(port="TEST_PORT", firmware="bruce", firmware_forced=True)
    dm.add_device(device)
    dm._connections[device.port] = _FakeConn(MARAUDER_HELP)

    result = dm.identify(device.port, origin=Origin.PERSON, settle=0)

    assert result.alive and not result.identified
    assert "Bruce" in result.note and "Marauder" in result.note
    assert "unverified" in result.note
    assert device.firmware == "bruce" and device.firmware_forced


def test_chosen_firmware_can_match_its_own_reply_without_losing_choice():
    dm = DeviceManager()
    device = Device(port="TEST_PORT", firmware="marauder", firmware_forced=True)
    dm.add_device(device)
    dm._connections[device.port] = _FakeConn(MARAUDER_HELP)

    result = dm.identify(device.port, origin=Origin.PERSON, settle=0)

    assert result.identified
    assert device.firmware == "marauder" and device.firmware_forced
