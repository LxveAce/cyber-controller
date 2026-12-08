"""A drive trail is a bounded GeoJSON file in the app's kept folder."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import random
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import conftest
import pytest

from src.core import kept_files, map_trails
from src.security import win_acl
from src.ui.qt.flock_heatmap_tab import trail_from_geojson, trail_to_geojson


def _bytes(points):
    return json.dumps(trail_to_geojson(points)).encode("utf-8")


def test_the_core_and_qt_read_each_others_coordinate_order():
    points = [(37.8, -122.4), (38.2, -121.9), (-12.3, 42.6)]
    doc = map_trails.to_geojson(points)
    assert doc == trail_to_geojson(points)
    assert doc["features"][0]["geometry"]["coordinates"][0] == [-122.4, 37.8]
    assert map_trails.read(_bytes(points)) == points
    assert trail_from_geojson(doc) == points
    assert map_trails.read(json.dumps(doc, indent=2).encode()) == points


def test_the_reader_keeps_good_points_and_refuses_whole_over_a_bound():
    points = [(1.0, 2.0), (3.0, 4.0)]
    doc = trail_to_geojson(points)
    coords = doc["features"][0]["geometry"]["coordinates"]
    coords[1:1] = [[2, 1, 100], ["x", 2], [True, 2], [None, 2],
                   [float("nan"), 2], [float("inf"), 2], [-float("inf"), 2],
                   [0, 91], [181, 0], [10**400, 2], [2]]
    doc["features"].append(trail_to_geojson([(5.0, 6.0)])["features"][0])
    assert map_trails.read(json.dumps(doc).encode()) == [(1.0, 2.0), (1.0, 2.0),
                                                          (3.0, 4.0), (5.0, 6.0)]
    assert map_trails.read(b"\xef\xbb\xbf" + _bytes(points)) == points
    assert len(map_trails.read(_bytes([(1.0, 2.0)] * 5000))) == 5000
    padded = _bytes(points).ljust(map_trails.MOST_BYTES, b" ")
    assert map_trails.read(padded) == points
    with pytest.raises(map_trails.NotATrail, match="larger than 1 MB"):
        map_trails.read(padded + b" ")
    with pytest.raises(map_trails.NotATrail, match="at most 5000"):
        map_trails.read(_bytes([(1.0, 2.0)] * 5001))


def test_the_reader_says_only_the_point_count_it_knows():
    with pytest.raises(map_trails.NotATrail) as refused:
        map_trails.read(_bytes([(1.0, 2.0)] * 5002))
    assert "more than 5000 points" in str(refused.value)
    assert "5001 points" not in str(refused.value)


@pytest.mark.parametrize("data, words", [
    (b"", "not GeoJSON"), (b"\xff", "not GeoJSON"),
    (b"not json {{{", "not GeoJSON"), (b"[" * 100000, "not GeoJSON"),
    (b"{}", "no drive trail"),
    (b'{"features":[]}', "no drive trail"),
    (b'{"features":[{"geometry":{"type":"Point","coordinates":[1,2]}}]}',
     "no drive trail"),
    (b'{"features":[{"geometry":{"type":"LineString","coordinates":[['
     + b"1" * 5000 + b',2]]}}]}', "not GeoJSON"),
], ids=["empty", "not-utf8", "not-json", "nested", "no-features",
        "empty-features", "point-geometry", "huge-integer"])
def test_the_reader_has_one_refusal_type_for_broken_files(data, words):
    with pytest.raises(map_trails.NotATrail, match=words):
        map_trails.read(data)


def _judge(data):
    if len(data) > 1024 * 1024:
        return None
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    points = []
    features = doc.get("features", []) if isinstance(doc, dict) else []
    for feature in features if isinstance(features, list) else []:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "LineString":
            continue
        coordinates = geometry.get("coordinates")
        for coordinate in coordinates if isinstance(coordinates, list) else []:
            if not isinstance(coordinate, list) or len(coordinate) < 2:
                continue
            lon, lat = coordinate[:2]
            if not all(type(value) in (int, float) for value in (lat, lon)):
                continue
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                points.append((float(lat), float(lon)))
                if len(points) > 5000:
                    return None
    return points or None


def test_seeded_broken_files_match_an_independent_judge():
    for seed in range(300):
        rng = random.Random(seed)
        doc = trail_to_geojson([(rng.uniform(-90, 90), rng.uniform(-180, 180))
                                for _ in range(rng.randint(1, 60))])
        data = json.dumps(doc).encode()
        for _ in range(rng.randint(1, 3)):
            choice = rng.randrange(11)
            if choice == 0:
                data = data[:rng.randrange(len(data) + 1)]
            elif choice == 1:
                at = rng.randrange(len(data))
                data = data[:at] + bytes([rng.randrange(256)]) + data[at + 1:]
            elif choice == 2:
                data = b"[" * 50000 + data + b"]" * 50000
            elif choice in (3, 4, 5):
                value = rng.choice(["NaN", "Infinity", "true", "null", '"x"',
                                    "1" * 400, "1" * 5000, "[1]", "[1,2,3]"])
                data = data.replace(b"[[", b"[[" + value.encode() + b",", 1)
            elif choice == 6:
                data = data.replace(b'"LineString"', b'"Point"')
            elif choice == 7:
                value = rng.choice([b"1", b"{}", b'"x"'])
                data = data.replace(b'"features": [', b'"features": ' + value + b', "old": [')
            elif choice == 8:
                data = (b"\xef\xbb\xbf" + data if rng.randrange(2)
                        else data.decode(errors="replace").encode("utf-16"))
            elif choice == 9:
                data = data.ljust(1024 * 1024 + 1, b" ")
            else:
                data = _bytes([(1.0, 2.0)] * 5001)
        expected = _judge(data)
        if expected is None:
            with pytest.raises(map_trails.NotATrail):
                map_trails.read(data)
        else:
            assert map_trails.read(data) == expected, seed


@pytest.fixture
def store():
    folder = Path(map_trails._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    folder.mkdir()
    return folder


#: The one file of the folder that is no trail and stays: the lock of its names.
NAMES_LOCK = "names.lock"


def _trails(store):
    return sorted(p.name for p in store.iterdir() if p.name != NAMES_LOCK)


def _seen_as_kept(store, name, points):
    """What a person sees of a kept trail: listed once, opened with its points."""
    assert [row["name"] for row in map_trails.known()] == [name]
    assert map_trails.load(name) == [tuple(map(float, point)) for point in points]
    assert map_trails.read((store / name).read_bytes()) == [tuple(map(float, p)) for p in points]


def test_the_ordinary_save_open_list_and_delete(store):
    assert map_trails.save("meet", [[1, 2]]) == "meet.geojson"
    assert _trails(store) == ["meet.geojson"]
    _seen_as_kept(store, "meet.geojson", [[1, 2]])
    before = (store / "meet.geojson").read_bytes()
    stamp = (store / "meet.geojson").stat().st_mtime_ns
    for yes in ("", "other.geojson", "meet", "meet.geojson.part", True):
        with pytest.raises(map_trails.NameTaken) as refused:
            map_trails.save("meet", [[3, 4]], replace_name=yes)
        assert refused.value.name == "meet.geojson"
        assert str(refused.value) == ("A trail called meet.geojson is kept already, so nothing "
                                      "was saved. Save it under another name, or say yes to "
                                      "replace that trail.")
        assert (store / "meet.geojson").read_bytes() == before
        assert (store / "meet.geojson").stat().st_mtime_ns == stamp
        assert _trails(store) == ["meet.geojson"]
        _seen_as_kept(store, "meet.geojson", [[1, 2]])
    assert map_trails.save("meet", [[3, 4]], replace_name="meet.geojson") == "meet.geojson"
    assert _trails(store) == ["meet.geojson"]
    _seen_as_kept(store, "meet.geojson", [[3, 4]])
    assert map_trails._STORE.delete("meet.geojson") is True
    assert _trails(store) == [] and map_trails.known() == []
    assert map_trails.load("meet.geojson") is None
    assert map_trails.save("meet", [[5, 6]]) == "meet.geojson"
    _seen_as_kept(store, "meet.geojson", [[5, 6]])


@pytest.mark.parametrize("typed, kept", [
    ("COM3", "_COM3.geojson"), ("nul.trip", "_nul.trip.geojson"),
    ("trail.", "trail.geojson"), ("trail ", "trail.geojson"), (" trail.geojson", "trail.geojson"),
    ("../../x", "_.._x.geojson"), ("a/b\\c", "a_b_c.geojson"),
])
def test_odd_names_save_as_before(store, typed, kept):
    assert map_trails.save(typed, [[1, 2]]) == kept
    assert _trails(store) == [kept]
    _seen_as_kept(store, kept, [[1, 2]])
    with pytest.raises(map_trails.NameTaken) as refused:
        map_trails.save(typed, [[3, 4]])
    assert refused.value.name == kept
    assert map_trails.save(typed, [[3, 4]], replace_name=kept) == kept
    assert _trails(store) == [kept]
    _seen_as_kept(store, kept, [[3, 4]])
    assert map_trails._STORE.delete(kept) is True and _trails(store) == []


def test_a_taken_part_name_and_a_folder_under_the_name_as_before(store, monkeypatch):
    other = store / "fixed.part"
    other.write_bytes(b"another save's unfinished bytes")
    names = iter(("fixed", "fresh"))
    monkeypatch.setattr(map_trails.secrets, "token_hex", lambda _size: next(names))
    assert map_trails.save("new", [[1, 2]]) == "new.geojson"
    assert other.read_bytes() == b"another save's unfinished bytes"
    assert _trails(store) == ["fixed.part", "new.geojson"]
    _seen_as_kept(store, "new.geojson", [[1, 2]])
    monkeypatch.undo()
    (store / "folder.geojson").mkdir()
    for yes in ("", "folder.geojson"):
        with pytest.raises(map_trails.NotWritten):
            map_trails.save("folder", [[1, 2]], replace_name=yes)
        assert (store / "folder.geojson").is_dir()
        assert _trails(store) == ["fixed.part", "folder.geojson", "new.geojson"]
        assert [row["name"] for row in map_trails.known()] == ["new.geojson"]
        assert map_trails.load("folder.geojson") is None
        assert map_trails._STORE.delete("folder.geojson") is False


def _lock_raw(fd):
    """The system's lock of the first byte, taken without waiting, as another copy takes it."""
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_raw(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


def _names_held(store):
    """Whether something holds the folder's lock: a handle of the test's own is refused."""
    path = store / NAMES_LOCK
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        try:
            _lock_raw(fd)
        except OSError:
            return True
        _unlock_raw(fd)
        return False
    finally:
        os.close(fd)


def _given(**how):
    """The folder's lock with the clock and the sleep of a test."""
    names_locked = kept_files.names_locked

    def locked(folder):
        return names_locked(folder, **how)
    return locked


def _answer(*args, **kwargs):
    try:
        return map_trails.save(*args, **kwargs)
    except (map_trails.NameTaken, map_trails.NameInProgress) as refused:
        return refused


def test_the_names_lock_is_one_fixed_file_that_is_no_trail_and_stays(store):
    assert map_trails.save("meet", [[1, 2]]) == "meet.geojson"
    lock = store / NAMES_LOCK
    assert lock.is_file()
    made = lock.stat().st_ino, lock.stat().st_ctime_ns
    assert not _names_held(store)
    assert map_trails.save("names", [[3, 4]]) == "names.geojson"
    assert map_trails.save("names.lock", [[5, 6]]) == "names.lock.geojson"
    assert sorted(p.name for p in store.iterdir()) == [
        "meet.geojson", "names.geojson", NAMES_LOCK, "names.lock.geojson"]
    assert (lock.stat().st_ino, lock.stat().st_ctime_ns) == made
    assert NAMES_LOCK not in [row["name"] for row in map_trails.known()]
    assert map_trails.load(NAMES_LOCK) is None
    assert map_trails._STORE.delete(NAMES_LOCK) is False and lock.is_file()


def test_a_save_decides_and_moves_while_it_holds_the_names(store, monkeypatch):
    map_trails.save("meet", [[0, 0]])
    question, move = map_trails._kept_spelling, os.replace
    held = []

    def asked(folder, typed_name):
        held.append(("decided", _names_held(store)))
        return question(folder, typed_name)

    def moved(part, target):
        held.append(("moved", _names_held(store)))
        return move(part, target)

    monkeypatch.setattr(map_trails, "_kept_spelling", asked)
    monkeypatch.setattr(map_trails.os, "replace", moved)
    assert map_trails.save("meet", [[1, 1]], replace_name="meet.geojson") == "meet.geojson"
    assert held == [("decided", True), ("moved", True)]
    assert not _names_held(store)
    with pytest.raises(map_trails.NameTaken):
        map_trails.save("meet", [[2, 2]])
    assert not _names_held(store)


def test_two_handles_of_this_process_are_held_apart_by_the_system(store):
    """On this system the lock of one handle refuses a second handle of the same process."""
    path = str(store / NAMES_LOCK)
    one = os.open(path, os.O_RDWR | os.O_CREAT)
    two = os.open(path, os.O_RDWR)
    try:
        _lock_raw(one)
        with pytest.raises(OSError) as refused:
            _lock_raw(two)
        assert refused.value.errno in (errno.EACCES, errno.EAGAIN)
        _unlock_raw(one)
        _lock_raw(two)
        _unlock_raw(two)
    finally:
        os.close(one)
        os.close(two)


class HeldClock:
    """A clock that moves only when the save sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds


BUSY_WORDS = ("Another save of a trail kept the trails folder busy, so meet.geojson was not "
              "saved. Any trail kept under that name is as it was. You can try again.")


@contextlib.contextmanager
def _held_elsewhere(store):
    """The folder's lock, held as another copy of the app holds it."""
    fd = os.open(str(store / NAMES_LOCK), os.O_RDWR | os.O_CREAT)
    try:
        _lock_raw(fd)
        try:
            yield
        finally:
            _unlock_raw(fd)
    finally:
        os.close(fd)


@pytest.mark.parametrize("yes", ["", "meet.geojson"])
def test_names_held_past_the_wait_save_nothing_and_say_so(store, monkeypatch, yes):
    map_trails.save("meet", [[0, 0]])
    before = (store / "meet.geojson").read_bytes()
    clock = HeldClock()
    monkeypatch.setattr(kept_files, "names_locked", _given(clock=lambda: clock.now,
                                                           sleep=clock.sleep))
    with _held_elsewhere(store):
        with pytest.raises(map_trails.NameInProgress) as refused:
            map_trails.save("meet", [[1, 1]], replace_name=yes)
    assert str(refused.value) == BUSY_WORDS
    assert kept_files.NAMES_WAIT_SECONDS == 10.0
    assert 10.0 <= clock.now < 10.0 + 2 * kept_files._NAMES_TRY_EVERY
    assert (store / "meet.geojson").read_bytes() == before
    assert _trails(store) == ["meet.geojson"]
    assert not _names_held(store)
    assert map_trails.save("meet", [[2, 2]], replace_name="meet.geojson") == "meet.geojson"


def test_names_let_go_within_the_wait_are_taken(store, monkeypatch):
    clock = HeldClock()
    fd = os.open(str(store / NAMES_LOCK), os.O_RDWR | os.O_CREAT)
    try:
        _lock_raw(fd)

        def sleep(seconds):
            clock.sleep(seconds)
            if clock.sleeps == 3:
                _unlock_raw(fd)

        monkeypatch.setattr(kept_files, "names_locked", _given(clock=lambda: clock.now,
                                                               sleep=sleep))
        assert map_trails.save("meet", [[1, 1]]) == "meet.geojson"
    finally:
        os.close(fd)
    assert clock.sleeps == 3


LOCK_MODULE = "msvcrt" if os.name == "nt" else "fcntl"


def _no_system_lock(monkeypatch, way):
    if way == "no lock call":
        monkeypatch.setitem(sys.modules, LOCK_MODULE, None)
    elif way == "lock file cannot be made":
        made = os.open

        def refused(path, *args, **kwargs):
            if Path(path).name == NAMES_LOCK:
                raise PermissionError(13, "Access is denied", path)
            return made(path, *args, **kwargs)

        monkeypatch.setattr(kept_files.os, "open", refused)
    else:
        module = __import__(LOCK_MODULE)
        call = "locking" if os.name == "nt" else "flock"
        real = getattr(module, call)

        def unsupported(fd, how, *rest):
            if how in (getattr(module, "LK_UNLCK", None), getattr(module, "LOCK_UN", None)):
                return real(fd, how, *rest)
            raise OSError(errno.EINVAL, "Invalid argument")

        monkeypatch.setattr(module, call, unsupported)


NO_LOCK = ["no lock call", "lock file cannot be made", "the system refuses this file a lock"]


@pytest.mark.parametrize("way", NO_LOCK)
def test_a_folder_the_system_gives_no_lock_still_saves(store, monkeypatch, way):
    def waited(_seconds):
        raise AssertionError("a save waited for a lock the system does not give")

    monkeypatch.setattr(kept_files, "names_locked", _given(clock=lambda: 0.0, sleep=waited))
    _no_system_lock(monkeypatch, way)
    assert map_trails.save("meet", [[1, 1]]) == "meet.geojson"
    with pytest.raises(map_trails.NameTaken):
        map_trails.save("meet", [[2, 2]])
    assert map_trails.save("meet", [[3, 3]], replace_name="meet.geojson") == "meet.geojson"
    assert map_trails.load("meet.geojson") == [(3.0, 3.0)]
    assert _trails(store) == ["meet.geojson"]


class TwoSaves:
    """Pause the first save between its decision and the move. The second must wait for it. Each
    wait advances the clock by a second so a stalled save reaches its timeout.
    """

    def __init__(self, monkeypatch):
        self.clock = HeldClock()
        self.waiting, self.decided, self.go, self.first_done = (
            threading.Event(), threading.Event(), threading.Event(), threading.Event())
        move = os.replace

        def sleep(_seconds):
            self.clock.sleep(1.0)
            if threading.current_thread().name.startswith("second"):
                self.waiting.set()
                self.first_done.wait(10)

        def paused(part, target):
            if threading.current_thread().name.startswith("first"):
                self.decided.set()
                assert self.go.wait(10)
            return move(part, target)

        monkeypatch.setattr(kept_files, "names_locked",
                            _given(clock=lambda: self.clock.now, sleep=sleep))
        monkeypatch.setattr(map_trails.os, "replace", paused)

    def run(self, first, second):
        with ThreadPoolExecutor(1, thread_name_prefix="first") as one, \
                ThreadPoolExecutor(1, thread_name_prefix="second") as two:
            try:
                first_answer = one.submit(_answer, "meet", **first)
                assert self.decided.wait(10)
                second_answer = two.submit(_answer, "meet", **second)
                assert self.waiting.wait(10)
                assert not second_answer.done()
            finally:
                self.go.set()
            try:
                answers = [first_answer.result(10)]
            finally:
                self.first_done.set()
            return answers + [second_answer.result(10)]


@pytest.mark.parametrize("first_yes, second_yes", [
    ("", ""), ("", "meet.geojson"), ("meet.geojson", ""), ("meet.geojson", "meet.geojson")])
def test_a_second_save_waits_for_the_first_and_decides_on_what_it_left(
        store, monkeypatch, first_yes, second_yes):
    if first_yes:
        map_trails.save("meet", [[0, 0]])
    first, second = TwoSaves(monkeypatch).run(
        {"points": [[1, 1]], "replace_name": first_yes},
        {"points": [[2, 2]], "replace_name": second_yes})
    assert first == "meet.geojson"
    if second_yes:
        assert second == "meet.geojson"
        assert map_trails.load("meet.geojson") == [(2.0, 2.0)]
    else:
        assert isinstance(second, map_trails.NameTaken) and second.name == "meet.geojson"
        assert map_trails.load("meet.geojson") == [(1.0, 1.0)]
    assert _trails(store) == ["meet.geojson"]


@pytest.mark.parametrize("way", NO_LOCK)
def test_without_a_system_lock_two_threads_are_still_held_apart(store, monkeypatch, way):
    saves = TwoSaves(monkeypatch)
    _no_system_lock(monkeypatch, way)
    first, second = saves.run({"points": [[1, 1]]}, {"points": [[2, 2]]})
    assert first == "meet.geojson"
    assert isinstance(second, map_trails.NameTaken)
    assert map_trails.load("meet.geojson") == [(1.0, 1.0)]
    assert _trails(store) == ["meet.geojson"]


def test_two_saves_of_one_new_name_take_it_once(store, monkeypatch):
    barrier = threading.Barrier(2)
    names_locked = kept_files.names_locked
    answered = threading.Event()
    clock = HeldClock()

    def sleep(_seconds):
        answered.wait(10)
        clock.sleep(1.0)

    def together(folder):
        barrier.wait()
        return names_locked(folder, clock=lambda: clock.now, sleep=sleep)

    def save(point):
        try:
            return _answer("same", [[point, point]])
        finally:
            answered.set()

    monkeypatch.setattr(kept_files, "names_locked", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save, n) for n in (1, 2)]
        results = [future.result(timeout=30) for future in futures]
    assert sum(result == "same.geojson" for result in results) == 1
    assert sum(isinstance(result, map_trails.NameTaken) for result in results) == 1
    assert _trails(store) == ["same.geojson"]
    assert map_trails.read((store / "same.geojson").read_bytes()) in (
        [(1.0, 1.0)], [(2.0, 2.0)])


