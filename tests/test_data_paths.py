"""Where the app keeps things, as a record the code is held to.

``data_paths.json`` says where each folder and file lies below the app's own folder, and which
environment variable replaces it. A door is one way the code reaches such a place. Every door is
asked with no variable set, with each variable alone and with all of them together, and answers
what the record says. A changed answer moves a person's data, so the record changes only when a
move is meant.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import TEST_HOME

pytest.importorskip("flask")

from src import app  # noqa: E402
from src.config import settings  # noqa: E402
from src.core import (  # noqa: E402
    downloads,
    firmware_vault,
    flash_core,
    install,
    kept_files,
    log_files,
    macro_recorder,
    map_tiles,
    node_provision,
    qflipper_tool,
    tool_installer,
    wordlist_manager,
)
from src.core.backends import adb_backend, sd_backend  # noqa: E402
from src.security import (  # noqa: E402
    audit_trail,
    physical_key,
    secure_store,
    vault,
    web_auth,
    web_lockout,
)
from src.ui.web import map_files_api  # noqa: E402

RECORD = json.loads((Path(__file__).parent / "data_paths.json").read_text(encoding="utf-8"))
ROOT_NAME = RECORD["root"]
PLACES = {row["name"]: row for row in RECORD["places"]}
VARIABLES = {row["variable"]: row["name"] for row in RECORD["places"] if row["variable"]}
SETTINGS = {"nothing": (), **{name: (name,) for name in VARIABLES}, "all": tuple(VARIABLES)}
ADB = "adb.exe" if sys.platform == "win32" else "adb"


class Door(NamedTuple):
    """One way the code reaches a place, and what the code puts after the place's own path."""

    ask: Callable[[], object]
    place: str           # a name of the record, or "" for the app's own folder itself
    tail: str = ""
    beside: str = ""     # the name of a neighbour, for a door that answers with one
    fixed: bool = False  # a name that is filled when its module is loaded
    gives: type = Path

    def expected(self, root: Path, chosen: dict[str, Path]) -> Path:
        row = PLACES.get(self.place, {"under": self.place, "variable": ""})
        path = root / row["under"]
        if not self.fixed:
            path = chosen.get(row["variable"], path)
        if self.beside:
            path = path.with_name(self.beside)
        return path / self.tail


def _kept(name: str) -> Door:
    return Door(lambda: kept_files.Kept(name).folder(), name, gives=str)


def _cache(name: str) -> Door:
    return Door(lambda: sd_backend.private_cache_dir(name, lambda _line: None), name, gives=str)


#: The record's family of folders for the images of systems, by one of its names.
CACHE_NAMES = {"os_*": "os_of_a_test"}

DOORS = {
    "install.captures_dir": Door(install.captures_dir, "captures"),
    "install.recon_dir": Door(install.recon_dir, "recon"),
    "install.drive_dir": Door(install.drive_dir, "drive"),
    "install.sdr_dir": Door(install.sdr_dir, "sdr"),
    "install.aircraft_dir": Door(install.aircraft_dir, "aircraft"),
    "install.alerts_dir": Door(install.alerts_dir, "alerts"),
    "install.uploads_dir": Door(install.uploads_dir, "uploads"),
    "install.qm_import_dir": Door(install.qm_import_dir, "qm-import"),
    "install.config_dir": Door(install.config_dir, ""),
    "install._CONFIG_DIR": Door(lambda: install._CONFIG_DIR, "", fixed=True),
    "tool_installer.default_tools_dir": Door(
        tool_installer.default_tools_dir, "tools", gives=str),
    "adb_backend.installer_tools_dir": Door(
        adb_backend.installer_tools_dir, "tools", "rayhunter", gives=str),
    "adb_backend.find_adb": Door(
        adb_backend.find_adb, "tools", f"platform-tools/{ADB}", gives=str),
    "qflipper_tool.default_qflipper_dir": Door(
        qflipper_tool.default_qflipper_dir, "qflipper", gives=str),
    "wordlist_manager.default_wordlist_dir": Door(
        wordlist_manager.default_wordlist_dir, "wordlists", gives=str),
    "map_tiles.default_cache_root": Door(map_tiles.default_cache_root, "tile-cache"),
    "vault._dir": Door(vault._dir, "vault"),
    "vault._hdr_path": Door(vault._hdr_path, "vault", "vault.hdr.json"),
    "vault._data_path": Door(vault._data_path, "vault", "vault.enc"),
    "vault._DEFAULT_DIR": Door(lambda: vault._DEFAULT_DIR, "", fixed=True),
    "node_provision._lock_dir": Door(node_provision._lock_dir, "vault"),
    "physical_key._config_path": Door(physical_key._config_path, "gate"),
    "physical_key._CONFIG_DIR": Door(lambda: physical_key._CONFIG_DIR, "", fixed=True),
    "web_lockout._path": Door(web_lockout._path, "gate", beside="web_lockout.json"),
    "audit_trail.default_path": Door(audit_trail.default_path, "audit-trail"),
    "log_files.folder": Door(log_files.folder, "logs", gives=str),
    "app._default_log_file": Door(app._default_log_file, "logs", "cyber-controller.log"),
    "settings.SETTINGS_DIR": Door(lambda: settings.SETTINGS_DIR, "", fixed=True),
    "settings.SETTINGS_PATH": Door(lambda: settings.SETTINGS_PATH, "settings", fixed=True),
    "settings.DEFAULTS vault dir": Door(
        lambda: settings.DEFAULTS["vault"]["dir"], "firmware-vault", fixed=True, gives=str),
    "ruview_api ledger": Door(
        lambda: settings.SETTINGS_DIR / "ruview-starts.json", "ruview-starts", fixed=True),
    "firmware_vault._DEFAULT_VAULT_DIR": Door(
        lambda: firmware_vault._DEFAULT_VAULT_DIR, "firmware-vault", fixed=True),
    "macro_recorder._DEFAULT_MACROS_DIR": Door(
        lambda: macro_recorder._DEFAULT_MACROS_DIR, "macros", fixed=True),
    "web_auth._CONFIG_DIR": Door(lambda: web_auth._CONFIG_DIR, "", fixed=True),
    "web_auth._SECRET_KEY_FILE": Door(
        lambda: web_auth._SECRET_KEY_FILE, "web-secret", fixed=True),
    "web_auth._WEB_AUTH_FILE": Door(lambda: web_auth._WEB_AUTH_FILE, "web-auth", fixed=True),
    "secure_store._DIR": Door(lambda: secure_store._DIR, "secure", fixed=True),
    "secure_store._MACRO_DIR": Door(
        lambda: secure_store._MACRO_DIR, "secure", "macros", fixed=True),
    "secure_store.container_dir": Door(secure_store.container_dir, "secure"),
    **{f"Kept({name}).folder": _kept(name) for name in RECORD["kept"]},
    "downloads.folder": Door(downloads.folder, "downloads", gives=str),
    "flash_core.cache_dir": Door(flash_core.cache_dir, "downloads", gives=str),
    "adb_backend.cache_dir": Door(adb_backend.cache_dir, "rayhunter-downloads", gives=str),
    "map_files_api._camera_folder": Door(map_files_api._camera_folder, "flock"),
    **{f"private_cache_dir({name})": _cache(CACHE_NAMES.get(name, name))
       for name in RECORD["caches"]},
}


