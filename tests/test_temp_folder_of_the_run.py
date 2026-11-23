"""The run's own temp folder, and the guard of the one it was started with (``tests/conftest.py``).

A flash removes the folders of the app's names that earlier flashes left in the temp folder,
and tests leave folders behind. Neither is for the temp folder of the machine the tests run on.
So the run works in a folder of its own, and a test that makes or removes something in the
folder the run was started with fails. The tests of the guard point it at a folder of their
own, so that they would make and remove nothing outside it if the guard ever failed.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import conftest
import pytest

REFUSED = "the test suite makes or removes nothing in the temp folder it was started with"


def same(one, other) -> bool:
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


# -- the run's own folder --------------------------------------------------------------------------

def test_a_test_works_in_a_temp_folder_of_the_runs_own():
    inside = tempfile.gettempdir()

    assert Path(inside).name.startswith("cc-tests-"), "the run's own, not the one it was given"
    folders = conftest._temp_folder_of_the_run()
    assert same(inside, folders["run"]) and not same(inside, folders["outer"])
    assert same(os.path.dirname(folders["run"]), folders["outer"]), (
        "it lies in the folder the run was started with")
    assert Path(folders["run"]) in Path(conftest.TEST_HOME).parents, "and so does the home"


def test_a_process_the_run_starts_has_the_runs_temp_folder():
    folders = conftest._temp_folder_of_the_run()
    asked = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
                           capture_output=True, text=True)

    assert asked.returncode == 0, asked.stderr
    assert same(asked.stdout.strip(), folders["run"])
    assert {name: os.environ[name] for name in ("TMP", "TEMP", "TMPDIR")} == dict.fromkeys(
        ("TMP", "TEMP", "TMPDIR"), folders["run"])


def test_tmp_path_lies_in_a_short_folder_of_the_run(tmp_path, request):
    """pytest would put it in a folder of the user's name and one numbered for the run, in the
    run's folder: one level deeper than before the run had a folder of its own, and closer to
    the 260 signs Windows takes. A worker of pytest-xdist is handed a folder in the one of the
    main process, whose run's folder is the one the worker was started with."""
    folders = conftest._temp_folder_of_the_run()
    given = Path(request.config.option.basetemp)
    worker = bool(os.environ.get("PYTEST_XDIST_WORKER"))

    assert same(given.parent if worker else given,
                os.path.join(folders["outer" if worker else "run"], "tmp"))
    assert given in tmp_path.parents


def test_the_run_removes_its_folder_when_it_ends(monkeypatch):
    removed = []
    monkeypatch.setitem(conftest._device_guards(), "rmtree",
                        lambda path, **how: removed.append((path, how)))
    session = types.SimpleNamespace(exitstatus=0, config=types.SimpleNamespace(
        pluginmanager=types.SimpleNamespace(get_plugin=lambda name: None)))

    conftest.pytest_sessionfinish(session, 0)

    assert removed == [(conftest._temp_folder_of_the_run()["run"],
                        {"onexc": conftest.writable_and_again})]


def test_a_file_git_keeps_read_only_is_removed_with_its_folder(tmp_path):
    """git makes the files of a repository's objects read-only, and tests make repositories.
    Windows removes no such file."""
    folder = tmp_path / "a repository of a test"
    (folder / "objects").mkdir(parents=True)
    kept = folder / "objects" / "3d31d3c4c8d0"
    kept.write_bytes(b"an object")
    os.chmod(kept, stat.S_IREAD)

    shutil.rmtree(folder, onexc=conftest.writable_and_again)

    assert not folder.exists()


def test_what_cannot_be_removed_is_left(tmp_path, monkeypatch):
    folder = tmp_path / "held"
    folder.mkdir()
    (folder / "held.bin").write_bytes(b"held by another program")
    real_unlink = os.unlink

    def held(path, *args, **kwargs):
        if Path(path).name == "held.bin":
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held)

    shutil.rmtree(folder, onexc=conftest.writable_and_again)

    assert os.listdir(folder) == ["held.bin"]


