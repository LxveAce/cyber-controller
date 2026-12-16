"""Reconstruct ESP32 menus for the web Device View. The board draws its own TFT menu and
exposes only a serial CLI, so this tree binds each leaf to a real command. ``menu_tree``
includes the shared safety classifier's danger label for confirmation. The Operate
console and Devices terminal handle commands without Qt.
"""
from __future__ import annotations

from typing import Optional

from src.core import safety


class MenuNode:
    """A single menu entry: a submenu (children) or a leaf bound to a serial command."""

    def __init__(self, label: str, *, command: Optional[str] = None,
                 needs_arg: bool = False, children: "Optional[list[MenuNode]]" = None):
        self.label = label
        self.command = command
        self.needs_arg = needs_arg   # The menu can't supply required arguments.
        self.children = children or []

    @property
    def is_menu(self) -> bool:
        return bool(self.children)


def marauder_menu() -> "list[MenuNode]":
    M = MenuNode
    return [
        M("WiFi", children=[
            M("Scan APs", command="scanall"),
            M("Scan Stations", command="scanall"),
            M("Attacks", children=[
                M("Beacon Spam", command="attack -t beacon -r"),
                M("Rick Roll", command="attack -t rickroll"),
                M("Deauth", command="attack -t deauth"),
                M("Probe Flood", command="attack -t probe"),
            ]),
            M("Sniffers", children=[
                M("Beacon Sniff", command="sniffbeacon"),
                M("Deauth Sniff", command="sniffdeauth"),
                M("PMKID", command="sniffpmkid"),
                M("Raw", command="sniffraw"),
                M("Probe Sniff", command="sniffprobe"),
                M("SAE Commit Sniff", command="sniffsae"),
                M("Pwnagotchi Sniff", command="sniffpwn"),
                M("Pinescan Sniff", command="sniffpinescan"),
                M("Multi-SSID Sniff", command="sniffmultissid"),
                M("Packet Count", command="packetcount"),
            ]),
            M("Lists", children=[
                M("Access points", command="list -a"),
                M("Stations", command="list -c"),
                M("SSIDs", command="list -s"),
                M("Probed names", command="list -p"),
                M("Pineapple-like APs", command="list -x"),
                M("Multi-SSID APs", command="list -m"),
                M("Access point details…", command="info -a <idx>", needs_arg=True),
            ]),
            M("Select", children=[
                M("All access points", command="select -a all"),
                M("All stations", command="select -c all"),
                M("Access point…", command="select -a <idx>", needs_arg=True),
                M("Station…", command="select -c <idx>", needs_arg=True),
                M("SSID…", command="select -s <idx>", needs_arg=True),
            ]),
            M("Clear", children=[
                M("Access points", command="clearlist -a"),
                M("Stations", command="clearlist -c"),
                M("SSIDs", command="clearlist -s"),
            ]),
            M("Recon", children=[
                M("Wi-Fi recon", command="recon wifi"),
                M("Status", command="recon status"),
                M("Stop", command="recon stop"),
            ]),
            M("Channel", command="channel"),
            M("Stop", command="stopscan"),
        ]),
        M("Bluetooth", children=[
            M("BLE Scan", command="sniffbt"),
            M("BLE Spam", command="blespam -t all"),
            M("BLE Track", command="sniffbt -t airtag"),
            M("Flipper Zero Sniff", command="sniffbt -t flipper"),
            M("Flock Sniff", command="sniffbt -t flock"),
            M("Meta Glasses Sniff", command="sniffbt -t meta"),
            M("Skimmer Scan", command="sniffskim"),
            M("Bluetooth recon", command="recon ble"),
            M("Lists", children=[
                M("Bluetooth devices", command="list -b"),
                M("AirTags", command="list -t"),
                M("Flipper Zero devices", command="list -f"),
            ]),
        ]),
        M("Tracking", children=[
            M("MAC Tracker", command="mactrack"),
            M("Fox-hunt an access point…", command="foxhunt -w <idx>", needs_arg=True),
            M("Fox-hunt a station…", command="foxhunt -s <ap> <sta>", needs_arg=True),
            M("Fox-hunt a Bluetooth device…", command="foxhunt -b <idx>", needs_arg=True),
            M("Fox-hunt an AirTag…", command="foxhunt -t <idx>", needs_arg=True),
            M("Remote ID", children=[
                M("Scan", command="remoteid scan"),
                M("List", command="remoteid list"),
                M("Track…", command="remoteid track <idx>", needs_arg=True),
                M("Clear", command="remoteid clear"),
            ]),
            M("Stop", command="stopscan"),
        ]),
        M("GPS and wardrive", children=[
            M("GPS data", command="gpsdata"),
            M("NMEA stream", command="nmea"),
            M("Latitude", command="gps -g lat"),
            M("Longitude", command="gps -g lon"),
            M("Altitude", command="gps -g alt"),
            M("Wardrive", command="wardrive"),
            M("Start POI log", command="gpspoi -s"),
            M("Log a POI here", command="gpspoi -m"),
            M("Stop POI log", command="gpspoi -e"),
            M("Geofences", command="geofence list"),
            M("Stop", command="stopscan"),
        ]),
        M("Device", children=[
            M("Info", command="info"),
            M("Settings", command="settings"),
            M("Show brightness", command="brightness"),
            M("Cycle brightness", command="brightness -c"),
            M("Rainbow LED", command="led -p rainbow"),
            M("List SD card root", command="ls /"),
            M("Backup status", command="backupstatus"),
            M("GPS", children=[
                M("Fix status", command="gps -g fix"),
                M("Satellite count", command="gps -g sat"),
                M("Accuracy", command="gps -g accuracy"),
                M("Date and time", command="gps -g date"),
            ]),
            M("Reboot", command="reboot"),
        ]),
    ]


