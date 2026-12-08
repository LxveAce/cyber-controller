"""Requests must name a full path on a local drive. Even a Windows metadata lookup can
connect to a remote host with the user's credentials or open a device. Fakes intercept every
such lookup, including COM3 and LPT1. No share names a real host.
"""
from __future__ import annotations

import builtins
import ntpath
import os
import random
import re

import pytest

from src.core import local_paths

BS = "\\"
HOST = "host.invalid"

SHARE = "That path is on another computer. Copy the file to this computer and give its full path."
SHARE_FOLDER = ("That folder is on another computer. "
                "Give the full path of a folder on this computer.")
PREFIX = (r"A path that starts with \\.\, \\?\ or \??\ is not taken here. "
          "Give the full path of a file on this computer.")
PREFIX_FOLDER = (r"A path that starts with \\.\, \\?\ or \??\ is not taken here. "
                 "Give the full path of a folder on this computer.")
NOT_FULL = "Give the full path of a file on this computer."
NOT_FULL_FOLDER = "Give the full path of a folder on this computer."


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
    (BS + "words.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("C:words.txt", NOT_FULL, NOT_FULL_FOLDER),
    ("C:a.csv", NOT_FULL, NOT_FULL_FOLDER),
    ("", NOT_FULL, NOT_FULL_FOLDER),
    ("COM3", NOT_FULL, NOT_FULL_FOLDER),
    ("CONIN$", NOT_FULL, NOT_FULL_FOLDER),
    ("1:" + BS + "a.txt", NOT_FULL, NOT_FULL_FOLDER),
    # a device name in the path
    ("C:" + BS + "x" + BS + "COM3", device("COM3"), device_folder("COM3")),
    ("C:" + BS + "x" + BS + "nul.txt", device("nul.txt"), device_folder("nul.txt")),
    ("C:/x/LPT1", device("LPT1"), device_folder("LPT1")),
    ("C:" + BS + "x" + BS + "CONIN$", device("CONIN$"), device_folder("CONIN$")),
    ("C:" + BS + "x" + BS + "com3 .log", device("com3 .log"), device_folder("com3 .log")),
    ("C:/x/com3.txt", device("com3.txt"), device_folder("com3.txt")),
    ("C:/x/COM3:", device("COM3:"), device_folder("COM3:")),
    ("C:/x/a.txt:COM3", device("a.txt:COM3"), device_folder("a.txt:COM3")),
    ("C:/x/COM3/. ", device("COM3"), device_folder("COM3")),
    ("C:/x/COM3/..", device("COM3"), device_folder("COM3")),
    ("C:" + BS + "COM3" + BS + "list.txt", device("COM3"), device_folder("COM3")),
    ("/home/me/NUL", device("NUL"), device_folder("NUL")),
    ("/./COM3", device("COM3"), device_folder("COM3")),
    # on a drive of this computer
    ("C:" + BS + "Users" + BS + "me" + BS + "list.txt", None, None),
    ("C:/Users/me/list.txt", None, None),
    ("Z:" + BS + "lists" + BS + "list.txt", None, None),
    ("/home/me/list.txt", None, None),
    ("C:" + BS + "x" + BS + "COM10.txt", None, None),
    ("C:" + BS + "a.csv", None, None),
    ("C:/a.csv", None, None),
    ("C:/a.csv:stream", None, None),
    ("C:" + BS + "Users" + BS + "Zoë Ångström" + BS + "Wörter Ελληνικά 単語" + BS + "list.txt",
     None, None),
    ("D:/Données de Zoë/listes à mots/lista ñ.txt", None, None),
]


@pytest.mark.parametrize("path, words, folder_words", TABLE, ids=[repr(r[0]) for r in TABLE])
def test_each_spelling_is_answered_from_its_text_alone(path, words, folder_words):
    (answer,), asked = refused_without_asking([path])
    assert asked == [], f"{path!r} was asked of the file system: {asked}"
    assert answer == words
    (answer,), asked = refused_without_asking([path], folder=True)
    assert asked == []
    assert answer == folder_words


# -- the one check, against a judge written apart from it ---------------------------------------

#: Every name Windows keeps for a device (Microsoft, "Naming Files, Paths, and Namespaces"),
#: typed here and not taken from the module the test holds.
DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                *(f"{port}{n}" for port in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3")}


def judged_on_this_computer(path: str) -> bool:
    """Whether *path* names a place on a drive of this computer and no device, by a rule that
    leans to "no": a drive must be one ASCII letter and a colon, and a part names a device when
    any piece of it between colons, up to its first dot, with blanks and dots at its end taken
    off, is a device name. Windows reads only the last part so, and only after it has taken
    the blanks and dots off the end of the path and read its "." and ".." parts. Reading every
    part covers each order in which it may do that."""
    text = path.replace("/", BS)
    if text.startswith(BS + BS) or text.startswith(BS + "??" + BS):
        return False
    drive, _rest = ntpath.splitdrive(text)
    if drive and not (len(drive) == 2 and drive[1] == ":" and drive[0].isascii()
                      and drive[0].isalpha()):
        return False
    for part in text.split(BS):
        for piece in part.rstrip(" .").split(":"):
            if piece.split(".", 1)[0].rstrip(" ").upper() in DEVICE_NAMES:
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
    wrongly_taken = [p for p in taken if not judged_on_this_computer(p)]
    assert wrongly_taken == []
    # The draw reaches both sides: paths it takes, and paths each kind of words refuses.
    assert len(taken) > 50
    said = {re.sub(r"^.* is the name of a device", "device", a) for a in answers if a}
    assert {SHARE, PREFIX, NOT_FULL} <= said and any(s.startswith("device") for s in said)