# -- the guard of the folder the run was started with ----------------------------------------------

@pytest.fixture
def outer(monkeypatch, tmp_path) -> Path:
    """The folder the run was started with, as the guard knows it: a folder of the test's own."""
    folder = tmp_path / "outer"
    folder.mkdir()
    monkeypatch.setitem(conftest._temp_folder_of_the_run(), "outer", str(folder))
    return folder


def spilled(folder: Path) -> None:
    """Make a file the way ``SpooledTemporaryFile`` does once it holds more than it keeps."""
    with tempfile.SpooledTemporaryFile(max_size=1, dir=folder) as spool:
        spool.write(b"more than one byte")


#: Every way ``tempfile`` makes a file or a folder, in a folder it is given.
MAKES = {
    "mkdtemp": lambda folder: tempfile.mkdtemp(dir=folder),
    "mkdtemp, given bytes": lambda folder: tempfile.mkdtemp(dir=os.fsencode(folder)),
    "mkstemp": lambda folder: tempfile.mkstemp(dir=folder),
    "NamedTemporaryFile": lambda folder: tempfile.NamedTemporaryFile(dir=folder),
    "TemporaryFile": lambda folder: tempfile.TemporaryFile(dir=folder),
    "TemporaryDirectory": lambda folder: tempfile.TemporaryDirectory(dir=folder),
    "SpooledTemporaryFile": spilled,
}


@pytest.mark.parametrize("make", sorted(MAKES))
def test_nothing_is_made_in_the_folder_the_run_was_started_with(
        _nothing_in_the_temp_folder_the_run_was_given, outer, make):
    """The one test of each that is meant to try. It takes back what the guard noted."""
    with pytest.raises(OSError, match=REFUSED):
        MAKES[make](outer)

    assert os.listdir(outer) == []
    assert _nothing_in_the_temp_folder_the_run_was_given == [f"tempfile in {outer}"]
    _nothing_in_the_temp_folder_the_run_was_given.clear()


def test_nothing_is_made_there_where_no_folder_is_named_either(
        _nothing_in_the_temp_folder_the_run_was_given, outer, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(outer))

    with pytest.raises(OSError, match=REFUSED):
        tempfile.mkdtemp(prefix="cc-flash-")

    assert os.listdir(outer) == []
    assert _nothing_in_the_temp_folder_the_run_was_given == [f"tempfile in {outer}"]
    _nothing_in_the_temp_folder_the_run_was_given.clear()


def test_nothing_is_removed_from_the_folder_the_run_was_started_with(
        _nothing_in_the_temp_folder_the_run_was_given, outer):
    (outer / "cc-flash-a1b2c3d4").mkdir()

    for path in (outer / "cc-flash-a1b2c3d4", outer):
        with pytest.raises(OSError, match=REFUSED):
            shutil.rmtree(path)

    assert os.listdir(outer) == ["cc-flash-a1b2c3d4"]
    assert _nothing_in_the_temp_folder_the_run_was_given == [
        f"rmtree {outer / 'cc-flash-a1b2c3d4'}", f"rmtree {outer}"]
    _nothing_in_the_temp_folder_the_run_was_given.clear()


def test_what_lies_deeper_is_made_and_removed_as_always(outer):
    deeper = outer / "deeper"
    deeper.mkdir()

    made = tempfile.mkdtemp(dir=deeper)
    with tempfile.NamedTemporaryFile(dir=deeper) as file:
        file.write(b"a file of a test")
    shutil.rmtree(made)

    assert os.listdir(deeper) == []


def test_a_test_that_touched_the_folder_the_run_was_started_with_fails_when_it_ends():
    """The guard, driven by hand: what it noted makes its end an assertion that fails."""
    guard = conftest.refusing_the_temp_folder_the_run_was_given()
    tried = next(guard)
    tried.append("rmtree C:\\a folder of a test")

    with pytest.raises(AssertionError) as failed:
        next(guard)

    assert str(failed.value).splitlines()[0] == (
        "the test made or removed something in the temp folder the run was started with: "
        "rmtree C:\\a folder of a test")
