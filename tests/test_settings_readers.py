"""A fallback must not turn a failed validation into permission to proceed."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from werkzeug.exceptions import Conflict

from src.config import settings
from src.core.aircraft.service import AircraftService
from src.core.ble_history_policy import REASON_MALFORMED_SECURITY, decide_ble_history_policy
from src.core.drive.service import DriveService
from src.core.geo.position import PositionService
from src.core.hostradio import deepscan
from src.core.lora.sender import Sender
from src.ui.web.workspace.handlers.parity_receiver_diagnostics import Reports


@pytest.fixture
def context(data_root):
    return SimpleNamespace(load_settings=settings.load_settings)


def test_receiver_preferences(context):
    settings.patch_settings({"sdr": {"receivers": "broken"}})
    with pytest.raises(Conflict, match="Receiver settings are unreadable"):
        Reports(None).preferences()


def test_invalid_program_is_not_discovered(context):
    settings.patch_settings({"hostradio": {"tshark_path": 5}})
    with patch.object(deepscan.shutil, "which", return_value=None) as search:
        assert deepscan._tshark(context) == (None, "Configured TShark path is invalid")
        search.assert_not_called()


def test_invalid_position_source(context):
    settings.patch_settings({"gps": {"source": False}})
    with pytest.raises(ValueError, match="invalid GPS source"):
        PositionService(None, context.load_settings, None)._configure(context.load_settings())


def test_invalid_aircraft_source(context):
    settings.patch_settings({"aircraft": {"source": False}})
    with patch("src.core.aircraft.service.threading.Thread") as thread:
        result = AircraftService(None, None, None, context).start_viewer(None)
        assert result == {"ok": False, "reason": "Unknown aircraft source."}
        thread.assert_not_called()


def test_invalid_security_choice_still_explains_the_refusal(context):
    settings.patch_settings({"security": {"secure_container": "false"},
                             "ble_history": {"mode": "persistent", "plaintext_ack": True}})
    view = context.load_settings()
    assert view["security"]["secure_container"] is True
    assert decide_ble_history_policy(view).reason == REASON_MALFORMED_SECURITY


@pytest.mark.parametrize("key", ["alias_mc", "alias_mt"])
def test_invalid_name_refused_before_loading_identity(context, key):
    settings.patch_settings({"lora": {key: 5}})
    context.hub = Mock()
    sender = Sender(None, context)
    with (patch.object(sender, "permission", return_value={"ok": True}),
          patch.object(sender, "_identity", side_effect=AssertionError)):
        assert sender.submit("meshcore", "test", user="test") == {
            "ok": False, "error": "identity or text"}


@pytest.mark.parametrize("section,key,reason", [
    ("drive", "row_policy", "Invalid row policy"),
    ("drive", "part_rows", "invalid integer"),
    ("drive", "ignore", "expected up to 64 ignore entries"),
    ("hostradio", "wifi", "expected a boolean"),
    ("hostradio", "ble", "expected a boolean"),
    ("hostradio", "deep_scan", "expected a boolean"),
])
def test_recording_requires_a_valid_choice(context, section, key, reason):
    settings.patch_settings({section: {key: None}})
    service = DriveService(context)
    default = settings.DEFAULTS[section][key]
    assert service.preferences()[section][key] == default
    with pytest.raises(ValueError, match=reason):
        service._recording({}, ["hostradio"])
    override = {key: default}
    request = override if section == "drive" else {"hostradio": override}
    assert service._recording(request, ["hostradio"])[section][key] == default
