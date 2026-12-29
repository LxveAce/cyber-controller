"""A typed line that restarts, resets, updates or joins a board is read as a change of the board."""
from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from src.core import safety
from src.core.device_manager import CTRL_C
from src.models.device import Device
from src.protocols import PROTOCOLS, GenericProtocol

KINDS = {
    "marauder": {"reboot": "restart", "update -s": "update", "join -a <idx> -p <pwd>": "join",
                 "join -s": "join"},
    "ghost-esp": {"reboot": "restart", "settings reset": "reset", "connect <ssid> [pass]": "join"},
    # `wifi on` makes the board a station of a network it knows. It opens an access point of
    # its own only when it finds none.
    "bruce": {"reboot": "restart", "power reboot": "restart", "factory_reset": "reset",
              "wifi on": "join"},
    "flipper": {"power reboot": "restart", "update install <path>": "update"},
    "esp32-div-serial": {"reboot": "restart"},
    "esp_at": {"AT+RST": "restart"},
    "quartermaster-node": {"#REBOOT": "restart"},
    "lxveos": {"reboot": "restart"},
}
NAMED = re.compile(r"reboot|restart|reset|factory|update|upgrade|join|connect", re.IGNORECASE)
JOINED = "sends traffic on a network the board joined before"
#: Entries that name such a change and make none of the four.
LEFT = {
    "marauder": {
        "stopscan -f": "leaves a network",
        "pingscan": JOINED, "arpscan": JOINED,
        "portscan -s <service>": JOINED, "portscan -a -t <idx>": JOINED,
        "attack -t deauth -c <ch>": "disconnects other stations, not the board",
        "restorespiffs": "writes back a backup of the board's files",
    },
    "ghost-esp": {
        "disconnect": "leaves a network",
        **dict.fromkeys(("scanports", "scanarp", "scanlocal", "scanssh", "netbiosscan",
                         "httpbannerscan", "snmpprobe", "enumscan"), JOINED),
        "autoreconnect <on|off>": "one setting, used at a later loss of the network",
        "dialconnect": "talks to televisions on a joined network",
        "commconnect": "opens a link to another board",
        "commdisconnect": "closes a link to another board",
        "apps reset <id>": "one app's saved state, not the board's settings",
        "chameleon connect": "opens a link to a card reader",
    },
    "bruce": {
        "wifi off": "leaves a network",
        "rfid reset": "restarts the card reader, not the board",
        "poweroff": "turns the board off",
    },
    "lxveos": {"sysinfo": "prints the reason of the last restart"},
    "lxvenode": {"target": "its entry covers a status read as well as a reset of the far board"},
    "bluestress": {"LOG": "prints a record that outlives a restart"},
    "esp_at": {
        "AT+CWSTATE?": "a query", "AT+CIPSTATE?": "a query",
        "AT+CWLIF": "lists the stations of the module's own access point",
    },
    "quartermaster-node": {
        "#PAIR": "opens the hub to other boards", "#UNPAIR": "leaves a hub",
    },
}


def _board(firmware, name="", relayed=""):
    device = Device(port="COM7", name=name, firmware=firmware)
    device.relayed_firmware = relayed
    return device


def test_every_entry_that_names_a_change_is_marked_or_left_out_for_a_reason():
    marked, named = {}, {}
    for firmware, protocol in PROTOCOLS.items():
        if protocol is GenericProtocol:
            continue
        for entry in protocol().get_commands():
            assert entry.changes in ("", *safety.CHANGES)
            if entry.changes:
                marked.setdefault(firmware, {})[entry.name] = entry.changes
            elif NAMED.search(entry.name + " " + entry.description):
                named.setdefault(firmware, set()).add(entry.name)
    assert marked == KINDS
    assert named == {firmware: set(entries) for firmware, entries in LEFT.items()}


@pytest.mark.parametrize("firmware,name,kind", [
    (firmware, name, kind) for firmware, entries in KINDS.items()
    for name, kind in entries.items()])
def test_each_marked_line_reads_as_its_change_however_it_is_written(firmware, name, kind):
    typed = re.sub(r"\s*\[[^\]]*\]", "", re.sub(r"<[^>]*>", "7", name))
    for line in (typed, typed.upper(), f"  {typed}  ", "  ".join(typed.split()), f"help; {typed}"):
        assert safety.board_change(line, _board(firmware)) == kind, line


@pytest.mark.parametrize("line,firmware,kind", [
    ("stopscan; reboot", "marauder", "restart"),
    ("settings -s x enable -r", "marauder", "reset"),
    ("settings -r", "marauder", "reset"),
    ("join -p secret -a 0", "marauder", "join"),
    ("reboot; update -s", "marauder", "update"),
    ("settings -r; update -s", "marauder", "update"),
    ("join -s; settings -r", "marauder", "reset"),
    ("reboot; join -s", "marauder", "join"),
    ('AT+CWJAP="a","b"', "esp_at", "join"),
    ("AT+CWJAP?", "esp_at", ""),
    ("#to,3,reboot", "", "restart"),
    ("#TO,3,REBOOT", "quartermaster-node", "restart"),
    ("#TO,3,START", "quartermaster-node", ""),
    ("#to,,reboot", "", ""),
    ("connect lab", "marauder", ""),
    ("update -w", "marauder", ""),
    ("settings", "marauder", ""),
    ("scanall", "marauder", ""),
    ("", "marauder", ""),
])
def test_a_line_reads_by_what_the_board_would_do(line, firmware, kind):
    assert safety.board_change(line, _board(firmware)) == kind


