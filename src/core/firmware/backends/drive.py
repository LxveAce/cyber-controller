"""An image that the app writes to an SD card or another drive itself."""
from __future__ import annotations

from src.core.firmware.backend import Asked, Backend, Planned, bundled
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, File, FileRef, WriteDrive

BACKEND = Backend("sd", "SD card image", port="none", find=bundled)

#: Profiles that resolve to no image to write: a folder listing of downloads (kali_arm) or an
#: install script with no image among its files (raspyjack). Per their notes.
NO_FLASHABLE_IMAGE: frozenset[str] = frozenset({"kali_arm", "raspyjack"})
NO_IMAGE = ("The app has no single image of this firmware to write, so there is nothing to "
            "flash.")
SD_CARD = "Writing SD card images is not available in the workspace yet."


def plan_flash(asked: Asked) -> Refused:
    """An SD card needs a drive that is chosen and confirmed, which a flash does not have."""
    if asked.job.profile in NO_FLASHABLE_IMAGE:
        return Refused(f"Nothing was written. {NO_IMAGE}", "no image")
    return Refused(f"Nothing was written. {SD_CARD}", "sd card")


def plan_image(asked: Asked) -> Planned | Refused:
    """The write of one image to the whole drive."""
    build = asked.build
    if build is None:
        return Planned((), None)
    given = getattr(asked.job, "sha256", None)
    if given and build.pin and given != build.pin:
        return Refused("Nothing was written. The SHA-256 you gave is not the one that "
                       f"{build.name} is known by.", "another file")
    image = FileRef("drive image", Expect("drive image", sha256=build.pin or given), build.name,
                    build.url, size=build.size, digest=build.digest)
    return Planned((image,), WriteDrive(File(image.role)))
