"""Read Hunt data from a second simulated board through the survey pages."""

from src.protocols.esp32_div_serial import Esp32DivSerialProtocol
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_wire_ble_reports import ADDRESS, NEWEST, PAGE, READ
from tests.workspace.test_wire_wifi_survey import AIR, desktop


def test_live_security_and_addressed_devices_come_from_hunt_lines(tmp_path):
    with desktop(tmp_path) as page:
        run_id = page.start()
        assert page.refresh(run_id)["rows"][0]["security"] is None
        second = next(board for board in page.boards.values() if not board.written)
        hub = page.app.config["cc_hub"]
        feed = hub.ingestor.attach(second, Esp32DivSerialProtocol())
        feed(f"AP bssid={AIR[0].bssid} ch=6 rssi=-65 enc=WPA2")
        assert page.refresh(run_id)["rows"][0]["security"] == "WPA2"
        page.stop(run_id)
        assert page.refresh(run_id)["rows"][0]["security"] is None

        page.boot = bootstrap(page.client, PAGE)[1]
        feed(f"BLE mac={ADDRESS} name=Bench rssi=-71")
        assert hub.feed.idle(10)
        data = page.invoke(READ, **NEWEST).json["result"]
        device, = data["devices"]["rows"]
        assert (device["addr"], device["name"], device["rssi"]) == (ADDRESS, "Bench", -71)
        assert device["samples"][-1]["rssi"] == -71
        assert not data["reports"]["rows"]
