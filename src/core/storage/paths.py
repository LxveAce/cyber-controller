"""Where the app keeps things.

Every path in the app's data folder is worked out here, from the environment and the home folder
as they are when it is asked for. Nothing is remembered between two questions, and nothing is
made, opened or changed.

``CC_DATA_DIR`` moves the whole folder. A place with a variable of its own lies where that
variable says, whatever ``CC_DATA_DIR`` says. A new folder is a new row of ``PLACES``.
"""

from __future__ import annotations

import os
import platform
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import NamedTuple

ROOT_NAME = ".cyber-controller"
ROOT_VARIABLE = "CC_DATA_DIR"
#: The folders the data folder has to lie in, split as a search path is. It moves nothing: the
#: test run sets it, so that no test reaches a person's own folder.
#: The limit is held by the path as written: a link inside one of these folders may lead out.
WITHIN_VARIABLE = "CC_DATA_WITHIN"


class Place(NamedTuple):
    """A folder or a file with a fixed path below the root."""

    name: str
    kind: str           # "dir" or "file"
    under: str          # "/" between parts, "" for the root itself
    variable: str = ""  # replaces this place's whole path, and moves no other place


PLACES: tuple[Place, ...] = (
    Place("captures", "dir", "captures", "CC_CAPTURES_DIR"),
    Place("recon", "dir", "recon", "CC_RECON_DIR"),
    Place("drive", "dir", "drive", "CC_DRIVE_DIR"),
    Place("sdr", "dir", "sdr", "CC_SDR_DIR"),
    Place("aircraft", "dir", "aircraft", "CC_AIRCRAFT_DIR"),
    Place("alerts", "dir", "alerts", "CC_ALERTS_DIR"),
    Place("uploads", "dir", "uploads", "CC_UPLOADS_DIR"),
    Place("qm-import", "dir", "qm-import", "CC_QM_IMPORT_DIR"),
    Place("tools", "dir", "tools", "CC_TOOLS_DIR"),
    Place("qflipper", "dir", "tools/qflipper", "CC_QFLIPPER_DIR"),
    Place("wordlists", "dir", "wordlists", "CC_WORDLIST_DIR"),
    # The variable moves the tiles that are read. The kept folder of the same name stays, so the
    # workspace saves no new tiles while it is set.
    Place("tile-cache", "dir", "map-tiles", "CC_MAP_TILE_DIR"),
    # The vault's files lie in the root itself, and its variable moves nothing else that does.
    Place("vault", "dir", "", "CC_VAULT_DIR"),
    Place("firmware-vault", "dir", "firmware_vault"),
    Place("firmware-profiles", "dir", "firmware-profiles"),
    Place("macros", "dir", "macros"),
    Place("secure", "dir", "secure"),
    Place("logs", "dir", "logs"),
    Place("os-writes", "dir", "os-writes"),
    Place("os-images", "dir", "os-images"),
    Place("gate", "file", "access_gate.json", "CC_GATE_CONFIG"),
    Place("settings", "file", "settings.json"),
    Place("audit-trail", "file", "audit-trail.jsonl"),
    Place("web-secret", "file", "web_secret.key"),
    Place("web-auth", "file", "web_auth.json"),
    Place("ruview-starts", "file", "ruview-starts.json"),
)
#: The folders ``kept_files.Kept`` makes directly in the root.
KEPT: tuple[str, ...] = (
    "backups", "downloads", "firmware-files", "flock", "map-exports", "map-tiles",
    "rayhunter-downloads", "releases", "trails",
)
#: The folders made in the cache root. A name that ends in "*" is a family of them.
CACHES: tuple[str, ...] = ("sd_images", "os_work", "tails_images", "os_*")

_ROWS = {place.name: place for place in PLACES}


class RootRefused(ValueError):
    """``CC_DATA_DIR`` names no folder the app can keep its data in."""


class HomeUnknown(RuntimeError):
    """The data folder is the one in the home, and the system names no home."""


class RootOutside(RuntimeError):
    """The data folder lies outside the folders ``CC_DATA_WITHIN`` names."""


@dataclass(frozen=True)
class AppPaths[P: PurePath]:
    """The app's paths for one environment and one home. *P* is the kind of path the home is."""

    root: P
    moved: Mapping[str, P]  # by the place's name, for each variable that is set
    within: tuple[P, ...]

    def dir(self, place: str) -> P:
        return self._path(place, "dir")

    def file(self, place: str) -> P:
        return self._path(place, "file")

    def kept(self, name: str) -> P:
        return self.root / name

    def _path(self, place: str, kind: str) -> P:
        return self.moved.get(place, self.root / _row(place, kind).under)


def _row(place: str, kind: str) -> Place:
    row = _ROWS.get(place)
    if row is None or row.kind != kind:
        raise KeyError(f"no {kind} of the app's data is called {place!r}")
    return row


