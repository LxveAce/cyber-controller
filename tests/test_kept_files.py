"""A folder of the app's own that keeps files for the person's account (``src/core/kept_files.py``).

The folder of these tests is one of the suite's throwaway home, made for them and looked at
before it is emptied. No name here reaches a device: the names of devices that the tests hand
in are refused before the system is asked anything, and a test fails if it is asked.
"""
from __future__ import annotations

import io
import os
import shutil
import threading
from pathlib import Path

import conftest
import pytest

from src.core import kept_files
from src.security import win_acl

KEPT = kept_files.Kept("kept-files-of-a-test")
DEVICES = ["COM3.bin", "com3.bin", "Com9.bin", "COM0.bin", "LPT1.bin", "NUL.bin", "nul.bin",
           "CON.bin", "PRN.bin", "AUX.bin", "AUX.tar.bin", "NUL .bin", "COM\u00b9.bin",
           "COM\u00b2.bin", "LPT\u00b3.bin", "CONIN$.bin", "CONOUT$.bin"]
NO_DEVICES = ["COM10.bin", "COMX.bin", "COM.bin", "NULL.bin", "CONSOLE.bin",
              "LPT.bin", "xCOM3.bin", "COM3_.bin", "_NUL.bin", "my.COM3.bin"]
#: What Windows says of a file that another program has open, when it is asked to delete it.
IN_USE = "The process cannot access the file because it is being used by another process"


@pytest.fixture(autouse=True)
def an_empty_folder():
    folder = Path(KEPT.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


@pytest.fixture
def secured(monkeypatch):
    seen = {"folders": [], "files": []}
    monkeypatch.setattr(win_acl, "secure_dir",
                        lambda path: seen["folders"].append(str(path)) or True)
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: seen["files"].append(str(path)) or True)
    return seen


def kept(name: str, content: bytes = b"x") -> str:
    path = os.path.join(KEPT.folder(), name)
    Path(path).write_bytes(content)
    return path


@pytest.fixture
def system_not_asked(monkeypatch):
    """Fail if the system is asked about a path at all."""
    def asked(path, *_more):
        pytest.fail(f"the system was asked about {path!r}")

    for question in ("isfile", "islink", "exists"):
        monkeypatch.setattr(kept_files.os.path, question, asked)


# -- the folder -----------------------------------------------------------------------------------

def test_the_folder_is_in_the_apps_own_and_for_the_persons_account(secured):
    folder = KEPT.folder()

    assert Path(folder) == Path.home() / ".cyber-controller" / "kept-files-of-a-test"
    assert os.path.isdir(folder) and secured["folders"] == [folder]


def test_the_folder_is_kept_to_the_account_when_it_is_made_and_not_each_time(secured):
    """On Windows that is a start of icacls, and the folder is asked for with every name."""
    folder = KEPT.folder()
    for _ in range(5):
        assert KEPT.folder() == folder
    KEPT.path_of("mine.bin")
    KEPT.take_name("mine")

    assert secured["folders"] == [folder]

    shutil.rmtree(folder)

    assert KEPT.folder() == folder and os.path.isdir(folder)
    assert secured["folders"] == [folder, folder], "it was made again, so it is kept again"


def test_a_folder_that_was_there_is_kept_to_the_account_on_its_first_use(secured, monkeypatch):
    """A folder an older version made, or one whose permissions were changed since."""
    folder = KEPT.folder()
    monkeypatch.setattr(kept_files, "_KEPT_TO_THE_ACCOUNT", set())

    KEPT.folder()

    assert secured["folders"] == [folder, folder]


def test_a_file_is_kept_to_the_persons_account(secured):
    path = kept("mine.bin")

    kept_files.secure_file(path)

    assert secured["files"] == [path]


@pytest.mark.parametrize("text, name", [
    ("esp32s3", "esp32s3"), ("my firmware (v2)", "my_firmware__v2_"), ("../../up", ".._.._up"),
    ("a\\b/c:d", "a_b_c_d"), ("v1.4-rc_2", "v1.4-rc_2"), ("", ""), ("caf\u00e9", "caf\u00e9"),
])
def test_a_part_of_a_name_cannot_lead_out_of_a_folder(text, name):
    assert kept_files.safe_name(text) == name


# -- a new file -----------------------------------------------------------------------------------

def test_the_name_of_a_new_file_is_taken_with_an_empty_file():
    path = KEPT.take_name("mine")

    assert path == os.path.join(KEPT.folder(), "mine.bin")
    assert os.path.getsize(path) == 0 and KEPT.path_of("mine.bin") == path


