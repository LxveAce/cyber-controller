import json
from datetime import date, timedelta

import pytest

from src.core.toolkit import reference_list
from src.core.toolkit.reference_index import ReferenceEntry
from src.core.toolkit.reference_list import BadList, parse

READ_ON = date(2026, 12, 28)
NOT_READ = {"flipperzero_protobuf_py", "Flipper protobuf definitions", "Flipper Lab"}
BUNDLED = {"aircrack-ng suite", "esptool", "MapLibre GL JS", "PMTiles"}
# Every field of every tool, in order, written out so that a slip in the shipped file fails.
# Priority, name, what it does, link, licence, where that was read, use, and the citation of the
# licence when it is not the link itself.
PINNED = {
    ("packets", "Packets and capture files"): (
        (1, "Wireshark, TShark and dumpcap",
         "The packet analyser, its command line and its capture program.",
         "https://gitlab.com/wireshark/wireshark", "GPL-2.0+", "COPYING", "run match", None),
        (1, "capinfos, editcap and mergecap",
         "Show facts about a capture file, convert and split captures, and merge them.",
         "https://www.wireshark.org/docs/man-pages/", "GPL-2.0+", "COPYING and capinfos.c",
         "run match", None),
        (1, "Npcap", "The Windows capture driver.", "https://npcap.com",
         "own EULA, not open source", "LICENSE", "",
         "https://raw.githubusercontent.com/nmap/npcap/master/LICENSE"),
        (2, "libpcap and tcpdump", "The capture library and its command.",
         "https://github.com/the-tcpdump-group/libpcap", "BSD-3", "LICENSE", "code", None),
        (2, "Zeek", "Turns traffic into connection logs.", "https://github.com/zeek/zeek", "BSD-3",
         "COPYING", "run match", None),
        (3, "Suricata", "Intrusion detection.", "https://github.com/OISF/suricata", "GPL-2.0",
         "LICENSE", "run", None),
        (3, "Arkime", "Capture search.", "https://github.com/arkime/arkime", "Apache-2.0",
         "LICENSE", "match", None),
        (3, "termshark", "A terminal front end over TShark.", "https://github.com/gcla/termshark",
         "MIT", "LICENSE", "code", None),
        (3, "PyShark", "A Python front end over TShark.", "https://github.com/KimiNewt/pyshark",
         "MIT", "LICENSE.txt", "code", None),
        (3, "dpkt", "A packet reader.", "https://github.com/kbandla/dpkt", "BSD-3", "LICENSE",
         "code", None),
        (3, "python-pcapng", "A PCAPNG reader.", "https://github.com/rshk/python-pcapng",
         "Apache-2.0", "LICENSE", "code", None),
        (3, "Scapy", "A packet toolkit.", "https://github.com/secdev/scapy", "GPL-2.0", "LICENSE",
         "", None),
        (3, "USBPcap", "USB capture on Windows.", "https://github.com/desowin/usbpcap",
         "driver GPL-2.0, command BSD-2", "README", "run", None),
    ),
    ("wireless", "Wi-Fi, Bluetooth, hosts, recovery"): (
        (1, "aircrack-ng suite",
         "Wi-Fi capture and key recovery, with airodump-ng and airdecap-ng.",
         "https://github.com/aircrack-ng/aircrack-ng", "GPL-2.0+ with an OpenSSL exception",
         "LICENSE and file headers", "run match",
         "https://raw.githubusercontent.com/aircrack-ng/aircrack-ng/master/LICENSE"),
        (1, "hcxtools", "Turns captures into the hashcat format with hcxpcapngtool.",
         "https://github.com/ZerBea/hcxtools", "MIT", "license.txt", "run code", None),
        (1, "hashcat", "Password recovery on a graphics card.",
         "https://github.com/hashcat/hashcat", "MIT", "docs/license.txt", "run code", None),
        (1, "Kismet", "A wireless detector, logger and wardriver.",
         "https://github.com/kismetwireless/kismet", "GPL-2.0", "LICENSE", "run match", None),
        (1, "Nmap", "A host, port and service scanner.", "https://github.com/nmap/nmap",
         "NPSL 0.95, GPL-2 plus terms", "LICENSE", "run match",
         "https://raw.githubusercontent.com/nmap/nmap/master/LICENSE"),
        (2, "bettercap", "Wi-Fi, BLE and network recon.", "https://github.com/bettercap/bettercap",
         "GPL-3.0", "LICENSE.md", "run match", None),
        (2, "hcxdumptool", "Handshake capture on Linux.", "https://github.com/ZerBea/hcxdumptool",
         "MIT", "license.txt", "run code", None),
        (2, "BlueZ btmon", "A Bluetooth traffic monitor.", "https://github.com/bluez/bluez",
         "own files LGPL-2.1+, GPL-2.0+ as built", "file headers", "match",
         "https://raw.githubusercontent.com/bluez/bluez/master/monitor/main.c"),
        (2, "Sniffle", "BLE sniffer firmware and its host program.",
         "https://github.com/nccgroup/Sniffle", "GPL-3.0", "LICENSE", "run", None),
        (2, "AirGuard", "Finds trackers that follow you.", "https://github.com/seemoo-lab/AirGuard",
         "Apache-2.0", "LICENSE", "code", None),
        (2, "Chasing-Your-Tail-NG", "Finds followers in Kismet logs.",
         "https://github.com/ArgeliusLabs/Chasing-Your-Tail-NG", "MIT", "LICENSE", "code", None),
        (3, "John the Ripper", "Password recovery.", "https://github.com/openwall/john",
         "GPL-2.0+ with exceptions", "LICENSE", "run", None),
        (3, "btlejack", "A Bluetooth sniffing hardware tool.",
         "https://github.com/virtualabs/btlejack", "MIT", "LICENSE", "code", None),
        (3, "Ubertooth", "A Bluetooth sniffing hardware tool.",
         "https://github.com/greatscottgadgets/ubertooth", "GPL-2.0", "licence file", "run", None),
        (3, "Sparrow-wifi", "A Wi-Fi, BLE and GPS survey window.",
         "https://github.com/ghostop14/sparrow-wifi", "GPL-3.0", "LICENSE", "match", None),
        (3, "naabu", "A fast port scanner.", "https://github.com/projectdiscovery/naabu", "MIT",
         "LICENSE.md", "run code", None),
        (3, "ZMap", "A fast port scanner.", "https://github.com/zmap/zmap", "Apache-2.0", "LICENSE",
         "run code", None),
        (3, "arp-scan", "A LAN scanner.", "https://github.com/royhills/arp-scan", "GPL-3.0",
         "licence file", "run", None),
        (3, "masscan", "A large-range scanner.", "https://github.com/robertdavidgraham/masscan",
         "AGPL-3.0", "licence file", "run", None),
    ),
    ("sdr", "SDR, aircraft, signals"): (
        (1, "rtl_433", "Decodes sensors and remotes.", "https://github.com/merbanan/rtl_433",
         "GPL-2.0", "COPYING", "run match", None),
        (1, "rtl-sdr programs", "The receiver programs rtl_power, rtl_fm and rtl_sdr.",
         "https://gitea.osmocom.org/sdr/rtl-sdr", "GPL-2.0", "COPYING", "run", None),
        (1, "HackRF tools", "The HackRF programs hackrf_sweep and hackrf_info.",
         "https://github.com/greatscottgadgets/hackrf", "GPL-2.0", "COPYING", "run", None),
        (1, "readsb", "An aircraft decoder.", "https://github.com/wiedehopf/readsb", "GPL-3.0+",
         "LICENSE", "run", None),
        (1, "dump1090-fa", "An aircraft decoder.", "https://github.com/flightaware/dump1090",
         "GPL-2.0+", "LICENSE", "run", None),
        (2, "dump1090", "The original aircraft decoder.", "https://github.com/antirez/dump1090",
         "BSD-3", "LICENSE", "code", None),
        (2, "tar1090", "An aircraft web map.", "https://github.com/wiedehopf/tar1090", "GPL-2.0",
         "LICENSE", "match", None),
        (2, "SoapySDR", "One interface to many radios.", "https://github.com/pothosware/SoapySDR",
         "Boost 1.0", "LICENSE_1_0.txt", "code", None),
        (2, "SDR++", "A receiver with a waterfall.",
         "https://github.com/AlexandreRouma/SDRPlusPlus", "GPL-3.0", "licence file", "match", None),
        (2, "GQRX", "A receiver with a waterfall.", "https://github.com/gqrx-sdr/gqrx", "GPL-3.0",
         "licence file", "match", None),
        (2, "SDRangel", "A receiver with a waterfall.", "https://github.com/f4exb/sdrangel",
         "GPL-3.0", "licence file", "match", None),
        (2, "Universal Radio Hacker", "Signal analysis.", "https://github.com/jopohl/urh",
         "GPL-3.0", "licence file", "match", None),
        (2, "inspectrum", "Signal analysis.", "https://github.com/miek/inspectrum", "GPL-3.0",
         "licence file", "match", None),
        (2, "SigMF", "The recording metadata standard.", "https://github.com/sigmf/SigMF",
         "CC BY-SA 4.0", "LICENSE.md", "match", None),
        (2, "sigmf-python", "The Python library for the recording metadata standard.",
         "https://github.com/sigmf/sigmf-python", "LGPL-3.0", "licence file", "match", None),
        (2, "multimon-ng", "A pager decoder.", "https://github.com/EliasOenal/multimon-ng",
         "GPL-2.0", "COPYING", "run", None),
        (3, "direwolf", "An APRS decoder.", "https://github.com/wb2osz/direwolf", "GPL-2.0",
         "licence file", "run", None),
        (3, "AIS-catcher", "A ship decoder.", "https://github.com/jvde-github/AIS-catcher",
         "GPL-3.0", "licence file", "run", None),
        (3, "SatDump", "A satellite decoder.", "https://github.com/SatDump/SatDump", "GPL-3.0",
         "licence file", "run", None),
        (3, "GNU Radio", "A signal toolkit.", "https://github.com/gnuradio/gnuradio", "GPL-3.0",
         "licence file", "run", None),
        (3, "gr-lora_sdr", "A LoRa decoder for GNU Radio.",
         "https://github.com/tapparelj/gr-lora_sdr", "GPL-3.0", "licence file", "run", None),
    ),
    ("lora", "LoRa and mesh"): (
        (1, "Meshtastic Python command line", "The Meshtastic command line.",
         "https://github.com/meshtastic/python", "GPL-3.0", "LICENSE.md", "run match", None),
        (1, "Meshtastic protobufs", "The Meshtastic wire definitions.",
         "https://github.com/meshtastic/protobufs", "GPL-3.0", "LICENSE", "match", None),
        (1, "MeshCore firmware", "The MeshCore mesh firmware.",
         "https://github.com/meshcore-dev/MeshCore", "MIT", "license.txt", "code", None),
        (1, "meshcore_py", "The MeshCore Python library.",
         "https://github.com/meshcore-dev/meshcore_py", "MIT", "LICENSE", "code", None),
        (2, "lora-packet", "A LoRaWAN decoder.", "https://github.com/anthonykirby/lora-packet",
         "MIT", "LICENSE", "code", None),
        (2, "ChirpStack", "A LoRaWAN network server.", "https://github.com/chirpstack/chirpstack",
         "MIT", "LICENSE", "code", None),
        (3, "Reticulum and RNode", "A mesh stack and its radio firmware.",
         "https://github.com/markqvist/Reticulum", "Reticulum License, RNode GPL-3.0+",
         "LICENSE of each and the file headers of RNode", "run match",
         "https://raw.githubusercontent.com/markqvist/Reticulum/master/LICENSE"),
    ),
    ("devices", "Devices, firmware, consoles"): (
        (1, "esptool", "ESP flashing.", "https://github.com/espressif/esptool", "GPL-2.0+",
         "LICENSE and pyproject.toml", "run",
         "https://raw.githubusercontent.com/espressif/esptool/v5.6.0/LICENSE"),
        (1, "cc2538-bsl", "TI CC13xx and CC26xx flashing.", "https://github.com/JelmerT/cc2538-bsl",
         "BSD-3", "LICENSE.md", "run code", None),
        (1, "dfu-util", "USB flashing.", "https://sourceforge.net/p/dfu-util/", "GPL-2.0",
         "COPYING", "run", None),
        (1, "adafruit-nrfutil", "nRF flashing.",
         "https://github.com/adafruit/Adafruit_nRF52_nrfutil", "BSD-3", "license.txt", "run", None),
        (1, "Android platform-tools", "The Android tools that hold adb.",
         "https://developer.android.com/studio/terms", "Google SDK terms", "terms page", "run",
         None),
        (2, "esp-idf-monitor", "A serial monitor that decodes crashes.",
         "https://github.com/espressif/esp-idf-monitor", "Apache-2.0", "LICENSE", "code", None),
        (2, "picotool", "The RP2040 and RP2350 tool.", "https://github.com/raspberrypi/picotool",
         "BSD-3", "LICENSE.TXT", "run code", None),
        (2, "Raspberry Pi Imager", "An image writer.", "https://github.com/raspberrypi/rpi-imager",
         "Apache-2.0", "license.txt", "match code", None),
        (2, "balenaEtcher", "An image writer.", "https://github.com/balena-io/etcher", "Apache-2.0",
         "LICENSE", "match code", None),
        (3, "Rufus", "A USB boot maker.", "https://github.com/pbatard/rufus", "GPL-3.0",
         "licence file", "match", None),
        (3, "Ventoy", "A USB boot maker.", "https://github.com/ventoy/Ventoy", "GPL-3.0",
         "licence file", "match", None),
        (3, "esptool-js", "ESP flashing from a browser.", "https://github.com/espressif/esptool-js",
         "Apache-2.0", "LICENSE", "code", None),
        (3, "pyserial miniterm", "A serial terminal.", "https://github.com/pyserial/pyserial",
         "BSD-3", "LICENSE.txt", "code", None),
        (3, "PuTTY", "A serial terminal.",
         "https://www.chiark.greenend.org.uk/~sgtatham/putty/licence.html", "MIT", "licence page",
         "code", None),
        (3, "tio", "A serial terminal.", "https://github.com/tio/tio", "GPL-2.0+", "licence file",
         "match", None),
    ),
    ("flipper", "Flipper"): (
        (1, "qFlipper and its command line", "The Flipper updater.",
         "https://github.com/flipperdevices/qFlipper", "GPL-3.0", "LICENSE", "run", None),
        (1, "Flipper firmware", "Serial commands and file formats.",
         "https://github.com/flipperdevices/flipperzero-firmware", "GPL-3.0", "LICENSE", "match",
         None),
        (2, "pyFlipper", "A Python wrapper for the Flipper serial commands.",
         "https://github.com/wh00hw/pyFlipper", "MIT", "LICENSE", "code", None),
        (3, "ufbt", "Builds and launches Flipper apps.",
         "https://github.com/flipperdevices/flipperzero-ufbt", "GPL-3.0+", "licence file", "run",
         None),
        (3, "flipperzero_protobuf_py", "The Flipper remote protocol in Python.",
         "https://github.com/flipperdevices/flipperzero_protobuf_py",
         "declares BSD-3, no licence file", "pyproject.toml", "", None),
        (3, "Flipper protobuf definitions", "The definitions of the Flipper remote protocol.",
         "https://github.com/flipperdevices/flipperzero-protobuf", "none found", "none found",
         "match", None),
        (3, "Flipper Lab", "The Flipper web app.",
         "https://github.com/flipperdevices/lab.flipper.net", "declares MIT, no licence file",
         "frontend/package.json", "match",
         "https://raw.githubusercontent.com/flipperdevices/lab.flipper.net/HEAD/frontend/package.json"),
    ),
    ("survey", "Survey, maps, sensing"): (
        (1, "WiGLE WiFi Wardriving", "The WiGLE wardriving app.",
         "https://github.com/wiglenet/wigle-wifi-wardriving", "BSD-3", "LICENSE", "match code",
         None),
        (1, "WiGLE service and data", "The WiGLE network map service.",
         "https://wigle.net/eula.html", "individual, non-commercial data licence", "terms page", "",
         None),
        (1, "gpsd", "A GPS service.", "https://gitlab.com/gpsd/gpsd", "BSD-2", "COPYING", "run",
         None),
        (1, "MapLibre GL JS", "Map drawing.", "https://github.com/maplibre/maplibre-gl-js", "BSD-3",
         "LICENSE.txt", "code",
         "https://raw.githubusercontent.com/maplibre/maplibre-gl-js/v6.22.0/LICENSE.txt"),
        (1, "PMTiles", "Map tile files.", "https://github.com/protomaps/PMTiles", "BSD-3",
         "LICENSE", "code", "https://raw.githubusercontent.com/protomaps/PMTiles/main/LICENSE"),
        (2, "opendroneid-core-c", "Drone Remote ID.",
         "https://github.com/opendroneid/opendroneid-core-c", "Apache-2.0", "LICENSE", "code",
         None),
        (2, "RuView", "Wi-Fi sensing.", "https://github.com/ruvnet/RuView", "MIT", "LICENSE",
         "code", None),
        (2, "esp-csi", "Wi-Fi sensing.", "https://github.com/espressif/esp-csi", "Apache-2.0",
         "LICENSE", "code", None),
        (3, "GPSBabel", "A GPS file converter.", "https://github.com/GPSBabel/gpsbabel", "GPL-2.0",
         "COPYING", "run", None),
        (3, "ATAK-CIV", "A team map app.",
         "https://github.com/deptofdefense/AndroidTacticalAssaultKit-CIV", "GPL-3.0", "LICENSE.md",
         "match", None),
    ),
}
NOTES = {
    "Wireshark, TShark and dumpcap": (
        "The deep scan runs TShark. Display filters, the protocol tree, conversations, endpoints,"
        " the I/O graph and followed streams should agree with it."),
    "capinfos, editcap and mergecap": (
        "Packet counts and duration should equal those of capinfos. A merge should order packets "
        "by frame time, as mergecap does."),
    "libpcap and tcpdump": "The app already reads through libpcap.",
    "Zeek": "Connection, DNS, HTTP and TLS records should agree with it.",
    "Suricata": "Run it over a saved file.",
    "Arkime": "Session search should agree with it.",
    "termshark": "Shows how to drive TShark as a child program.",
    "PyShark": "Shows how to drive TShark as a child program.",
    "dpkt": "A second reader in tests.",
    "python-pcapng": "A second reader in tests.",
    "USBPcap": "The app has no USB page yet.",
    "aircrack-ng suite": (
        "The app already runs it, and Windows builds also carry it. The access point and client "
        "table should agree with airodump-ng."),
    "hcxtools": "The app already runs it. The app's hash lines should equal its output.",
    "hashcat": "The app already runs it. Code may come from its own files.",
    "Kismet": (
        "The device list and alerts should agree with it, and exports with kismetdb_to_wiglecsv. "
        "Read its kismetdb files. Run it through its REST API."),
    "Nmap": (
        "The app already runs the user's own copy. Port states and service names should agree "
        "with it."),
    "bettercap": (
        "Live recon tables and scripted sessions should agree with it. Run it through its REST "
        "API."),
    "hcxdumptool": "Run it on Linux.",
    "BlueZ btmon": "The app reads btsnoop logs, so counts should agree.",
    "Sniffle": "Run it with its board, whose firmware the app lists. Read its captures.",
    "AirGuard": "Its rules for what counts as following.",
    "Chasing-Your-Tail-NG": "Its follower scoring.",
    "John the Ripper": "A further recovery engine.",
    "Sparrow-wifi": "The survey screen should agree with it.",
    "rtl_433": "The app already runs it. Its JSON fields should agree.",
    "rtl-sdr programs": "The app already runs rtl_power and rtl_fm.",
    "HackRF tools": "The app already runs them.",
    "readsb": "The app already runs it.",
    "dump1090-fa": "The app already runs it.",
    "tar1090": "The map and table should agree with it.",
    "SoapySDR": "Adds radios without a driver for each.",
    "SDR++": "The waterfall, tuning and bookmarks should agree with it.",
    "GQRX": "The waterfall, tuning and bookmarks should agree with it.",
    "SDRangel": "The waterfall, tuning and bookmarks should agree with it.",
    "Universal Radio Hacker": "The steps from recording to pulses to bits should agree with it.",
    "inspectrum": "The steps from recording to pulses to bits should agree with it.",
    "SigMF": "Recordings should follow its format.",
    "sigmf-python": "Recordings should follow its format.",
    "multimon-ng": "A new decoder entry.",
    "Meshtastic Python command line": (
        "The node list, channel and config views should agree with it."),
    "Meshtastic protobufs": "The wire format should agree with it.",
    "lora-packet": "Check the app's LoRaWAN decoding against it.",
    "ChirpStack": "Check the app's LoRaWAN decoding against it.",
    "esptool": "The app already runs it as its own process, and its builds also ship it.",
    "cc2538-bsl": "The app already runs it.",
    "dfu-util": "The app already runs it.",
    "adafruit-nrfutil": "The app already runs it.",
    "Android platform-tools": "The app already runs the user's own copy.",
    "esp-idf-monitor": "Crash decoding in Console.",
    "Raspberry Pi Imager": (
        "A write should be followed by a verify, as it does. Take only its own code, because the "
        "libraries it uses have other licences."),
    "balenaEtcher": "A write should be followed by a verify, as it does.",
    "tio": "Reconnect and logging should agree with it.",
    "qFlipper and its command line": "The app already runs it.",
    "Flipper firmware": (
        "Command behaviour and the .sub, .nfc and .ir formats should agree with it."),
    "WiGLE WiFi Wardriving": (
        "The survey screen and CSV columns should agree with it. The app writes WiGLE CSV."),
    "gpsd": "The app connects to the user's own running service. It does not start it.",
    "MapLibre GL JS": "Already in the app with its licence file.",
    "PMTiles": "Already in the app with its licence file.",
    "opendroneid-core-c": "Check the app's Remote ID decoding against it.",
    "RuView": "The app already has a RuView client.",
    "ATAK-CIV": "The app's markers and mission packages should open in it.",
}
LIMITS = {
    "Npcap": (
        "The user installs it, and the app only loads it. Never ship or fetch it. Its licence "
        "forbids redistribution, and use in other software, without special permission. The free "
        "licence covers five copies, computers and users. Copies used only with Nmap, Wireshark "
        "or Microsoft Defender for Identity do not count toward that, but copies used with this "
        "app do."),
    "Scapy": "Never import it into the app.",
    "USBPcap": "Only run it.",
    "Nmap": "Never bundle it, download it for the user or read its data files.",
    "arp-scan": "Only run it.",
    "masscan": "Only run it.",
    "SigMF": "Do not copy its schema file.",
    "Meshtastic protobufs": "Never copy its .proto or generated files.",
    "Reticulum and RNode": (
        "Reticulum's licence forbids use in any system whose functions include the ability to "
        "purposefully harm people. It also forbids any use, direct or indirect, in creating a "
        "training dataset for artificial intelligence, machine learning or language models, and "
        "any use that contributes to the training or development of such a model or algorithm. "
        "RNode has separate terms, the GPL, without these limits. Only run or match either one, "
        "and take no code from it."),
    "Android platform-tools": "Do not bundle it.",
    "Rufus": "Only match it.",
    "Ventoy": "Only match it.",
    "flipperzero_protobuf_py": (
        "Ask upstream first, because it includes the unlicensed definitions."),
    "Flipper protobuf definitions": "Do not copy it. Only match it.",
    "Flipper Lab": "Do not copy it. Only match it.",
    "WiGLE service and data": (
        "Upload, key check and your own account statistics only, which the app already does. Do "
        "not fetch or re-share its map or network data."),
}


