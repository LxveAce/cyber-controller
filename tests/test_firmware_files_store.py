"""The store of firmware files a person brings (``src/core/firmware_files.py``).

The store is the one of the suite's throwaway home, looked at before it is emptied. Every
file is made by the test. Nothing is fetched, no tool is started and no board is asked.
"""
from __future__ import annotations

import io
import os
import shutil
import time
from pathlib import Path

import conftest
import pytest

from src.core import firmware_file, firmware_files, kept_files
from src.core.firmware_files import NotTaken, NotWritten
from src.security import win_acl
from tests.esp_image_vectors import MIB, esp_image_bytes, merged_image_bytes


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(firmware_files.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


def take(name, content: bytes, length=None) -> str:
    source = io.BytesIO(content)
    return firmware_files.take(name, len(content) if length is None else length, source.read)


def in_the_store() -> list:
    return sorted(os.listdir(firmware_files.folder()))


# -- the folder -----------------------------------------------------------------------------------

def test_the_store_is_a_folder_of_the_apps_own():
    assert Path(firmware_files.folder()) == Path.home() / ".cyber-controller" / "firmware-files"


# -- a file comes in ------------------------------------------------------------------------------

def test_a_file_is_written_as_it_arrives_and_kept_under_its_name(monkeypatch):
    secured: list = []
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: secured.append(os.path.basename(str(path))) or True)
    content = bytes(range(256)) * 1000
    asked, kept_before_its_first_byte = [], []

    def read(most: int) -> bytes:
        if not asked:
            kept_before_its_first_byte.extend(secured)
        asked.append(most)
        return source.read(most)

    source = io.BytesIO(content)
    name = firmware_files.take("marauder.bin", len(content), read)

    assert name == "marauder.bin" and in_the_store() == ["marauder.bin"]
    assert Path(firmware_files.path_of(name)).read_bytes() == content
    assert max(asked) == 64 * 1024 and sum(asked) == len(content), (
        "it is asked for in pieces, and for no more than it was said to have")
    arriving = [name for name in kept_before_its_first_byte if name != "firmware-files"]
    assert len(arriving) == 1 and arriving[0].endswith(".part"), (
        "it is kept to this account before its first byte is asked for, under the name it "
        "arrives as")
    assert [name for name in secured if name != "firmware-files"] == arriving, (
        "and that goes with it when it is moved onto its name")


def test_a_reader_that_gives_less_than_it_is_asked_for_is_asked_again():
    content = b"0123456789" * 50
    source = io.BytesIO(content)

    name = firmware_files.take("slow.bin", len(content), lambda most: source.read(min(most, 7)))

    assert Path(firmware_files.path_of(name)).read_bytes() == content


def test_a_name_that_is_taken_gets_a_number():
    assert [take("fw.bin", b"a"), take("fw.bin", b"b"), take("fw.bin", b"c")] == [
        "fw.bin", "fw_2.bin", "fw_3.bin"]
    assert Path(firmware_files.path_of("fw_2.bin")).read_bytes() == b"b"


def test_two_files_of_one_name_that_end_together_are_both_kept(monkeypatch):
    """The second arrives whole between the moment the first is given its name and the moment
    it is moved there."""
    move, names = os.replace, []

    def moved(arriving, kept):
        if not names:
            names.append(None)
            names[0] = take("fw.bin", b"the second")
        move(arriving, kept)

    monkeypatch.setattr(firmware_files.os, "replace", moved)

    names.append(take("fw.bin", b"the first"))

    assert sorted(names) == ["fw.bin", "fw_2.bin"] == in_the_store()
    assert {name: Path(firmware_files.path_of(name)).read_bytes() for name in names} == {
        names[0]: b"the second", names[1]: b"the first"}


class OnAFullDisk:
    """A file as the store opens it, on a disk that refuses one thing that is asked of it."""

    def __init__(self, file, refused: str):
        self.file, self.refused = file, refused

    def __enter__(self):
        return self

    def __exit__(self, *_how):
        self.file.close()

    def write(self, piece):
        return no_room("a path") if self.refused == "a piece is written" else self.file.write(piece)

    def close(self):
        self.file.close()
        if self.refused == "the last of it is written":
            no_room("a path")


def no_room(path, *_more):
    """Refuse as the system does: with its reason, and with the path it was asked about."""
    raise OSError(28, "No space left on device", str(path))


