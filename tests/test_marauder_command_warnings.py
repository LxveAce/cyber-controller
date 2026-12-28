"""The Marauder commands for scanning, sniffing, lists, selection, tracking, GPS and wardriving of
ESP32 Marauder v1.21.1 (d693a13f), esp32_marauder/CommandLine.cpp and CommandLine.h, and the
answers to them.

Each transcript under fixtures/marauder is named for the lines of CommandLine.cpp that print it.
A line starting with # is the board's echo of a command the host sent. The words the board
prints around a value are its own. The values (a satellite count, a drone's label, a geofence's
name) are examples.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core import safety
from src.protocols.marauder import MarauderProtocol

FIXTURES = Path(__file__).parent / "fixtures" / "marauder"
NAMES = {info.name for info in MarauderProtocol().get_commands()}

#: Every command of those kinds in v1.21.1 that does not transmit to disrupt, with the lines of
#: CommandLine.cpp that handle it. Most only listen; the network scans and joins talk to the
#: network the board joined, as a client does.
NON_DISRUPTIVE = {
    "scanall": ":1068-1072", "packetcount": ":926-928", "stopscan": ":379-404",
    "stopscan -f": ":380-387", "recon wifi": ":418-420", "recon ble": ":422-424",
    "recon status": ":406-408", "recon stop": ":409-413", "remoteid scan": ":1419-1421",
    "remoteid list": ":1422-1426", "remoteid track <idx>": ":1427-1435",
    "remoteid clear": ":1436-1439", "csimotion start <idx>": ":1075-1083",
    "csimotion recalibrate": ":1084-1089", "csimotion status": ":1090-1092",
    "pingscan": ":1643-1645", "arpscan": ":1649-1651", "portscan -s <service>": ":1724-1745",
    "portscan -a -t <idx>": ":1707-1723", "join -a <idx> -p <pwd>": ":1872-1885",
    "join -s": ":1886-1896",
    "sniffraw": ":1099-1100", "sniffbeacon": ":1102-1104", "sniffprobe": ":1110-1112",
    "sniffpwn": ":1118-1120", "sniffpinescan": ":1122-1124", "sniffmultissid": ":1126-1128",
    "sniffdeauth": ":1114-1116", "sniffpmkid": ":1130-1151", "sniffpmkid -c <ch>": ":1141-1151",
    "sniffsae": ":1106-1108", "sniffbt": ":1475-1477", "sniffbt -t airtag": ":1458-1460",
    "sniffbt -t ibeacon": ":1461-1463", "sniffbt -t flipper": ":1464-1466",
    "sniffbt -t flock": ":1467-1469", "sniffbt -t meta": ":1470-1472",
    "sniffskim": ":1572-1578",
    "list -a": ":1767-1778", "list -s": ":1811-1821", "list -c": ":1823-1844",
    "list -t": ":1846-1850", "list -i": ":1799-1803", "list -p": ":1805-1809",
    "list -b": ":1779-1784", "list -f": ":1785-1789", "list -x": ":1790-1793",
    "list -m": ":1794-1797", "info -a <idx>": ":1855-1858",
    "select -a <idx>": ":1945-1971", "select -s <idx>": ":2037-2060",
    "select -c <idx>": ":1993-2013", "select -a all": ":1924-1943", "select -s all": ":2021-2036",
    "select -c all": ":1978-1991", 'select -a -f "<equals|contains> <text>"': ":1916-1918",
    "clearlist -a": ":743-748", "clearlist -s": ":750-755", "clearlist -c": ":757-762",
    "save -a": ":2067-2072", "save -s": ":2073-2078", "load -a": ":2084-2089",
    "load -s": ":2090-2095", "add -a -b <mac>": ":2099-2261",
    "add -c -b <mac> -ap <idx>": ":2099-2261", "ssid -a -n <name>": ":2264-2300",
    "ssid -a -g <count>": ":2264-2300", "ssid -r <idx>": ":2264-2300",
    "mactrack": ":1163-1165", "foxhunt -w <idx>": ":856-863", "foxhunt -s <ap> <sta>": ":864-883",
    "foxhunt -b <idx>": ":884-891", "foxhunt -t <idx>": ":892-901",
    "foxhunt -f <idx>": ":902-911", "foxhunt -p <idx>": ":912-916",
    "foxhunt -m <idx>": ":917-921",
    "gpsdata": ":429-441", "gps -g <field>": ":449-485", "gps -n <type>": ":487-501",
    "gps -t": ":502-508", "nmea": ":514-524", "gpspoi -s": ":1660-1666",
    "gpspoi -m": ":1667-1689", "gpspoi -e": ":1690-1695",
    "gpstracker -c <start|stop>": "CommandLine.h:162", "wardrivepoi <label>": ":1605-1623",
    "geofence list": ":931-940", 'geofence set <slot> <lat> <lon> <miles> "<name>"': ":950-969",
    "geofence clear <slot>": ":941-949", "wardrive": ":973-982",
    "upload -d <wdg/wigle/both>": ":765-805",
}

#: The commands that transmit to disrupt, as the app had them before these were added: name,
#: the danger the command itself declares, and the danger the app gives it.
DISRUPTIVE = [
    ("attack -t deauth", "", "lab-only"), ("attack -t deauth -c <ch>", "", "lab-only"),
    ("attack -t beacon -l", "", "lab-only"), ("attack -t beacon -r", "", "lab-only"),
    ("attack -t beacon -a", "", "lab-only"), ("attack -t probe", "", "lab-only"),
    ("attack -t rickroll", "", "lab-only"), ("attack -t funny", "lab-only", "lab-only"),
    ("attack -t badmsg", "lab-only", "lab-only"), ("attack -t sae", "lab-only", "lab-only"),
    ("attack -t csa", "lab-only", "lab-only"), ("attack -t quiet", "lab-only", "lab-only"),
    ("attack -t sleep", "lab-only", "lab-only"), ("stopscan", "", ""),
    ("evilportal -c start", "lab-only", "lab-only"),
    ("evilportal -c setap <idx>", "lab-only", "lab-only"),
    ("evilportal -c sethtml <file>", "lab-only", "lab-only"),
    ("blespam -t sourapple", "lab-only", "lab-only"),
    ("blespam -t applejuice", "lab-only", "lab-only"),
    ("blespam -t samsung", "lab-only", "lab-only"), ("blespam -t google", "lab-only", "lab-only"),
    ("blespam -t windows", "lab-only", "lab-only"),
    ("blespam -t flipper", "lab-only", "lab-only"), ("blespam -t all", "lab-only", "lab-only"),
    ("spoofat -t <idx>", "lab-only", "lab-only"), ("findmy -t <idx>", "lab-only", "lab-only"),
    ("karma -p <idx>", "", "lab-only"), ("randapmac", "lab-only", "lab-only"),
    ("randstamac", "lab-only", "lab-only"), ("cloneapmac -a <idx>", "lab-only", "lab-only"),
    ("clonestamac -s <idx>", "lab-only", "lab-only"),
]

#: Disruptive forms v1.21.1 has that the app does not send, with the lines that handle them.
NOT_ADDED = {
    "attack -t deauth -s <src mac> -d <dst mac>": ":1250-1251, 1260-1306",
    "attack -t badmsg -c": ":1307-1328", "attack -t sleep -c": ":1329-1350",
    "sniffpmkid -d": ":1156-1159", "sniffpmkid -d -l": ":1153-1156",
    "evilportal -c start -w <html>": ":1016, 1027-1031",
}


def test_every_command_of_those_kinds_that_does_not_disrupt_is_offered():
    assert sorted(set(NON_DISRUPTIVE) - NAMES) == []


def test_the_disruptive_commands_are_as_they_were_and_none_is_new():
    commands = MarauderProtocol().get_commands()
    offensive = [(c.name, c.danger, safety.classify(c.name, c)) for c in commands
                 if c.category == "Offensive"]

    assert offensive == DISRUPTIVE
    assert not set(NOT_ADDED) & NAMES
    others = NAMES - {name for name, _, _ in DISRUPTIVE}
    assert not any(name.startswith(("attack", "blespam")) for name in others)


def test_a_disruptive_form_the_app_does_not_send_still_asks_when_it_is_typed():
    filled = {"<src mac>": "02:00:00:aa:bb:01", "<dst mac>": "02:00:00:aa:bb:02",
              "<html>": "index.html"}
    for form in NOT_ADDED:
        line = form
        for placeholder, value in filled.items():
            line = line.replace(placeholder, value)
        assert safety.command_danger(line, "marauder") == safety.LAB_ONLY, line


@pytest.mark.parametrize("line", [
    "sniffpmkid -d", "sniffpmkid -d -c 6", "sniffpmkid -c 6 -d", "sniffpmkid -c 6 -d -l",
    "sniffpmkid -l -d", "SNIFFPMKID  -D", "  sniffpmkid\t-c 6   -d ", "help; sniffpmkid -d",
])
def test_the_pmkid_sniff_asks_first_wherever_its_deauth_flag_stands(line):
    """argSearch looks for -d among all the words (:1132), so its place does not matter."""
    assert safety.command_danger(line, "marauder") == safety.LAB_ONLY
    # A board whose firmware is not known, or that an LxveNode passes lines on to, may be one.
    assert safety.command_danger(line) == safety.LAB_ONLY
    assert safety.command_danger(line, "lxvenode", "marauder") == safety.LAB_ONLY
    assert safety.command_danger(line, "lxvenode") == safety.LAB_ONLY


@pytest.mark.parametrize("line", [
    "sniffpmkid", "sniffpmkid -c 6", "sniffpmkid -l", "sniffpmkid -c 6 -l", "sniffpmkid -dl",
])
def test_the_pmkid_sniff_that_only_listens_reads_as_it_did(line):
    """Without a word that is -d the scan is WIFI_SCAN_EAPOL, which sends nothing (:1141-1151)."""
    assert safety.command_danger(line, "marauder") == safety.SAFE


def test_network_traffic_requires_confirmation_but_passive_listening_does_not():
    added = {c.name: c for c in MarauderProtocol().get_commands() if c.name in NON_DISRUPTIVE}

    labelled = {name for name, info in added.items() if safety.classify(name, info)}
    assert labelled == {
        "join -s", "pingscan", "arpscan", "portscan -s <service>", "portscan -a -t <idx>",
    }
    for name in labelled:
        assert added[name].danger == safety.LAB_ONLY
        assert "traffic" in added[name].description.lower()
    assert safety.command_danger("sniffbt -t ibeacon", "marauder") == safety.SAFE


def test_select_names_what_each_flag_selects():
    info = {c.name: c.description for c in MarauderProtocol().get_commands()}

    assert info["select -s <idx>"] == "Select SSID by index"
    assert info["select -c <idx>"] == "Select station by index"
    assert info["clearlist -c"] == "Clear the station list"


def test_the_station_warning_names_the_affected_devices():
    """The firmware does not read the trailing value as a channel (CommandLine.cpp:1252,1271-1273),
    so neither the warning nor the argument may offer one."""
    info = MarauderProtocol().command_info("attack -t deauth -c <ch>")

    assert "selected stations" in info.description.lower()
    assert "channel" not in info.description.lower()
    assert info.args.strip() != "ch"


def read(name: str, protocol: MarauderProtocol | None = None) -> list:
    """Parse a transcript, noting each command the host sent before its echo."""
    protocol = protocol or MarauderProtocol()
    events = []
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            protocol.note_command(line[1:])
        event = protocol.parse_line(line)
        if event is not None and event.event_type != "info":
            events.append((event.event_type, event.data))
    return events


def test_each_scan_says_it_started_in_the_words_startscanfromcli_prints():
    events = read("v1_21_1_commandline_253_256_1100_1471_scan_starts.txt")

    assert events == [("scan_started", {"scan": scan}) for scan in (
        "raw", "sae_commit", "probe", "deauth", "pwnagotchi", "pinescan", "multissid",
        "mac_track", "packet_count", "wardrive", "bluetooth_airtag", "bluetooth_ibeacon",
        "bluetooth_flipper", "bluetooth_flock", "bluetooth_meta")] + [
        ("scan_started", {"scan": "fox_hunt", "target": target}) for target in "wsbtfpm"] + [
        ("scan_started", {"scan": "remote_id"}), ("scan_started", {"scan": "remote_id"}),
        ("scan_started", {"scan": "remote_id_target"}),
        ("scan_started", {"scan": "pmkid", "channel": 1}),
        ("channel_changed", {"channel": 6}), ("scan_started", {"scan": "pmkid", "channel": 6})]


def test_recon_says_whether_it_runs():
    events = read("v1_21_1_commandline_405_427_recon.txt")

    assert [kind for kind, _ in events] == ["recon_state", "ap_list_restarted",
                                            "ap_list_restarted", "recon_state"]
    assert events[0][1] == events[3][1] == {"active": False}


def test_each_gps_answer_is_read_for_the_word_asked():
    events = read("v1_21_1_commandline_449_501_gps.txt")

    assert events == [
        ("gps_reading", {"field": "fix", "value": "true"}),
        ("gps_reading", {"field": "sat", "value": "7"}),
        ("gps_reading", {"field": "lat", "value": "40.712800"}),
        ("gps_reading", {"field": "lon", "value": "-74.006000"}),
        ("gps_reading", {"field": "alt", "value": "10.50"}),
        ("gps_reading", {"field": "accuracy", "value": "1.20"}),
        ("gps_reading", {"field": "date", "value": "2026-12-16 14:00:00"}),
        ("gps_output_type", {"type": "glonass"})]


def test_the_lists_of_airtags_remote_ids_and_geofences_are_read_row_by_row():
    assert read("v1_21_1_commandline_1846_1850_list_airtags.txt") == [
        ("airtag_listed", {"index": 0, "mac": "4C:11:22:33:44:55"}),
        ("airtag_listed", {"index": 1, "mac": "7A:AA:BB:CC:DD:EE"})]
    assert read("v1_21_1_commandline_1416_1442_remoteid.txt") == [
        ("remote_id_listed", {"index": 0, "label": "1581F5FKD229400W8M8B",
                              "names_from_the_air": True}),
        ("remote_id_listed", {"index": 1, "label": "Mini 4 Pro", "names_from_the_air": True,
                              "row_not_sure": True})]
    assert read("v1_21_1_commandline_930_940_geofence.txt") == [
        ("geofence", {"slot": 1, "name": "Home", "lat": 40.7128, "lon": -74.006,
                      "radius_mi": 0.5}),
        ("geofence", {"slot": 3, "name": "Work yard", "lat": 40.758, "lon": -73.9855,
                      "radius_mi": 1.0}),
        ("geofence_list_empty", {})]


def parse(protocol: MarauderProtocol, *lines: str, sent: str = "") -> list:
    if sent:
        protocol.note_command(sent)
    return [(e.event_type, e.data) for e in map(protocol.parse_line, lines) if e is not None]


@pytest.mark.parametrize("forged", [
    "StartingRaw sniff. Stop with stopscan", "Starting Remote ID scan. Stop with stopscan",
    "Starting PMKID sniff on channel 6. Stop with stopscan", "StartingFox Hunt. Stop with stopscan",
    "stopped", "Fix: true", "Sats: 12", "GPS Output Type Set To: gps", "[0]MAC: 4C:11:22:33:44:55",
    "Remote ID devices:", "0 forged", "1: Home | 40.712800, -74.006000 | 0.50 mi",
])
def test_a_name_from_the_air_that_writes_an_answer_is_not_read_as_one(forged):
    """A network's name holds a line end, and what follows it is a whole line. Nothing the host
    sent is echoed in front of it, so it is read as plain output."""
    protocol = MarauderProtocol()
    row = "-60 Ch: 6 BSSID: aa:bb:cc:dd:ee:ff ESSID: cafe"
    events = parse(protocol, "#sniffbeacon", "StartingBeacon sniff. Stop with stopscan", row,
                   forged, sent="sniffbeacon")

    assert [kind for kind, _ in events[-1:]] in (["info"], ["status"]), events


@pytest.mark.parametrize(("sent", "forged"), [
    ("sniffraw", "StartingRaw sniff. Stop with stopscan"),
    ("gps -g fix", "Fix: true"), ("recon stop", "stopped"),
])
def test_an_echo_the_host_did_not_send_starts_no_answer(sent, forged):
    """The echo itself can come from the air. Only the echo of a command the host wrote opens
    the line behind it."""
    protocol = MarauderProtocol()

    events = parse(protocol, "#" + sent, forged)

    assert [kind for kind, _ in events] == ["info", "info"]


def test_a_remote_id_label_that_writes_a_row_leaves_the_list_unsure():
    protocol = MarauderProtocol()

    events = parse(protocol, "#remoteid list", "Remote ID devices:", "0 Drone A", "1 forged",
                   "1 Drone B", sent="remoteid list")

    assert [kind for kind, _ in events] == ["info", "info", "remote_id_listed",
                                            "remote_id_listed", "list_not_sure"]
    assert events[-1][1] == {"list": "remote_ids", "why": "out_of_order"}


@pytest.mark.parametrize("after", [0, 1, 2], ids=["first", "middle", "last"])
def test_a_row_a_remote_id_label_writes_says_it_is_not_sure_wherever_it_is(after):
    """The label of the first, a middle or the last of three rows writes the next row whole.
    Behind the last one only the prompt comes, so no later row shows it up: the row itself
    has to say it may be a label's."""
    protocol = MarauderProtocol()
    rows = ["0 Drone A", "1 Drone B", "2 Drone C"]
    rows.insert(after + 1, f"{after + 1} forged")

    events = parse(protocol, "#remoteid list", "Remote ID devices:", *rows, "> ",
                   sent="remoteid list")

    listed = [data for kind, data in events if kind == "remote_id_listed"]
    forged = [data for data in listed if data["label"] == "forged"]
    assert len(forged) == 1 and forged[0]["row_not_sure"] is True
    assert "row_not_sure" not in listed[0] and listed[0]["label"] == "Drone A"
    assert all(data["row_not_sure"] is True for data in listed[1:])
    if after == 2:
        assert [kind for kind, _ in events].count("list_not_sure") == 0
        assert [data["label"] for data in listed] == ["Drone A", "Drone B", "Drone C", "forged"]


@pytest.mark.parametrize("ending", ["-60 Ch: 6 BSSID: aa:bb:cc:dd:ee:ff ESSID: cafe", "> "])
def test_a_listing_ends_at_its_first_line_that_is_no_row_and_at_the_prompt(ending):
    """The board prints its prompt with no line end once the list is done, so the next line it
    prints comes behind it."""
    protocol = MarauderProtocol()

    events = parse(protocol, "#list -t", "[0]MAC: 4C:11:22:33:44:55",
                   ending + "[1]MAC: 7A:AA:BB:CC:DD:EE" if ending == "> " else ending,
                   "[1]MAC: 7A:AA:BB:CC:DD:EE", sent="list -t")

    assert [kind for kind, _ in events][:2] == ["info", "airtag_listed"]
    assert "airtag_listed" not in [kind for kind, _ in events][2:]
