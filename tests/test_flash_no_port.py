"""A flash through a tool that finds its board itself needs no serial port.

Each backend's record says what it does with a port (``flash_backends.Backend.port``), and the
handlers are held to it. The engine holds a flash with no port under its backend, so that two
flashes through one such tool do not run at once. The tools, the release and the drives are
stood in for: no board, no port, no drive, no network.
"""
from __future__ import annotations

import shutil

import pytest
import serial

from src.core import flash_backends, flash_core
from src.core.flash_backends import BACKENDS
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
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
    """Every way a port can reach a tool or be opened: a command started, the board read by
    esptool, the Realtek tool, pyserial's port, and the drive a file is copied to. Each is noted
    for every backend, so a handler that reached one with the port it was named is seen."""

    def __init__(self, rig, monkeypatch, backend):
        from src.core.backends import rtl8720_backend

        self.rig, self.read, self.opened, self.copied = rig, [], [], []
        all_tools(rig)
        if backend in TAKEN:
            rig.build(named_as(TAKEN[backend]), file_of(TAKEN[backend], rig.tmp))
        self.realtek = RealtekRig(rig, monkeypatch) if backend == "rtl8720" else None
        if self.realtek is None:
            monkeypatch.setattr(rtl8720_backend, "flash_ambd", self.realtek_tool)
        a_drive(rig, monkeypatch)
        monkeypatch.setattr(flash_core, "read_board", self.read_board)
        monkeypatch.setattr(serial, "Serial", self.open_port)
        monkeypatch.setattr(serial, "serial_for_url", self.open_port)
        copy = shutil.copyfile
        monkeypatch.setattr(shutil, "copyfile", lambda src, dst, **kw: self.copied.append(
            str(dst)) or copy(src, dst, **kw))

    def read_board(self, port, on_line):
        self.read.append(port)
        return flash_core.Board(None, None, "no answer")

    def realtek_tool(self, port, bundle, **options):
        self.read.append(port)
        return 1

    def open_port(self, port=None, *args, **options):
        self.opened.append(port)
        raise serial.SerialException(f"could not open port {port!r}")

    def seen(self) -> list:
        return [*self.rig.started, *self.read, *(self.realtek.flashed if self.realtek else []),
                *self.opened]


STARTS_NO_TOOL = {"uf2", "adb", "sd", "sd-image"}


def handler_run(handed, backend, port):
    """What *backend*'s handler answered when it was handed *port*, what reached its tools or a
    port, and where it copied a file."""
    before, copies = len(handed.seen()), len(handed.copied)
    profile = FirmwareProfile(backend=backend, core_id="fw", chip="rp2040")
    outcome = FlashEngine()._backends[backend](port, profile, None)
    return outcome, handed.seen()[before:], handed.copied[copies:]


@pytest.mark.parametrize("backend", sorted(BACKENDS))
def test_what_a_backend_says_of_a_port_is_what_its_handler_does_with_one(rig, monkeypatch,
                                                                         backend):
    handed = Handed(rig, monkeypatch, backend)

    with_port, reached, copied = handler_run(handed, backend, PORT)
    with_none, reached_with_none, copied_with_none = handler_run(handed, backend, "")

    # Each handler went as far as its tool: a UF2 copy has none and writes to the drive, the adb
    # and SD handlers start nothing at all, and esptool's board does not answer.
    assert bool(reached) is (backend not in STARTS_NO_TOOL), with_port
    assert bool(copied) is (backend == "uf2"), copied
    assert with_port.ok is (backend not in {"esptool", "adb", "sd", "sd-image"}), with_port

    given = [str(word) for seen in [*reached, *copied]
             for word in ([seen] if isinstance(seen, str) or seen is None else seen)]
    if BACKENDS[backend].port == "handed":
        assert PORT in given, reached
    else:
        assert [word for word in given if PORT in word] == [], given
        assert with_port == with_none and len(reached) == len(reached_with_none)
        assert copied == copied_with_none


# -- a flash with no port is held under its tool ---------------------------------------------

ANOTHER_DFU = "Another flash with dfu-util is running. Wait for it to end and flash again."
PORT_HELD = (f"Port {PORT} is busy with another flash/backup/erase — aborted so a second "
             "esptool can't fight the first over the same port (a known way to brick it).")


class Inside:
    """An engine whose handlers stand in for the tools. Each handler notes its tool, its port
    and what the engine holds while it runs. The first one also starts the flash *then* names,
    so that a second flash is asked for while the first one runs, with no thread."""

    def __init__(self, then=None):
        self.engine, self.then = FlashEngine(), then
        self.ran: list[tuple] = []
        self.said: list[str] = []
        self.second = None
        for backend in self.engine._backends:
            self.engine._backends[backend] = self.handler(backend)

    def handler(self, backend):
        def run(port, profile, progress):
            self.ran.append((backend, port, self.engine.active_ports()))
            then, self.then = self.then, None
            if then:
                self.second = self.flash(*then)
                self.held_after = self.engine.active_ports()
            return FlashOutcome(True, wrote=True)
        return run

    def flash(self, backend, port="", raw=None, chip="auto"):
        profile = FirmwareProfile(backend=backend, core_id="fw", chip=chip, raw=raw or {})
        return self.engine.flash_outcome(port, profile, lambda _pct, msg: self.said.append(msg))


