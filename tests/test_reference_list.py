import json
from datetime import date, timedelta

import pytest

from src.core.toolkit import reference_list
from src.core.toolkit.reference_index import ReferenceEntry
from src.core.toolkit.reference_list import BadList, parse

READ_ON = date(2026, 12, 28)
NOT_READ = {"flipperzero_protobuf_py", "Flipper protobuf definitions", "Flipper Lab"}
BUNDLED = {"aircrack-ng suite", "esptool", "MapLibre GL JS", "PMTiles"}
# What each tool may be used for, written out here so that a slip in the shipped file shows.
# Name, link, licence, use, and the licence citation when it is not the link itself.
PINNED = (
    ("Wireshark, TShark and dumpcap", "https://gitlab.com/wireshark/wireshark", "GPL-2.0+",
     "run match", None),
    ("capinfos, editcap and mergecap", "https://www.wireshark.org/docs/man-pages/", "GPL-2.0+",
     "run match", None),
    ("Npcap", "https://npcap.com", "own EULA, not open source", "",
     "https://raw.githubusercontent.com/nmap/npcap/master/LICENSE"),
    ("libpcap and tcpdump", "https://github.com/the-tcpdump-group/libpcap", "BSD-3", "code", None),
    ("Zeek", "https://github.com/zeek/zeek", "BSD-3", "run match", None),
    ("Suricata", "https://github.com/OISF/suricata", "GPL-2.0", "run", None),
    ("Arkime", "https://github.com/arkime/arkime", "Apache-2.0", "match", None),
    ("termshark", "https://github.com/gcla/termshark", "MIT", "code", None),
    ("PyShark", "https://github.com/KimiNewt/pyshark", "MIT", "code", None),
    ("dpkt", "https://github.com/kbandla/dpkt", "BSD-3", "code", None),
    ("python-pcapng", "https://github.com/rshk/python-pcapng", "Apache-2.0", "code", None),
    ("Scapy", "https://github.com/secdev/scapy", "GPL-2.0", "", None),
    ("USBPcap", "https://github.com/desowin/usbpcap", "driver GPL-2.0, command BSD-2", "run", None),
    ("aircrack-ng suite", "https://github.com/aircrack-ng/aircrack-ng",
     "GPL-2.0+ with an OpenSSL exception", "run match",
     "https://raw.githubusercontent.com/aircrack-ng/aircrack-ng/master/LICENSE"),
    ("hcxtools", "https://github.com/ZerBea/hcxtools", "MIT", "run code", None),
    ("hashcat", "https://github.com/hashcat/hashcat", "MIT", "run code", None),
    ("Kismet", "https://github.com/kismetwireless/kismet", "GPL-2.0", "run match", None),
    ("Nmap", "https://github.com/nmap/nmap", "NPSL 0.95, GPL-2 plus terms", "run match",
     "https://raw.githubusercontent.com/nmap/nmap/master/LICENSE"),
    ("bettercap", "https://github.com/bettercap/bettercap", "GPL-3.0", "run match", None),
    ("hcxdumptool", "https://github.com/ZerBea/hcxdumptool", "MIT", "run code", None),
    ("BlueZ btmon", "https://github.com/bluez/bluez", "own files LGPL-2.1+, GPL-2.0+ as built",
     "match", "https://raw.githubusercontent.com/bluez/bluez/master/monitor/main.c"),
    ("Sniffle", "https://github.com/nccgroup/Sniffle", "GPL-3.0", "run", None),
    ("AirGuard", "https://github.com/seemoo-lab/AirGuard", "Apache-2.0", "code", None),
    ("Chasing-Your-Tail-NG", "https://github.com/ArgeliusLabs/Chasing-Your-Tail-NG", "MIT", "code",
     None),
    ("John the Ripper", "https://github.com/openwall/john", "GPL-2.0+ with exceptions", "run",
     None),
    ("btlejack", "https://github.com/virtualabs/btlejack", "MIT", "code", None),
    ("Ubertooth", "https://github.com/greatscottgadgets/ubertooth", "GPL-2.0", "run", None),
    ("Sparrow-wifi", "https://github.com/ghostop14/sparrow-wifi", "GPL-3.0", "match", None),
    ("naabu", "https://github.com/projectdiscovery/naabu", "MIT", "run code", None),
    ("ZMap", "https://github.com/zmap/zmap", "Apache-2.0", "run code", None),
    ("arp-scan", "https://github.com/royhills/arp-scan", "GPL-3.0", "run", None),
    ("masscan", "https://github.com/robertdavidgraham/masscan", "AGPL-3.0", "run", None),
    ("rtl_433", "https://github.com/merbanan/rtl_433", "GPL-2.0", "run match", None),
    ("rtl-sdr programs", "https://gitea.osmocom.org/sdr/rtl-sdr", "GPL-2.0", "run", None),
    ("HackRF tools", "https://github.com/greatscottgadgets/hackrf", "GPL-2.0", "run", None),
    ("readsb", "https://github.com/wiedehopf/readsb", "GPL-3.0+", "run", None),
    ("dump1090-fa", "https://github.com/flightaware/dump1090", "GPL-2.0+", "run", None),
    ("dump1090", "https://github.com/antirez/dump1090", "BSD-3", "code", None),
    ("tar1090", "https://github.com/wiedehopf/tar1090", "GPL-2.0", "match", None),
    ("SoapySDR", "https://github.com/pothosware/SoapySDR", "Boost 1.0", "code", None),
    ("SDR++", "https://github.com/AlexandreRouma/SDRPlusPlus", "GPL-3.0", "match", None),
    ("GQRX", "https://github.com/gqrx-sdr/gqrx", "GPL-3.0", "match", None),
    ("SDRangel", "https://github.com/f4exb/sdrangel", "GPL-3.0", "match", None),
    ("Universal Radio Hacker", "https://github.com/jopohl/urh", "GPL-3.0", "match", None),
    ("inspectrum", "https://github.com/miek/inspectrum", "GPL-3.0", "match", None),
    ("SigMF", "https://github.com/sigmf/SigMF", "CC BY-SA 4.0", "match", None),
    ("sigmf-python", "https://github.com/sigmf/sigmf-python", "LGPL-3.0", "match", None),
    ("multimon-ng", "https://github.com/EliasOenal/multimon-ng", "GPL-2.0", "run", None),
    ("direwolf", "https://github.com/wb2osz/direwolf", "GPL-2.0", "run", None),
    ("AIS-catcher", "https://github.com/jvde-github/AIS-catcher", "GPL-3.0", "run", None),
    ("SatDump", "https://github.com/SatDump/SatDump", "GPL-3.0", "run", None),
    ("GNU Radio", "https://github.com/gnuradio/gnuradio", "GPL-3.0", "run", None),
    ("gr-lora_sdr", "https://github.com/tapparelj/gr-lora_sdr", "GPL-3.0", "run", None),
    ("Meshtastic Python command line", "https://github.com/meshtastic/python", "GPL-3.0",
     "run match", None),
    ("Meshtastic protobufs", "https://github.com/meshtastic/protobufs", "GPL-3.0", "match", None),
    ("MeshCore firmware", "https://github.com/meshcore-dev/MeshCore", "MIT", "code", None),
    ("meshcore_py", "https://github.com/meshcore-dev/meshcore_py", "MIT", "code", None),
    ("lora-packet", "https://github.com/anthonykirby/lora-packet", "MIT", "code", None),
    ("ChirpStack", "https://github.com/chirpstack/chirpstack", "MIT", "code", None),
    ("Reticulum and RNode", "https://github.com/markqvist/Reticulum",
     "Reticulum License, RNode GPL-3.0", "run match",
     "https://raw.githubusercontent.com/markqvist/Reticulum/master/LICENSE"),
    ("esptool", "https://github.com/espressif/esptool", "GPL-2.0+", "run",
     "https://raw.githubusercontent.com/espressif/esptool/v5.6.0/LICENSE"),
    ("cc2538-bsl", "https://github.com/JelmerT/cc2538-bsl", "BSD-3", "run code", None),
    ("dfu-util", "https://sourceforge.net/p/dfu-util/", "GPL-2.0", "run", None),
    ("adafruit-nrfutil", "https://github.com/adafruit/Adafruit_nRF52_nrfutil", "BSD-3", "run",
     None),
    ("Android platform-tools", "https://developer.android.com/studio/terms", "Google SDK terms",
     "run", None),
    ("esp-idf-monitor", "https://github.com/espressif/esp-idf-monitor", "Apache-2.0", "code", None),
    ("picotool", "https://github.com/raspberrypi/picotool", "BSD-3", "run code", None),
    ("Raspberry Pi Imager", "https://github.com/raspberrypi/rpi-imager", "Apache-2.0",
     "match code", None),
    ("balenaEtcher", "https://github.com/balena-io/etcher", "Apache-2.0", "match code", None),
    ("Rufus", "https://github.com/pbatard/rufus", "GPL-3.0", "match", None),
    ("Ventoy", "https://github.com/ventoy/Ventoy", "GPL-3.0", "match", None),
    ("esptool-js", "https://github.com/espressif/esptool-js", "Apache-2.0", "code", None),
    ("pyserial miniterm", "https://github.com/pyserial/pyserial", "BSD-3", "code", None),
    ("PuTTY", "https://www.chiark.greenend.org.uk/~sgtatham/putty/licence.html", "MIT", "code",
     None),
    ("tio", "https://github.com/tio/tio", "GPL-2.0+", "match", None),
    ("qFlipper and its command line", "https://github.com/flipperdevices/qFlipper", "GPL-3.0",
     "run", None),
    ("Flipper firmware", "https://github.com/flipperdevices/flipperzero-firmware", "GPL-3.0",
     "match", None),
    ("pyFlipper", "https://github.com/wh00hw/pyFlipper", "MIT", "code", None),
    ("ufbt", "https://github.com/flipperdevices/flipperzero-ufbt", "GPL-3.0+", "run", None),
    ("flipperzero_protobuf_py", "https://github.com/flipperdevices/flipperzero_protobuf_py",
     "declares BSD-3, no licence file", "", None),
    ("Flipper protobuf definitions", "https://github.com/flipperdevices/flipperzero-protobuf",
     "none found", "match", None),
    ("Flipper Lab", "https://github.com/flipperdevices/lab.flipper.net",
     "declares MIT, no licence file", "match",
     "https://raw.githubusercontent.com/flipperdevices/lab.flipper.net/HEAD/frontend/package.json"),
    ("WiGLE WiFi Wardriving", "https://github.com/wiglenet/wigle-wifi-wardriving", "BSD-3",
     "match code", None),
    ("WiGLE service and data", "https://wigle.net/eula.html",
     "individual, non-commercial data licence", "", None),
    ("gpsd", "https://gitlab.com/gpsd/gpsd", "BSD-2", "run", None),
    ("MapLibre GL JS", "https://github.com/maplibre/maplibre-gl-js", "BSD-3", "code",
     "https://raw.githubusercontent.com/maplibre/maplibre-gl-js/v6.22.0/LICENSE.txt"),
    ("PMTiles", "https://github.com/protomaps/PMTiles", "BSD-3", "code",
     "https://raw.githubusercontent.com/protomaps/PMTiles/main/LICENSE"),
    ("opendroneid-core-c", "https://github.com/opendroneid/opendroneid-core-c", "Apache-2.0",
     "code", None),
    ("RuView", "https://github.com/ruvnet/RuView", "MIT", "code", None),
    ("esp-csi", "https://github.com/espressif/esp-csi", "Apache-2.0", "code", None),
    ("GPSBabel", "https://github.com/GPSBabel/gpsbabel", "GPL-2.0", "run", None),
    ("ATAK-CIV", "https://github.com/deptofdefense/AndroidTacticalAssaultKit-CIV", "GPL-3.0",
     "match", None),
)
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
        "Its licence forbids use in any system that has among its functions the ability to "
        "purposefully harm people, and any use, direct or indirect, in making a training dataset "
        "for artificial intelligence. Only run it or match it, and take no code from it."),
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
    assert [area for area, _title in shipped.areas] == [
        "packets", "wireless", "sdr", "lora", "devices", "flipper", "survey"]
    assert len(shipped.tools) == 92
    assert len({tool.entry.source_url for tool in shipped.tools}) == 92
    for tool in shipped.tools:
        assert type(tool.entry) is ReferenceEntry
        assert tool.entry.kind == "tool"
        assert tool.entry.evidence_date == READ_ON
        assert tool.entry.revision is None and tool.entry.prerequisites == ()


