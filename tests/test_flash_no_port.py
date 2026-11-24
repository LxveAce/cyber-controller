"""A flash through a tool that finds its board itself needs no serial port.

Each backend's record says what it does with a port (``flash_backends.Backend.port``), and the
handlers are held to it. The engine holds a flash with no port under its backend, so that two
flashes through one such tool do not run at once. The tools, the release and the drives are
stood in for: no board, no port, no drive, no network.
"""
from __future__ import annotations

import pytest

from src.core import flash_backends, flash_core
from src.core.flash_backends import BACKENDS
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.test_flash_tool_and_file import (
    PORT,
    TAKEN,
    RealtekRig,
    Rig,
    a_drive,
    all_tools,
    file_of,
    named_as,
)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    return Rig(monkeypatch, tmp_path)


class Handed:
    """Every way a port can reach a tool: a command started, the board read by esptool, the
    Realtek tool."""

    def __init__(self, rig, monkeypatch, backend):
        self.rig, self.read = rig, []
        all_tools(rig)
        if backend in TAKEN:
            rig.build(named_as(TAKEN[backend]), file_of(TAKEN[backend], rig.tmp))
        self.realtek = RealtekRig(rig, monkeypatch) if backend == "rtl8720" else None
        a_drive(rig, monkeypatch)
        monkeypatch.setattr(flash_core, "read_board", self.read_board)

    def read_board(self, port, on_line):
        self.read.append(port)
        return flash_core.Board(None, None, "no answer")

    def seen(self) -> list:
        return [*self.rig.started, *self.read, *(self.realtek.flashed if self.realtek else [])]


STARTS_NO_TOOL = {"uf2", "adb", "sd", "sd-image"}


def handler_run(handed, backend, port):
    """What *backend*'s handler answered when it was handed *port*, and what reached its tools."""
    before = len(handed.seen())
    profile = FirmwareProfile(backend=backend, core_id="fw", chip="rp2040")
    outcome = FlashEngine()._backends[backend](port, profile, None)
    return outcome, handed.seen()[before:]


@pytest.mark.parametrize("backend", sorted(BACKENDS))
def test_what_a_backend_says_of_a_port_is_what_its_handler_does_with_one(rig, monkeypatch,
                                                                         backend):
    handed = Handed(rig, monkeypatch, backend)

    with_port, reached = handler_run(handed, backend, PORT)
    with_none, reached_with_none = handler_run(handed, backend, "")

    # Each handler went as far as its tool: a UF2 copy has none and writes to the drive, the adb
    # and SD handlers start nothing at all, and esptool's board does not answer.
    assert bool(reached) is (backend not in STARTS_NO_TOOL), with_port
    assert with_port.ok is (backend not in {"esptool", "adb", "sd", "sd-image"}), with_port

    given = [word for seen in reached for word in ([seen] if isinstance(seen, str) else seen)]
    if BACKENDS[backend].port == "handed":
        assert PORT in given, reached
    else:
        assert PORT not in given, reached
        assert with_port == with_none and len(reached) == len(reached_with_none)
