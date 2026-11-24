"""The firmware vault's folder, and the check of the firmware kept on this computer.

The vault once kept a copy of each firmware for a flash with no network, chosen by a rule of
its own. That is folded into the store of downloads (``downloads``): every build a flash wrote
is kept there with a record, and a flash that cannot ask GitHub takes it from there. The
vault's folder and what an older version kept in it are left as they are, and the folder is no
longer made when the app starts. Its setting is still read, checked and saved.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

_DEFAULT_VAULT_DIR = Path.home() / ".cyber-controller" / "firmware_vault"


def configured_vault_dir() -> Path:
    """Resolve the firmware-cache directory from ``settings['vault']['dir']``.

    A blank/missing setting (or any read error) falls back to :data:`_DEFAULT_VAULT_DIR`.
    The import is lazy to avoid a settings<->vault import cycle.
    """
    raw = None
    try:
        from src.config.settings import load_settings
        raw = (load_settings().get("vault") or {}).get("dir")
    except Exception:  # noqa: BLE001 - never let a settings hiccup break vault construction
        raw = None
    if raw and str(raw).strip():
        return Path(str(raw).strip()).expanduser()
    return _DEFAULT_VAULT_DIR


def vault_dir_problem(raw: str) -> str | None:
    """Why *raw* cannot be the firmware vault folder, or None when it can be created and written.

    This is the check to run before such a path is stored. It creates the folder.
    """
    text = raw.strip()
    if not text:
        return "Enter a folder for the firmware vault."
    try:
        path = Path(text).expanduser()
        if not path.is_absolute():
            return "The firmware vault folder must be a full path, starting from a drive or from /."
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    except (OSError, ValueError, RuntimeError) as exc:
        # ValueError: a NUL in the text. RuntimeError: "~name" for a user with no home folder.
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else exc
        return f"The firmware vault folder {text} cannot be used: {reason}."
    return None


def check_updates_cli() -> int:
    """CLI for ``--check-firmware-updates``: ask GitHub for the latest release of each firmware a
    download is kept of, through the lookup a flash makes (``releases``), and print those whose
    kept builds are of an earlier release. It says only what it asked: one GitHub was not asked
    for says why, one whose release the app pins says so, and a kept download whose record names
    no firmware is said to be kept and not known. None of these is ever said to be up to date.
    One request a firmware at most, and none while a limit holds. Exit 0 always: what is found
    is no error. The firmware is named by its id, and a download by its name, which are ASCII."""
    from src.core import downloads, flash_core, releases

    kept: dict[str, set] = {}
    unknown = []
    for name, record in downloads.kept():
        if record.firmware:
            kept.setdefault(record.firmware, set()).add(record.release)
        else:
            unknown.append(name)
    if not kept and not unknown:
        print("[firmware] No firmware is kept on this computer.")
        return 0
    said = bool(unknown)
    for firmware in sorted(kept):
        try:
            core = flash_core.get_profile(firmware)
        except KeyError:
            print(f"[firmware] {firmware}: the app has no profile of it any more.")
            said = True
            continue
        try:
            # What the lookup came to says what was asked: a release the app pins asks GitHub
            # nothing, and leaves no answer.
            with releases.asking() as asked:
                tag, _assets = core.latest_release()
        except Exception as exc:  # noqa: BLE001 - each reason is said in its own words
            print(f"[firmware] {firmware}: {releases.why_no_release(exc).reason(firmware)}")
            said = True
            continue
        if asked.not_asked is not None:
            print(f"[firmware] {firmware}: {asked.not_asked.reason(firmware)}")
        elif asked.answer is None:
            print(f"[firmware] {firmware}: the app pins its release ({tag}), so GitHub was not "
                  "asked.")
        elif kept[firmware] != {tag}:
            print(f"[firmware] {firmware}: kept {', '.join(sorted(kept[firmware]))}, latest "
                  f"{tag}.")
        else:
            continue
        said = True
    for name in sorted(unknown):
        print(f"[firmware] {name} is kept, and the firmware it is of is not known.")
    if not said:
        print("[firmware] Every kept firmware is at GitHub's latest release.")
    return 0
