"""One rule for the warning label of a firmware, held over every shipped profile.

A firmware that attacks others' devices over the air without being told to is labelled at least
``lab-only``. One that attacks only when a person tells it to needs no label of its own, since the
command has one. What any radio sends to do its work, such as a mesh node's own packets, a probe
request or an access point's beacon, is no attack. A label refuses nothing.
"""
from __future__ import annotations

import json

import pytest
from conftest import PROFILES_DIR

from src.core import flash_badges
from src.core.safety import ILLEGAL_TX, LAB_ONLY
from src.ui.web.workspace.handlers import wire_firmware_run

#: What each sends once it is on, with nobody asking.
ATTACKS_UNASKED = {
    "m5gotchi": LAB_ONLY,               # deauthentication, on by default in its own loop
    "minigotchi": LAB_ONLY,             # deauthentication
    "nrf_bluenullifier2": ILLEGAL_TX,   # a carrier that jams, from power-up
    "pwnagotchi": LAB_ONLY,             # deauthentication
}

#: Labelled for what they can send when told to. The rule asks for no label here, and takes none
#: away.
LABELLED_ALL_THE_SAME = {
    "bluejammer_bw16": ILLEGAL_TX, "bluejammer_esp32": ILLEGAL_TX, "bluestress": ILLEGAL_TX,
    "mayhem": ILLEGAL_TX, "poseidon": ILLEGAL_TX, "sniffle": LAB_ONLY, "whad_butterfly": LAB_ONLY,
}

#: Those that attack only when told to, and those that attack nothing.
NOT_LABELLED = frozenset("""
    airtag_scanner bit_pirate ble_collector bruce catsniffer custom cyt_ng drone_mesh_mapper
    esp32_div esp32_wardriver esp32_wifi_pentest esp8266_deauther esp_at flipper_momentum
    flipper_roguemaster flipper_unleashed flock_you ghost_esp halehound hydra32 kali_arm lxveos
    m5launcher m5stick_nemo marauder mclite meshcore meshtastic nautilus
    nrf802154_sniffer oui_spy porkchop quartermaster_node raspyjack rayhunter rnode rnode_nrf
    rtl8720 sky_spy trex wifi_duck zstack_coordinator
""".split())

LABELLED = {**ATTACKS_UNASKED, **LABELLED_ALL_THE_SAME}


def _shipped() -> dict[str, dict]:
    return {path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in PROFILES_DIR.glob("*.json")}


def test_every_shipped_firmware_is_held_to_the_rule():
    """A new profile fails here until somebody has said which of the three it is."""
    assert sorted(_shipped()) == sorted([*LABELLED, *NOT_LABELLED])


def test_each_firmware_has_the_label_the_rule_gives_it():
    labels = {stem: data.get("danger") or "" for stem, data in _shipped().items()}
    assert labels == {**dict.fromkeys(NOT_LABELLED, ""), **LABELLED}


@pytest.mark.parametrize("stem", sorted(ATTACKS_UNASKED))
def test_the_firmware_page_warns_of_one_that_attacks_unasked(stem):
    (row,) = [row for row in flash_badges.rows(lambda _backend: True) if row.id == stem]
    words = wire_firmware_run._danger(row.as_dict())
    assert words == wire_firmware_run.DANGER[ATTACKS_UNASKED[stem]]


def test_the_readme_table_shows_the_label_of_each_firmware():
    """A row with no label in the table is a firmware with none."""
    readme = (PROFILES_DIR.parents[2] / "README.md").read_text(encoding="utf-8")
    table = readme.split("| Firmware | Purpose | Chips / boards | Backend |", 1)[1].split("\n\n")[0]
    first = [line.split("|")[1] for line in table.splitlines()[2:]]
    shown = sorted(cell.split("`")[1] for cell in first if cell.count("`") == 2
                   and cell.split("`")[1] in (LAB_ONLY, ILLEGAL_TX))
    assert shown == sorted(LABELLED.values())
    for name in ("M5Gotchi", "MinigotchiV3", "Pwnagotchi"):
        assert f" {name} `{LAB_ONLY}` " in first
