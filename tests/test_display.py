"""Whether a person can see a window opened by this process.

The platform, the environment and the Windows window station are all passed in or doubled, so
the cases run the same on every machine.
"""
from __future__ import annotations

import ctypes
import sys
import types

import pytest

from src.core import display

WSF_VISIBLE = 0x0001


@pytest.mark.parametrize("environ, expected", [
    ({}, False),
    ({"DISPLAY": ""}, False),
    ({"DISPLAY": ":0"}, True),
    ({"WAYLAND_DISPLAY": "wayland-0"}, True),
    ({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, True),
])
def test_linux_needs_an_x11_or_wayland_session(environ, expected):
    assert display.has_display(platform="linux", environ=environ) is expected


def test_macos_always_has_a_display():
    assert display.has_display(platform="darwin", environ={}) is True


@pytest.mark.parametrize("visible", [True, False])
def test_windows_follows_the_window_station(monkeypatch, visible):
    monkeypatch.setattr(display, "_window_station_visible", lambda: visible)
    assert display.has_display(platform="win32", environ={}) is visible


def test_defaults_read_this_process(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert display.has_display() is False and display.can_show_windows() is False
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert display.has_display() is True and display.can_show_windows() is True
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert display.has_display() is True and display.can_show_windows() is False


@pytest.mark.parametrize("frozen, environ, expected", [
    (False, {}, False),
    (False, {"DISPLAY": ":0"}, True),
    (False, {"WAYLAND_DISPLAY": "wayland-0"}, True),
    (True, {"DISPLAY": ":0"}, True),
    (True, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, True),
    (True, {"WAYLAND_DISPLAY": "wayland-0"}, False),
    (True, {}, False),
])
def test_packaged_linux_build_cannot_draw_on_wayland_alone(frozen, environ, expected):
    assert display.can_show_windows(platform="linux", frozen=frozen, environ=environ) is expected


@pytest.mark.parametrize("visible", [True, False])
def test_windows_dialogs_follow_the_window_station(monkeypatch, visible):
    monkeypatch.setattr(display, "_window_station_visible", lambda: visible)
    assert display.can_show_windows(platform="win32", frozen=True, environ={}) is visible


def fake_user32(*, flags, answers):
    """The two calls the probe makes, answering with scripted station flags. They are plain
    functions because the probe sets ctypes prototypes on them as attributes."""

    def get_station():
        return 0x1234

    def get_information(station, index, info, size, needed):
        assert (station, index) == (0x1234, 1), "asks for the flags of this process's station"
        if not answers:
            return 0
        info._obj.dwFlags = flags
        return 1

    return types.SimpleNamespace(GetProcessWindowStation=get_station,
                                 GetUserObjectInformationW=get_information)


@pytest.mark.parametrize("flags, answers, expected", [
    (WSF_VISIBLE, True, True),
    (0, True, False),
    (WSF_VISIBLE, False, False),
])
def test_window_station_probe_reads_the_visible_flag(monkeypatch, flags, answers, expected):
    fake = fake_user32(flags=flags, answers=answers)
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: fake, raising=False)
    assert display._window_station_visible() is expected


@pytest.mark.skipif(sys.platform != "win32", reason="the real probe is a Windows call")
def test_real_window_station_probe_answers():
    assert display._window_station_visible() in (True, False)