OLD_MARKS = {
    "of no process": b"999999:0",
    "of no process, a claim": b"999999:0:" + b"0" * 32,
    "of this process": "{pid}:{started}",
    "of this process, a claim": "{pid}:{started}:" + "a" * 32,
    "empty": b"",
    "of nothing that reads": b"held",
}


@pytest.mark.parametrize("age", [60, 2 * 86400], ids=["young", "day-old"])
@pytest.mark.parametrize("mark", list(OLD_MARKS))
def test_a_marker_of_the_old_kind_holds_no_name(store, mark, age):
    owner = OLD_MARKS[mark]
    if isinstance(owner, str):
        owner = owner.format(pid=os.getpid(),
                             started=kept_files.psutil.Process().create_time()).encode()
    left = [store / "meet.geojson.taken", store / "meet.geojson.taken.recover-0a1b.taken"]
    then = time.time() - age
    for marker in left:
        marker.write_bytes(owner)
        os.utime(marker, (then, then))
    assert map_trails.save("meet", [[1, 1]]) == "meet.geojson"
    with pytest.raises(map_trails.NameTaken) as refused:
        map_trails.save("meet", [[2, 2]])
    assert refused.value.name == "meet.geojson"
    assert map_trails.save("meet", [[3, 3]], replace_name="meet.geojson") == "meet.geojson"
    assert [row["name"] for row in map_trails.known()] == ["meet.geojson"]
    assert map_trails.load("meet.geojson") == [(3.0, 3.0)]
    assert not list(store.glob("*.part"))


