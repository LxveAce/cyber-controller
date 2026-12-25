"""A saved control map is trusted only when its author marked it validated, and an unmarked
one never sends. The chosen path is remembered in settings for the next start. No Qt or hardware.
"""

from __future__ import annotations

import json
import os

import pytest

from src.config import settings
from src.core.bluejammer_control import (
    BlueJammerController,
    ControlUnavailable,
    HttpTransport,
    Mode,
    SavedMapState,
    choose_control_map,
    describe_control_map,
    load_saved_control_map,
)

IDLE = ["POST", "/mode", "idle"]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_DIR", tmp_path / "home")
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "home" / "settings.json")
    return tmp_path


def _map_file(folder, name, body):
    path = folder / name
    path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    return str(path)


def _remember(path):
    current = settings.load_settings()
    current.setdefault("bluejammer", {})["control_map_path"] = path
    settings.save_settings(current)


def test_parse_map_roundtrip_and_failsafe_default(home):
    good = _map_file(home, "map.json", {
        "validated": True,
        "http_calls": {"Idle": IDLE, "WiFi": ["POST", "/mode", "wifi"]},
    })
    cmap = choose_control_map(good)
    assert cmap.validated
    assert cmap.http_calls[Mode.IDLE] == ("POST", "/mode", "idle")
    assert cmap.has_http(Mode.WIFI)
    # A missing validation flag cannot establish that a map is safe.
    nomark = _map_file(home, "nomark.json", {"http_calls": {"Idle": IDLE}})
    assert choose_control_map(nomark).validated is False


def test_chosen_path_is_saved_and_loaded_back(home):
    good = _map_file(home, "map.json", {"validated": True, "http_calls": {"Idle": IDLE}})
    choose_control_map(good)
    assert settings.load_settings()["bluejammer"]["control_map_path"] == good
    saved = load_saved_control_map()
    assert saved.state is SavedMapState.VALIDATED
    assert saved.loaded and saved.path == good
    assert saved.control_map.has_http(Mode.IDLE)
    assert describe_control_map(saved.control_map) == (
        "Control map loaded (1 web-UI) — full control active.")


def test_nothing_saved_gives_the_empty_map():
    saved = load_saved_control_map()
    assert saved.state is SavedMapState.NONE
    assert not saved.loaded
    assert saved.control_map.validated is False
    assert not saved.control_map.http_calls and not saved.control_map.uart_frames


def test_malformed_choice_raises_and_remembers_nothing(home):
    broken = _map_file(home, "broken.json", "{not json")
    with pytest.raises(ValueError):
        choose_control_map(broken)
    assert load_saved_control_map().state is SavedMapState.NONE


@pytest.mark.parametrize("body", ["{not json", {"http_calls": {"Sideways": IDLE}}, "[1, 2]"])
def test_saved_map_that_cannot_be_read_is_reported(home, body):
    path = _map_file(home, "map.json", body)
    _remember(path)
    saved = load_saved_control_map()
    assert saved.state is SavedMapState.UNREADABLE
    assert saved.path == path
    assert saved.control_map.validated is False


def test_saved_path_to_a_missing_file_is_unreadable(home):
    _remember(str(home / "gone.json"))
    assert load_saved_control_map().state is SavedMapState.UNREADABLE


def test_saved_number_is_not_opened_as_a_file_descriptor(home):
    path = _map_file(home, "map.json", {"validated": True, "http_calls": {"Idle": IDLE}})
    fd = os.open(path, os.O_RDONLY)
    try:
        _remember(fd)
        assert load_saved_control_map().state is SavedMapState.UNREADABLE
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


@pytest.mark.parametrize("marked", [
    {"validated": False}, {}, {"validated": "false"}, {"validated": "true"},
    {"validated": 1}, {"validated": [True]}, {"validated": None}])
def test_unvalidated_saved_map_loads_but_will_not_send(home, marked):
    path = _map_file(home, "map.json", {**marked, "http_calls": {"Idle": IDLE}})
    choose_control_map(path)
    saved = load_saved_control_map()
    assert saved.state is SavedMapState.NOT_VALIDATED
    assert saved.loaded
    assert describe_control_map(saved.control_map) == (
        "Control map loaded but not marked validated — it will not send.")

    sent = []
    controller = BlueJammerController(
        HttpTransport(lambda method, url, body: sent.append(body) or 200),
        saved.control_map)
    with pytest.raises(ControlUnavailable, match="not captured/validated"):
        controller.stop()
    with pytest.raises(ControlUnavailable, match="not captured/validated"):
        controller.set_mode(Mode.WIFI, confirm_unsafe=True)
    assert sent == []
    assert controller.available is False
