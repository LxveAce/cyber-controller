"""A diagnostics report from the workspace: made at this computer, read whole, saved as it was
read. The server writes no file and sends nothing.

The real app is used, with a device manager, a target pool and a capture store of the test's
own. This computer's home, user and name are stood in for, and so is the ring of log records.
No board, no port, no network.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import redaction
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.capture import CaptureRecord
from src.models.device import Device
from src.models.target import Target, TargetType
from src.ui.web import diagnostics_api
from src.ui.web.app import create_app

#: This computer, as the test has it.
HERE = redaction.Known(user_names=("robin",), computer_names=("deskbox",),
                       homes=("C:\\Users\\robin",))
WIGLE = "wigle-token-of-the-test"
GITHUB = "github-token-of-the-test"
GH = "gh-token-of-the-test"


@pytest.fixture(autouse=True)
def this_computer(monkeypatch):
    monkeypatch.setattr(redaction.Known, "here", classmethod(lambda cls: HERE))
    monkeypatch.setenv("CC_WEB_USER", "operator-of-the-test")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)


@pytest.fixture
def settings(monkeypatch):
    """The settings the app reads, with no WiGLE token until a test gives one."""
    held = app_settings._defaults_copy()
    monkeypatch.setattr(app_settings, "load_settings", lambda: held)
    return held


class Rig:
    """The real app with sources of the test's own, open to this computer alone."""

    def __init__(self, settings, **how):
        self.settings = settings
        self.devices = DeviceManager()
        self.targets = TargetPool()
        self.captures = CaptureStore()
        self.app, _sio = create_app(self.devices, FlashEngine(), EventBus(), self.targets,
                                    **{"host_shell_loopback": True,
                                       "capture_store": self.captures, **how})
        self.creds = self.app.extensions["cc_web_credentials"]


@pytest.fixture
def rig(settings, monkeypatch):
    handed = {}
    real = diagnostics_api.register

    def register(app, **how):
        handed.update(how)
        real(app, **how)

    monkeypatch.setattr(diagnostics_api, "register", register)

    def make(**how):
        made = Rig(settings, **how)
        made.gather = handed["gather"]
        return made
    return make


def test_the_app_hands_the_routes_what_it_knows_is_private(rig, monkeypatch):
    made = rig()
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:02", target_type=TargetType.BLE, ssid="Earbuds"))
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi"))
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin", connected=True))
    made.devices.add_device(Device(port="/dev/cu.usbserial-A50285BI", name="Spare board"))
    made.settings["uploads"]["wigle_token"] = f"  {WIGLE}  "
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    monkeypatch.setenv("GH_TOKEN", GH)
    made.creds.generated_password = "made-password-of-the-test"

    facts, known = made.gather()

    assert sorted(known.secrets) == sorted([WIGLE, GITHUB, GH, "made-password-of-the-test"])
    assert sorted(known.network_names) == ["CafeWifi", "Earbuds", "HomeNet"]
    assert sorted(known.device_names) == ["Marauder of Robin", "Spare board"]
    assert known.user_names == ("operator-of-the-test",)
    assert sorted(known.ports) == ["/dev/cu.usbserial-A50285BI", "COM7"]
    assert (known.computer_names, known.homes) == ((), ())
    assert facts == {"ui": "web", "devices": 2, "connected": 1, "ports": 2}


def test_a_secret_that_is_empty_or_not_set_is_not_handed_over(rig, monkeypatch):
    made = rig()
    made.settings["uploads"]["wigle_token"] = "   "
    monkeypatch.setenv("GH_TOKEN", "")

    facts, known = made.gather()

    assert known.secrets == ()
    assert facts == {"ui": "web", "devices": 0, "connected": 0, "ports": 0}


def test_the_app_window_is_named_as_the_desktop(rig):
    facts, _known = rig(desktop_token="one-time-token-of-the-test").gather()
    assert facts["ui"] == "desktop"


def test_without_a_capture_store_the_app_hands_the_names_it_has(rig, settings):
    made = rig(capture_store=None)
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    _facts, known = made.gather()
    assert known.network_names == ("HomeNet",)