@pytest.mark.parametrize("when", ["the file is made", "a piece is written",
                                  "the last of it is written", "its name is taken",
                                  "it is moved onto its name"])
def test_a_file_the_disk_refuses_is_not_taken_and_leaves_nothing(monkeypatch, when):
    opened = open
    if when == "the file is made":
        monkeypatch.setattr(firmware_files, "open", no_room, raising=False)
    elif when == "its name is taken":
        monkeypatch.setattr(kept_files, "open", no_room, raising=False)
    elif when == "it is moved onto its name":
        monkeypatch.setattr(firmware_files.os, "replace", no_room)
    else:
        monkeypatch.setattr(firmware_files, "open",
                            lambda path, how: OnAFullDisk(opened(path, how), when), raising=False)

    with pytest.raises(NotWritten) as refused:
        take("fw.bin", b"x" * 100_000)

    assert str(refused.value) == (
        "The file could not be written to the disk, so nothing of it was kept. The system said: "
        "No space left on device."), "the system's reason, and not the path it gave with it"
    assert in_the_store() == [], "neither what arrived nor a name that was taken for it"


@pytest.mark.parametrize("came_as, kept_as", [
    ("marauder.bin", "marauder.bin"), ("Marauder v1.4.6 (CYD).BIN", "Marauder_v1.4.6__CYD_.bin"),
    ("sketch.ino.bin", "sketch.ino.bin"), ("image.img", "image.img.bin"),
    ("C:\\fakepath\\fw.bin", "fw.bin"), ("../../etc/fw.bin", "fw.bin"), ("a/b\\c.bin", "c.bin"),
    ("..", "firmware.bin"), ("", "firmware.bin"), (None, "firmware.bin"), (".bin", "firmware.bin"),
    ("...hidden.bin", "hidden.bin"), ("fw.bin.", "fw.bin"), ("COM3.bin", "_COM3.bin"),
    ("nul", "_nul.bin"), ("x" * 200 + ".bin", "x" * 80 + ".bin"),
    ("stream:name.bin", "stream_name.bin"), ("fw.bin.bin", "fw.bin.bin"), ("fw..bin", "fw.bin"),
])
def test_a_file_is_kept_under_a_name_made_of_the_one_it_came_with(came_as, kept_as):
    assert take(came_as, b"x") == kept_as
    assert in_the_store() == [kept_as] and firmware_files.path_of(kept_as)


# -- a file that is not taken ---------------------------------------------------------------------

@pytest.mark.parametrize("length, words", [
    (0, "The file is empty."), (-1, "The file is empty."), (None, "The file is empty."),
    (True, "The file is empty."), ("12", "The file is empty."),
    (firmware_files.MOST_BYTES + 1, "The file has 67108865 bytes. The largest that is taken has "
                                    "67108864, which is 64 MB."),
])
def test_a_file_of_no_size_or_too_large_is_refused_before_anything_is_read(length, words):
    def read(_most):
        pytest.fail("the file was read")

    with pytest.raises(NotTaken) as refused:
        firmware_files.take("fw.bin", length, read)

    assert str(refused.value) == words and in_the_store() == []


def test_the_largest_file_that_is_taken_is_taken(monkeypatch):
    monkeypatch.setattr(firmware_files, "MOST_BYTES", 1000)

    assert take("fw.bin", b"x" * 1000) == "fw.bin"
    with pytest.raises(NotTaken):
        take("fw.bin", b"x" * 1001)


def test_a_file_that_stops_before_its_end_leaves_nothing():
    with pytest.raises(NotTaken) as refused:
        take("fw.bin", b"x" * 100_000, length=250_000)

    assert str(refused.value) == "The file stopped arriving after 100000 of 250000 bytes."
    assert in_the_store() == []


@pytest.mark.parametrize("gives", [lambda most: b"x" * (most + 1), lambda most: "text",
                                   lambda most: None, lambda most: 5])
def test_a_reader_that_gives_what_it_was_not_asked_for_leaves_nothing(gives):
    with pytest.raises(NotTaken) as refused:
        firmware_files.take("fw.bin", 10, gives)

    assert str(refused.value) == "The file did not arrive as bytes." and in_the_store() == []