def test_a_name_that_was_given_is_not_given_again():
    """Nothing has to be written under a name for it to be taken."""
    given = [os.path.basename(KEPT.take_name("mine")) for _ in range(3)]

    assert given == ["mine.bin", "mine_2.bin", "mine_3.bin"]


def test_askers_of_one_name_at_one_moment_are_each_given_a_name_of_their_own():
    together, given = threading.Barrier(8), []

    def ask():
        together.wait(5)
        given.append(os.path.basename(KEPT.take_name("mine")))

    askers = [threading.Thread(target=ask) for _ in range(8)]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(5)

    assert sorted(given) == sorted(os.listdir(KEPT.folder())) and len(set(given)) == 8


def test_a_name_that_a_file_has_is_not_given_and_the_file_keeps_what_it_holds():
    path = kept("mine.bin", b"what was kept")

    assert os.path.basename(KEPT.take_name("mine")) == "mine_2.bin"
    assert Path(path).read_bytes() == b"what was kept"


def test_a_name_that_a_folder_has_is_not_given():
    """Windows refuses to make a file where a folder is, and not with the words it has for a
    name that is taken."""
    os.mkdir(os.path.join(KEPT.folder(), "mine.bin"))

    assert os.path.basename(KEPT.take_name("mine")) == "mine_2.bin"


@pytest.mark.parametrize("stem", ["COM3", "nul", "LPT1", "CON", "COM3.old"])
def test_a_new_file_is_never_named_as_a_device_is(stem, monkeypatch):
    """The system is stood in for. If the code were broken, a file with the name of a device
    would be made, and on Windows 10 and before that is to open the device."""
    folder, reached = KEPT.folder(), []

    def is_folder(path):
        reached.append(os.path.basename(path))
        return path == folder

    def make(path, _how):
        reached.append(os.path.basename(path))
        return io.BytesIO()

    monkeypatch.setattr(kept_files.os.path, "isdir", is_folder)
    monkeypatch.setattr(kept_files, "open", make, raising=False)

    name = os.path.basename(KEPT.take_name(stem))

    assert name == "_" + stem + ".bin" and not kept_files.is_device_name(name)
    assert set(reached) <= {os.path.basename(folder), name}, "no other name reached the system"


def test_a_folder_can_keep_files_of_another_ending():
    notes = kept_files.Kept("kept-files-of-a-test", ".txt")
    path = notes.take_name("a")

    assert os.path.basename(path) == "a.txt"
    assert os.path.basename(notes.take_name("a")) == "a_2.txt", "the next of that name too"
    assert notes.path_of("a.txt") == path and notes.path_of("a.bin") is None
    assert KEPT.path_of("a.txt") is None


# -- a file by its name ---------------------------------------------------------------------------

def test_a_file_is_found_by_its_name():
    path = kept("mine.bin")

    assert KEPT.path_of("mine.bin") == path


@pytest.mark.parametrize("name", [
    "../mine.bin", "..\\mine.bin", "sub/mine.bin", "sub\\mine.bin", "/mine.bin", "\\mine.bin",
    "C:mine.bin", "C:\\mine.bin", "mine.bin.meta", "mine", "mine.BIN", "mine.bin.", "mine.bin ",
    "", None, 7, "mine.bin\x00", "mi\x00ne.bin", "no-such.bin", "a-folder.bin",
])
def test_a_name_is_the_name_of_a_file_in_the_folder_and_nothing_else(name):
    kept("mine.bin")
    outside = Path(KEPT.folder()).parent / "mine.bin"
    outside.write_bytes(b"not a file of the folder")
    os.mkdir(os.path.join(KEPT.folder(), "a-folder.bin"))
    os.mkdir(os.path.join(KEPT.folder(), "sub"))
    Path(KEPT.folder(), "sub", "mine.bin").write_bytes(b"x")

    assert KEPT.path_of(name) is None
    assert KEPT.delete(name) is False
    assert outside.exists() and Path(KEPT.folder(), "sub", "mine.bin").exists()


def test_a_file_the_system_calls_a_link_is_no_file_of_the_folder(monkeypatch):
    path = kept("mine.bin")
    monkeypatch.setattr(kept_files.os.path, "islink", lambda asked: asked == path)

    assert KEPT.path_of("mine.bin") is None
    assert KEPT.delete("mine.bin") is False and os.path.isfile(path)


