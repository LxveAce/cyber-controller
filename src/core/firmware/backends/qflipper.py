"""qFlipper, for the Flipper Zero."""
from __future__ import annotations

import os

from src.core import firmware_file, qflipper_tool
from src.core.firmware.backend import (
    PRINTED_VERSION,
    Asked,
    Backend,
    FromTool,
    Planned,
    Program,
    by_exit_code,
)
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, File, FileRef, RunTool

GET_QFLIPPER = "Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it."


def find(options: object) -> Program:
    found = qflipper_tool.find_qflipper()
    if found.cli:
        return Program((found.cli,), found.source)
    if os.environ.get("CC_QFLIPPER_AUTOFETCH", "").lower() in ("1", "true", "yes"):
        return Program(next_step="A flash fetches it first, as CC_QFLIPPER_AUTOFETCH asks. "
                                 "A preview fetches nothing.")
    if found.gui:
        return Program(next_step=(
            f"The qFlipper app is at {found.gui}: open it and use Install from file on the "
            "package, for a full install with its resources."))
    return Program(next_step=GET_QFLIPPER)


BACKEND = Backend(
    "qflipper", "qFlipper", "the qFlipper app", frozenset({firmware_file.FLIPPER_PACKAGE}),
    offered=True, port="freed", find=find, ended=by_exit_code,
    version=FromTool({"qflipper-cli": (("--version",),)}, PRINTED_VERSION))


def plan_flash(asked: Asked) -> Planned | Refused:
    if asked.erase_first:
        return Refused("Nothing was written. qFlipper erases nothing first. Leave the erase out.",
                       "mode", chip=asked.chip)
    if not asked.program.start:
        return Refused(
            "Nothing was written. qFlipper-cli, which writes the firmware, was not found on "
            "this computer. " + (asked.program.next_step or GET_QFLIPPER),
            "no tool", chip=asked.chip)
    build = asked.build
    if build is None:
        return Planned((), None)
    member = qflipper_tool._BUNDLE_FIRMWARE
    firmware = FileRef("firmware", Expect(firmware_file.DFUSE, asked.chip, build.pin),
                       member, build.url, member=member, size=build.size, digest=build.digest)
    argv = ("-d", "1", "firmware", File(firmware.role))
    return Planned((firmware,), RunTool(asked.program, argv, "writes board"))