@pytest.fixture(scope="module")
def shipped():
    return reference_list.load()


def two_tools():
    first = {
        "name": "Heron Reader",
        "does": "Reads saved tables.",
        "area": "tables",
        "url": "https://example.org/heron",
        "licence": "MIT",
        "licence_from": "LICENSE",
        "licence_url": "https://example.org/heron/LICENSE",
        "licence_read": True,
        "use": ["run", "match", "code"],
        "bundled": True,
        "priority": 1,
        "note": "A second reader for tests.",
        "limit": None,
    }
    second = first | {
        "name": "Plover Radio",
        "does": "Listens to one channel.",
        "area": "radio",
        "url": "https://example.org/plover",
        "licence": "GPL-2.0+",
        "licence_url": None,
        "use": ["run"],
        "bundled": False,
        "priority": 3,
        "note": None,
        "limit": "Only run it.",
    }
    return {
        "version": 1,
        "read_on": "2026-12-28",
        "areas": [{"id": "tables", "title": "Tables"}, {"id": "radio", "title": "Radio"}],
        "tools": [first, second],
    }


def as_bytes(data):
    return json.dumps(data).encode()


def refused(data, *words):
    with pytest.raises(BadList) as caught:
        parse(data if isinstance(data, bytes) else as_bytes(data))
    for word in words:
        assert word in str(caught.value)


