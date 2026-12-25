"""A second mark must never make a Realtek write or UF2 copy cancellable again. Interrupting
either after it starts is unsafe. These tests reserve engine work without starting tools or
opening ports.
"""
from __future__ import annotations

from src.core import tool_process
from src.core.flash_engine import FlashEngine

PORT = "PORT-OF-A-TEST"
WORK = "0a1b2c3d"


def test_a_later_mark_does_not_make_a_write_that_cannot_be_cut_stoppable():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        assert isinstance(engine._writing(False), tool_process.WriteMark)
        assert isinstance(engine._writing(True), tool_process.WriteMark)
        assert engine.cancel(PORT, WORK, meant=True) == "cannot stop"
        engine.cancel_all()
        assert tool_process.stop_asked() is False


def test_a_write_marked_stoppable_and_then_not_cannot_be_cut():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._writing(True)
        engine._writing(False)
        assert engine.cancel(PORT, WORK, meant=True) == "cannot stop"
        assert tool_process.stop_asked() is False


def test_one_mark_that_cannot_be_cut_is_enough():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._writing(False)
        assert engine.cancel(PORT, WORK, meant=True) == "cannot stop"


def test_a_write_marked_stoppable_twice_is_still_stopped_when_the_stop_is_meant():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._writing(True)
        engine._writing(True)
        assert engine.cancel(PORT, WORK) == "confirm"
        assert engine.cancel(PORT, WORK, meant=True) == "asked"
        assert tool_process.stop_asked() is True


def test_the_next_work_on_the_port_begins_stoppable_again():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._writing(False)
    with engine._port_guard(PORT, "restore", WORK):
        engine._writing(True)
        assert engine.cancel(PORT, WORK, meant=True) == "asked"