def resolve[P: PurePath](environ: Mapping[str, str], home: P, *, root: P | None = None
                         ) -> AppPaths[P]:
    """The paths for *environ* and *home*, which are all this reads. Every path is of the home's
    kind. With *root* given, ``CC_DATA_DIR`` is not read and nothing but the kind is taken from
    *home*.

    Raises:
        RootRefused: ``CC_DATA_DIR`` is not the full path of a folder.
        RootOutside: the root lies outside ``CC_DATA_WITHIN``.
    """
    kind = type(home)
    if root is None:
        chosen = _chosen_root(environ, kind)
        root = home / ROOT_NAME if chosen is None else chosen
    within = _within(environ, kind)
    _require_within(root, within)
    return AppPaths(root, _moved(environ, kind), within)


def _moved[P: PurePath](environ: Mapping[str, str], kind: type[P]) -> dict[str, P]:
    return {place.name: kind(value) for place in PLACES
            if place.variable and (value := environ.get(place.variable, ""))}


def _chosen_root[P: PurePath](environ: Mapping[str, str], kind: type[P]) -> P | None:
    value = environ.get(ROOT_VARIABLE, "")
    if not value:
        return None
    path = kind(value)
    # ".." can lead to the top of a drive. So can a name of spaces or dots alone, which Windows
    # drops from the end of a path.
    if path.is_absolute() and ".." not in path.parts and path.name.strip(". "):
        return path
    raise RootRefused(
        f"{ROOT_VARIABLE} is set to \"{value}\", and the app cannot keep its data there. Set it "
        "to the full path of a folder, with no \"..\" in it, that is not the top of a drive, or "
        "clear it to use the folder in your home folder.")


def _within[P: PurePath](environ: Mapping[str, str], kind: type[P]) -> tuple[P, ...]:
    return tuple(kind(part) for part in environ.get(WITHIN_VARIABLE, "").split(os.pathsep) if part)


def _require_within(root: PurePath, within: tuple[PurePath, ...]) -> None:
    # A path with ".." in it can begin with a folder's path and lie outside that folder.
    if within and (".." in root.parts or not any(root.is_relative_to(one) for one in within)):
        raise RootOutside(f"the app's data folder would be {root}, which is outside the folders "
                          f"that {WITHIN_VARIABLE} names")


def current(*, root: Path | None = None) -> AppPaths[Path]:
    """The app's paths as the environment and the home are now.

    The home is asked for only when nothing else says where the root is: the system may name none.

    Raises:
        HomeUnknown: the root is the folder in the home, and there is no home.
    """
    given = chosen_root() if root is None else root
    return resolve(os.environ, _home() if given is None else given, root=given)


def _home() -> Path:
    try:
        return Path.home()
    except RuntimeError as error:
        raise HomeUnknown(
            "The system names no home folder for this account, and the app keeps its data in a "
            f"folder there. Set {ROOT_VARIABLE} to the full path of a new or empty folder "
            "instead.") from error


def _find(place: str, kind: str, root: Path | None) -> Path:
    # A place with a path of its own does not need the root, and so not the home either.
    own = _moved(os.environ, Path).get(_row(place, kind).name)
    return current(root=root)._path(place, kind) if own is None else own


def root() -> Path:
    """The app's own folder."""
    return current().root


def chosen_root() -> Path | None:
    """The folder ``CC_DATA_DIR`` names, or None when the app's folder is the one in the home."""
    return _chosen_root(os.environ, Path)


def dir(place: str, *, root: Path | None = None) -> Path:
    """The folder called *place* in ``PLACES``."""
    return _find(place, "dir", root)


def file(place: str, *, root: Path | None = None) -> Path:
    """The file called *place* in ``PLACES``."""
    return _find(place, "file", root)


def kept(name: str) -> Path:
    """The folder *name* that lies directly in the root."""
    return current().kept(name)


def own_home(uid: int) -> str:
    """The home the password database gives the user *uid*."""
    import pwd

    return pwd.getpwuid(uid).pw_dir


def _own_home_of_root() -> str:
    # ``cache_root`` has an argument of the function's name.
    return own_home(0)


def cache_root(*, system: str | None = None, euid: int | None = None,
               own_home: Callable[[int], str] | None = None) -> Path:
    """The folder the images that are written to a drive are kept under.

    On Linux and macOS it has no link above it, as the check that it is private needs. For root
    it lies in root's own home, whatever ``HOME`` and ``CC_DATA_DIR`` say: sudo keeps ``HOME`` on
    macOS and on some Linux setups, and the person whose home that is could swap a folder in it
    between the check and the write.
    """
    if (platform.system() if system is None else system) not in ("Linux", "Darwin"):
        return root()
    if (os.geteuid() if euid is None else euid) == 0:
        home = _own_home_of_root() if own_home is None else own_home(0)
        found = Path(os.path.realpath(home)) / ROOT_NAME
    else:
        chosen = root()
        found = Path(os.path.realpath(chosen.parent)) / chosen.name
    _require_within(found, _within(os.environ, Path))
    return found
