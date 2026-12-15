from __future__ import annotations

from src.core.device_manager import can_choose_firmware
from src.protocols import PROTOCOLS
pytest_plugins = ("tests.test_web_firmware_choice",)


def test_choice_names_are_exactly_the_firmwares_the_write_route_accepts(workspace):
    _, _, client = workspace
    response = client.get('/api/device/firmware/options')
    assert response.status_code == 200
    assert response.get_json() == {
        'firmwares': sorted(name for name in PROTOCOLS if can_choose_firmware(name))
    }


def test_choice_names_require_sign_in(workspace):
    _, _, client = workspace
    with client.session_transaction() as session:
        session.clear()
    assert client.get('/api/device/firmware/options').status_code == 401
