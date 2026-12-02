"""The flash backends: one record each, read by the engine and by the firmware list.

A backend is the way a firmware reaches its board: esptool over a serial port, a tool of its
own, or a copy to the drive a board shows. The engine has a handler for each name here, and a
test holds the two to each other.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from src.core import firmware_file


@dataclass(frozen=True)
class Backend:
    #: What a row of the firmware list shows, and the name a sentence gives the backend.
    label: str
    #: The tool a person installs for it, in words. Empty when the app brings what it needs.
    tool: str = ""
    #: The programs it is looked up by on the PATH, in order. Empty where the app finds its tool
    #: by a way of its own (qFlipper, the Realtek ImageTool, adb) or needs none.
    programs: tuple[str, ...] = ()
    #: The kinds of file (``firmware_file``) its tool is handed, held against the file before
    #: the tool is started. Empty for a backend that is handed no single file of a release, or
    #: that checks its file its own way (esptool).
    takes: frozenset[str] = frozenset()
    #: Whether the workspace offers it. A backend that no board has shown working is not
    #: offered, so that opening one after a bench session is this one value.
    offered: bool = False
    #: What a flash does with the serial port it is named: "handed" to the tool; "freed", not
    #: handed, but the app lets go of its own connection on it first; "none", where the tool
    #: finds its board itself or nothing is started, so a port is not needed and left alone.
    port: Literal["handed", "freed", "none"] = "handed"
    #: Where it takes no port: what finds the board, as the line that says a port named all the
    #: same is left alone begins. Empty for "<label> finds the board itself".
    finds_board: str = ""
    #: One flash through it, as a sentence names it after "Another". Empty for
    #: "flash with <label>".
    one_flash: str = ""


_SD = Backend("SD card image", port="none")

BACKENDS: dict[str, Backend] = {
    "esptool": Backend("esptool bundled", offered=True),
    "qflipper": Backend("qFlipper", "the qFlipper app",
                        takes=frozenset({firmware_file.FLIPPER_PACKAGE}), offered=True,
                        port="freed"),
    "adb": Backend("adb", "Android platform-tools (adb)", port="none"),
    "sd": _SD,
    "sd-image": _SD,
    "rtl8720": Backend("Realtek ImageTool", "the Realtek AmebaD ImageTool", offered=True),
    "cc2538_bsl": Backend("cc2538-bsl", "cc2538-bsl", ("cc2538-bsl", "cc2538-bsl.py"),
                          frozenset({firmware_file.INTEL_HEX})),
    # A raw binary has no mark of its own, so a file that is known for anything is refused.
    "hackrf_spiflash": Backend("hackrf_spiflash", "the hackrf tools", ("hackrf_spiflash",),
                               frozenset({firmware_file.UNKNOWN}), port="none"),
    "dfu": Backend("dfu-util", "dfu-util", ("dfu-util",), frozenset({firmware_file.DFUSE}),
                   port="none"),
    "uf2": Backend("A UF2 bootloader", takes=frozenset({firmware_file.UF2}), port="none",
                   finds_board="The app looks for the board's UF2 drive itself",
                   one_flash="copy to a UF2 drive"),
    "nrf_dfu": Backend("nrfutil", "adafruit-nrfutil", ("adafruit-nrfutil", "nrfutil"),
                       frozenset({firmware_file.NRF_DFU_PACKAGE})),
}


def held_as(backend: str) -> str:
    """The name the engine holds a flash through *backend* under where it is named no port, in
    place of a port, so that two flashes through one such tool do not run at once."""
    return f"{backend} (no port)"


def left_alone(backend: str, port: str) -> str:
    """The first line of a flash through *backend*, which takes no port, where *port* was named."""
    record = BACKENDS[backend]
    finds = record.finds_board or f"{record.label} finds the board itself"
    return f"{finds}, so {port} is left alone."


def another_flash(backend: str) -> str:
    """The words for a flash with no port while another one through *backend* runs. A name the
    app has no record of is its own label."""
    record = BACKENDS.get(backend) or Backend(backend)
    return (f"Another {record.one_flash or f'flash with {record.label}'} is running. Wait for it "
            "to end and flash again.")


def backend_of(raw: Mapping[str, Any], build: str = "") -> tuple[str, str]:
    """The backend a flash of the profile *raw* reaches with *build* named, and the chip that
    sends it there: the profile's own backend and no chip, or ``("uf2", <chip>)`` where the
    profile has boards that take a UF2 file (``resolver_params.chip_uf2_boards``, Meshtastic's)
    and *build* is one of their chips or names one of their boards as a whole piece of its name,
    by the rule a flash finds a named build by (``flash_engine._builds_named``). The case of
    *build* is ignored. It reads the profile only and fetches nothing."""
    from src.core.flash_engine import _builds_named

    backend = str(raw.get("backend") or "esptool").strip().lower()
    params = raw.get("resolver_params")
    family = params.get("chip_uf2_boards") if isinstance(params, dict) else None
    by_chip = family.get("boards_by_chip") if isinstance(family, dict) else None
    if not isinstance(by_chip, dict):
        return backend, ""
    named = build.strip().lower()
    for chip, boards in by_chip.items():
        if named == chip or any(
                isinstance(board, str) and board and _builds_named([{"name": named}], board)
                for board in boards):
            return "uf2", chip
    return backend, ""


def program_choice(backend: str, first: str = "") -> tuple[str | None, str]:
    """The selected path and name, with *first* ahead of the backend's program names."""
    programs = BACKENDS[backend].programs
    return next(((found, name) for name in ((first, *programs) if first else programs)
                 if (found := shutil.which(name))), (None, ""))


def program(backend: str, first: str = "") -> str | None:
    """The program *backend* starts, by *first* and then its record's names. Starts nothing."""
    return program_choice(backend, first)[0]