def test_a_new_trail_is_whole_before_it_takes_its_name(store, monkeypatch):
    points = [[37.8, -122.4], [38.2, -121.9]]
    secured = []

    def secure(path, **_how):
        assert not list(store.glob("*.taken"))
        assert not _names_held(store)
        secured.append((Path(path), Path(path).read_bytes()))
        return True

    monkeypatch.setattr(win_acl, "restrict_to_current_user", secure)
    name = map_trails.save("Morning drive", points)
    assert name == "Morning_drive.geojson"
    assert _trails(store) == [name]
    assert (store / name).read_bytes() == json.dumps(
        map_trails.to_geojson(points), separators=(",", ":")).encode()
    assert map_trails.read((store / name).read_bytes()) == [tuple(p) for p in points]
    assert len(secured) == 1 and secured[0][0].suffix == ".part"
    assert secured[0][0].parent == store
    assert secured[0][1] == b""


def test_saved_numbers_keep_the_geojson_format_the_page_sent(store):
    points = [[1, 2], [3.5, 4.5]]
    name = map_trails.save("numbers", points)
    assert (store / name).read_bytes() == json.dumps(
        map_trails.to_geojson(points), separators=(",", ":")).encode()


def test_an_existing_trail_needs_yes_for_its_exact_name(store):
    name = map_trails.save("Morning drive", [[1, 2]])
    before = (store / name).read_bytes()
    stamp = (store / name).stat().st_mtime_ns
    for yes in ("", "Other.geojson", "morning drive", True):
        with pytest.raises(map_trails.NameTaken) as refused:
            map_trails.save("Morning drive", [[3, 4]], replace_name=yes)
        assert refused.value.name == name
        assert (store / name).read_bytes() == before
        assert (store / name).stat().st_mtime_ns == stamp
        assert _trails(store) == [name]
    assert map_trails.save("Morning drive", [[3, 4]], replace_name=name) == name
    assert map_trails.read((store / name).read_bytes()) == [(3.0, 4.0)]