def test_a_second_flash_with_no_port_through_one_tool_is_busy_and_says_so():
    inside = Inside(then=("dfu",))

    assert inside.flash("dfu") == FlashOutcome(True, wrote=True)
    assert inside.ran == [("dfu", "", ["dfu (no port)"])]
    assert inside.second == FlashOutcome(False, message=ANOTHER_DFU, wrote=False, busy=True)
    assert inside.said == [ANOTHER_DFU]
    assert inside.engine.active_ports() == []


def test_a_flash_with_no_port_is_still_held_once_a_second_was_refused():
    inside = Inside(then=("dfu",))

    inside.flash("dfu")

    assert inside.second.busy is True
    assert inside.held_after == ["dfu (no port)"]


@pytest.mark.parametrize("ends", [RuntimeError("the tool went away"),
                                  FlashOutcome(False, message="Nothing was written.", wrote=False),
                                  FlashOutcome(False, wrote=True)],
                         ids=["raised", "refused", "failed"])
def test_the_hold_of_a_flash_with_no_port_goes_however_its_tool_ends(ends):
    inside = Inside()

    def run(port, profile, progress):
        inside.ran.append(inside.engine.active_ports())
        if isinstance(ends, Exception):
            raise ends
        return ends

    inside.engine._backends["dfu"] = run
    assert not inside.flash("dfu").ok
    assert inside.ran == [["dfu (no port)"]]
    assert inside.engine.active_ports() == []
    assert not inside.engine.is_port_busy("dfu (no port)")

    inside.engine._backends["dfu"] = inside.handler("dfu")
    assert inside.flash("dfu") == FlashOutcome(True, wrote=True)


def test_the_hold_of_a_flash_with_no_port_goes_when_an_error_gets_past_the_engine():
    """The line that says a tool raised is sent through the caller's own function, which can
    raise too: a socket that went away. The error then leaves the engine, and the hold with it."""
    engine = FlashEngine()
    engine._backends["dfu"] = lambda port, profile, progress: 1 / 0

    def gone(_pct, _msg):
        raise ConnectionError("the page went away")

    with pytest.raises(ConnectionError):
        engine.flash_outcome("", FirmwareProfile(backend="dfu", core_id="fw"), gone)
    assert engine.active_ports() == []


def test_a_second_flash_through_a_tool_the_app_has_no_record_of_is_refused_in_words():
    inside = Inside(then=("nonesuch",))
    inside.engine._backends["nonesuch"] = inside.handler("nonesuch")
    another = "Another flash with nonesuch is running. Wait for it to end and flash again."

    assert inside.flash("nonesuch").ok
    assert inside.second == FlashOutcome(False, message=another, wrote=False, busy=True)
    assert inside.said == [another]


def test_the_engine_says_a_tool_with_no_port_is_busy_while_it_flashes():
    inside = Inside()
    asked = []
    inside.engine._backends["dfu"] = lambda port, profile, progress: asked.append(
        (inside.engine.is_port_busy("dfu (no port)"), inside.engine.is_port_busy("uf2 (no port)"),
         inside.engine.is_port_busy(""))) or FlashOutcome(True)

    inside.flash("dfu")

    assert asked == [(True, False, False)]
    assert not inside.engine.is_port_busy("dfu (no port)")


def test_flashes_with_no_port_through_two_tools_both_run():
    inside = Inside(then=("hackrf_spiflash",))

    assert inside.flash("dfu").ok and inside.second.ok
    assert inside.ran == [("dfu", "", ["dfu (no port)"]),
                          ("hackrf_spiflash", "", ["dfu (no port)", "hackrf_spiflash (no port)"])]
    assert inside.said == []


def test_a_flash_with_no_port_and_one_with_a_port_both_run():
    inside = Inside(then=("esptool", PORT))

    assert inside.flash("uf2").ok and inside.second.ok
    assert inside.ran[1] == ("esptool", PORT, sorted([PORT, "uf2 (no port)"]))


def test_a_flash_on_a_port_that_is_held_is_refused_as_before():
    inside = Inside(then=("dfu", PORT))

    assert inside.flash("esptool", PORT).ok
    assert inside.second == FlashOutcome(False, wrote=False, busy=True)
    assert inside.said == [PORT_HELD]
    assert inside.ran == [("esptool", PORT, [PORT])]


def test_a_meshtastic_build_for_a_uf2_board_is_held_under_the_uf2_copy():
    raw = {"resolver_params": {"chip_uf2_boards": {"boards_by_chip": {"nrf52840": ["rak4631"]}}}}
    # The second is a Meshtastic build too: its profile names esptool, its chip the UF2 copy.
    inside = Inside(then=("esptool", "", raw, "nrf52840"))

    assert inside.flash("esptool", raw=raw, chip="nrf52840").ok
    assert inside.ran == [("uf2", "", ["uf2 (no port)"])]
    assert inside.second.busy is True
    assert inside.said == [
        "Another copy to a UF2 drive is running. Wait for it to end and flash again."]


@pytest.mark.parametrize("backend", sorted(BACKENDS))
def test_every_tool_is_held_under_its_own_name_when_it_has_no_port(backend):
    inside = Inside()

    assert inside.flash(backend).ok

    assert inside.ran == [(backend, "", [flash_backends.held_as(backend)])]
    assert flash_backends.held_as(backend) == f"{backend} (no port)"