def test_the_shipped_list_loads_whole(shipped):
    assert shipped.read_on == READ_ON
    assert len(shipped.tools) == 92
    assert len({tool.entry.source_url for tool in shipped.tools}) == 92
    for tool in shipped.tools:
        assert type(tool.entry) is ReferenceEntry
        assert tool.entry.kind == "tool"
        assert tool.entry.evidence_date == READ_ON
        assert tool.entry.revision is None and tool.entry.prerequisites == ()


def test_it_is_read_once(shipped):
    assert reference_list.load() is shipped


def test_every_tool_keeps_its_place_and_its_facts(shipped):
    expected = [
        (area, priority, name, does, url, licence, licence_from, tuple(use.split()),
         None if name in NOT_READ and cite is None else cite or url)
        for (area, _title), rows in PINNED.items()
        for priority, name, does, url, licence, licence_from, use, cite in rows]
    assert shipped.areas == tuple(PINNED)
    assert len(expected) == 92
    assert [(tool.area, tool.priority, tool.entry.name, tool.entry.description,
             tool.entry.source_url, tool.licence, tool.licence_from, tool.use,
             tool.entry.licence_url) for tool in shipped.tools] == expected


def test_each_note_and_limit_is_kept_word_for_word(shipped):
    assert {tool.entry.name: tool.note for tool in shipped.tools if tool.note} == NOTES
    assert {tool.entry.name: tool.limit for tool in shipped.tools if tool.limit} == LIMITS


