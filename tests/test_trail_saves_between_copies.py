"""Separate Python processes share an isolated home. Marker files control the order of concurrent
saves without depending on process speed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import conftest
import pytest

from src.core import kept_files, map_trails

ROOT = Path(__file__).resolve().parents[1]
NAMES_LOCK = "names.lock"

COPY = textwrap.dedent('''
    import functools, json, os, sys, time
    from pathlib import Path

    sync, role, name, points, yes, pause = (Path(sys.argv[1]), sys.argv[2], sys.argv[3],
                                            json.loads(sys.argv[4]), sys.argv[5], sys.argv[6])
    from src.core import kept_files, map_trails

    home = Path(os.path.expanduser("~")).resolve()
    folder = Path(map_trails._STORE.folder()).resolve()
    assert home in folder.parents and home == Path(sys.argv[7]).resolve(), (home, folder)

    def come(mark):
        while not (sync / mark).exists():
            time.sleep(0.01)

    def waits(_seconds):
        (sync / (role + "-waits")).touch()
        time.sleep(0.01)

    # The bound never passes for a copy of this test: it waits until it is let in.
    kept_files.names_locked = functools.partial(kept_files.names_locked,
                                                clock=lambda: 0.0, sleep=waits)
    if pause == "before-move":
        move = os.replace

        def paused(part, target):
            (sync / (role + "-decided")).touch()
            come(role + "-go")
            return move(part, target)

        os.replace = paused
    (sync / (role + "-started")).touch()
    try:
        answer = {"saved": map_trails.save(name, points, replace_name=yes)}
    except (map_trails.NameTaken, map_trails.NameInProgress, map_trails.NotWritten) as refused:
        answer = {"refused": type(refused).__name__, "name": getattr(refused, "name", None),
                  "words": str(refused)}
    print(json.dumps(answer), flush=True)
''')


@pytest.fixture
def store():
    folder = Path(map_trails._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    folder.mkdir()
    return folder


class Copies:
    """The copies a test started. Each is ended by the test, whatever happens."""

    def __init__(self, folder: Path):
        self.sync = folder / "sync"
        self.sync.mkdir()
        # Not copy.py: the script's folder comes first on the path, and that name would stand in
        # for the standard module of that name in every import of it.
        self.script = folder / "trail_copy.py"
        self.script.write_text(COPY, encoding="utf-8")
        self.started: dict[str, subprocess.Popen] = {}

    def start(self, role, name, points, *, yes="", pause="none"):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        self.started[role] = subprocess.Popen(
            [sys.executable, "-u", str(self.script), str(self.sync), role, name,
             json.dumps(points), yes, pause, str(conftest.TEST_HOME)],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def at(self, mark):
        """Wait until a copy has made *mark*. The limit only ends a test whose copy failed."""
        role = mark.split("-")[0]
        deadline = time.monotonic() + 60
        while not (self.sync / mark).exists():
            child = self.started[role]
            if child.poll() is not None:
                pytest.fail(f"{role} ended before {mark}: {child.stderr.read()}")
            assert time.monotonic() < deadline, f"{role} never came to {mark}"
            time.sleep(0.01)

    def let(self, mark):
        (self.sync / mark).touch()

    def seen(self, mark):
        return (self.sync / mark).exists()

    def answer(self, role):
        child = self.started[role]
        out, err = child.communicate(timeout=60)
        assert child.returncode == 0, err
        return json.loads(out.strip().splitlines()[-1])

    def end(self):
        for child in self.started.values():
            if child.poll() is None:
                child.kill()
            child.communicate()


@pytest.fixture
def copies(tmp_path):
    started = Copies(tmp_path)
    try:
        yield started
    finally:
        started.end()


def _trails(store):
    return sorted(p.name for p in store.iterdir() if p.name != NAMES_LOCK)


def _points(store, name):
    return map_trails.read((store / name).read_bytes())


def test_two_copies_save_one_new_name_and_the_second_is_told_it_is_kept(store, copies):
    copies.start("A", "meet", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    copies.start("B", "meet", [[2, 2]])
    copies.at("B-waits")
    copies.let("A-go")
    assert copies.answer("A") == {"saved": "meet.geojson"}
    second = copies.answer("B")
    assert second.get("refused") == "NameTaken" and second["name"] == "meet.geojson"
    assert _points(store, "meet.geojson") == [(1.0, 1.0)]
    assert sorted(p.name for p in store.iterdir()) == ["meet.geojson", NAMES_LOCK]


def test_a_second_copy_with_the_exact_yes_replaces_the_first(store, copies):
    copies.start("A", "meet", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    copies.start("B", "meet", [[2, 2]], yes="meet.geojson")
    copies.at("B-waits")
    copies.let("A-go")
    assert copies.answer("A") == {"saved": "meet.geojson"}
    assert copies.answer("B") == {"saved": "meet.geojson"}
    assert _points(store, "meet.geojson") == [(2.0, 2.0)]
    assert sorted(p.name for p in store.iterdir()) == ["meet.geojson", NAMES_LOCK]


def test_a_yes_for_one_spelling_meets_the_spelling_the_first_copy_kept(store, copies):
    probe = store / "Probe.txt"
    probe.write_bytes(b"")
    one_name = (store / "probe.txt").exists()
    probe.unlink()
    if not one_name:
        pytest.skip("this folder keeps MEET and meet apart")
    copies.start("A", "MEET", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    copies.start("B", "meet", [[2, 2]], yes="meet.geojson")
    copies.at("B-waits")
    copies.let("A-go")
    assert copies.answer("A") == {"saved": "MEET.geojson"}
    second = copies.answer("B")
    assert second.get("refused") == "NameTaken" and second["name"] == "MEET.geojson"
    assert _points(store, "MEET.geojson") == [(1.0, 1.0)]
    assert _trails(store) == ["MEET.geojson"]


def test_a_copy_saving_another_name_waits_and_both_are_saved(store, copies):
    copies.start("A", "meet", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    copies.start("B", "other", [[2, 2]])
    copies.at("B-waits")
    copies.let("A-go")
    assert copies.answer("A") == {"saved": "meet.geojson"}
    assert copies.answer("B") == {"saved": "other.geojson"}
    assert _points(store, "meet.geojson") == [(1.0, 1.0)]
    assert _points(store, "other.geojson") == [(2.0, 2.0)]
    assert _trails(store) == ["meet.geojson", "other.geojson"]


def test_three_copies_after_a_crashed_save_replace_nothing_without_a_yes(store, copies):
    """After a crash leaves a marker, pause the first copy just before its move while two others
    claim the same name.
    """
    (store / "meet.geojson.taken").write_bytes(b"999999:1.0")
    copies.start("A", "meet", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    copies.start("B", "meet", [[2, 2]])
    copies.start("C", "meet", [[3, 3]])
    copies.at("B-waits")
    copies.at("C-waits")
    copies.let("A-go")
    answers = [copies.answer(role) for role in "ABC"]
    saved = [answer for answer in answers if "saved" in answer]
    assert saved == [{"saved": "meet.geojson"}]
    assert [answer.get("refused") for answer in answers[1:]] == ["NameTaken", "NameTaken"]
    assert _points(store, "meet.geojson") == [(1.0, 1.0)]
    assert _trails(store) == ["meet.geojson", "meet.geojson.taken"]


def test_a_copy_ended_while_it_holds_the_names_holds_nothing_after(store, copies, monkeypatch):
    copies.start("A", "meet", [[1, 1]], pause="before-move")
    copies.at("A-decided")
    child = copies.started["A"]
    child.kill()
    child.communicate()
    left = _trails(store)
    assert len(left) == 1 and left[0].endswith(".part")

    def waited(_seconds):
        raise AssertionError("a save waited after the copy that held the names ended")

    monkeypatch.setattr(kept_files, "names_locked",
                        _given(kept_files.names_locked, clock=lambda: 0.0, sleep=waited))
    assert map_trails.save("meet", [[2, 2]]) == "meet.geojson"
    assert _points(store, "meet.geojson") == [(2.0, 2.0)]
    assert [row["name"] for row in map_trails.known()] == ["meet.geojson"]
    assert map_trails.load(left[0]) is None
    assert _trails(store) == sorted([left[0], "meet.geojson"])


def test_a_copy_that_keeps_the_names_past_the_wait_leaves_the_trail_as_it_was(
        store, copies, monkeypatch):
    map_trails.save("meet", [[0, 0]])
    before = (store / "meet.geojson").read_bytes()
    copies.start("A", "meet", [[1, 1]], yes="meet.geojson", pause="before-move")
    copies.at("A-decided")
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(kept_files, "names_locked",
                        _given(kept_files.names_locked, clock=lambda: now[0], sleep=sleep))
    with pytest.raises(map_trails.NameInProgress) as refused:
        map_trails.save("meet", [[2, 2]], replace_name="meet.geojson")
    assert str(refused.value) == (
        "Another save of a trail kept the trails folder busy, so meet.geojson was not saved. "
        "Any trail kept under that name is as it was. You can try again.")
    assert now[0] >= kept_files.NAMES_WAIT_SECONDS
    assert (store / "meet.geojson").read_bytes() == before
    assert [p for p in _trails(store) if p.endswith(".part")] != []
    copies.started["A"].kill()
    copies.started["A"].communicate()
    assert (store / "meet.geojson").read_bytes() == before
    assert map_trails.load("meet.geojson") == [(0.0, 0.0)]


def _given(names_locked, **how):
    def locked(folder):
        return names_locked(folder, **how)
    return locked
