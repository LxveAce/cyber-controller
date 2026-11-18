"""What the flashing code downloads: where it is kept.

A firmware's build is fetched from its release into a folder of the app's own, for the person's
account only. No other account can make that folder first or put a file into it. What it does
as a folder of the app's own is ``kept_files``.
"""

from __future__ import annotations

from src.core import kept_files

_STORE = kept_files.Kept("downloads", "")


class Refused(ValueError):
    """A download was refused, and nothing of it is kept. What it says is for the person.

    It is a ``ValueError``, as a name that was refused has always been."""


def not_a_name(name) -> str:
    return f"Nothing was written. {name!r} is not a name the app keeps a file under."


def folder() -> str:
    """The folder downloads are kept in: ``downloads`` in the app's own folder. It is made on
    first use, for the person's account only."""
    return _STORE.folder()