def test_a_reader_that_fails_leaves_nothing_and_its_failure_is_handed_on():
    def read(_most):
        raise ConnectionResetError("the connection went away")

    with pytest.raises(ConnectionResetError):
        firmware_files.take("fw.bin", 10, read)

    assert in_the_store() == []


def test_an_arrival_that_the_program_is_stopped_in_leaves_nothing():
    class Stopped(BaseException):
        """What ends a program from inside it, as a break from the keyboard does."""

    def read(_most):
        raise Stopped

    with pytest.raises(Stopped):
        firmware_files.take("fw.bin", 10, read)

    assert in_the_store() == []


def test_a_half_that_cannot_be_removed_does_not_hide_why_the_file_was_not_taken(monkeypatch):
    def held(path):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(firmware_files.os, "remove", held)

    with pytest.raises(NotTaken) as refused:
        take("fw.bin", b"x" * 10, length=20)

    assert str(refused.value) == "The file stopped arriving after 10 of 20 bytes."


def test_a_reader_may_give_its_bytes_as_a_bytearray():
    source = io.BytesIO(b"0123456789")

    name = firmware_files.take("fw.bin", 10, lambda most: bytearray(source.read(most)))

    assert Path(firmware_files.path_of(name)).read_bytes() == b"0123456789"


def test_two_files_that_arrive_at_the_same_time_do_not_share_a_half():
    """The second arrives whole while the first is still being read."""
    names, first = [], io.BytesIO(b"the first")

    def read(most: int) -> bytes:
        if not names:
            names.append(take("second.bin", b"the second"))
        return first.read(most)

    names.append(firmware_files.take("first.bin", 9, read))

    assert names == ["second.bin", "first.bin"] and in_the_store() == ["first.bin", "second.bin"]
    assert Path(firmware_files.path_of("first.bin")).read_bytes() == b"the first"
    assert Path(firmware_files.path_of("second.bin")).read_bytes() == b"the second"


def test_a_file_that_is_arriving_is_no_file_of_the_store():
    seen: list = []

    def read(most: int) -> bytes:
        seen.append((in_the_store(), firmware_files.known()))
        return b"x" * most

    firmware_files.take("fw.bin", 10, read)

    (arriving,), known = seen[0]
    assert arriving.endswith(".part") and known == []
    assert firmware_files.path_of(arriving) is None


def test_what_an_interrupted_arrival_left_is_removed_by_the_next_one_after_an_hour():
    folder = firmware_files.folder()
    aged = {"aaaa.part": 3700, "bbbb.part": 0, "cccc.part": 3500, "kept.bin": 7200}
    for name, seconds in aged.items():
        path = os.path.join(folder, name)
        Path(path).write_bytes(b"half a file")
        then = os.path.getmtime(path) - seconds
        os.utime(path, (then, then))

    take("fw.bin", b"x")

    assert in_the_store() == ["bbbb.part", "cccc.part", "fw.bin", "kept.bin"], (
        "another arrival may still be going on, and a file of the store is no arrival")


def test_a_half_that_cannot_be_removed_does_not_keep_the_next_file_out(monkeypatch):
    """Windows does not let go of a half that a request still has open."""
    half = os.path.join(firmware_files.folder(), "aaaa.part")
    Path(half).write_bytes(b"half a file")
    then = os.path.getmtime(half) - 7200
    os.utime(half, (then, then))
    remove = os.remove

    def held(path):
        if path == half:
            raise PermissionError(13, "Access is denied", path)
        remove(path)

    monkeypatch.setattr(firmware_files.os, "remove", held)

    assert take("fw.bin", b"x") == "fw.bin" and in_the_store() == ["aaaa.part", "fw.bin"]


# -- what is known of the files -------------------------------------------------------------------