def test_replacement_never_removes_the_kept_file_before_its_move(store, monkeypatch):
    name = map_trails.save("meet", [[0, 0]])
    kept = store / name
    remove = os.remove

    def guarded(path):
        assert Path(path) != kept, "the kept trail was removed before replacement"
        return remove(path)

    monkeypatch.setattr(map_trails.os, "remove", guarded)
    assert map_trails.save("meet", [[1, 1]], replace_name=name) == name
    assert map_trails.read(kept.read_bytes()) == [(1.0, 1.0)]


def test_yes_must_name_the_spelling_the_disk_kept(store):
    name = map_trails.save("Case", [[1, 2]])
    typed = store / "case.geojson"
    if not typed.exists() or not os.path.samefile(store / name, typed):
        pytest.skip("this folder keeps Case and case as separate names")
    before = (store / name).read_bytes()
    for yes in ("", "case.geojson"):
        with pytest.raises(map_trails.NameTaken) as refused:
            map_trails.save("case", [[3, 4]], replace_name=yes)
        assert refused.value.name == name
        assert name in str(refused.value)
        assert (store / name).read_bytes() == before
    move = os.replace
    targets = []

    def kept_target(part, target):
        targets.append(Path(target).name)
        return move(part, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(map_trails.os, "replace", kept_target)
        assert map_trails.save("case", [[5, 6]], replace_name=name) == name
    assert targets == [name]
    assert _trails(store) == [name]
    assert map_trails.read((store / name).read_bytes()) == [(5.0, 6.0)]


def test_distinct_case_names_stay_distinct_on_a_case_sensitive_disk(store):
    name = map_trails.save("Case", [[1, 2]])
    typed = store / "case.geojson"
    if typed.exists() and os.path.samefile(store / name, typed):
        pytest.skip("this folder keeps Case and case as one name")
    assert map_trails.save("case", [[3, 4]]) == typed.name
    assert (store / name).read_bytes() != typed.read_bytes()
    assert map_trails.read((store / name).read_bytes()) == [(1.0, 2.0)]
    assert map_trails.read(typed.read_bytes()) == [(3.0, 4.0)]


def test_the_kept_spelling_is_checked_while_the_name_is_held(store, monkeypatch):
    name = map_trails.save("meet", [[0, 0]])
    question = map_trails._kept_spelling
    asked = []

    def under_hold(folder, typed_name):
        assert _names_held(store)
        asked.append(typed_name)
        return question(folder, typed_name)

    monkeypatch.setattr(map_trails, "_kept_spelling", under_hold)
    assert map_trails.save("meet", [[1, 1]], replace_name=name) == name
    assert asked == [name]


def test_a_part_name_collision_keeps_the_other_part(store, monkeypatch):
    other = store / "fixed.part"
    other.write_bytes(b"another save's unfinished bytes")
    names = iter(("fixed", "fresh"))
    monkeypatch.setattr(map_trails.secrets, "token_hex", lambda _size: next(names))
    assert map_trails.save("new", [[1, 2]]) == "new.geojson"
    assert other.exists()
    assert other.read_bytes() == b"another save's unfinished bytes"
    assert map_trails.read((store / "new.geojson").read_bytes()) == [(1.0, 2.0)]
    assert _trails(store) == ["fixed.part", "new.geojson"]


def test_three_part_name_collisions_leave_every_other_part(store, monkeypatch):
    other = store / "fixed.part"
    other.write_bytes(b"another save's unfinished bytes")
    draws = []

    def fixed(_size):
        draws.append("fixed")
        return "fixed"

    monkeypatch.setattr(map_trails.secrets, "token_hex", fixed)
    with pytest.raises(map_trails.NotWritten):
        map_trails.save("new", [[1, 2]])
    assert draws == ["fixed"] * 3
    assert other.exists()
    assert other.read_bytes() == b"another save's unfinished bytes"
    assert sorted(p.name for p in store.iterdir()) == ["fixed.part"]


def test_two_threads_cannot_both_reclaim_one_dead_marker(store, monkeypatch):
    marker = store / "meet.geojson.taken"
    marker.write_bytes(b"999999:0")
    removed = os.remove
    first_held = threading.Event()
    count_lock = threading.Lock()
    calls = 0
    alive = kept_files._holder_alive

    def checked_holder(owner):
        assert kept_files._HOLD_NAME_LOCK.locked()
        return alive(owner)

    def paused_remove(path):
        nonlocal calls
        if Path(path) == marker and marker.exists() and marker.read_bytes() == b"999999:0":
            with count_lock:
                calls += 1
                first = calls == 1
            lock = getattr(kept_files, "_HOLD_NAME_LOCK", None)
            if first and (lock is None or not lock.locked()):
                assert first_held.wait(5), "the other thread never reached the hold"
        return removed(path)

    monkeypatch.setattr(kept_files.os, "remove", paused_remove)
    monkeypatch.setattr(kept_files, "_holder_alive", checked_holder)

    def hold():
        try:
            path = map_trails._STORE.hold_name("meet")
        except FileExistsError:
            return "under way", None
        first_held.set()
        return "held", path

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=10) for future in (pool.submit(hold), pool.submit(hold))]
    assert sorted(kind for kind, _ in results) == ["held", "under way"]
    assert sorted(p.name for p in store.iterdir()) == [marker.name]
    assert alive(marker.read_bytes())
    map_trails._STORE.let_go(next(path for kind, path in results if kind == "held"))


