"""A folder of the app's own that keeps files for the person's account alone.

Backups of a board's flash are kept in one. A file in such a folder is asked for by its name,
and a name is the name of a file in that folder and nothing else: no caller hands a path in,
and no page is handed one.
"""

from __future__ import annotations

import os
import re
from typing import NamedTuple, Optional

#: The names Windows keeps for its devices (Microsoft, "Naming Files, Paths, and Namespaces").
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3]",
                     re.IGNORECASE)


#: The folders this run of the app has kept to the person's account already.
_KEPT_TO_THE_ACCOUNT: set = set()


class NotDeleted(Exception):
    """A kept file was not deleted, because the system refused. What it says is for the
    person."""


def is_device_name(name: str) -> bool:
    """True for a file name that Windows can take for a device: one of its device names, by
    itself or with anything after a dot.

    On Windows 10 and before such a name is the device, in any folder and with any ending:
    ``COM3.bin`` is the serial port COM3, and to ask whether a file of that name is there is
    to open the port. Windows 11 takes a name with an ending for a file. No name of this kind
    names a kept file on any system, and none is asked of the system.
    """
    return bool(_DEVICE.fullmatch(str(name).split(".", 1)[0].rstrip(" ")))


def safe_name(text: str) -> str:
    """*text* as a part of a file's name: letters, digits, dash, underscore and dot stay, and
    every other sign becomes an underscore. No part made this way leads out of a folder."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text)


def secure_dir(path: str) -> None:
    """Keep a folder to the person's account: 0o700 on POSIX, an owner-only NTFS ACL on Windows.

    What is kept in such a folder can hold secrets. A whole flash holds the NVS partition, with
    Wi-Fi names and passwords in it. Under the usual umask a new folder is 0755, and a second
    account on the same machine could read what is in it. Best effort: a machine where this
    cannot be done still gets its folder."""
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass  # no POSIX permissions here (Windows): the ACL below is what holds there
    try:
        from src.security.win_acl import secure_dir
        secure_dir(path)
    except Exception:
        pass


def secure_file(path: str) -> None:
    """Keep a file to the person's account: 0o600 on POSIX, an owner-only NTFS ACL on Windows.
    Without it a new file is 0644 under the usual umask. Best effort, as for the folder."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        from src.security.win_acl import restrict_to_current_user
        restrict_to_current_user(path)
    except Exception:
        pass


class Kept(NamedTuple):
    """One such folder: its name inside the app's own folder, and what the name of a file in
    it ends in."""

    name: str
    ending: str = ".bin"

    def folder(self) -> str:
        """The folder's path. It is made on first use, for the person's account only.

        Keeping a path to one account starts a program on Windows, and this is asked with
        every name that is looked up. So it is done when this run of the app first asks for
        the folder, and again whenever the folder has to be made."""
        d = os.path.join(os.path.expanduser("~"), ".cyber-controller", self.name)
        if d not in _KEPT_TO_THE_ACCOUNT or not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            secure_dir(d)
            _KEPT_TO_THE_ACCOUNT.add(d)
        return d

    def take_name(self, stem: str) -> str:
        """Take a name in the folder for a new file named for *stem*, and give its path.

        The name is taken by making an empty file under it, in the way that fails when a
        file of that name is there. So a name is given once, also to two that ask at the
        same moment. A name that is taken gets a number after it, and one that a device has
        gets an underscore before it.

        Until the one who asked has put its bytes there, the name is that of an empty file of
        the folder: it is listed, and a flash or a restore of it writes nothing, because the
        engine writes no empty file to a board.
        """
        if is_device_name(stem):
            stem = "_" + stem
        folder = self.folder()
        count, path = 1, os.path.join(folder, stem + self.ending)
        while True:
            # Where a folder has the name, Windows refuses with other words than it has for
            # a name that is taken. So a folder is looked for.
            if not os.path.isdir(path):
                try:
                    with open(path, "xb"):
                        return path
                except FileExistsError:
                    pass
            count += 1
            path = os.path.join(folder, f"{stem}_{count}{self.ending}")

    def path_of(self, name) -> Optional[str]:
        """The path of the file called *name* in the folder, or None when it has none.

        A name is the name of a file in the folder and nothing else. One with a folder or a
        drive in it, one that does not end as the folder's files do, a folder and a link name
        no file. Neither does a name a device has, nor one with a colon in it, which on
        Windows names a stream of another file. For those two the system is not asked.
        """
        name = str(name)
        if not name.endswith(self.ending) or name != os.path.basename(name):
            return None
        if ":" in name or is_device_name(name):
            return None
        path = os.path.join(self.folder(), name)
        return path if os.path.isfile(path) and not os.path.islink(path) else None

    def delete(self, name, *beside: str) -> bool:
        """Remove the file called *name*, and with it the files that lie beside it under its
        own name with each of *beside* after it. False when the folder has no such file.

        Raises ``NotDeleted`` when the system does not let the file go, and then nothing is
        removed. Windows refuses for as long as a program has the file open, and esptool
        keeps a file open until it has written it to a board.
        """
        path = self.path_of(name)
        if path is None:
            return False
        try:
            os.remove(path)
        except FileNotFoundError:
            return False
        except OSError as refused:
            raise NotDeleted(f"{name} is in use, so it was not deleted. It can be deleted when "
                             f"that is done. The system said: {refused.strerror}.") from None
        for ending in beside:
            try:
                os.remove(path + ending)
            except OSError:
                pass
        return True