# -- the names of devices -------------------------------------------------------------------------

@pytest.mark.parametrize("name", DEVICES)
def test_a_name_a_device_has_names_no_file_and_the_system_is_not_asked(name, system_not_asked):
    """On Windows 10 and before, to ask whether such a file is there is to open the device."""
    assert kept_files.is_device_name(name)
    assert KEPT.path_of(name) is None
    assert KEPT.delete(name) is False


@pytest.mark.parametrize("name", NO_DEVICES)
def test_a_name_that_only_looks_like_a_devices_is_a_file(name):
    path = kept(name)

    assert not kept_files.is_device_name(name)
    assert KEPT.path_of(name) == path


@pytest.mark.parametrize("name", ["ab:mine.bin", "mine:stream.bin", ":mine.bin", "COM3:.bin",
                                  "mine.bin::$DATA.bin"])
def test_a_name_with_a_colon_names_no_file_and_the_system_is_not_asked(name, system_not_asked):
    """On Windows a colon in a name is where the name of a stream of another file begins."""
    assert KEPT.path_of(name) is None


@pytest.mark.parametrize("name", ["COM3", "NUL", "con", "COM3.bin.meta", "nul.tar.gz"])
def test_a_devices_name_is_known_with_any_ending_and_with_none(name):
    assert kept_files.is_device_name(name)


@pytest.mark.parametrize("name", [" COM3.bin", " NUL", "  con.bin"])
def test_a_blank_before_a_devices_name_makes_it_another_name(name):
    """A blank is dropped where it ends a device's name, and nowhere else."""
    assert not kept_files.is_device_name(name)


# -- deleting -------------------------------------------------------------------------------------

def test_deleting_a_file_takes_what_lies_beside_it():
    path = kept("mine.bin")
    for ending in (".meta", ".note"):
        Path(path + ending).write_bytes(b"x")
    other = kept("other.bin")
    Path(other + ".meta").write_bytes(b"x")

    assert KEPT.delete("mine.bin", ".meta") is True

    assert sorted(os.listdir(KEPT.folder())) == ["mine.bin.note", "other.bin", "other.bin.meta"]
    assert KEPT.delete("mine.bin", ".meta") is False, "it is gone"


def test_a_file_with_nothing_beside_it_is_deleted_too():
    path = kept("bare.bin")

    assert KEPT.delete("bare.bin", ".meta") is True and not os.path.exists(path)


def test_deleting_with_nothing_named_beside_it_leaves_what_lies_there():
    path = kept("mine.bin")
    Path(path + ".meta").write_bytes(b"x")

    assert KEPT.delete("mine.bin") is True

    assert os.listdir(KEPT.folder()) == ["mine.bin.meta"]


def test_a_file_the_system_keeps_hold_of_is_not_deleted_and_the_refusal_says_why(monkeypatch):
    """Windows says this of a file that a program has open, a flash that is written from it
    among them. The refusal carries the system's reason and not the path it gave with it."""
    path = kept("mine.bin")
    Path(path + ".meta").write_bytes(b"x")

    def refuse(asked):
        raise PermissionError(13, IN_USE, asked)

    monkeypatch.setattr(kept_files.os, "remove", refuse)

    with pytest.raises(kept_files.NotDeleted) as refused:
        KEPT.delete("mine.bin", ".meta")

    assert str(refused.value) == (
        "mine.bin is in use, so it was not deleted. It can be deleted when that is done. The "
        f"system said: {IN_USE}.")
    assert sorted(os.listdir(KEPT.folder())) == ["mine.bin", "mine.bin.meta"], (
        "what lies beside it stays with it")


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_on_windows_a_file_that_is_open_is_not_deleted_until_it_is_let_go_of():
    path = kept("mine.bin")

    with open(path, "rb"), pytest.raises(kept_files.NotDeleted) as refused:
        KEPT.delete("mine.bin")

    assert str(refused.value).startswith("mine.bin is in use, so it was not deleted. ")
    assert KEPT.folder() not in str(refused.value), "the system's reason, and not its path"
    assert os.path.isfile(path) and KEPT.delete("mine.bin") is True


def test_a_file_that_another_delete_took_first_is_no_file_of_the_folder(monkeypatch):
    """Two requests to delete one file can both find it there."""
    kept("mine.bin")

    def gone(asked):
        raise FileNotFoundError(2, "No such file or directory", asked)

    monkeypatch.setattr(kept_files.os, "remove", gone)

    assert KEPT.delete("mine.bin") is False