def test_changed_marker_is_put_back_when_dead_marker_is_renamed(store, monkeypatch):
    marker = store / "meet.geojson.taken"
    marker.write_bytes(b"999999:0")
    live = f"{os.getpid()}:{kept_files.psutil.Process().create_time()}".encode()
    rename = os.rename

    def changed(source, target):
        if Path(source) == marker:
            marker.write_bytes(live)
        return rename(source, target)

    monkeypatch.setattr(kept_files.os, "rename", changed)
    with pytest.raises(FileExistsError):
        map_trails._STORE.hold_name("meet")
    assert marker.read_bytes() == live
    assert sorted(p.name for p in store.iterdir()) == [marker.name]


def test_a_cut_off_recovery_name_is_swept_and_never_lists_as_a_trail(store):
    moved = store / "meet.geojson.taken.recover-left.taken"
    moved.write_bytes(b"999999:0")
    then = time.time() - 2 * 86400
    os.utime(moved, (then, then))
    assert map_trails.known() == []
    assert map_trails.save("meet", [[1, 2]]) == "meet.geojson"
    assert _trails(store) == ["meet.geojson"]


def test_a_changed_marker_is_read_again_before_the_rename(store, monkeypatch):
    marker = store / "meet.geojson.taken"
    dead = b"999999:0"
    marker.write_bytes(dead)
    live = f"{os.getpid()}:{kept_files.psutil.Process().create_time()}".encode()
    alive, rename = kept_files._holder_alive, os.rename
    renamed = []

    def changed(owner):
        answer = alive(owner)
        if owner == dead:
            marker.write_bytes(live)
        return answer

    def seen(source, target):
        renamed.append((source, target))
        return rename(source, target)

    monkeypatch.setattr(kept_files, "_holder_alive", changed)
    monkeypatch.setattr(kept_files.os, "rename", seen)
    with pytest.raises(FileExistsError):
        map_trails._STORE.hold_name("meet")
    assert renamed == []
    assert marker.read_bytes() == live


