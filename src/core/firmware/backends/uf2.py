"""A copy to the drive that a board's UF2 bootloader shows."""
from __future__ import annotations

from src.core import firmware_file
from src.core.firmware.backend import Asked, Backend, Planned, bundled
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import CopyToVolume, Expect, File, FileRef, kept_as

BACKEND = Backend(
    "uf2", "A UF2 bootloader", takes=frozenset({firmware_file.UF2}), port="none",
    finds_board="The app looks for the board's UF2 drive itself",
    one_flash="copy to a UF2 drive", find=bundled)


def plan_flash(asked: Asked) -> Planned | Refused:
    """The copy of one file. Which board the drive has to be of is not known here, so the file is
    held to the chip."""
    build = asked.build
    if asked.erase_first:
        return Refused(
            "Nothing was written. A copy to a UF2 drive erases nothing first. Leave the erase out.",
            "mode", chip=asked.chip)
    if build is None:
        return Planned((), None)
    firmware = FileRef(
        "firmware", Expect(firmware_file.UF2, asked.chip, build.pin),
        kept_as(build.url, build.member) if build.member else build.name,
        build.url, member=build.member, size=build.size, digest=build.digest)
    return Planned((firmware,), CopyToVolume(File(firmware.role)))
