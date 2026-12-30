"""dfu-util, for boards with a USB DFU bootloader."""
from __future__ import annotations

from dataclasses import dataclass

from src.core import firmware_file
from src.core.firmware.backend import Asked, Backend, Planned, by_exit_code, on_path
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, File, FileRef, RunTool, kept_as


@dataclass(frozen=True, slots=True)
class Options:
    #: The number of the memory to write, which dfu-util calls the alternate setting.
    alt: int = 0
    #: The board's USB "VID:PID". Empty: the one DFU device there is.
    device: str = ""


BACKEND = Backend(
    "dfu", "dfu-util", "dfu-util", frozenset({firmware_file.DFUSE}), port="none",
    options=Options, find=on_path(("dfu-util",)), ended=by_exit_code)


def plan_flash(asked: Asked) -> Planned | Refused:
    if asked.erase_first:
        return Refused("Nothing was written. dfu-util erases nothing first. Leave the erase out.",
                       "mode", chip=asked.chip)
    if not asked.program.start:
        return Refused(f"Nothing was written. This firmware is flashed with {BACKEND.tool}, "
                       "which this computer does not have.", "no tool", chip=asked.chip)
    build = asked.build
    if build is None:
        return Planned((), None)
    firmware = FileRef(
        "firmware", Expect(firmware_file.DFUSE, asked.chip, build.pin),
        kept_as(build.url, build.member) if build.member else build.name,
        build.url, member=build.member, size=build.size, digest=build.digest)
    options = asked.options
    device = ("-d", options.device) if options.device else ()
    argv = ("-a", str(options.alt), *device, "-D", File(firmware.role), "-R")
    return Planned((firmware,), RunTool(asked.program, argv, "writes board"))
