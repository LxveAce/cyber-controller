"""The plans of the two ways to flash that start no tool: a copy to the drive of a board's UF2
bootloader, and an image written to a drive. They are held to what the old path does
(``tests/golden/flash``), and each difference stands in ``intended/doorplans.json`` with its
reason.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from src.core.firmware import registry
from src.core.firmware.backend import NoOptions, Planned, Program
from src.core.firmware.backends import esptool, uf2
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import (
    Build,
    Known,
    Plan,
    Port,
    Release,
    RunTool,
    resolve,
)
from src.core.firmware.request import (
    Confirm,
    Erase,
    Firmware,
    OnPort,
    Restore,
    ask,
)
from src.core.firmware.schema import How
from tests.test_plan_equals_record import FLASH, SHA, _registry, _work_in

JOBS, BSL, NORDIC, DFU = (
    FLASH / "jobs", FLASH / "tools" / "bsl", FLASH / "tools" / "nordic", FLASH / "tools" / "dfu")
E_DRIVE = {"E:\\": "E:\\ (Model: Stand-in, Board-ID: STAND-IN-0)"}


def _with_profile(name: str, **changes) -> registry.Registry:
    """A registry with the one firmware *name*, changed."""
    profile = replace(_registry().profiles[name], **changes)
    return registry.Registry({profile.id: profile}, (), frozenset())


@pytest.mark.parametrize("job, backend, planner, word", [
    (Erase(), esptool, "plan_erase", Confirm.ERASES_BOARD),
    (Restore("backup.bin", SHA), esptool, "plan_restore", Confirm.ERASES_BOARD),
    (Firmware("marauder"), uf2, "plan_flash", Confirm.UNPROVEN_TOOL),
], ids=["an erase", "a restore", "a firmware of a way that is not offered"])
def test_a_question_is_asked_only_of_a_job_that_a_yes_would_start(
        monkeypatch, job, backend, planner, word):
    known = Known(
        _with_profile("marauder", flash=How("uf2", NoOptions()), chip=""),
        release=Release((Build("one.bin", "esp32"),)), file=Build("backup.bin"))
    request = ask(job, OnPort("COM7"), work_id="w1")

    monkeypatch.setattr(backend, planner, lambda asked: Refused("It cannot be done.", "no way"),
                        raising=False)
    assert resolve(request, known) == Refused("It cannot be done.", "no way")

    monkeypatch.setattr(backend, planner, lambda asked: Planned((), RunTool(
        Program(("tool",)), (Port(),), "writes board")), raising=False)
    asked = resolve(request, known)
    assert isinstance(asked, Refused) and asked.ask is word and not _work_in(asked)
    yes = ask(job, OnPort("COM7"), work_id="w1", consent=[word])
    assert isinstance(resolve(yes, known), Plan)