def test_what_a_page_is_told_of_the_files_the_newest_first():
    whole, _csv, _args = merged_image_bytes(chip="esp32s3", flash_size_bytes=4 * MIB)
    names = [take("whole.bin", whole),
             take("app.bin", esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)),
             take("noise.bin", b"\x00" * 100)]
    for age, name in enumerate(reversed(names)):
        path = firmware_files.path_of(name)
        os.utime(path, (1_800_000_000 - age * 60, 1_800_000_000 - age * 60))

    known = firmware_files.known()

    assert [row["name"] for row in known] == ["noise.bin", "app.bin", "whole.bin"]
    assert known[2] == {"name": "whole.bin", "size": len(whole), "arrived": 1_800_000_000 - 120,
                        "kind": "whole image", "chip": "esp32s3", "project": "", "version": "",
                        "found": ""}
    assert (known[1]["kind"], known[1]["chip"], known[1]["project"], known[1]["version"]) == (
        "app", "esp32", "lxveos", "test-vector")
    assert (known[0]["kind"], known[0]["found"]) == (
        "unknown", "no image of the ESP32 family at its start, and no partition table")
    assert not any("path" in row for row in known), "a file is asked for by its name"


def test_two_files_of_one_second_are_told_by_their_names():
    for name in ("fw.bin", "fw.bin"):
        os.utime(firmware_files.path_of(take(name, b"x")), (1_800_000_000, 1_800_000_000))

    assert [row["name"] for row in firmware_files.known()] == ["fw_2.bin", "fw.bin"]


def test_when_a_file_arrived_is_told_in_whole_seconds():
    path = firmware_files.path_of(take("fw.bin", b"x"))
    os.utime(path, (1_800_000_000.75, 1_800_000_000.75))

    (row,) = firmware_files.known()

    assert row["arrived"] == 1_800_000_000 and type(row["arrived"]) is int


def test_what_is_no_file_of_the_store_is_passed_over_wherever_it_lies_in_the_folder(monkeypatch):
    """Half an arrival, a folder and a file of another ending, each of them before a file of
    the store in the order the folder is read."""
    for name in ("b.bin", "d.bin", "f.bin"):
        take(name, b"x")
    folder, listed = firmware_files.folder(), os.listdir
    Path(folder, "a.part").write_bytes(b"half a file")
    os.mkdir(os.path.join(folder, "c.bin"))
    Path(folder, "e.txt").write_bytes(b"a note")
    monkeypatch.setattr(firmware_files.os, "listdir", lambda path: sorted(listed(path)))

    assert sorted(row["name"] for row in firmware_files.known()) == ["b.bin", "d.bin", "f.bin"]


def test_an_empty_store_has_nothing_to_tell():
    assert firmware_files.known() == []


@pytest.mark.parametrize("deleted", ["before it is read", "after it is read"])
def test_a_file_that_goes_away_while_the_list_is_made_is_left_out(monkeypatch, deleted):
    """The file that stays comes after it in the order the folder is read."""
    take("gone.bin", b"x")
    take("stays.bin", b"y")
    read, listed = firmware_files._read, os.listdir
    monkeypatch.setattr(firmware_files.os, "listdir", lambda path: sorted(listed(path)))

    def meanwhile(path):
        if os.path.basename(path) != "gone.bin":
            return read(path)
        if deleted == "before it is read":
            os.remove(path)
            return read(path)
        what = read(path)
        os.remove(path)
        return what

    monkeypatch.setattr(firmware_files, "_read", meanwhile)

    assert [row["name"] for row in firmware_files.known()] == ["stays.bin"]


def test_what_a_file_is_can_be_asked_by_its_name():
    name = take("app.bin", esp_image_bytes(kind="app", chip_id=9, flash_size_code=2))

    assert firmware_files.what_is(name) == firmware_file.FirmwareFile(
        "app", "esp32s3", "lxveos", "test-vector")
    assert firmware_files.what_is("no-such.bin") is None
    assert firmware_files.what_is("../app.bin") is None


def test_a_file_that_cannot_be_read_is_not_known_for_what_it_is(monkeypatch):
    name = take("app.bin", esp_image_bytes(kind="app", chip_id=9, flash_size_code=2))

    def cannot(*_args, **_how):
        raise PermissionError("no")

    monkeypatch.setattr("builtins.open", cannot)

    assert firmware_files.what_is(name) == firmware_file.FirmwareFile(
        "unknown", found="a file that cannot be read")


# -- deleting -------------------------------------------------------------------------------------

def test_a_file_is_deleted_by_its_name():
    take("fw.bin", b"a")
    take("other.bin", b"b")

    assert firmware_files.delete("fw.bin") is True

    assert in_the_store() == ["other.bin"]
    assert firmware_files.delete("fw.bin") is False, "it is gone"
    assert firmware_files.delete("../other.bin") is False


# -- the name a file is moved onto ----------------------------------------------------------------

