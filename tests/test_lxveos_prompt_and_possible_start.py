"""Prompt display and start claims through the serial reader and device ingestor."""

from __future__ import annotations

import pytest

from src.core import arm_gate
from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_a_name_through_the_reader import (
    PROMPT,
    PROMPT_COLOURED,
    crlf,
    through_the_reader,
)


@pytest.mark.parametrize("prompt", [PROMPT, PROMPT_COLOURED])
def test_the_console_prompt_is_displayed_without_moving_the_gate(monkeypatch, prompt):
    dev, pool, captures, lines = through_the_reader(monkeypatch, crlf(prompt + "\n"))
    event = LxveOSProtocol().parse_line(lines[0])
    assert event.event_type == "status"
    assert event.data["prompt"] is True
    assert LxveOSProtocol().identify(lines[0])
    assert (dev.arm_state, dev.seen_running) == ("", ())
    assert arm_gate.view(dev, now=100.0)["words"] == arm_gate.UNKNOWN
    assert (pool, captures) == ([], [])


@pytest.mark.parametrize("line", [
    "before lxveos> after", "  lxveos>  -40dB", "  lxveos>  ",
    "\x1b[0;32mlxveos> ",
    "lxveos> \x1b[0m", "\x1b[0;33mlxveos> \x1b[0m",
    "\x1b[0;32mlxveos> \x1b[31m", "\x1b[0;32mlxveos> help\x1b[0m",
])
def test_a_name_or_broken_colour_is_not_a_console_prompt(monkeypatch, line):
    _, _, _, lines = through_the_reader(monkeypatch, crlf(line + "\n"))
    event = LxveOSProtocol().parse_line(lines[0])
    assert event.event_type == "info"