def test_a_link_stand_in_needs_yes_before_it_is_replaced(store, monkeypatch):
    path = store / "linked.geojson"
    path.write_bytes(b"other bytes")
    islink = os.path.islink
    monkeypatch.setattr(map_trails.os.path, "islink",
                        lambda asked: Path(asked) == path or islink(asked))
    with pytest.raises(map_trails.NameTaken) as refused:
        map_trails.save("linked", [[1, 2]])
    assert refused.value.name == path.name
    assert path.read_bytes() == b"other bytes"
    assert _trails(store) == [path.name]
    assert map_trails.save("linked", [[1, 2]], replace_name=path.name) == path.name
    assert map_trails.read(path.read_bytes()) == [(1.0, 2.0)]


def test_a_real_link_needs_yes_before_it_is_replaced(store, tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_bytes(b"elsewhere")
    link = store / "linked.geojson"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("this account cannot make a link here")
    with pytest.raises(map_trails.NameTaken) as refused:
        map_trails.save("linked", [[1, 2]])
    assert refused.value.name == link.name
    assert link.is_symlink() and target.read_bytes() == b"elsewhere"
    assert map_trails.save("linked", [[1, 2]], replace_name=link.name) == link.name
    assert not link.is_symlink()
    assert target.read_bytes() == b"elsewhere"
    assert map_trails.read(link.read_bytes()) == [(1.0, 2.0)]


def test_a_folder_under_the_typed_name_keeps_the_disk_refusal(store):
    folder = store / "folder.geojson"
    folder.mkdir()
    with pytest.raises(map_trails.NotWritten):
        map_trails.save("folder", [[1, 2]])
    assert folder.is_dir()
    assert _trails(store) == [folder.name]


def test_yes_recovers_a_day_old_marker_from_a_stopped_program(store, monkeypatch):
    name = map_trails.save("meet", [[0, 0]])
    marker = store / (name + ".taken")
    marker.write_bytes(b"stopped")
    then = time.time() - 25 * 3600
    os.utime(marker, (then, then))
    monkeypatch.setattr(map_trails.kept_files, "_holder_alive", lambda _owner: False)
    assert map_trails.save("meet", [[1, 1]], replace_name=name) == name
    assert map_trails.read((store / name).read_bytes()) == [(1.0, 1.0)]
    assert _trails(store) == [name]


def test_a_disk_error_without_words_ends_before_the_system_said(store, monkeypatch):
    def refused(*_args):
        raise OSError()

    monkeypatch.setattr(map_trails.os, "replace", refused)
    with pytest.raises(map_trails.NotWritten) as failed:
        map_trails.save("meet", [[1, 1]])
    assert "The system said" not in str(failed.value)
    assert str(failed.value).endswith("as it was.")
    assert _trails(store) == []


def test_a_failed_part_write_or_move_keeps_the_old_bytes(store, monkeypatch):
    name = map_trails.save("old", [[1, 2]])
    old = (store / name).read_bytes()
    real_open = open

    class BrokenWrite:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def write(self, data):
            assert not list(store.glob("*.taken"))
            self.file.write(data[:10])
            raise OSError(28, "No space left on device")

    def broken_open(path, mode):
        file = real_open(path, mode)
        return BrokenWrite(file) if str(path).endswith(".part") else file

    monkeypatch.setattr(map_trails, "open", broken_open, raising=False)
    with pytest.raises(map_trails.NotWritten, match="No space left on device"):
        map_trails.save("old", [[3, 4]], replace_name=name)
    monkeypatch.delattr(map_trails, "open")
    assert (store / name).exists()
    assert (store / name).read_bytes() == old
    assert _trails(store) == [name]

    real_replace = os.replace

    def broken_replace(_part, _target):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(map_trails.os, "replace", broken_replace)
    with pytest.raises(map_trails.NotWritten, match="Permission denied"):
        map_trails.save("old", [[3, 4]], replace_name=name)
    with pytest.raises(map_trails.NotWritten):
        map_trails.save("new", [[3, 4]])
    assert (store / name).exists()
    assert (store / name).read_bytes() == old
    assert _trails(store) == [name]

    seen = []

    def inspect_replace(part, target):
        seen.append((Path(part).read_bytes(), Path(target).read_bytes()))
        return real_replace(part, target)

    monkeypatch.setattr(map_trails.os, "replace", inspect_replace)
    map_trails.save("old", [[3, 4]], replace_name=name)
    assert seen == [(json.dumps(map_trails.to_geojson([[3, 4]]),
                                separators=(",", ":")).encode(), old)]


@pytest.mark.parametrize("name, points, words", [
    ("", [[1, 2]], "Give the trail"), ("   ", [[1, 2]], "Give the trail"),
    (".geojson", [[1, 2]], "Give the trail"),
    ("x" * 81, [[1, 2]], "at most 80"),
    (5, [[1, 2]], "Give the trail"), ("x", None, "no point"),
    ("x", {}, "no point"), ("x", [], "no point"),
    ("x", [[1, 2]] * 5001, "at most 5000"),
    *[("x", [[1, 2], [3, 4], bad], "Point 3") for bad in
      ([91, 0], [0, 181], [True, 0], ["1", 0], [1], [1, 2, 3],
       [float("nan"), 0], [10**400, 0])],
], ids=["empty-name", "spaces-name", "extension-name", "long-name", "number-name",
        "none-points", "object-points", "empty-points", "many-points", "latitude",
        "longitude", "bool", "text", "short", "long", "nan", "huge"])
def test_a_bad_save_is_refused_whole(store, name, points, words):
    with pytest.raises(map_trails.NotATrail, match=words):
        map_trails.save(name, points)
    assert list(store.iterdir()) == []


def test_a_name_cannot_reach_outside_the_store_or_a_device(store, monkeypatch):
    real_isfile = os.path.isfile
    real_lexists = os.path.lexists
    real_open = open
    real_replace = os.replace

    def safe(path, real):
        assert not any(piece.upper().split(".")[0] in ("CON", "PRN", "AUX", "NUL", "COM3")
                       for piece in Path(path).parts)
        return real(path)

    monkeypatch.setattr(os.path, "isfile", lambda path: safe(path, real_isfile))
    monkeypatch.setattr(os.path, "lexists", lambda path: safe(path, real_lexists))
    monkeypatch.setattr(map_trails, "open", lambda path, mode: (safe(path, lambda p: None),
                                                               real_open(path, mode))[1],
                        raising=False)
    monkeypatch.setattr(os, "replace", lambda src, dst: (
        safe(src, lambda p: None), safe(dst, lambda p: None), real_replace(src, dst))[2])
    assert map_trails._stem("COM3") == "_COM3"
    assert map_trails._stem("nul.trip") == "_nul.trip"
    assert map_trails.save("COM3", [[1, 2]]) == "_COM3.geojson"
    assert map_trails.save("nul.trip", [[1, 2]]) == "_nul.trip.geojson"
    assert map_trails.save("../../x", [[1, 2]]) == "_.._x.geojson"
    assert _trails(store) == ["_.._x.geojson", "_COM3.geojson",
                                                     "_nul.trip.geojson"]


def test_open_and_list_leave_every_file_as_it_was(store, monkeypatch):
    files = {
        "good.geojson": b"\xef\xbb\xbf" + json.dumps(
            trail_to_geojson([(1.0, 2.0)]), indent=2).encode(),
        "large.geojson": b" " * (map_trails.MOST_BYTES + 1),
        "broken.geojson": b"not json",
        "empty.geojson": b"{}",
        "many.geojson": _bytes([(1.0, 2.0)] * 5001),
        "notes.txt": b"leave me alone",
    }
    for stamp, (name, data) in enumerate(files.items(), 1000):
        path = store / name
        path.write_bytes(data)
        os.utime(path, (stamp, stamp))
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in store.iterdir()}

    real_open = open
    asked = []

    class BoundedRead:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def read(self, length=None):
            asked.append(length)
            assert length is not None
            assert length <= map_trails.MOST_BYTES + 1
            return self.file.read(length)

    def checked_open(path, mode):
        assert mode == "rb"
        return BoundedRead(real_open(path, mode))

    monkeypatch.setattr(map_trails, "open", checked_open, raising=False)
    assert map_trails.load("good.geojson") == [(1.0, 2.0)]
    for name, words in (("large.geojson", "larger than 1 MB"),
                        ("broken.geojson", "not GeoJSON"),
                        ("empty.geojson", "no drive trail"),
                        ("many.geojson", "at most 5000")):
        with pytest.raises(map_trails.NotATrail, match=words):
            map_trails.load(name)
    assert asked == [map_trails.MOST_BYTES + 1] * 5
    rows = map_trails.known()
    assert [row["name"] for row in rows] == ["many.geojson", "empty.geojson",
                                               "broken.geojson", "large.geojson",
                                               "good.geojson"]
    assert all(set(row) == {"name", "size", "saved"} for row in rows)
    assert {row["name"]: row["size"] for row in rows} == {
        name: len(data) for name, data in files.items() if name.endswith(".geojson")}
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in store.iterdir()} == before


def test_open_rejects_names_that_are_not_files_in_its_folder(store, monkeypatch):
    real_isfile = os.path.isfile
    real_open = open
    asked = []

    def checked_isfile(path):
        assert Path(path).parent == store
        assert not map_trails.kept_files.is_device_name(Path(path).name)
        asked.append(path)
        return real_isfile(path)

    def checked_open(path, mode):
        assert Path(path).parent == store
        assert not map_trails.kept_files.is_device_name(Path(path).name)
        asked.append(path)
        return real_open(path, mode)

    monkeypatch.setattr(os.path, "isfile", checked_isfile)
    monkeypatch.setattr(map_trails, "open", checked_open, raising=False)
    for name in ("COM3.geojson", "sub/x.geojson", "C:x.geojson", "x.txt",
                 "../escape.geojson"):
        before = len(asked)
        assert map_trails.load(name) is None
        assert len(asked) == before
    assert map_trails.load("missing.geojson") is None
    assert len(asked) == 1
    assert list(store.iterdir()) == []