def test_an_unknown_board_is_read_by_every_catalog_and_a_node_by_its_far_board():
    assert safety.board_change("reboot") == "restart"
    for firmware, name in (("", ""), ("", "ESP32"), ("generic", "")):
        assert safety.board_change("connect lab", _board(firmware, name)) == "join"
    assert safety.board_change("connect lab", _board("", "Ghost ESP")) == "join"
    assert safety.board_change("connect lab", _board("", "marauder")) == ""
    assert safety.board_change("connect lab", _board("lxvenode")) == "join"
    assert safety.board_change("connect lab", _board("lxvenode", "marauder")) == "join"
    assert safety.board_change("connect lab", _board("lxvenode", relayed="ghost-esp")) == "join"
    assert safety.board_change("connect lab", _board("lxvenode", relayed="marauder")) == ""


def test_a_stop_is_never_a_change_unless_it_restarts_the_board():
    stops = ["stop", "stopscan", "stopscan -f", "disarm", "power off", "poweroff", "disconnect",
             "commdisconnect", "wifi off", "hop stop", "at+blescan=0", CTRL_C, CTRL_C * 2]
    boards = [None, *(_board(firmware) for firmware in PROTOCOLS)]
    for device in boards:
        for line in stops:
            assert safety.board_change(line, device) == "", (line, device)
    # Whatever else a line holds, once the app counts it as an end it is not held back.
    line = "at+cwjap=lab stop"
    assert safety.ends_something(line) and safety.board_change(line) == ""
    with Path(__file__).with_name("ending_lines.tsv").open(encoding="utf-8") as table:
        ends = [(firmware, name if line == "=" else line)
                for firmware, name, line, verdict in csv.reader(table, delimiter="\t") if verdict]
    assert len(ends) > 80
    for firmware, line in ends:
        assert safety.board_change(line, _board(firmware)) in ("", "restart"), (firmware, line)
        assert safety.typed_danger(line, _board(firmware)) == "", (firmware, line)


def test_only_a_line_that_ends_and_starts_nothing_loses_its_question():
    ghost = _board("ghost-esp")
    for line in ("karma start", "karma stop; karma start", "blespam -apple", "tplinktest loop"):
        assert safety.typed_danger(line, ghost) == safety.LAB_ONLY, line
    # A stop of another firmware, or on a board the app has not identified, is still asked.
    for line, board in (("evilportal stop", ghost), ("karma stop; evilportal stop", ghost),
                        ("karma stop", _board("")), ("karma stop", _board("", "ghost-esp")),
                        ("karma stop", _board("lxvenode")), ("karma stop", None)):
        assert safety.typed_danger(line, board) == safety.LAB_ONLY, (line, board)
    assert safety.typed_danger("karma stop", _board("lxvenode", relayed="ghost-esp")) == ""
    assert safety.typed_danger("settings reset", ghost) == ""
    assert safety.typed_danger("factory_reset", _board("bruce")) == safety.LAB_ONLY
    # The label itself stays for whatever else reads it.
    assert safety.device_danger("karma stop", ghost) == safety.LAB_ONLY


def test_the_words_name_the_change_and_the_line():
    assert set(safety.CHANGE_WORDS) == set(safety.CHANGES)
    for line, kind, words in (
        ("update -s", "update", "This line starts a firmware update on the board."),
        ("settings -r", "reset", "This line resets the board's saved settings."),
        ("join -s", "join", "This line joins the board to a network."),
        (" reboot ", "restart", "This line restarts the board. What it was doing ends."),
    ):
        assert safety.change_text(line, kind) == f"{words}\n\nCommand:  {line.strip()}"


@pytest.mark.parametrize("kind", safety.CHANGES)
def test_a_change_is_no_danger_class(kind):
    assert kind not in (safety.SAFE, safety.LAB_ONLY, safety.ILLEGAL_TX)
    assert safety.device_danger("reboot", _board("marauder")) == safety.SAFE


def test_asking_follows_the_two_switches_and_the_notice():
    def settings(confirm=True, suppress=False, notice=True):
        return {"safety": {"confirm_dangerous": confirm, "suppress_all_warnings": suppress},
                "_disclaimer_ack": notice}
    assert safety.asking(settings()) is True
    assert safety.asking(settings(confirm=False)) is False
    assert safety.asking(settings(suppress=True)) is False
    assert safety.asking(settings(suppress=True, notice=False)) is True
    for unreadable in (None, {}, {"safety": "off"}):
        assert safety.asking(unreadable) is True