def test_a_file_is_moved_onto_a_name_with_no_file_under_it(monkeypatch):
    """A list that is made at that moment opens every file of the store, and Windows does not
    let a file that is open be replaced. The name the arrival holds is no file of the store."""
    move, seen = os.replace, []

    def moved(arriving, kept):
        seen.append((os.path.lexists(kept), firmware_files.known()))
        if not os.path.lexists(kept):
            return move(arriving, kept)
        with open(kept, "rb"):
            return move(arriving, kept)

    monkeypatch.setattr(firmware_files.os, "replace", moved)

    assert take("fw.bin", b"what arrived") == "fw.bin"
    assert seen == [(False, [])]
    assert in_the_store() == ["fw.bin"]
    assert Path(firmware_files.path_of("fw.bin")).read_bytes() == b"what arrived"


def test_a_name_an_arrival_held_when_the_program_was_stopped_is_free_again_after_a_day(
        monkeypatch):
    """The arrival was whole and the program stopped before it was moved onto its name."""
    left = kept_files.Kept("firmware-files").take_name("fw")
    then = time.time() - 25 * 3600
    for name in os.listdir(firmware_files.folder()):
        os.utime(os.path.join(firmware_files.folder(), name), (then, then))

    monkeypatch.setattr(kept_files, "_holder_alive", lambda _owner: False)

    assert take("fw.bin", b"x") == os.path.basename(left) == "fw.bin"
    assert in_the_store() == ["fw.bin"]


# -- what the system refuses before the file is opened --------------------------------------------

def test_a_folder_the_system_does_not_let_be_made_refuses_the_file_in_words(monkeypatch):
    """The store's folder is made on first use, and again when it has gone."""
    def refused(path, *_how, **_more):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(firmware_files.os, "makedirs", refused)

    with pytest.raises(NotWritten) as refusal:
        take("fw.bin", b"x")

    assert str(refusal.value) == (
        "The file could not be written to the disk, so nothing of it was kept. The system said: "
        "Access is denied.")


def test_a_sweep_the_system_refuses_does_not_stop_a_file_from_being_taken(monkeypatch):
    def refused(path):
        raise PermissionError(13, "Access is denied", path)

    with monkeypatch.context() as refusing:
        refusing.setattr(firmware_files.os, "listdir", refused)
        name = take("fw.bin", b"what arrived")

    assert name == "fw.bin" and in_the_store() == ["fw.bin"]
    assert Path(firmware_files.path_of(name)).read_bytes() == b"what arrived"


# -- an arrival that is still going on ------------------------------------------------------------

def aged(path: str, hours: float) -> None:
    then = time.time() - hours * 3600
    os.utime(path, (then, then))


def test_an_arrival_of_this_program_is_not_swept_however_old_its_half_looks(monkeypatch):
    """A sender that brings a byte now and then leaves its half unchanged for long, because
    the file holds back what it is given until it has a piece to write. Windows does not let a
    half that is open be removed, so what the sweep asks to remove is noted."""
    remove, asked = os.remove, []

    def noted(path):
        asked.append(os.path.basename(path))
        remove(path)

    monkeypatch.setattr(firmware_files.os, "remove", noted)
    first, halves, names = io.BytesIO(b"the first"), [], []

    def read(most: int) -> bytes:
        if not halves:
            halves.extend(name for name in in_the_store() if name.endswith(".part"))
            aged(os.path.join(firmware_files.folder(), halves[0]), hours=2)
            names.append(take("second.bin", b"the second"))
        return first.read(most)

    names.append(firmware_files.take("first.bin", 9, read))

    assert names == ["second.bin", "first.bin"] and halves[0] not in asked
    assert Path(firmware_files.path_of("first.bin")).read_bytes() == b"the first"


def test_a_half_this_program_could_not_remove_is_swept_once_its_arrival_has_ended(monkeypatch):
    with monkeypatch.context() as refusing:
        refusing.setattr(firmware_files.os, "remove", lambda path: no_room(path))
        with pytest.raises(NotTaken):
            take("fw.bin", b"x" * 10, length=20)
    (half,) = in_the_store()
    aged(os.path.join(firmware_files.folder(), half), hours=2)

    assert take("fw.bin", b"x") == "fw.bin" and in_the_store() == ["fw.bin"]