def test_only_four_tools_are_shipped_with_the_app(shipped):
    assert {tool.entry.name for tool in shipped.tools if tool.bundled} == BUNDLED


@pytest.mark.parametrize("words, count", [
    ("BSD-3", 12), ("bsd-3 maplibre", 1), ("AGPL-3.0", 1), ("Boost", 1), ("esptool GPL-2.0+", 1),
    ("maplibre AGPL-3.0", 0),
])
def test_a_licence_is_found_by_its_name(shipped, words, count):
    assert len(shipped.index().search(words, as_of=READ_ON, max_age_days=365)) == count


def test_no_sentence_carries_a_marking_of_the_working_notes(shipped):
    for tool in shipped.tools:
        # The licence is left out: "CC BY-SA" is a licence's own name.
        words = " ".join((tool.entry.name, tool.entry.description, tool.licence_from,
                          tool.note or "", tool.limit or "")).split()
        assert not {"RUN", "MATCH", "CODE", "P1", "P2", "P3", "CC"} & {
            word.strip(".,()") for word in words}, tool.entry.name


def test_loading_and_searching_never_probe_open_or_run_anything(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The list must never probe, open or run anything")

    for target in ("shutil.which", "subprocess.Popen", "webbrowser.open", "socket.getaddrinfo"):
        monkeypatch.setattr(target, unexpected)
    reference_list.load.cache_clear()
    found = reference_list.load().index().search("tshark", as_of=READ_ON, max_age_days=365)
    assert "Wireshark, TShark and dumpcap" in [match.entry.name for match in found]


def test_a_search_marks_unread_licences_and_old_readings(shipped):
    index = shipped.index()
    today = index.search("", as_of=READ_ON, max_age_days=365)
    assert len(today) == 92
    assert {m.entry.name for m in today if "unverified_licence" in m.issues} == NOT_READ
    assert not any("stale_evidence" in match.issues for match in today)
    later = index.search("", as_of=READ_ON + timedelta(days=366), max_age_days=365)
    assert len(later) == 92
    assert all("stale_evidence" in match.issues for match in later)


def test_an_entry_is_derived_from_the_file():
    listed = parse(as_bytes(two_tools()))
    heron, plover = listed.tools
    assert listed.areas == (("tables", "Tables"), ("radio", "Radio"))
    assert heron.entry == ReferenceEntry(
        kind="tool", name="Heron Reader", description="Reads saved tables.",
        source_url="https://example.org/heron", support="external", evidence_date=READ_ON,
        licence_url="https://example.org/heron/LICENSE", licence_verified=True)
    assert (heron.area, heron.licence, heron.licence_from, heron.use, heron.bundled,
            heron.priority, heron.note, heron.limit) == (
        "tables", "MIT", "LICENSE", ("run", "match", "code"), True, 1,
        "A second reader for tests.", None)
    assert plover.entry.licence_url == "https://example.org/plover"


@pytest.mark.parametrize("use, support", [
    (["run", "match"], "external"),
    (["run"], "external"), (["run", "code"], "external"), (["code"], "library"),
    (["match", "code"], "library"), (["match"], "unknown"), ([], "unknown"),
])
def test_support_follows_use_and_never_claims_a_comparison(use, support):
    data = two_tools()
    data["tools"][1] |= {"use": use, "licence": "BSD-3"}
    assert parse(as_bytes(data)).tools[1].entry.support == support


def test_shipped_tools_for_running_and_matching_are_external(shipped):
    entries = [tool.entry for tool in shipped.tools if tool.use == ("run", "match")]
    assert len(entries) == 10
    for entry in entries:
        assert entry.support == "external", entry.name


def test_an_unread_licence_gets_no_link_of_its_own():
    data = two_tools()
    data["tools"][1]["licence_read"] = False
    entry = parse(as_bytes(data)).tools[1].entry
    assert entry.licence_url is None and entry.licence_verified is False


@pytest.mark.parametrize("key", sorted(two_tools()["tools"][0]))
def test_every_key_of_a_tool_is_required(key):
    data = two_tools()
    del data["tools"][1][key]
    refused(data, "tool 2" if key == "name" else "Plover Radio", key)


@pytest.mark.parametrize("fields, field", [
    ({"install": "x"}, "install"),
    ({"name": "Heron Reader"}, "name"),
    ({"url": "https://example.org/heron"}, "url"),
    ({"url": "http://example.org/plover"}, "url"),
    ({"url": "https://example.org/setup.exe"}, "url"),
    ({"licence_url": "https://example.org/a?b"}, "licence_url"),
    ({"area": "kites"}, "area"),
    ({"area": "tables"}, "radio"),
    ({"use": ["match", "run"]}, "use"),
    ({"use": ["run", "run"]}, "use"),
    ({"use": ["install"]}, "use"),
    ({"use": "run"}, "use"),
    ({"use": [["run"]]}, "use"),
    ({"use": [], "limit": None}, "limit"),
    ({"use": ["run", "code"]}, "code"),
    ({"bundled": True}, "licence_url"),
    ({"bundled": True, "licence_url": "https://example.org/l", "licence_read": False},
     "licence_read"),
    ({"bundled": True, "licence_url": "https://example.org/plover"}, "licence_url"),
    ({"bundled": 1}, "bundled"),
    ({"licence_read": "yes"}, "licence_read"),
    ({"priority": 4}, "priority"),
    ({"priority": True}, "priority"),
    ({"does": "See https://example.org"}, "does"),
    ({"licence": "GPL-2.0; MIT"}, "licence"),
    ({"licence_from": ""}, "licence_from"),
    ({"note": "pip install plover"}, "note"),
    ({"limit": "plover --install"}, "limit"),
    ({"name": "plover.exe"}, "name"),
    ({"does": None}, "does"),
])
def test_a_wrong_field_is_refused_by_name(fields, field):
    data = two_tools()
    data["tools"][1] |= fields
    name = "radio" if fields == {"area": "tables"} else fields.get("name", "Plover Radio")
    refused(data, name, field)


@pytest.mark.parametrize("licence, admitted", [
    ("MIT", True), ("BSD-2", True), ("BSD-3", True), ("Apache-2.0", True), ("Boost 1.0", True),
    ("GPL-3.0", False), ("LGPL-3.0", False), ("CC BY-SA 4.0", False), ("declares MIT", False),
])
def test_code_is_taken_only_under_a_licence_that_fits(licence, admitted):
    data = two_tools()
    data["tools"][1] |= {"use": ["code"], "licence": licence}
    if admitted:
        assert parse(as_bytes(data)).tools[1].use == ("code",)
    else:
        refused(data, "Plover Radio", "use", "code")


def test_a_doubled_key_is_refused():
    text = as_bytes(two_tools())
    refused(text.replace(b'"priority": 3', b'"priority": 3, "priority": 2'),
            "Plover Radio", "priority")
    refused(text.replace(b'"version": 1', b'"version": 1, "version": 1'), "version")


@pytest.mark.parametrize("change, word", [
    ({"version": 2}, "version"),
    ({"version": True}, "version"),
    ({"read_on": "28 December 2026"}, "read_on"),
    ({"read_on": "20261228"}, "read_on"),
    ({"extra": 1}, "extra"),
    ({"areas": []}, "area"),
    ({"areas": [{"id": "tables", "title": "Tables"}] * 2 + [{"id": "radio", "title": "Radio"}]},
     "tables"),
    ({"areas": [{"id": "tables"}, {"id": "radio", "title": "Radio"}]}, "title"),
    ({"areas": {}}, "areas"),
    ({"tools": {}}, "tools"),
    ({"tools": ["Heron Reader"]}, "tool 1"),
])
def test_a_wrong_list_is_refused(change, word):
    refused(two_tools() | change, word)


@pytest.mark.parametrize("data", [
    b"", b"\xff\xfe", b"[]", b"null", b"{", pytest.param(b"[" * 200_000, id="nested"),
])
def test_what_is_not_a_list_is_refused(data):
    refused(data)


def test_a_file_over_the_size_limit_is_refused():
    text = as_bytes(two_tools())
    assert parse(text.ljust(256 * 1024)).tools
    refused(text.ljust(256 * 1024 + 1), "256 KiB")


def test_more_than_400_tools_are_refused():
    data = two_tools()
    more = [data["tools"][1] | {"name": f"Plover {n}", "url": f"https://example.org/p{n}"}
            for n in range(399)]
    data["tools"][1:] = more
    assert len(parse(as_bytes(data)).tools) == 400
    data["tools"].append(more[0] | {"name": "Plover Last", "url": "https://example.org/last"})
    refused(data, "400")
