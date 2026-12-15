"""Playback preserves whitespace through recording, loading and variable substitution. The
gate must judge the exact text sent, including padding, just as it would for a typed
command.
"""
from __future__ import annotations

import pytest

from src.core import safety
from src.core.macro_recorder import Macro, MacroStep, macro_danger, resolve_macro
from src.protocols import PROTOCOLS, get_protocol

PADDINGS = (" {} ", "  {}  ", "\t{}\t", " \t{}\t ", "{}  ", "\t{}")


def _one_step(command: str) -> Macro:
    return Macro(name="one step", steps=[MacroStep(command)], created_at="")


def _catalog_lines():
    for firmware in PROTOCOLS:
        for info in get_protocol(firmware).cached_commands():
            yield firmware, info.name


def test_a_padded_catalog_line_reads_as_its_typed_send():
    differ = []
    for firmware, name in _catalog_lines():
        for padding in PADDINGS:
            step = padding.format(name)
            sent = safety.command_danger(step, firmware)
            if macro_danger(_one_step(step), firmware) != sent:
                differ.append((firmware, step, sent))
    assert not differ, f"{len(differ)} differ, among them {differ[:5]}"


@pytest.mark.parametrize(("step", "firmware"), [
    ("  probes  ", "lxveos"),
    ("  evilportal stop  ", "lxveos"),
    ("  evilportal stop  ", "esp32-div-serial"),
])
def test_a_padded_step_asks_as_its_typed_send_asks(step, firmware):
    assert safety.command_danger(step, firmware) == "lab-only"
    assert macro_danger(_one_step(step), firmware) == "lab-only"


def test_an_unpadded_catalog_line_reads_as_its_typed_send():
    for firmware, name in _catalog_lines():
        assert macro_danger(_one_step(name), firmware) == safety.command_danger(name, firmware), (
            firmware, name)


@pytest.mark.parametrize(("step", "value", "firmware", "danger"), [
    ("{{CMD}}", "factory_reset", "bruce", "lab-only"),
    ("help; {{CMD}}", "FACTORY_RESET", "bruce", "lab-only"),
    ("{{CMD}}", "start", "bluestress", "illegal-tx"),
    ("{{CMD}}", "  probes  ", "lxveos", "lab-only"),
    ("{{CMD}}", "probes", "lxveos", ""),
])
def test_a_filled_step_reads_as_the_filled_text(step, value, firmware, danger):
    resolved = resolve_macro(_one_step(step), {"CMD": value})
    assert resolved.steps[0].command == step.replace("{{CMD}}", value)
    assert macro_danger(resolved, firmware) == danger
