"""Requests must name a full path on a local drive. Even a Windows metadata lookup can
connect to a remote host with the user's credentials or open a device. Fakes intercept every
such lookup, including COM3 and LPT1. No share names a real host.
"""
from __future__ import annotations

import ast
import builtins
import io
import ntpath
import os
import pathlib
import random
import re
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from src.config import settings as app_settings
from src.core import (
    crack_pipeline,
    firmware_vault,
    flash_core,
    kept_files,
    local_paths,
    qflipper_tool,
    wardrive_upload,
)
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.recon.nmap_runner import NmapInfo
from src.core.recon.service import ReconService
from src.ui.web import app as webapp
from tests.support.web_inputs import web_inputs as web_inputs

BS = "\\"
HOST = "host.invalid"
#: A share on an address kept for documentation, so no real host has it.
ON_A_SHARE = [BS + BS + "198.51.100.9" + BS + "share" + BS + "list.txt",
              "//198.51.100.9/share/list.txt",
              "/" + BS + "198.51.100.9" + BS + "share" + BS + "list.txt"]

SHARE = "That path is on another computer. Copy the file to this computer and give its full path."
SHARE_FOLDER = ("That folder is on another computer. "
                "Give the full path of a folder on this computer.")
PREFIX = (r"A path that starts with \\.\, \\?\ or \??\ is not taken here. "
          "Give the full path of a file on this computer.")
PREFIX_FOLDER = (r"A path that starts with \\.\, \\?\ or \??\ is not taken here. "
                 "Give the full path of a folder on this computer.")
NOT_FULL = "Give the full path of a file on this computer."
NOT_FULL_FOLDER = "Give the full path of a folder on this computer."
NO_DRIVE = (r"Give the full path of a file on this computer, starting with its drive letter, "
            r"such as C:\lists\words.txt.")
NO_DRIVE_FOLDER = (r"Give the full path of a folder on this computer, starting with its drive "
                   r"letter, such as C:\lists.")


def from_no_drive(path: str) -> bool:
    """Whether *path* starts from a separator with no drive letter before it: on Windows it is
    read on whatever drive the app's process stands on."""
    return path[:1] in (BS, "/") and path[1:2] not in (BS, "/")


def device(name: str) -> str:
    return (f"{name} is the name of a device on Windows, not of a file or a folder. "
            "Rename it and give the full path of the file.")


def device_folder(name: str) -> str:
    return (f"{name} is the name of a device on Windows, not of a folder. "
            "Give the full path of a folder with another name.")


#: Every call through which a path could reach the file system, each replaced by a stand-in.
ASKED_THROUGH = [(os, "stat"), (os, "lstat"), (os, "open"), (os, "scandir"), (os, "listdir"),
                 (os, "access"), (os.path, "isfile"), (os.path, "isdir"), (os.path, "exists"),
                 (os.path, "lexists"), (os.path, "realpath"), (builtins, "open")]


def refused_without_asking(paths, *, folder=False):
    """What ``refusal`` answers for each of *paths*, and every call that asked the file system
    while it answered."""
    asked = []

    def stand_in(name):
        def record(*args, **_kwargs):
            asked.append((name, args))
            raise OSError(5, "stand-in: the file system is not asked")
        return record

    with pytest.MonkeyPatch.context() as mp:
        for owner, name in ASKED_THROUGH:
            mp.setattr(owner, name, stand_in(name))
        answers = [local_paths.refusal(p, folder=folder) for p in paths]
    return answers, asked


@pytest.fixture(autouse=True)
def _on_windows(monkeypatch):
    """Default to Windows even on other hosts so device checks run everywhere."""
    monkeypatch.setattr(local_paths, "ON_WINDOWS", True)


#: The spellings whose only fault is a device name. On a system that is not Windows each is taken.
NAMING_A_DEVICE = [
    ("C:" + BS + "x" + BS + "COM3", device("COM3"), device_folder("COM3")),
    ("C:" + BS + "x" + BS + "nul.txt", device("nul.txt"), device_folder("nul.txt")),
    ("C:/x/LPT1", device("LPT1"), device_folder("LPT1")),
    ("C:" + BS + "x" + BS + "CONIN$", device("CONIN$"), device_folder("CONIN$")),
    ("C:" + BS + "x" + BS + "com3 .log", device("com3 .log"), device_folder("com3 .log")),
    ("C:/x/com3.txt", device("com3.txt"), device_folder("com3.txt")),
    # After a colon comes the name of a stream of the file before it, and that file is a device.
    ("C:/x/COM3:", device("COM3"), device_folder("COM3")),
    ("C:" + BS + "x" + BS + "COM3:stream", device("COM3"), device_folder("COM3")),
    ("C:/x/NUL:x", device("NUL"), device_folder("NUL")),
    ("C:/x/com3.txt:s", device("com3.txt"), device_folder("com3.txt")),
    ("C:/x/COM3/. ", device("COM3"), device_folder("COM3")),
    ("C:/x/COM3/..", device("COM3"), device_folder("COM3")),
    ("C:" + BS + "COM3" + BS + "list.txt", device("COM3"), device_folder("COM3")),
    ("/home/me/NUL", device("NUL"), device_folder("NUL")),
    ("/./COM3", device("COM3"), device_folder("COM3")),
]

