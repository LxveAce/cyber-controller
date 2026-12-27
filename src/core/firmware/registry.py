"""Every firmware the app knows: the files it brings, those a person has put into a folder of their
own, and for each file that is no firmware the reason.
"""
from __future__ import annotations

import os
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType

from src.core.firmware import convert
from src.core.firmware.backend import options_of
from src.core.firmware.schema import NotAProfile, Origin, Profile, ProfileId, Sha256
from src.core.resources import resource_path
from src.core.storage import paths


@dataclass(frozen=True, slots=True)
class LoadError:
    """Why *file* is not among the firmwares. The first thing that is wrong with it, and no
    more."""

    file: Path
    #: Its place in the file as it is written. Empty: the file as a whole.
    key: str
    #: It never repeats a value of the file, which can hold the password of an access point.
    problem: str

    @property
    def id(self) -> str:
        return self.file.stem

    def words(self) -> str:
        return str(NotAProfile(self.file, self.key, self.problem))


@dataclass(frozen=True, slots=True)
class Bundled:
    """An image that the app brings."""

    name: str
    file: Path
    sha256: Sha256
    chip: str


@dataclass(frozen=True, slots=True)
class Registry:
    #: In the order they were read.
    profiles: Mapping[ProfileId, Profile]
    #: One for a file.
    errors: tuple[LoadError, ...]
    #: Those that were read from a file of the old shape.
    converted: frozenset[ProfileId] = frozenset()
    bundled: tuple[Bundled, ...] = ()

    def find(self, name: str) -> Profile | LoadError | None:
        """The firmware that goes by *name*: its id, another name of it, or the one a person sees.
        A file with an error goes by its own name alone, after all of these. None: nothing does."""
        if not name:  # an old file can hold an empty id, and it names nothing
            return None
        profiles = self.profiles.values()
        return (self.profiles.get(ProfileId(name))
                or next((profile for profile in profiles if name in profile.aliases), None)
                or next((profile for profile in profiles if name == profile.name), None)
                or next((error for error in self.errors if name == error.id), None))


def your_folder() -> Path:
    """Where a person puts the files of their own firmwares. It is not looked at and not made."""
    return paths.dir("firmware-profiles")


def load(shipped: Path, yours: Path | None = None) -> Registry:
    """The firmwares of the app's own folder, *shipped*, and then of a person's, *yours*. A file
    that cannot be read is one of the errors, and the others load."""
    reading = _Reading(options_of())
    reading.read_folder(shipped, "bundled")
    if yours is not None:
        reading.read_folder(yours, "yours")
    return Registry(MappingProxyType(reading.profiles), tuple(reading.errors),
                    frozenset(reading.converted))


@cache
def registry() -> Registry:
    """The firmwares of this run of the app. A file that is added later needs a new start."""
    return load(resource_path("src", "config", "profiles"), your_folder())


def _files_in(folder: Path) -> list[Path]:
    """The ``.json`` files of *folder* and of no folder in it, in an order that is the same on
    every system."""
    names = [name for name in os.listdir(folder)
             if name.lower().endswith(".json") and not os.path.isdir(folder / name)]
    return [folder / name for name in sorted(names, key=lambda name: (name.casefold(), name))]


class _Reading:
    """The files read so far, and the names that they go by."""

    def __init__(self, options_of_backends: Mapping[str, type]) -> None:
        self.options_of = options_of_backends
        self.profiles: dict[ProfileId, Profile] = {}
        self.errors: list[LoadError] = []
        self.converted: set[ProfileId] = set()
        #: Each name as it is compared, and the file that goes by it, as a refusal tells it.
        self.goes_by: dict[str, str] = {}

    def read_folder(self, folder: Path, origin: Origin) -> None:
        try:
            files = _files_in(folder)
        except OSError as exc:
            if not (origin == "yours" and isinstance(exc, FileNotFoundError)):
                why = exc.strerror or type(exc).__name__
                self.errors.append(LoadError(folder, "", f"cannot be listed: {why}"))
            return
        for file in files:
            try:
                self.read_file(file, origin)
            except NotAProfile as exc:
                self.errors.append(LoadError(file, exc.key, exc.problem))
        if origin == "bundled":
            # Else a person's file would step into the place of a broken one, and nobody would
            # be told.
            for error in self.errors:
                self.goes_by.setdefault(_compared(error.id), _told(error.file, origin))

    def read_file(self, file: Path, origin: Origin) -> None:
        found = convert.read(file)
        profile = convert.profile_of(found, file=file, origin=origin, options_of=self.options_of)
        names = {"": str(profile.id)}
        names |= {f"aliases[{index}]": alias for index, alias in enumerate(profile.aliases)}
        names["name"] = profile.name
        names = {key: _compared(name) for key, name in names.items() if name}
        for key, name in names.items():
            if name in self.goes_by:
                raise NotAProfile(file, found.place(key), (
                    f"is what {self.goes_by[name]} goes by" if key
                    else f"has the name of {self.goes_by[name]}. Give it another one"))
        self.goes_by |= dict.fromkeys(names.values(), _told(file, origin))
        self.profiles[profile.id] = profile
        if found.stood_at:
            self.converted.add(profile.id)


def _compared(name: str) -> str:
    """*name* without case, and in one form where Unicode can write a letter in two."""
    return unicodedata.normalize("NFC", name.casefold())


def _told(file: Path, origin: Origin) -> str:
    return f"the app's own {file.name}" if origin == "bundled" else file.name