def test_it_is_read_once(shipped):
    assert reference_list.load() is shipped


def test_each_tool_keeps_its_link_licence_use_and_citation(shipped):
    expected = {name: (url, licence, tuple(use.split()),
                       None if name in NOT_READ and cite is None else cite or url)
                for name, url, licence, use, cite in PINNED}
    found = {tool.entry.name: (tool.entry.source_url, tool.licence, tool.use,
                               tool.entry.licence_url) for tool in shipped.tools}
    assert len(expected) == len(PINNED) == 92
    assert found.keys() == expected.keys()
    assert {name: found[name] for name in found if found[name] != expected[name]} == {}


def test_each_limit_is_kept_word_for_word(shipped):
    assert {tool.entry.name: tool.limit for tool in shipped.tools if tool.limit} == LIMITS


def test_only_four_tools_are_shipped_with_the_app(shipped):
    assert {tool.entry.name for tool in shipped.tools if tool.bundled} == BUNDLED


def test_the_app_is_not_said_to_run_what_it_only_connects_to(shipped):
    (gpsd,) = [tool for tool in shipped.tools if tool.entry.name == "gpsd"]
    assert gpsd.note == (
        "The app connects to the user's own running service. It does not start it.")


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
    (["run"], "external"), (["run", "code"], "external"), (["code"], "library"),
    (["match", "code"], "library"), (["match"], "unknown"), ([], "unknown"),
])
def test_support_follows_use_and_never_claims_a_comparison(use, support):
    data = two_tools()
    data["tools"][1] |= {"use": use, "licence": "BSD-3"}
    assert parse(as_bytes(data)).tools[1].entry.support == support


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
