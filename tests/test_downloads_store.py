"""Where the flashing code keeps what it downloads (``src/core/downloads.py``).

The folders are those of the suite's throwaway home, looked at before they are emptied. Nothing
is fetched, no tool is started and no board is asked.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from src.core.backends import adb_backend
from src.security import win_acl

FOLDERS = {"downloads": flash_core.cache_dir, "rayhunter-downloads": adb_backend.cache_dir}


@pytest.fixture(autouse=True)
def empty_folders():
    for folder in FOLDERS.values():
        made = Path(folder()).resolve()
        assert Path(conftest.TEST_HOME).resolve() in made.parents, made
        shutil.rmtree(made)


# -- the folders ----------------------------------------------------------------------------------

def test_the_store_is_a_folder_of_the_apps_own():
    assert Path(downloads.folder()) == Path.home() / ".cyber-controller" / "downloads"


@pytest.mark.parametrize("name", sorted(FOLDERS))
def test_downloads_are_kept_in_a_folder_of_the_apps_own(name):
    folder = FOLDERS[name]()

    assert Path(folder) == Path.home() / ".cyber-controller" / name
    assert os.path.isdir(folder)


def test_the_flash_core_keeps_its_downloads_in_the_store():
    assert flash_core.cache_dir() == downloads.folder()


@pytest.mark.parametrize("name", sorted(FOLDERS))
def test_a_folder_of_downloads_is_made_for_the_account(monkeypatch, name):
    kept_to_the_account: list = []
    monkeypatch.setattr(win_acl, "secure_dir",
                        lambda path: kept_to_the_account.append(str(path)) or True)

    folder = FOLDERS[name]()

    assert kept_to_the_account == [folder]


@pytest.mark.parametrize("name, old", [("downloads", "marauder_fw"),
                                       ("rayhunter-downloads", "rayhunter_fw")])
def test_the_folder_of_an_older_version_in_the_temp_folder_is_left_as_it_is(
        monkeypatch, tmp_path, name, old):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    (tmp_path / old).mkdir()
    (tmp_path / old / "kept-by-an-older-version.zip").write_bytes(b"OLD")

    folder = FOLDERS[name]()

    assert os.listdir(folder) == [], "nothing of the old folder is taken over"
    assert [path.name for path in tmp_path.iterdir()] == [old], "and nothing is made beside it"
    assert (tmp_path / old / "kept-by-an-older-version.zip").read_bytes() == b"OLD"


def test_no_folder_is_made_in_the_temp_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    flash_core.cache_dir()
    adb_backend.cache_dir()

    assert list(tmp_path.iterdir()) == []