#: Each path has separate file and folder answers. Cover both orders of mixed separators.
TABLE = [
    # another computer
    (BS + BS + "host" + BS + "share" + BS + "a.txt", SHARE, SHARE_FOLDER),
    ("//host/share/a.txt", SHARE, SHARE_FOLDER),
    ("/" + BS + "host" + BS + "share" + BS + "a.txt", SHARE, SHARE_FOLDER),
    (BS + "/host/a.txt", SHARE, SHARE_FOLDER),
    (BS + BS + HOST + BS + "share" + BS + "x.csv", SHARE, SHARE_FOLDER),
    ("//" + HOST + "/share/x.csv", SHARE, SHARE_FOLDER),
    (BS + "/" + HOST + "/share/x.csv", SHARE, SHARE_FOLDER),
    ("/" + BS + HOST + BS + "share" + BS + "x.csv", SHARE, SHARE_FOLDER),
    (BS + "/" + HOST + BS + "share", SHARE, SHARE_FOLDER),
    ("/" + BS + HOST + "/share", SHARE, SHARE_FOLDER),
    (BS + BS, SHARE, SHARE_FOLDER),
    # the device and long-path namespaces, and the system's own
    (BS + BS + "." + BS + "COM3", PREFIX, PREFIX_FOLDER),
    (BS + BS + "?" + BS + "C:" + BS + "a.txt", PREFIX, PREFIX_FOLDER),
    ("//./COM3", PREFIX, PREFIX_FOLDER),
    ("/" + BS + "?" + BS + "UNC" + BS + HOST + BS + "share" + BS + "x.csv", PREFIX, PREFIX_FOLDER),
    (BS + "/?/UNC/" + HOST + "/share/x.csv", PREFIX, PREFIX_FOLDER),
    (BS + "/?" + BS + "UNC" + BS + HOST + BS + "share", PREFIX, PREFIX_FOLDER),
    ("/" + BS + "?/UNC/" + HOST + "/share", PREFIX, PREFIX_FOLDER),
    ("/" + BS + "." + BS + "pipe" + BS + "x", PREFIX, PREFIX_FOLDER),
    (BS + "/./pipe/x", PREFIX, PREFIX_FOLDER),
    (BS + "/./COM3", PREFIX, PREFIX_FOLDER),
    ("/" + BS + "." + BS + "COM3", PREFIX, PREFIX_FOLDER),
    ("/" + BS + "." + BS + "PhysicalDrive0", PREFIX, PREFIX_FOLDER),
    (BS + "/./PhysicalDrive0", PREFIX, PREFIX_FOLDER),
    (BS + "??" + BS + "C:" + BS + "a.txt", PREFIX, PREFIX_FOLDER),
    ("/??/UNC/" + HOST + "/share/x.csv", PREFIX, PREFIX_FOLDER),
    # not a full path
    ("words.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("sub" + BS + "words.txt", NOT_FULL, NOT_FULL_FOLDER),
    # from a separator and no drive letter: on Windows refused for that, with the words to give
    (BS + "words.txt", NOT_FULL, NOT_FULL_FOLDER),
    (BS + "lists" + BS + "words.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("/lists/words.txt", None, None),
    ("C:words.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("C:a.csv", NOT_FULL, NOT_FULL_FOLDER),
    ("", NOT_FULL, NOT_FULL_FOLDER),
    ("COM3", NOT_FULL, NOT_FULL_FOLDER),
    ("CONIN$", NOT_FULL, NOT_FULL_FOLDER),
    ("1:" + BS + "a.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("Ä:" + BS + "a.txt", NOT_FULL, NOT_FULL_FOLDER),
    # a device name in the path
    *NAMING_A_DEVICE,
    # on a drive of this computer
    ("C:" + BS + "Users" + BS + "me" + BS + "list.txt", None, None),
    ("C:/Users/me/list.txt", None, None),
    ("Z:" + BS + "lists" + BS + "list.txt", None, None),
    ("/home/me/list.txt", None, None),
    ("C:" + BS + "x" + BS + "COM10.txt", None, None),
    ("C:" + BS + "a.csv", None, None),
    ("C:/a.csv", None, None),
    ("C:/a.csv:stream", None, None),
    # a stream named like a device is a stream of the file before the colon
    ("C:" + BS + "folder" + BS + "file.txt:COM3", None, None),
    ("C:/folder/file.txt:NUL", None, None),
    ("C:/folder/a:b:COM3", None, None),
    ("C:" + BS + "Users" + BS + "Zoë Ångström" + BS + "Wörter Ελληνικά 単語" + BS + "list.txt",
     None, None),
    ("D:/Données de Zoë/listes à mots/lista ñ.txt", None, None),
]


@pytest.mark.parametrize("windows", [True, False], ids=["on Windows", "elsewhere"])
@pytest.mark.parametrize("path, words, folder_words", TABLE, ids=[repr(r[0]) for r in TABLE])
def test_each_spelling_is_answered_from_its_text_alone(monkeypatch, windows, path, words,
                                                       folder_words):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", windows)
    if windows and from_no_drive(path) and words not in (SHARE, PREFIX):
        # Read on whatever drive the app's process stands on, which nobody sees.
        words, folder_words = NO_DRIVE, NO_DRIVE_FOLDER
    elif not windows and (path, words, folder_words) in NAMING_A_DEVICE:
        words = folder_words = None
    (answer,), asked = refused_without_asking([path])
    assert asked == [], f"{path!r} was asked of the file system: {asked}"
    assert answer == words
    (answer,), asked = refused_without_asking([path], folder=True)
    assert asked == []
    assert answer == folder_words


#: Keep this list independent of the app. Microsoft lists the reserved names in "Naming Files,
#: Paths, and Namespaces". Python adds two console names. Port numbers start at 1.
DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                *(f"{port}{n}" for port in ("COM", "LPT") for n in "123456789\u00b9\u00b2\u00b3")}


def judged_on_this_computer(path: str) -> bool:
    """Check every component of an absolute path on an ASCII drive. Windows normalizes
    dots and spaces and resolves . and .. before checking the final component. Checking
    each one covers different normalization orders. A stream belongs to the file before
    the colon, whose base name can still denote a device.
    """
    text = path.replace("/", BS)
    if text.startswith(BS + BS) or text.startswith(BS + "??" + BS):
        return False
    drive, _rest = ntpath.splitdrive(text)
    if drive and not (len(drive) == 2 and drive[1] == ":" and drive[0].isascii()
                      and drive[0].isalpha()):
        return False
    for part in text.split(BS):
        name = part.split(":", 1)[0].rstrip(" .")
        if name.split(".", 1)[0].rstrip(" ").upper() in DEVICE_NAMES:
            return False
    return True


#: What a drawn path is made of. Each is put anywhere in the path, any number of times.
PIECES = [BS, "/", BS, "/", ".", "..", "?", "??", HOST, "C", "C:", "z:", "x", "list.txt",
          "Wörter Ω", "COM3", "LPT1", "nul.txt", "CON", "com3.log", "AUX", "PRN", "CONIN$",
          " ", ".", ":", "share", "UNC", "pipe"]
ENDS = ["", "", "", " ", ".", " .", ". ", "  "]


def drawn_paths(seed: int, count: int):
    draw = random.Random(seed)
    for _ in range(count):
        parts = []
        if draw.random() < 0.4:
            parts.append(draw.choice(["C:", "c:", "Z:", "/", BS]) + draw.choice([BS, "/"]))
        for _ in range(draw.randint(1, 7)):
            piece = draw.choice(PIECES)
            parts.append(draw.choice(ENDS) + piece + draw.choice(ENDS)
                         if draw.random() < 0.3 else piece)
        yield "".join(parts)


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_no_drawn_path_it_lets_through_is_off_this_computer(seed):
    paths = list(drawn_paths(seed, 3000))
    answers, asked = refused_without_asking(paths)
    folder_answers, folder_asked = refused_without_asking(paths, folder=True)
    assert asked == [] and folder_asked == []
    taken = [p for p, a in zip(paths, answers) if a is None]
    assert taken == [p for p, a in zip(paths, folder_answers) if a is None]
    wrongly_taken = [p for p in taken if not judged_on_this_computer(p) or from_no_drive(p)]
    assert wrongly_taken == []
    # The draw reaches both sides: paths it takes, and paths each kind of words refuses.
    assert len(taken) > 50
    said = {re.sub(r"^.* is the name of a device", "device", a) for a in answers if a}
    assert {SHARE, PREFIX, NOT_FULL} <= said and any(s.startswith("device") for s in said)


@pytest.fixture
def elsewhere(monkeypatch):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", False)


def judged_elsewhere(path: str) -> bool | None:
    """Off Windows, reject remote paths and namespace prefixes with either separator.
    Accept other rooted paths even with Windows device names. Leave relative cases to
    the table.
    """
    text = path.replace("/", BS)
    if text.startswith(BS + BS) or text.startswith(BS + "??" + BS):
        return False
    return True if path.startswith("/") else None


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_no_drawn_path_is_judged_by_the_device_names_of_windows_elsewhere(elsewhere, seed):
    drawn = list(drawn_paths(seed, 3000))
    # Each draw once more from /, where every path is full on such a system.
    paths = drawn + ["/" + p for p in drawn]
    for folder in (False, True):
        answers, asked = refused_without_asking(paths, folder=folder)
        assert asked == []
        judged = [(p, a, judged_elsewhere(p)) for p, a in zip(paths, answers)]
        assert [p for p, a, j in judged if a is None and j is False] == []
        assert [(p, a) for p, a, j in judged if a is not None and j] == []
    # The draw reaches both sides, and many of the paths it takes have a device name in them.
    assert sum(judged_elsewhere(p) is False for p in paths) > 1000
    assert sum(judged_elsewhere(p) is True and not judged_on_this_computer(p) for p in paths) > 300


SEPARATORS = (BS, "/")
#: The names the corpus puts in a path: each once as a folder, as a file and after a colon.
CORPUS_NAMES = ("AUX", "nul.txt", "con. ", "PrN ", "COM3", "LPT1.txt", "COM\u00b9", "COM\u00b2",
                "lpt\u00b2.", "LPT\u00b3", "COM0", "LPT0")


def corpus() -> list[str]:
    """Mixed separators, namespaces, relative paths, device names, streams and lookalike
    characters alongside 500 ordinary paths drawn with seed 189.
    """
    draw = random.Random(189)
    rows = set()
    for first in SEPARATORS:
        for second in SEPARATORS:
            lead = first + second
            for host in (HOST, "198.51.100.9"):
                rows.add(lead + host + first + "share" + second + "words.txt")
            for prefix in ("?", "."):
                rows.add(lead + prefix + second + "COM3")
                rows.add(lead + prefix + second + "UNC" + first + HOST + second + "share")
    rows.update((BS + "??" + BS + "C:" + BS + "words.txt", "/??/UNC/" + HOST + "/share/words.txt"))
    for name in CORPUS_NAMES:
        for sep in SEPARATORS:
            for end in ("", ".txt", "...", "   "):
                rows.add("C:" + sep + "folder" + sep + name + end)
                rows.add("C:" + sep + name + end + sep + "words.txt")
                rows.add("/home/user" + sep + name + end)
        rows.add("C:/folder/file.txt:" + name)
    rows.update(("C:words.txt", "C:folder" + BS + "words.txt", "/words.txt", "relative/words.txt",
                 "~" + BS + "words.txt", "C:/folder/a.txt:stream",
                 *("C:" + BS + "folder" + look_alike + "COM3"
                   for look_alike in ("\u2215", "\u2044", "\uff0f", "\u2216"))))
    for _ in range(500):
        drive = draw.choice("CDEFZ")
        sep = draw.choice(SEPARATORS)
        folder = "".join(draw.choices("abcxyz0123456789", k=draw.randint(3, 12)))
        name = "".join(draw.choices("abcxyz0123456789", k=draw.randint(3, 12)))
        rows.add(f"{drive}:{sep}{folder}{sep}{name}.txt")
    return sorted(rows)


#: The corpus's streams of an ordinary file, each named like a device.
STREAMS = ["C:/folder/file.txt:" + name for name in CORPUS_NAMES]


@pytest.mark.parametrize("windows", [True, False], ids=["on Windows", "elsewhere"])
def test_every_spelling_of_the_corpus_that_reaches_a_host_or_a_device_is_refused(
        monkeypatch, windows):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", windows)
    paths = corpus()
    assert len(paths) == 836
    answers, asked = refused_without_asking(paths)
    assert asked == []
    reaching = [p for p in paths
                if judged_elsewhere(p) is False or (windows and not judged_on_this_computer(p))]
    assert [p for p, a in zip(paths, answers) if a is None and p in reaching] == []
    assert len(reaching) > (200 if windows else 20)


def test_a_stream_named_like_a_device_is_taken():
    answers, asked = refused_without_asking(STREAMS)
    assert asked == []
    assert dict(zip(STREAMS, answers)) == dict.fromkeys(STREAMS)
    assert len(STREAMS) == 12


#: The corpus's paths with a folder COM0 or LPT0 in the middle: no name Windows keeps.
MIDDLE_PORTS_OF_NONE = ["C:" + sep + name + end + sep + "words.txt"
                        for name in ("COM0", "LPT0") for sep in SEPARATORS
                        for end in ("", ".txt", "...", "   ")]


def full(path: str, windows: bool) -> bool:
    """A drive letter, a colon and a separator; elsewhere also a path from /."""
    return bool(re.match(r"[A-Za-z]:[/\\]", path) or (not windows and path.startswith("/")))


@pytest.mark.parametrize("windows", [True, False], ids=["on Windows", "elsewhere"])
def test_no_spelling_of_the_corpus_is_refused_without_a_reason(monkeypatch, windows):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", windows)
    paths = corpus()
    answers, asked = refused_without_asking(paths)
    assert asked == []
    refused = {p for p, a in zip(paths, answers) if a is not None}
    reaching = {p for p in paths
                if judged_elsewhere(p) is False or (windows and not judged_on_this_computer(p))}
    assert refused == reaching | {p for p in paths if not full(p, windows)}
    assert not refused & set(MIDDLE_PORTS_OF_NONE)
    assert len(MIDDLE_PORTS_OF_NONE) == 16


#: kept_files.is_device_name can be stricter for names the app chooses. A user may have a
#: legitimate folder called COM0.
TAKEN_HERE_REFUSED_FOR_A_KEPT_FILE = {"COM0", "LPT0"}


def names_to_compare() -> list[str]:
    """Each name of the list in each case, with an ending, blanks and dots, every COM and LPT
    with any one of the first 12288 characters after it, and names near the list."""
    names = set()
    for name in DEVICE_NAMES | TAKEN_HERE_REFUSED_FOR_A_KEPT_FILE:
        names.update((name, name.lower(), name.title(), name + ".txt", name + " .log",
                      name + ". ", name + ".tar.gz"))
    names.update(f"{port}{chr(code)}" for port in ("COM", "lpt") for code in range(1, 0x3000))
    names.update(("COM10", "LPT10", "CLOCK$", "CONIN", "CONOUT", "CON$", "NULL", "AUXX",
                  "console", "aux2", "COM\u2074", "COM\u2070", "\u00b9COM"))
    return sorted(names)


def test_a_name_windows_keeps_for_a_device_is_refused_in_every_part():
    for name in sorted(DEVICE_NAMES):
        for spelled in (name, name.lower(), name + ".txt", name + " .log", name + ". "):
            paths = ["C:" + BS + "x" + BS + spelled, "C:/" + spelled + "/list.txt"]
            answers, asked = refused_without_asking(paths)
            assert asked == []
            assert answers == [device(spelled)] * 2, spelled


def test_the_check_parts_from_the_names_of_kept_files_only_where_the_list_says():
    names = names_to_compare()
    paths = ["C:" + BS + "x" + BS + name for name in names]
    answers, asked = refused_without_asking(paths)
    assert asked == []
    differ = {name for name, answer in zip(names, answers)
              if (answer is not None) != kept_files.is_device_name(name)}
    assert {name.split(".", 1)[0].rstrip(" ").upper() for name in differ} == (
        TAKEN_HERE_REFUSED_FOR_A_KEPT_FILE)
    assert all(kept_files.is_device_name(name) for name in differ)


@pytest.mark.parametrize("folder", ["COM0", "aux2", "console", "LPT0", "COM10"])
def test_a_folder_named_near_a_device_is_taken(folder):
    paths = ["C:" + BS + folder + BS + "list.txt", "C:/x/" + folder]
    for as_folder in (False, True):
        answers, asked = refused_without_asking(paths, folder=as_folder)
        assert asked == [] and answers == [None, None]


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path, web_inputs):
    _isolate(monkeypatch, tmp_path)


class _Captures:
    """One capture, so that a crack run reaches its wordlist."""

    def __init__(self):
        self.rec = SimpleNamespace(
            key="cap1", ssid="HomeNet", bssid="aa:bb:cc:dd:ee:ff", capture_type="pmkid",
            device_source="COM3", captured_at=None, crack_status="", password="",
            password_hex="", cracked_ssid="")

    def all(self):
        return [self.rec]

    def get(self, key):
        return self.rec if key == self.rec.key else None

    def other_keys(self, _key):
        return []

    def rows_held_apart(self):
        return []

    def state(self):
        return {"saved": True, "problem": None}


@contextmanager
def _app(audit=None):
    bus = EventBus()
    app, _socketio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                       audit=audit, capture_store=_Captures(),
                                       host_shell_loopback=True)
    try:
        yield app
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def _client(app):
    made = app.test_client()
    with made.session_transaction() as sess:
        assert not sess, "a previous request left a session on the client"
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return made


@pytest.fixture
def client():
    with _app() as app:
        yield _client(app)


@pytest.fixture(scope="module")
def refusal_app(web_inputs, tmp_path_factory):
    # These refusals touch neither rate limiter, start no work and have no audit sink.
    with pytest.MonkeyPatch.context() as patch:
        _isolate(patch, tmp_path_factory.mktemp("refusals"))
        with _app() as app:
            yield app


@pytest.fixture
def refused(refusal_app):
    return _client(refusal_app)


@pytest.fixture
def asked(monkeypatch):
    """Record and intercept nonlocal or device paths before any route can pass them to
    the real file system.
    """
    seen = []

    def standing_in(real, answer):
        def call(path, *args, **kwargs):
            text = os.fspath(path)
            if not judged_on_this_computer(str(text)):
                seen.append(str(text))
                return answer()
            return real(path, *args, **kwargs)
        return call

    def raise_os_error():
        raise OSError(5, "stand-in: not asked")

    monkeypatch.setattr(os.path, "isfile", standing_in(os.path.isfile, lambda: False))
    monkeypatch.setattr(os.path, "getsize", standing_in(os.path.getsize, raise_os_error))
    monkeypatch.setattr(pathlib.Path, "mkdir", standing_in(pathlib.Path.mkdir, raise_os_error))
    real_temporary_file = tempfile.TemporaryFile

    def temporary_file(*args, dir=None, **kwargs):
        if dir is not None and not judged_on_this_computer(str(dir)):
            seen.append(str(dir))
            raise_os_error()
        return real_temporary_file(*args, dir=dir, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryFile", temporary_file)
    monkeypatch.setattr(wardrive_upload, "open", standing_in(builtins.open, raise_os_error),
                        raising=False)
    return seen


def post(client, route, body):
    return client.post(route, json=body, headers={"X-CSRF-Token": "tok"},
                       environ_base={"REMOTE_ADDR": "127.0.0.1"})


WORDLIST_ROUTES = {
    "crack-run": lambda path: ("/api/crack/run",
                               {"consent": True, "capture_key": "cap1", "wordlist": path}),
    "byo": lambda path: ("/api/wordlists/byo", {"path": path}),
}


@pytest.mark.parametrize("share", ON_A_SHARE)
@pytest.mark.parametrize("route", sorted(WORDLIST_ROUTES))
def test_a_network_share_named_as_a_wordlist_is_never_asked(client, asked, route, share):
    answer = post(client, *WORDLIST_ROUTES[route](share))
    assert asked == [], f"{route} asked a network share, which signs this computer in to it"
    assert answer.status_code == 400
    assert answer.get_json()["error"] == SHARE


@pytest.mark.parametrize("share", ON_A_SHARE)
def test_a_network_share_held_by_the_page_is_left_out_of_the_wordlists_it_keeps(
        client, asked, share, tmp_path):
    kept = tmp_path / "kept.txt"
    kept.write_text("password\n", encoding="utf-8")
    answer = post(client, "/api/wordlists/byo/validate", {"paths": [share, str(kept)]})
    assert asked == []
    assert answer.status_code == 200
    assert [entry["requested"] for entry in answer.get_json()["valid"]] == [str(kept)]


def devices_under(folder) -> list[str]:
    return ["COM3", str(folder / "COM3"), str(folder / "nul.txt"), BS + BS + "." + BS + "COM3",
            str(folder / "LPT1" / "list.txt")]


@pytest.mark.parametrize("route", sorted(WORDLIST_ROUTES))
def test_a_device_named_as_a_wordlist_is_never_asked(client, asked, route, tmp_path):
    for path in devices_under(tmp_path):
        answer = post(client, *WORDLIST_ROUTES[route](path))
        assert answer.status_code == 400, path
        assert answer.get_json()["error"] == local_paths.refusal(path)
    assert asked == [], f"{route} asked the file system about a device name"


def test_a_device_held_by_the_page_is_left_out_of_the_wordlists_it_keeps(refused, asked, tmp_path):
    answer = post(refused, "/api/wordlists/byo/validate", {"paths": devices_under(tmp_path)})
    assert asked == []
    assert answer.get_json() == {"valid": []}


#: A folder and a file name with blanks and letters of other languages in them.
ORDINARY = ("Zoë Ångström", "Wörter Ελληνικά 単語", "lista ñ.txt")


def ordinary_file(tmp_path, text: str):
    folder = tmp_path.joinpath(*ORDINARY[:2])
    folder.mkdir(parents=True)
    made = folder / ORDINARY[2]
    made.write_text(text, encoding="utf-8")
    return made


def spelled_both_ways(path) -> list[str]:
    return [str(path), path.as_posix()]


def test_a_wordlist_on_this_computer_is_taken_by_every_route(client, monkeypatch, tmp_path):
    wordlist = ordinary_file(tmp_path, "password\nletmein\n")
    sized = []
    real_getsize = os.path.getsize

    def getsize(path):
        sized.append(os.fspath(path))
        return real_getsize(path)

    monkeypatch.setattr(os.path, "getsize", getsize)
    monkeypatch.setattr(crack_pipeline, "hashline_from_capture", lambda _rec: "")
    for path in spelled_both_ways(wordlist):
        sized.clear()
        byo = post(client, "/api/wordlists/byo", {"path": path})
        assert (byo.status_code, byo.get_json()) == (200, {"ok": True, "path": path})
        kept = post(client, "/api/wordlists/byo/validate", {"paths": [path]})
        assert kept.get_json() == {"valid": [{"requested": path, "path": path}]}
        run = post(client, "/api/crack/run",
                   {"consent": True, "capture_key": "cap1", "wordlist": path})
        # Past the wordlist: the capture's line is what stops this run.
        assert run.status_code == 400
        assert run.get_json()["error"].startswith("This capture has nothing this app can crack")
        assert sized == [path, path, path]


def vault_answer(client, folder: str):
    return post(client, "/api/settings", {"vault": {"dir": folder}})


@pytest.mark.parametrize("share", [p.replace("list.txt", "vault") for p in ON_A_SHARE])
def test_a_network_share_named_as_the_vault_folder_is_never_asked(refused, asked, share):
    answer = vault_answer(refused, share)
    assert asked == [], "the vault folder was made or written on a network share"
    assert answer.status_code == 400
    assert answer.get_json()["error"] == (
        f"The firmware vault folder {share} cannot be used. {SHARE_FOLDER}")
    assert app_settings.load_settings()["vault"]["dir"] != share


def test_a_device_named_as_the_vault_folder_is_never_asked(refused, asked, tmp_path):
    for folder in (str(tmp_path / "NUL"), str(tmp_path / "COM3" / "vault")):
        answer = vault_answer(refused, folder)
        assert answer.status_code == 400, folder
        assert answer.get_json()["error"] == (
            f"The firmware vault folder {folder} cannot be used. "
            f"{local_paths.refusal(folder, folder=True)}")
    # The device namespace has no root, so the vault's own check refuses it as not full.
    answer = vault_answer(refused, BS + BS + "." + BS + "COM3")
    assert answer.get_json()["error"] == (
        "The firmware vault folder must be a full path, starting from a drive or from /.")
    assert asked == [], "the vault folder was asked of the file system with a device name"


def test_a_vault_folder_on_this_computer_is_made_and_kept(client, tmp_path):
    for n, spelled in enumerate(spelled_both_ways(tmp_path.joinpath(*ORDINARY[:2]))):
        folder = f"{spelled} {n}"
        answer = vault_answer(client, folder)
        assert answer.status_code == 200, answer.get_json()
        assert app_settings.load_settings()["vault"]["dir"] == folder
        assert pathlib.Path(folder).is_dir()


@pytest.fixture
def posted(monkeypatch):
    """A WiGLE token in settings, and a stand-in for the one network call: what it was handed."""
    settings = app_settings.load_settings()
    settings["uploads"]["wigle_token"] = "dGVzdDp0b2tlbg=="
    app_settings.save_settings(settings)
    bodies = []

    class Reply(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def urlopen(request, **_kwargs):
        bodies.append(request.data)
        return Reply(b'{"success": true, "results": [{"transid": "stand-in"}]}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return bodies


@pytest.mark.parametrize("share", [p.replace("list.txt", "survey.csv") for p in ON_A_SHARE])
def test_a_network_share_named_for_the_wardrive_upload_is_never_asked(
        client, asked, posted, share):
    answer = post(client, "/api/wardrive/upload", {"path": share})
    assert asked == [], "the wardrive upload asked a network share"
    assert (answer.status_code, answer.get_json()) == (400, {"ok": False, "error": SHARE})
    assert posted == []


def test_a_device_named_for_the_wardrive_upload_is_never_asked(client, asked, posted, tmp_path):
    for path in devices_under(tmp_path):
        answer = post(client, "/api/wardrive/upload", {"path": path})
        assert (answer.status_code, answer.get_json()) == (
            400, {"ok": False, "error": local_paths.refusal(path)}), path
    assert asked == [], "the wardrive upload asked the file system about a device name"
    assert posted == []


class _Recorded:
    """What the app writes to its activity record."""

    def __init__(self):
        self.records = []

    def record(self, action, details):
        self.records.append((action, details))


@pytest.fixture
def here():
    """The app open to this computer alone, where the program run as Nmap may be chosen."""
    recorded = _Recorded()
    with _app(recorded) as app:
        made = _client(app)
        made.recorded = recorded
        yield made


@pytest.fixture
def nmap_looked_for(monkeypatch):
    """Record each lookup and report Nmap 7.95 without consulting the file system."""
    given = []

    def nmap(_service, configured):
        if not configured:
            return None
        given.append(configured)
        if not judged_on_this_computer(configured):
            raise OSError(5, "stand-in: the program is not looked for")
        return NmapInfo(configured, "7.95")

    monkeypatch.setattr(ReconService, "nmap", nmap)
    return given


def nmap_path_kept() -> str:
    return app_settings.load_settings().get("recon", {}).get("nmap_path", "")


NMAP_OFF_THIS_COMPUTER = {
    "a share": ("/" + BS + HOST + BS + "share" + BS + "nmap.exe", SHARE),
    "a device": ("C:" + BS + "x" + BS + "COM3" + BS + "nmap.exe", device("COM3")),
    # The path is answered before the name of its file.
    "a share, of a file named otherwise": ("/" + BS + HOST + BS + "share" + BS + "ncat.exe",
                                           SHARE),
}


@pytest.mark.parametrize("path, words", NMAP_OFF_THIS_COMPUTER.values(),
                         ids=NMAP_OFF_THIS_COMPUTER.keys())
def test_a_program_off_this_computer_is_never_looked_for_as_nmap(here, nmap_looked_for, path,
                                                                  words):
    answer = post(here, "/api/recon/engines/nmap", {"path": path})
    assert nmap_looked_for == [], "the finder of Nmap was handed a path off this computer"
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "invalid", "field": "path", "message": words}
    assert nmap_path_kept() == ""


@pytest.mark.parametrize("path, windows", [
    (r"C:\Program Files (x86)\Nmap\nmap.exe", True), ("/usr/bin/nmap", False)])
def test_a_program_on_this_computer_is_set_as_nmap_as_before(here, nmap_looked_for, monkeypatch,
                                                             path, windows):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", windows)
    answer = post(here, "/api/recon/engines/nmap", {"path": path})
    assert answer.status_code == 200, answer.get_json()
    assert answer.get_json()["nmap"] == {"available": True, "path": path, "version": "7.95"}
    assert nmap_looked_for == [path, path]
    assert nmap_path_kept() == path
    action, details = here.recorded.records[-1]
    assert (action, details["path"]) == ("recon_nmap_path", path)


QFLIPPER_CLI = "qflipper-cli-stand-in"


@pytest.fixture
def flipper_tool(monkeypatch):
    """A qFlipper-cli that is installed and never started: every command line built for it, and
    every one handed to the runner."""
    seen = SimpleNamespace(built=[], started=[])
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(QFLIPPER_CLI, None, "PATH"))
    for name in ("build_backup_argv", "build_restore_argv"):
        def building(*args, _real=getattr(qflipper_tool, name)):
            seen.built.append(args)
            return _real(*args)
        monkeypatch.setattr(qflipper_tool, name, building)

    def run(argv, _on_line, **_kwargs):
        seen.started.append(argv)
        if not judged_on_this_computer(argv[-1]):
            raise OSError(5, "stand-in: the tool is not started")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run)
    return seen


FOLDERS_OFF_THIS_COMPUTER = {
    "a share": (BS + BS + HOST + BS + "share" + BS + "backup", SHARE_FOLDER),
    "a device": ("C:" + BS + "backup" + BS + "COM3", device_folder("COM3")),
}


@pytest.mark.parametrize("op", ["backup", "restore"])
@pytest.mark.parametrize("path, words", FOLDERS_OFF_THIS_COMPUTER.values(),
                         ids=FOLDERS_OFF_THIS_COMPUTER.keys())
def test_a_flipper_folder_off_this_computer_is_never_handed_to_the_tool(
        refused, flipper_tool, op, path, words):
    answer = post(refused, "/api/qflipper/control",
                  {"op": op, "path": path, "confirm": op == "restore"})
    assert flipper_tool.started == [], "qFlipper-cli was handed a folder off this computer"
    assert flipper_tool.built == [], "a command line was built with a folder off this computer"
    assert (answer.status_code, answer.get_json()) == (400, {"error": words})


@pytest.mark.parametrize("op", ["backup", "restore"])
def test_a_flipper_folder_is_checked_after_the_tool_is_found(refused, monkeypatch, op):
    """The route's own refusals keep their order: with no qFlipper-cli, that is what is said."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(None, None, "PATH"))
    answer = post(refused, "/api/qflipper/control",
                  {"op": op, "path": FOLDERS_OFF_THIS_COMPUTER["a share"][0]})
    assert answer.status_code == 409
    assert "not installed" in answer.get_json()["error"]


@pytest.mark.parametrize("op", ["backup", "restore"])
def test_a_flipper_folder_on_this_computer_is_handed_to_the_tool_as_before(client, flipper_tool,
                                                                           op):
    folder = r"C:\Users\someone\flipper backup"
    answer = post(client, "/api/qflipper/control",
                  {"op": op, "path": folder, "confirm": op == "restore"})
    assert answer.status_code == 200, answer.get_json()
    assert (answer.get_json()["ok"], answer.get_json()["op"]) == (True, op)
    assert flipper_tool.started == [[QFLIPPER_CLI, "-d", "1", op, folder]]


#: Routes that pass a user path to the file system or a tool must validate it first. Exclude
#: names resolved in the app's own tables, such as backup names and catalog IDs.
ROUTES_THAT_TAKE_A_PATH = {
    "/api/crack/file": (lambda path: {"consent": True, "path": path}, False),
    "/api/crack/run": (lambda path: {"consent": True, "capture_key": "cap1", "wordlist": path},
                       False),
    "/api/wordlists/byo": (lambda path: {"path": path}, False),
    "/api/wordlists/byo/validate": (lambda path: {"paths": [path]}, False),
    "/api/settings": (lambda path: {"vault": {"dir": path}}, True),
    "/api/wardrive/upload": (lambda path: {"path": path}, False),
    "/api/recon/engines/nmap": (lambda path: {"path": path}, False),
    "/api/qflipper/control": (lambda path: {"op": "backup", "path": path}, True),
}
#: Routes can check directly or through the wordlist and vault helpers.
ASKS_THE_CHECK = ("local_paths.refusal(", "validate_wordlist(", "register_byo(",
                  "vault_dir_problem(")


def strings_in(body) -> list[str]:
    if isinstance(body, dict):
        return [s for value in body.values() for s in strings_in(value)]
    if isinstance(body, list):
        return [s for value in body for s in strings_in(value)]
    return [body] if isinstance(body, str) else []


@pytest.mark.parametrize("path", [BS + BS + HOST + BS + "share" + BS + "nmap.exe",
                                  "C:" + BS + "COM3" + BS + "nmap.exe"], ids=["share", "device"])
@pytest.mark.parametrize("route", sorted(ROUTES_THAT_TAKE_A_PATH))
def test_every_route_that_takes_a_path_asks_the_check_first(here, asked, nmap_looked_for,
                                                           flipper_tool, posted, route, path):
    body, folder = ROUTES_THAT_TAKE_A_PATH[route]
    answer = post(here, route, body(path))
    assert asked == [] and nmap_looked_for == [] and flipper_tool.started == []
    assert posted == []
    words = local_paths.refusal(path, folder=folder)
    if route == "/api/wordlists/byo/validate":
        # It answers which of the page's wordlists it keeps, and keeps none of these.
        assert answer.get_json() == {"valid": []}
    else:
        assert answer.status_code == 400
        assert [s for s in strings_in(answer.get_json()) if words in s], answer.get_json()


def test_the_list_of_routes_that_take_a_path_is_every_route_that_asks_the_check():
    """Check both directions to catch new routes and missing validation."""
    asking = set()
    for source in pathlib.Path(webapp.__file__).parent.glob("*.py"):
        text = source.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.FunctionDef):
                continue
            routes = [decorator.args[0].value for decorator in node.decorator_list
                      if isinstance(decorator, ast.Call)
                      and getattr(decorator.func, "attr", "") == "route"]
            if not routes:
                continue
            handler = ast.get_source_segment(text, node)
            if any(call in handler for call in ASKS_THE_CHECK):
                asking.update(routes)
    assert asking == set(ROUTES_THAT_TAKE_A_PATH)


def test_a_wardrive_file_on_this_computer_is_read_and_sent_whole(client, posted, tmp_path):
    survey = ordinary_file(tmp_path, "WigleWifi-1.6,appRelease=1.0\nMAC,SSID\n"
                                     "aa:bb:cc:dd:ee:ff,Café Ω\n")
    for path in spelled_both_ways(survey):
        posted.clear()
        answer = post(client, "/api/wardrive/upload", {"path": path})
        assert answer.status_code == 200, answer.get_json()
        assert answer.get_json()["transid"] == "stand-in"
        assert len(posted) == 1 and survey.read_bytes() in posted[0]
        assert f'filename="{ORDINARY[2]}"'.encode() in posted[0]


#: Linux and macOS allow ordinary files and folders with Windows device names.
ELSEWHERE = ["/home/user/aux/words.txt", "/home/user/con/list.txt", "/home/user/lists/nul.txt",
             "/srv/prn/wigle.csv", "/home/user/com3/a.csv", "/opt/lists/aux.txt",
             "/home/user/con.d/list.txt", "/home/user/lpt1.log"]
SURVEY = b"WigleWifi-1.6,appRelease=1.0\nMAC,SSID\naa:bb:cc:dd:ee:ff,Home\n"


def test_a_device_name_of_windows_is_an_ordinary_name_elsewhere(elsewhere):
    for folder in (False, True):
        answers, asked = refused_without_asking(ELSEWHERE, folder=folder)
        assert asked == []
        assert dict(zip(ELSEWHERE, answers)) == dict.fromkeys(ELSEWHERE), f"folder={folder}"


def test_no_word_about_windows_is_said_elsewhere(elsewhere):
    paths = [row[0] for row in TABLE] + ELSEWHERE + list(drawn_paths(5, 3000))
    for folder in (False, True):
        answers, asked = refused_without_asking(paths, folder=folder)
        assert asked == []
        assert [(p, a) for p, a in zip(paths, answers) if a and "Windows" in a] == []
        # What is refused there is still said.
        assert {NOT_FULL_FOLDER if folder else NOT_FULL,
                PREFIX_FOLDER if folder else PREFIX,
                SHARE_FOLDER if folder else SHARE} <= set(answers)


@pytest.mark.parametrize("name, windows", [("nt", True), ("posix", False)])
def test_the_module_asks_the_system_whether_it_is_windows(name, windows):
    """Load the module under each os.name to test the platform check that other cases
    stub out.
    """
    loaded = {"__name__": f"local_paths_on_{name}"}
    code = compile(pathlib.Path(local_paths.__file__).read_text(encoding="utf-8"),
                   local_paths.__file__, "exec")
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, "os", SimpleNamespace(name=name))
        exec(code, loaded)
    assert loaded["ON_WINDOWS"] is windows
    said = loaded["refusal"]("/home/user/aux/words.txt")
    assert said == (NO_DRIVE if windows else None)
    said = loaded["refusal"]("C:/home/user/aux/words.txt")
    assert said == (device("aux") if windows else None)
    assert loaded["refusal"]("//" + HOST + "/share/a.txt") == SHARE


@pytest.fixture
def found(monkeypatch, elsewhere):
    """Simulate ELSEWHERE paths as folders or files containing SURVEY. Record their
    lookups and pass unrelated paths through.
    """
    seen = []
    there = {(os.path, "isfile"): lambda: True, (os.path, "getsize"): lambda: len(SURVEY),
             (builtins, "open"): lambda: io.BytesIO(SURVEY)}

    def one_of_them(path) -> bool:
        return isinstance(path, (str, os.PathLike)) and os.fspath(path) in ELSEWHERE

    def standing_in(owner, name):
        real = getattr(owner, name)

        def call(path, *args, **kwargs):
            if not one_of_them(path):
                return real(path, *args, **kwargs)
            seen.append(("os." + name if owner is os else name, os.fspath(path)))
            if (owner, name) not in there:
                raise OSError(5, "stand-in: not asked")
            return there[owner, name]()
        return call

    for owner, name in [*ASKED_THROUGH, (os.path, "getsize")]:
        monkeypatch.setattr(owner, name, standing_in(owner, name))
    real_temporary_file = tempfile.TemporaryFile

    def temporary_file(*args, dir=None, **kwargs):
        if not one_of_them(dir):
            return real_temporary_file(*args, dir=dir, **kwargs)
        seen.append(("TemporaryFile", os.fspath(dir)))
        return io.BytesIO()

    monkeypatch.setattr(tempfile, "TemporaryFile", temporary_file)
    return seen


@pytest.mark.parametrize("route", sorted(WORDLIST_ROUTES))
def test_a_wordlist_with_a_device_name_of_windows_is_taken_elsewhere(
        client, found, monkeypatch, route):
    monkeypatch.setattr(crack_pipeline, "hashline_from_capture", lambda _rec: "")
    for path in ELSEWHERE:
        found.clear()
        answer = post(client, *WORDLIST_ROUTES[route](path))
        if route == "byo":
            assert (answer.status_code, answer.get_json()) == (200, {"ok": True, "path": path})
        else:
            # Past the wordlist: the capture's line is what stops this run.
            assert answer.get_json()["error"].startswith(
                "This capture has nothing this app can crack"), path
        assert found == [("isfile", path), ("getsize", path)]


def test_a_vault_folder_with_a_device_name_of_windows_is_made_elsewhere(
        client, found, monkeypatch):
    class Folder(pathlib.PurePosixPath):
        """A folder of that system, made by the stand-in."""

        def expanduser(self):
            return self

        def mkdir(self, *_args, **_kwargs):
            found.append(("mkdir", str(self)))

    monkeypatch.setattr(firmware_vault, "Path", Folder)
    for folder in ELSEWHERE:
        found.clear()
        answer = vault_answer(client, folder)
        assert answer.status_code == 200, answer.get_json()
        assert app_settings.load_settings()["vault"]["dir"] == folder
        assert found == [("mkdir", folder), ("TemporaryFile", folder)]


def test_a_wardrive_file_with_a_device_name_of_windows_is_sent_elsewhere(client, found, posted):
    for path in ELSEWHERE:
        found.clear()
        posted.clear()
        answer = post(client, "/api/wardrive/upload", {"path": path})
        assert answer.status_code == 200, answer.get_json()
        assert found == [("isfile", path), ("open", path)]
        assert len(posted) == 1 and SURVEY in posted[0]
        assert f'filename="{path.rsplit("/", 1)[1]}"'.encode() in posted[0]