def ghostesp_menu() -> "list[MenuNode]":
    M = MenuNode
    return [
        M("WiFi", children=[
            M("Scan APs", command="scanap"),
            M("Scan Stations", command="scansta"),
            M("Attacks", children=[
                M("Deauth", command="attack -d"),
                M("Beacon Spam", command="beaconspam -r"),
                M("Rick Roll", command="beaconspam -rr"),
            ]),
            M("Capture", children=[
                M("Start", command="capture -eapol"),
                M("Stop", command="capture -stop"),
            ]),
            M("Evil Portal", children=[
                M("Start", command="startportal"),
                M("Stop", command="stopportal"),
            ]),
        ]),
        M("Bluetooth", children=[
            M("BLE Scan", command="blescan"),
            M("BLE Track", command="trackgatt"),
        ]),
        M("Wardrive", children=[
            M("Start", command="startwd"),
            M("Stop", command="startwd -s"),
        ]),
        M("Device", children=[
            M("Info", command="chipinfo"),
            M("GPS Info", command="gpsinfo"),
            M("SD Info", command="sd info"),
            M("Settings", command="settings"),
            M("Reboot", command="reboot"),
        ]),
    ]


def esp32div_stock_menu() -> "list[MenuNode]":
    M = MenuNode
    return [
        M("Touch-operated device", children=[
            M("Stock ESP32-DIV has no serial CLI — operate it from the on-device touchscreen."),
            M("Command control needs a serial fork of this firmware, which is not released yet."),
        ]),
    ]


def bruce_menu() -> "list[MenuNode]":
    M = MenuNode
    return [
        M("System", children=[
            M("Info", command="info"),
            M("Free Heap", command="free"),
            M("Uptime", command="uptime"),
            M("Reboot", command="reboot"),
        ]),
        M("Infrared", children=[
            M("IR Receive", command="ir rx"),
            M("IR Transmit", command="ir tx"),
        ]),
        M("Sub-GHz", children=[
            M("SubGHz Receive", command="subghz rx"),
            M("SubGHz Transmit", command="subghz tx"),
            M("Replay from File…", command="subghz tx_from_file", needs_arg=True),
        ]),
        M("BadUSB", children=[
            M("Run Ducky Script…", command="badusb run_from_file <script>", needs_arg=True),
        ]),
        M("Apps", children=[
            M("Open App…", command="loader open <app>", needs_arg=True),
        ]),
    ]


# firmware -> (display title, menu factory) for the web Device View
SKINS = {
    "marauder": ("ESP32 Marauder", marauder_menu),
    "ghostesp": ("GhostESP", ghostesp_menu),
    "esp32div": ("ESP32-DIV", esp32div_stock_menu),   # stock = touch-only note (no serial CLI)
    "bruce": ("Bruce", bruce_menu),
}
# The ESP32-DIV serial fork uses the Operate command grid.


def resolve_skin(firmware: "Optional[str]") -> "Optional[str]":
    """Map a firmware identifier to a SKINS key, tolerating separator drift (device_detect emits
    'esp32-div'/'ghostesp' while the skin keys are 'esp32div'/'ghostesp'). None if there is no skin."""
    if not firmware:
        return None
    key = firmware.strip().lower()
    if key in SKINS:
        return key
    squashed = key.replace("_", "").replace("-", "")
    return next((k for k in SKINS if k.replace("_", "").replace("-", "") == squashed), None)


def _command_info_index(skin_key: str) -> dict:
    """command-string -> CommandInfo for the firmware's protocol, so a menu leaf can pick up an AUTHORITATIVE
    danger annotation (e.g. Bruce 'subghz tx'). Best-effort — empty on any error."""
    try:
        from src.protocols import get_protocol
        return {getattr(ci, "name", ""): ci for ci in get_protocol(skin_key).get_commands()}
    except Exception:  # noqa: BLE001
        return {}


def _leaf_danger(command: "Optional[str]", label: str, info_by_cmd: dict) -> str:
    """Danger level for a menu leaf. Prefer the protocol's real CommandInfo (authoritative annotation);
    otherwise classify the command with the menu label as a description hint so the shared classifier can
    still catch a command whose danger is only in its label (e.g. 'Probe Flood')."""
    if not command:
        return ""
    ci = info_by_cmd.get(command)
    if ci is not None:
        return safety.classify(command, ci)
    from src.protocols.base import CommandInfo
    return safety.classify(command, CommandInfo(name=command, description=label or ""))


def _node_to_dict(node: MenuNode, info_by_cmd: dict) -> dict:
    if node.is_menu:
        return {"label": node.label, "children": [_node_to_dict(c, info_by_cmd) for c in node.children]}
    return {
        "label": node.label,
        "command": node.command,
        "needs_arg": node.needs_arg,
        "danger": _leaf_danger(node.command, node.label, info_by_cmd),
    }


def menu_tree(firmware: "Optional[str]") -> "Optional[dict]":
    """Serialize a firmware's reconstructed menu to a JSON-able tree (title + nested nodes, each leaf tagged
    with `command`/`needs_arg`/`danger`). None if the firmware has no skin."""
    key = resolve_skin(firmware)
    if key is None:
        return None
    title, factory = SKINS[key]
    info_by_cmd = _command_info_index(key)
    return {"firmware": key, "title": title,
            "root": [_node_to_dict(n, info_by_cmd) for n in factory()]}