@pytest.fixture(scope="module", autouse=True)
def _the_home_is_left_as_it_was():
    """Several doors make the folder they answer with. A later test of this run must not find it."""
    root = TEST_HOME / ROOT_NAME

    def there() -> set[Path]:
        return {root, *root.rglob("*")} if root.exists() else set()

    before = there()
    yield
    for path in sorted(there() - before, reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()


def ask_from(monkeypatch) -> None:
    """Begin with no variable set and with nothing of this machine for a door to find."""
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.delenv("CC_ADB", raising=False)
    monkeypatch.setattr(adb_backend.shutil, "which", lambda *_a, **_k: None)
    # Root's images go to root's own home, which in a run as root is a real one.
    monkeypatch.setattr(sd_backend, "_own_home", lambda _uid: str(TEST_HOME))


def choose(monkeypatch, folder: Path, names) -> dict[str, Path]:
    """Set each of the variables *names* to a path of its own in *folder*."""
    chosen = {}
    for variable in names:
        row = PLACES[VARIABLES[variable]]
        path = folder / f"moved-{row['name']}"
        chosen[variable] = path / "gate-of-a-test.json" if row["kind"] == "file" else path
        monkeypatch.setenv(variable, str(chosen[variable]))
    return chosen


def answers(root: Path, chosen: dict[str, Path], doors=None) -> dict[str, tuple]:
    """What each door gives and what the record says it gives, for the doors that differ."""
    wrong = {}
    for name, door in (doors or DOORS).items():
        expected = door.expected(root, chosen)
        if door.ask is adb_backend.find_adb:
            expected.parent.mkdir(parents=True, exist_ok=True)
            expected.write_bytes(b"")
        given = door.ask()
        if not isinstance(given, door.gives) or str(given) != str(expected):
            wrong[name] = (given, expected)
    return wrong


def test_every_place_of_the_record_is_reached_by_a_door():
    reached = {door.place for door in DOORS.values()}
    recorded = {*PLACES, *RECORD["kept"], *(CACHE_NAMES.get(n, n) for n in RECORD["caches"]), ""}
    assert len(PLACES) == 25 and len(VARIABLES) == 14
    # These two are asked for inside a longer job, and are held by the tests of that job.
    assert recorded - reached == {"os-writes", "os-images"}
    assert reached <= recorded


@pytest.mark.parametrize("names", SETTINGS.values(), ids=SETTINGS)
def test_every_door_answers_what_the_record_says(tmp_path, monkeypatch, names):
    ask_from(monkeypatch)
    chosen = choose(monkeypatch, tmp_path, names)

    assert answers(TEST_HOME / ROOT_NAME, chosen) == {}
    # New tiles are kept only in the app's own folder of tiles.
    assert map_tiles.web_cache_available() is ("CC_MAP_TILE_DIR" not in chosen)
    assert all(os.environ[name] == str(path) for name, path in chosen.items())
