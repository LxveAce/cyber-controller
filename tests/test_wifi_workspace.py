"""Only synthetic desktop replies enter these adapter checks."""

import socket
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.uploads import connectivity as net


def test_windows_reads_names_only_and_keeps_colons():
    status = "Name : Other\nState : disconnected\nName : Wireless\nState : connected\nSSID : Room:2\n"
    profiles = "    All User Profile     : Room:2\n    Current User Profile : Cabin\n"
    with patch.object(net, "_read", side_effect=[status, profiles]) as run:
        assert net._windows("netsh") == net.Wifi("Wireless", "Room:2", ("Room:2", "Cabin"))
    assert [item.args for item in run.call_args_list] == [
        ("netsh", "wlan", "show", "interfaces"), ("netsh", "wlan", "show", "profiles")]


def test_absent_wifi_evidence_is_distinct_from_disconnected_and_no_saved_networks():
    with patch.object(net, "_read", side_effect=[None, None]):
        assert net._windows("netsh") == net.Wifi()
    with patch.object(net, "_read", side_effect=[
        "Name : Wireless\nState : disconnected\n", "User profiles\n-------------\n    <None>\n",
    ]):
        assert net._windows("netsh") == net.Wifi("Wireless", "", ())


def test_linux_saved_and_active_references_never_request_secrets():
    with patch.object(net, "_read", side_effect=[
        "eth0:ethernet:Cable\nwlan0:wifi:Guest:room\n",
        "802-11-wireless:Library\nethernet:Cable\nwifi:Guest:room\n",
    ]) as run:
        assert net._linux("nmcli") == net.Wifi("wlan0", "Guest:room", ("Library", "Guest:room"))
    assert [item.args[4:] for item in run.call_args_list] == [
        ("-f", "DEVICE,TYPE,CONNECTION", "device", "status"),
        ("-f", "TYPE,NAME", "connection", "show")]


def test_windows_handoff_uses_only_the_settings_uri(monkeypatch):
    launch = Mock()
    monkeypatch.setattr(net.sys, "platform", "win32")
    monkeypatch.setattr(net.os, "startfile", launch, raising=False)
    assert net.open_setup()
    launch.assert_called_once_with("ms-settings:network-wifi")
    launch.side_effect = OSError
    assert not net.open_setup()


def test_linux_handoff_asks_for_the_wifi_panel(monkeypatch):
    panel = Mock()
    gio = Mock()
    gio.DesktopAppInfo.new.return_value = panel
    monkeypatch.setitem(net.sys.modules, "gi.repository", SimpleNamespace(Gio=gio, GLib=Mock()))
    monkeypatch.setattr(net, "sys", SimpleNamespace(platform="linux"))
    assert net.open_setup()
    gio.DesktopAppInfo.new.assert_called_once_with("gnome-wifi-panel.desktop")
    panel.launch.assert_called_once_with([], None)


def test_mac_handoff_and_hidden_network_name(monkeypatch):
    workspace = Mock()
    card = Mock()
    card.ssid.return_value = card.configuration.return_value = None
    card.interfaceName.return_value = "en0"
    wlan = Mock()
    wlan.CWWiFiClient.sharedWiFiClient.return_value.interface.return_value = card
    monkeypatch.setitem(net.sys.modules, "AppKit", SimpleNamespace(NSWorkspace=workspace))
    monkeypatch.setitem(net.sys.modules, "Foundation", SimpleNamespace(
        NSURL=SimpleNamespace(URLWithString_=str)))
    monkeypatch.setitem(net.sys.modules, "CoreWLAN", wlan)
    monkeypatch.setattr(net, "sys", SimpleNamespace(platform="darwin"))
    assert net.open_setup()
    workspace.sharedWorkspace.return_value.openURL_.assert_called_once_with(
        "x-apple.systempreferences:com.apple.wifi-settings-extension")
    assert net.system_wifi() == net.Wifi("en0", None, None)


def test_disconnected_wifi_with_another_active_connection():
    def address(value):
        return SimpleNamespace(address=value, family=socket.AF_INET6 if ":" in value else socket.AF_INET)

    with (patch.object(net, "system_wifi", return_value=net.Wifi("wlan0")),
          patch.object(net.psutil, "net_if_stats", return_value={
              key: SimpleNamespace(isup=key != "wlan0") for key in ["wlan0", "eth0", "lo"]}),
          patch.object(net.psutil, "net_if_addrs", return_value={
              "lo": [address("127.0.0.1")], "wlan0": [address("192.0.2.7")],
              "eth0": [address("fe80::1%eth0"), address("2001:db8::1")]})):
        assert net.active_addresses() == {"eth0": ["2001:db8::1"]}
        assert net.local_status()["address"] is None
        assert net.local_status()["host"] == "addressed"


@pytest.mark.parametrize("status,state", [(204, "reachable"), (302, "reachable"),
                                          (403, "rejected"), (503, "unavailable")])
def test_fixed_anonymous_request_discards_reply(status, state):
    with (patch.object(net, "local_status", return_value={"host": "addressed"}),
          patch.object(net.wardrive_upload, "https_request", return_value=(status, "ignored")) as send):
        result = net.check("wigle")
        assert result["state"] == state and result["status"] == status
        assert "ignored" not in str(result)
        send.assert_called_once_with("HEAD", "https://api.wigle.net/api/v2/file/upload", {}, None, 5)


def test_transport_error_does_not_claim_the_desktop_is_offline():
    with (patch.object(net, "local_status", return_value={"host": "addressed"}),
          patch.object(net.wardrive_upload, "https_request", side_effect=TimeoutError)):
        result = net.check("wardrift")
        assert result["state"] == "unreachable" and result["local"]["host"] == "addressed"
