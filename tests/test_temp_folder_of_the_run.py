"""Flash cleanup and test leftovers must stay out of the machine's temp directory. Test the guard
against a disposable directory so even a broken guard can't affect the real one.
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
    """Extra pytest directories can push paths past the Windows 260-character limit. An xdist
    worker inherits the main process's temporary directory.
    """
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
    """Git marks object files read-only, which prevents Windows from removing them."""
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


@pytest.fixture
def outer(monkeypatch, tmp_path) -> Path:
    """A test directory stands in for the original temp directory."""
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
    """Clear the expected violation so teardown doesn't report it twice."""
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
    """A recorded violation must fail teardown."""
    guard = conftest.refusing_the_temp_folder_the_run_was_given()
    tried = next(guard)
    tried.append("rmtree C:\\a folder of a test")

    with pytest.raises(AssertionError) as failed:
        next(guard)

    assert str(failed.value).splitlines()[0] == (
        "the test made or removed something in the temp folder the run was started with: "
        "rmtree C:\\a folder of a test")
