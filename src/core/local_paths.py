"""Whether a path named in a request is a full path on a drive of this computer.

On Windows the first question about a path that names another computer (``\\\\host\\share``,
``//host/share``, or the two separators in any mix) connects to that host with the person's
sign-in, and a question about a device name (``COM3``, ``nul.txt``) opens the device. So
:func:`refusal` reads the text alone and asks the file system nothing. A route that takes a path
of this computer from a request asks it before anything else. On Linux and macOS such a name
opens nothing, and a folder called ``aux`` or a file called ``nul.txt`` is taken there.
"""

from __future__ import annotations

import os
from pathlib import PureWindowsPath

#: Whether a device name opens a device here. Asked once, when the module is loaded.
ON_WINDOWS = os.name == "nt"

#: The names Windows keeps for a device in every folder (Microsoft, "Naming Files, Paths, and
#: Namespaces"), and the two of the console that Python's own list adds. Ports count from 1:
#: a folder called COM0 is a folder.
DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(
    port + n for port in ("COM", "LPT") for n in "123456789¹²³")})


def refusal(path: str, *, folder: bool = False) -> str | None:
    """None for a full path on a drive of this computer, on Windows with no device name in it,
    otherwise the words that say why it is not taken and what to give instead.

    A full path is a drive letter, a colon and a separator (``C:\\x``), or, on a system that is
    not Windows, a path from ``/``. Windows reads ``\\x`` and ``/x`` on whatever drive the app's
    process stands on, which the person cannot see. A drive letter the person mapped to a share
    is taken: that connection is one they made. A device name is looked for in every part,
    because Windows reads the ``.`` and ``..`` parts and the blanks and dots at the end of a path
    before it knows which part is the last.
    """
    what = "folder" if folder else "file"
    give = f"Give the full path of a {what} on this computer."
    text = path.replace("/", "\\")
    if text.startswith(("\\\\.\\", "\\\\?\\", "\\??\\")):
        return f"A path that starts with \\\\.\\, \\\\?\\ or \\??\\ is not taken here. {give}"
    if text.startswith("\\\\"):
        if folder:
            return f"That folder is on another computer. {give}"
        return ("That path is on another computer. Copy the file to this computer and give its "
                "full path.")
    windows = PureWindowsPath(path)
    drive = windows.drive
    if ON_WINDOWS and not drive and windows.root:
        example = "C:\\lists" if folder else "C:\\lists\\words.txt"
        return (f"Give the full path of a {what} on this computer, starting with its drive "
                f"letter, such as {example}.")
    on_a_drive = (len(drive) == 2 and drive[0].isascii() and drive[0].isalpha()
                  and drive[1] == ":" and windows.root)
    if not (on_a_drive or path.startswith("/")):
        return give
    if not ON_WINDOWS:
        return None
    for part in windows.parts[1:]:
        # After a colon comes the name of a stream of the file before it, which is no device.
        name = part.split(":", 1)[0]
        # NUL.txt and NUL.tar.gz are NUL, and so is NUL with blanks at its end.
        if name.split(".", 1)[0].rstrip(" ").upper() in DEVICE_NAMES:
            if folder:
                return (f"{name} is the name of a device on Windows, not of a folder. "
                        "Give the full path of a folder with another name.")
            return (f"{name} is the name of a device on Windows, not of a file or a folder. "
                    "Rename it and give the full path of the file.")
    return None
