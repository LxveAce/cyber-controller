"""Local network references and a separate, anonymous upload destination check."""

import os
import re
import shutil
import socket
import sys
from dataclasses import asdict, dataclass
from http.client import HTTPException
from ipaddress import ip_address

import psutil

from src.core import tool_process, wardrive_upload

DESTINATIONS = {key: (provider.label, provider.url)
                for key, provider in wardrive_upload.PROVIDERS.items()}
DESTINATIONS["wardrift"] = ("Wardrift", "https://wardrift.net/v1/ingest/signals")


@dataclass(frozen=True)
class Wifi:
    interface: str = ""
    network: str | None = None
    saved: tuple[str, ...] | None = None


def open_setup() -> bool:
    """Request the system settings pane. Launch does not imply association."""
    try:
        if sys.platform == "win32":
            os.startfile("ms-settings:network-wifi")
            return True
        if sys.platform == "darwin":
            from AppKit import NSWorkspace
            from Foundation import NSURL
            url = NSURL.URLWithString_("x-apple.systempreferences:com.apple.wifi-settings-extension")
            return bool(NSWorkspace.sharedWorkspace().openURL_(url))
        if sys.platform.startswith("linux"):
            from gi.repository import Gio, GLib
            for name in ("gnome-wifi-panel.desktop", "nm-connection-editor.desktop"):
                try:
                    panel = Gio.DesktopAppInfo.new(name)
                    if panel and panel.launch([], None):
                        return True
                except GLib.Error:
                    continue
    except (ImportError, AttributeError, OSError, RuntimeError):
        return False
    return False


def _read(program, *args):
    result = tool_process.capture(
        tool_process.Command([program, *args], tool_process.Touch.COMPUTER), whole=5)
    return result.stdout if result.code == 0 else None


def _windows(netsh):
    status = _read(netsh, "wlan", "show", "interfaces") or ""
    choices = _read(netsh, "wlan", "show", "profiles")
    saved = None
    if choices is not None:
        names = re.findall(r"(?im)^[ \t]*(?:All User|Current User|Group Policy) Profile[ \t]*:[ \t]*(.+)$",
                           choices)
        if names or re.search(r"(?im)^User profiles\s*\n-+\s*<None>\s*$", choices):
            saved = tuple(name.strip() for name in names)
    interface = ""
    for block in re.split(r"(?im)^[ \t]*Name[ \t]*:", status)[1:]:
        lines = block.splitlines()
        if not lines:
            continue
        fields = {}
        for line in lines[1:]:
            key, _, value = line.partition(":")
            fields[key.strip().lower()] = value.strip()
        name = lines[0].strip()
        if fields.get("state", "").lower() == "connected" and fields.get("ssid"):
            return Wifi(name, fields["ssid"], saved)
        if fields.get("state", "").lower() == "disconnected":
            interface = name
    return Wifi(interface, "" if interface else None, saved)


def _linux(nmcli):
    def rows(fields, *args):
        return _read(nmcli, "-t", "-e", "no", "-f", fields, *args)

    devices = rows("DEVICE,TYPE,CONNECTION", "device", "status") or ""
    profiles = rows("TYPE,NAME", "connection", "show")
    saved = None if profiles is None else tuple(
        line.partition(":")[2] for line in profiles.splitlines()
        if line.partition(":")[0] in ("wifi", "802-11-wireless"))
    interface = ""
    for line in devices.splitlines():
        name, _, rest = line.partition(":")
        kind, _, connection = rest.partition(":")
        if kind == "wifi":
            interface = name
            if connection and connection != "--":
                return Wifi(name, connection, saved)
    return Wifi(interface, "" if interface else None, saved)


def system_wifi() -> Wifi:
    try:
        if sys.platform == "win32" and (netsh := shutil.which("netsh")):
            return _windows(netsh)
        if sys.platform.startswith("linux") and (nmcli := shutil.which("nmcli")):
            return _linux(nmcli)
        if sys.platform == "darwin":
            import CoreWLAN
            card = CoreWLAN.CWWiFiClient.sharedWiFiClient().interface()
            if card:
                config = card.configuration()
                saved = tuple(p.ssid() for p in config.networkProfiles() if p.ssid()) if config else None
                return Wifi(card.interfaceName(), card.ssid(), saved)
    except (ImportError, AttributeError, OSError, RuntimeError):
        pass
    return Wifi()


def active_addresses():
    """Local addressing alone says nothing about the route to a service."""
    stats = psutil.net_if_stats()
    addresses = {}
    for name, entries in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for entry in entries:
            if entry.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = ip_address(entry.address.split("%")[0])
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                addresses.setdefault(name, []).append(str(ip))
    return addresses


def local_status() -> dict:
    wifi = system_wifi()
    try:
        addresses = active_addresses()
    except (OSError, psutil.Error, ValueError):
        return dict(asdict(wifi), host="unknown", address=None)
    return dict(asdict(wifi), host="addressed" if addresses else "offline",
                address=", ".join(addresses.get(wifi.interface, ())) or None)


def check(service: str) -> dict:
    label, url = DESTINATIONS[service]
    local = local_status()
    result = dict(kind="wifiCheck", local=local, service=service, label=label)
    if local["host"] == "offline":
        return dict(result, state="offline")
    try:
        status, _ = wardrive_upload.https_request("HEAD", url, {}, None, 5)
    except (OSError, HTTPException):
        return dict(result, state="unreachable")
    if 400 <= status < 500:
        state = "rejected"
    elif 200 <= status < 400:
        state = "reachable"
    else:
        state = "unavailable"
    return dict(result, state=state, status=status)
