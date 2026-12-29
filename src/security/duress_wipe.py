"""The duress wipe: what it destroys, what it leaves, and how a wiped copy is started fresh.

After the number of wrong secrets in a row that the owner chose, the app destroys its own keys:
what ``WIPED`` names, and nothing else. ``KEPT`` names what stays. Both lists hold the words
the user is shown, so what the card says and what the wipe does cannot drift apart.

The app never opens by itself afterwards. The mark of the wipe takes the gate file's place, as
the first step and in one step, so a wipe that is cut off at any later point leaves a copy that
stays shut and says why (``physical_key.mark_wiped``).

Nothing is destroyed at a start. A start that finds the mark refuses and says what is left, and
:func:`reset` is the one thing that destroys the rest and takes the mark away.

The wipe defeats casual access and a seizure of the machine. It does not defeat a forensic lab
on a solid-state drive, where an overwritten block may live on.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from src.security import audit_trail
from src.security import physical_key as pk

log = logging.getLogger(__name__)

#: The fewest and the most wrong secrets in a row the wipe can be set to. 0 is off.
FLOOR, LIMIT = pk._MIN_WIPE_THRESHOLD, pk._MAX_WIPE_THRESHOLD


@dataclass(frozen=True)
class Item:
    """One thing the wipe destroys or leaves: the words the user is shown, and for what is
    destroyed, the files it is made of."""

    words: str
    files: Callable[[], list[Path]] = list
    #: Asked before ``files``. It takes the secret out of a file that is kept otherwise.
    clear: Callable[[], None] = lambda: None


def _vault_files() -> list[Path]:
    from src.security import vault

    return [Path(vault._data_path()), Path(vault._hdr_path())]


def _gate_files() -> list[Path]:
    return [pk._config_path()]


def _container() -> Path:
    from src.security import secure_store

    return Path(secure_store.container_dir())


def _container_files() -> list[Path]:
    return sorted(pk._files_under(_container()))


def _key_files() -> list[Path]:
    from src.core.uploads import keys

    return keys.files_with_a_key()


def _strip_settings() -> None:
    from src.core.uploads import keys

    try:
        keys.strip_settings(_destroy)
    except Exception as exc:  # noqa: BLE001 (the file still holds a key, so it goes whole)
        # The words of the error may hold what was read from the file.
        log.error("duress wipe: the upload keys could not be taken out of the settings (%s), so "
                  "the file is destroyed", type(exc).__name__)


#: The upload keys come last. They wait for the lock of the settings, and nothing else may.
WIPED = (
    Item("The encrypted vault: the node keys, the upload keys, and the key that opens encrypted "
         "macros and saved sessions.", _vault_files),
    Item("The access gate's settings. The password, the USB key and the recovery code stop "
         "working.", _gate_files),
    Item("The secure container: encrypted macros and saved sessions.", _container_files),
    Item("Any WiGLE, WDG Wars or Wardrift key that is still in the settings file. Settings that "
         "cannot be read or rewritten are destroyed whole when they may hold one.", _key_files,
         _strip_settings),
)
KEPT = (
    Item("Macros that are not encrypted."),
    Item("Captures and wardrive logs."),
    Item("Recon scans and saved Flock data."),
    Item("The settings, without the upload keys."),
    Item("The web sign-in."),
    Item("The app's log and the activity log."),
    Item("Your firmware profiles, downloaded firmware, tools, wordlists and map tiles."),
)


def _second_name() -> Path:
    path = pk._config_path()
    return path.with_name(path.name + pk.SECOND_NAME)


def _destroy(file: Path) -> bool:
    try:
        gone = pk._secure_delete(file)
    except Exception:  # noqa: BLE001 (one file that cannot be destroyed must not save the others)
        log.exception("duress wipe: destroying %s failed", file)
        gone = False
    if not gone:
        log.error("duress wipe: FAILED to destroy %s. It may remain on disk", file)
    return gone


def _remove_container() -> bool:
    # rmtree removes a link or a junction itself and does not go through it.
    shutil.rmtree(_container(), ignore_errors=True)
    return not _exists_or_unknown(_container())


def _exists_or_unknown(path: Path) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _targets(*, clear: bool = False) -> Iterator[Path]:
    """Every file ``WIPED`` names. The gate file itself is not among them: the mark of the wipe
    takes its place, and its old contents are destroyed under their second name.

    An item is asked for its files only once those before it were taken, so what goes wrong or
    waits in a later one holds up nothing."""
    gate = pk._config_path()
    yield _second_name()
    for item in WIPED:
        if clear:
            item.clear()
        yield from (file for file in item.files() if file != gate)


def left() -> list[Path]:
    """Protected paths that remain or cannot be checked. A wiped copy with none is complete."""
    remaining = [file for file in _targets() if _exists_or_unknown(file)]
    container = _container()
    if _exists_or_unknown(container) and not any(
        file == container or container in file.parents for file in remaining
    ):
        remaining.append(container)
    return remaining


def forget_old_settings() -> bool:
    """Overwrite and delete the gate settings from before the wipe, if they are still there
    under their second name. For a gate that was put back on what a cut-short wipe left."""
    return _destroy(_second_name())


def run() -> bool:
    """Destroy what ``WIPED`` names. True only when all of it is verifiably gone: a wipe that
    could not destroy a file must not be reported as done, or the owner is told their secrets
    are gone while they can still be read off the disk."""
    log.warning("Duress wipe triggered (failed-attempt threshold reached): destroying the "
                "app's keys.")
    had_settings = os.path.lexists(pk._config_path())
    second = pk.mark_wiped()
    # With no second name the old settings were replaced and not overwritten.
    complete = second is not None or not had_settings
    for file in _targets(clear=True):
        complete = _destroy(file) and complete
    complete = _remove_container() and complete
    after = (pk.wiped() or {}).get("after_failures", 0)
    audit_trail.note("access_gate_wiped", {"after_failures": after, "complete": complete})
    return complete


def reset() -> list[Path]:
    """Destroy what a wipe left behind, and take its mark away. Returns what could not be
    destroyed. The mark stays then: the copy must not start with protected files still there.

    Raises:
        ValueError: the copy was not wiped. This destroys a vault, and a copy whose gate is
            whole has one that is in use.
    """
    if pk.wiped() is None:
        raise ValueError("this copy was not wiped, so there is nothing to reset")
    for file in _targets(clear=True):
        _destroy(file)
    _remove_container()
    remaining = left()
    if not remaining:
        pk.clear_wiped()
    return remaining
