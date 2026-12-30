"""The arm gate reads what it says of a firmware from that firmware's table, so that each value
is said once, and it imports no parser."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.core import arm_gate
from src.core.hearing import Hears, Stop
from src.models.device import Device
from src.protocols import PROTOCOLS, GenericProtocol, lxveos

ROOT = Path(__file__).resolve().parents[1]


def imported(source: str) -> set[str]:
    """Every module *source* imports, at its top or inside a function, with each name it takes
    from a module as the module that name may be."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def parsers(source: str) -> set[str]:
    """The modules of src/protocols that *source* imports, by any form. The package itself,
    with its registry, is not one, and neither is the module of the records, which reads no
    line."""
    return {name for name in imported(source) if name.startswith("src.protocols.")
            and name != "src.protocols.events"
            and (ROOT / (name.replace(".", "/") + ".py")).is_file()}


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.mark.parametrize("source", [
    "from src.protocols import lxveos", "import src.protocols.lxveos",
    "from src.protocols.lxveos import HEARS", "import src.protocols.lxveos as parser",
    "def later():\n    from src.protocols import PROTOCOLS, marauder"])
def test_every_form_of_importing_a_parser_is_seen(source):
    assert parsers(source)


def test_the_registry_of_the_package_is_no_parser():
    assert parsers("from src.protocols import PROTOCOLS, get_protocol") == set()


@pytest.mark.parametrize("source", [
    "from src.protocols import events", "import src.protocols.events",
    "def take():\n    from src.protocols.events import ArmSaid"])
def test_the_module_of_the_records_is_no_parser_and_imports_none(source):
    assert parsers(source) == set()
    assert parsers(read("src/protocols/events.py")) == set()


@pytest.mark.parametrize("path", ["src/core/arm_gate.py", "src/models/device.py"])
def test_the_arm_gate_and_the_device_import_no_parser(path):
    assert parsers(read(path)) == set()


def test_the_record_imports_nothing_of_the_parsers_or_the_interface():
    assert not [name for name in imported(read("src/core/hearing.py"))
                if name == "src.protocols" or name.startswith(("src.protocols.", "src.ui"))]


def test_the_firmwares_whose_answer_the_air_can_write_are_those_their_tables_name():
    assert arm_gate.AIR_WRITES == frozenset(
        name for name, cls in PROTOCOLS.items()
        if cls.HEARS is not None and cls.HEARS.air_writes) == {"lxveos", "flipper"}


def test_what_prints_from_the_air_and_each_stop_line_are_the_tables():
    tables = [cls.HEARS for cls in PROTOCOLS.values() if cls.HEARS is not None]
    assert arm_gate.PRINTS_FROM_AIR == frozenset().union(*(t.from_air for t in tables))
    assert arm_gate.STOP_LINE == {name: line for t in tables
                                  for name, line in t.stop_lines.items()}
    assert arm_gate.STOP_LINE == {"the evil portal": "evilportal stop",
                                  "the karma access point": "evilportal stop",
                                  "the BLE keyboard": "badble stop"}


PORTAL, KEYBOARD = "the evil portal", "the BLE keyboard"


class _Other(GenericProtocol):
    """Another firmware whose table names a thing as LxveOS does, with a stop line of its own,
    and takes the BLE keyboard to print from the air."""

    HEARS = Hears(questions={}, stops={("stop",): Stop(frozenset({PORTAL, KEYBOARD}), True)},
                  from_air=frozenset({PORTAL, KEYBOARD}), starts={}, at_connect="",
                  quiet_s=1.0, wait_s=1.5, air_writes=False)


@pytest.fixture
def another_table(monkeypatch):
    """The other firmware registered after LxveOS, and the gate's views of every table as the
    gate would build them at its import."""
    monkeypatch.setitem(PROTOCOLS, "zz-other", _Other)
    monkeypatch.setattr(arm_gate, "STOP_LINE", {**arm_gate.STOP_LINE, PORTAL: "stop",
                                                KEYBOARD: "stop"})
    monkeypatch.setattr(arm_gate, "PRINTS_FROM_AIR", arm_gate.PRINTS_FROM_AIR | {KEYBOARD})


def test_another_table_s_line_for_a_thing_of_the_same_name_is_not_told_to_an_lxveos_owner(
        another_table):
    running = Device(port="COM23", firmware="lxveos", connected=True, arm_state="armed",
                     arm_state_since=0.0, seen_running=(PORTAL,))
    ended = Device(port="COM23", firmware="lxveos", connected=True,
                   running_when_ended=(PORTAL,))
    for words in (arm_gate.view(running, 1.0)["words"], arm_gate.not_known(running)["words"],
                  arm_gate.not_known(ended)["words"]):
        assert "Type evilportal stop in its terminal" in words and "Type stop" not in words


def test_what_prints_from_the_air_is_read_in_the_device_s_own_table(another_table):
    dev = Device(port="COM23", firmware="lxveos", connected=True, arm_state="armed",
                 arm_state_since=0.0, seen_running=(KEYBOARD,))
    assert arm_gate.not_known(dev) is None
    assert "Type badble stop in its terminal" in arm_gate.view(dev, 1.0)["words"]


def test_a_device_whose_firmware_has_no_table_is_read_by_every_table():
    dev = Device(port="COM9", firmware="lxvenode", connected=True, seen_running=(PORTAL,))
    entry = arm_gate.not_known(dev)
    assert (entry["why"], entry["what"]) == ("not_taken", [PORTAL])
    assert "Type evilportal stop in its terminal" in entry["words"]


# A Flipper's table has no stop: nothing the app writes ends what it prints, and its parser says
# of nothing that it started, so the gate is never handed one of its names.
@pytest.mark.parametrize("name", sorted(name for name, cls in PROTOCOLS.items()
                                        if cls.HEARS is not None and cls.HEARS.stops))
def test_each_thing_a_table_says_prints_from_the_air_has_its_stop_line_there(name):
    table = PROTOCOLS[name].HEARS
    assert table.from_air <= set(table.stop_lines)


def test_each_thing_lxveos_says_started_has_its_stop_line_in_its_table():
    started = {said["started"] for _line, said in lxveos._ATTACK_LINES if "started" in said}
    assert started == {PORTAL, "the karma access point", KEYBOARD}
    assert started <= set(lxveos.HEARS.stop_lines)


def test_the_board_s_console_splits_a_line_one_way_for_the_parser_and_the_gate():
    from src.core.esp_console import console_words

    assert lxveos.console_words is console_words
    assert arm_gate.console_words is console_words
