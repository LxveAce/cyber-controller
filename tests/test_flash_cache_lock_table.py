"""The flash cache keeps one lock for every path asked for during the app's run."""

from __future__ import annotations

import ast
import os
import threading
from pathlib import Path

import pytest

from src.core import downloads, flash_core, kept_files
from tests.github_stand_in import serve


@pytest.fixture(autouse=True)
def fresh_cache_tables(monkeypatch):
    monkeypatch.setattr(flash_core, "_cache_path_locks", type(flash_core._cache_path_locks)())
    monkeypatch.setattr(flash_core, "_downloaded_paths", {})


def other_paths():
    folder = downloads.folder()
    return [os.path.join(folder, f"other-{i:04d}.bin") for i in range(4096)]


def test_every_path_asked_keeps_its_one_lock_for_the_run():
    paths = other_paths()
    for path in paths:
        with flash_core._path_lock(path):
            pass

    table = flash_core._cache_path_locks
    assert len(table) == 4096
    for path in paths:
        original = table[os.path.normcase(path)]
        assert flash_core._path_lock(path) is original
    assert len(table) == 4096


def test_path_lock_reads_the_shared_table_under_its_guard(monkeypatch):
    class GuardedTable(dict):
        def get(self, key, default=None):
            assert flash_core._cache_locks_guard.locked()
            return super().get(key, default)

    monkeypatch.setattr(flash_core, "_cache_path_locks", GuardedTable())
    flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin"))


@pytest.mark.parametrize("taken_before_churn", [False, True], ids=["given", "taken"])
def test_a_path_has_one_lock_while_a_caller_holds_or_waits_for_it(taken_before_churn):
    path = os.path.join(downloads.folder(), "fw.bin")
    ready = threading.Barrier(2)
    churned = threading.Barrier(2)
    held = threading.Barrier(2)
    release = threading.Barrier(2)
    barriers = (ready, churned, held, release)
    answers = []
    errors = []

    def caller():
        lock = None
        owns = False
        try:
            lock = flash_core._path_lock(path)
            answers.append(lock)
            if taken_before_churn:
                owns = lock.acquire(blocking=False)
                assert owns
            ready.wait(timeout=30)
            churned.wait(timeout=30)
            if not taken_before_churn:
                owns = lock.acquire(blocking=False)
                assert owns
            held.wait(timeout=30)
            release.wait(timeout=30)
        except BaseException as exc:
            errors.append(exc)
            for barrier in barriers:
                barrier.abort()
        finally:
            if owns:
                lock.release()

    thread = threading.Thread(target=caller)
    thread.start()
    try:
        ready.wait(timeout=30)
        for other in other_paths():
            lock = flash_core._path_lock(other)
            assert lock.acquire(blocking=False)
            lock.release()
        same = flash_core._path_lock(path)
        churned.wait(timeout=30)
        held.wait(timeout=30)
        assert answers == [same]
        assert not same.acquire(blocking=False)
        release.wait(timeout=30)
    except BaseException:
        for barrier in barriers:
            barrier.abort()
        raise
    finally:
        thread.join(timeout=30)

    assert not thread.is_alive()
    assert errors == []
    assert same.acquire(blocking=False)
    same.release()


def kept(name: str) -> Path:
    path = Path(downloads.folder(), name)
    path.write_bytes(b"an earlier build")
    Path(f"{path}.meta").write_text(
        f"address=https://github.com/x/y/releases/download/old/{name}\n"
        "sha256=0\nsize=16\nfetched=20261120_140300\n"
    )
    return path


def test_a_delete_is_refused_while_a_download_holds_the_file_after_many_other_paths(monkeypatch):
    name = "fw.bin"
    path = kept(name)
    url = f"https://github.com/x/y/releases/download/new/{name}"
    serve(monkeypatch, {url: b"a newer build"})
    refused = []

    def on_line(line):
        if line != "[download] fw.bin":
            return
        for other in other_paths():
            lock = flash_core._path_lock(other)
            assert lock.acquire(blocking=False)
            lock.release()
        with pytest.raises(kept_files.NotDeleted) as error:
            flash_core.delete_download(name)
        refused.append(str(error.value))

    flash_core.download_to(url, downloads.folder(), name, on_line)
    assert refused == [
        "fw.bin is in use by a flash, so it was not deleted. "
        "It can be deleted when the flash is done."
    ]
    assert path.read_bytes() == b"a newer build"
    assert flash_core.delete_download(name) is True


def test_only_the_downloads_the_delete_and_the_rayhunter_archive_take_a_path_lock():
    """Downloads use profile or release names; delete uses the store; RayHunter uses its release.

    A new caller must explain where its paths come from before it is added.
    """
    src = Path(__file__).resolve().parents[1] / "src"
    uses = []

    for file in src.rglob("*.py"):
        functions = []

        class LockUses(ast.NodeVisitor):
            def visit_FunctionDef(self, node):
                functions.append(node.name)
                self.generic_visit(node)
                functions.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Name(self, node):
                if node.id == "_path_lock":
                    uses.append((file.relative_to(src).as_posix(), functions[-1]))

            def visit_Attribute(self, node):
                if node.attr == "_path_lock":
                    uses.append((file.relative_to(src).as_posix(), functions[-1]))
                self.generic_visit(node)

        LockUses().visit(ast.parse(file.read_text(encoding="utf-8")))

    assert sorted(uses) == sorted(
        [
            ("core/flash_core.py", "download_to"),
            ("core/flash_core.py", "delete_download"),
            ("core/flash_core.py", "download_and_extract"),
            ("core/flash_core.py", "download_and_extract"),
            ("core/backends/adb_backend.py", "_kept_archive"),
        ]
    )
