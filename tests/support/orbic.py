"""An Orbic for tests of the install: no adapter is read and no address is asked for."""
from collections import namedtuple

from src.core.backends import adb_backend

ROUTE = "/api/rayhunter/install"
CLEAR = {"conflict": False, "orbic_iface": None, "other_ifaces": ["Wi-Fi"]}
Device = namedtuple("Device", "adapter source mac")
ORBIC = Device("Wi-Fi", "192.168.1.50", "02:00:00:00:00:01")


def stand_in(monkeypatch):
    monkeypatch.setattr(adb_backend, "orbic_networks", lambda address: dict(CLEAR))
    monkeypatch.setattr(adb_backend, "orbic_device", lambda address: ORBIC, raising=False)


def confirmed(post, body):
    """Ask for the review as the page does, without the password, then confirm that review."""
    review = post(ROUTE, {key: value for key, value in body.items() if key != "admin_password"})
    assert review.status_code == 428, review.get_data(as_text=True)
    return post(ROUTE, {**body, "confirm": review.get_json()["confirm"]})
