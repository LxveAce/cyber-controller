"""What a report takes out of a text: ``src.core.redaction``.

Every name, secret, address and place here is made up for the test. Nothing of the machine the
tests run on is written into one: where a test needs a home folder, a user or a computer, it
hands them in, or stands in for the function that gives them.
"""

from __future__ import annotations

import getpass
import os
import platform
import re
import socket
from collections import Counter

import pytest

from src.core import redaction
from src.core.redaction import Known, Redacted, redact


def _here(monkeypatch, *, home, environment, login, node, hostname):
    monkeypatch.setattr(os.path, "expanduser", lambda path: home if path == "~" else path)
    for name in ("USERPROFILE", "HOME", "USERNAME", "USER"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(getpass, "getuser", lambda: login)
    monkeypatch.setattr(platform, "node", lambda: node)
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    return Known.here()


def test_here_reads_the_home_folder_the_user_and_the_computer(monkeypatch):
    known = _here(monkeypatch, home="C:\\Users\\Robin",
                  environment={"USERPROFILE": "D:\\Profiles\\rob", "HOME": "C:\\Users\\Robin",
                               "USERNAME": "rbn", "USER": "robin.q"},
                  login="Robin", node="ROBIN-DESK", hostname="robin-desk.example")
    assert {"C:\\Users\\Robin", "D:\\Profiles\\rob"} <= set(known.homes)
    assert {"Robin", "rbn", "robin.q", "rob"} <= set(known.user_names)
    assert {"ROBIN-DESK", "robin-desk.example", "robin-desk"} <= set(known.computer_names)
    assert known.secrets == known.network_names == known.device_names == known.ports == ()


def test_here_leaves_out_what_names_no_folder_below_a_root(monkeypatch):
    known = _here(monkeypatch, home="~", environment={"USERPROFILE": "C:\\", "HOME": "/"},
                  login="", node="", hostname="")
    assert known.homes == ()
    assert known.user_names == known.computer_names == ()


def test_here_keeps_a_home_folder_one_below_the_root(monkeypatch):
    known = _here(monkeypatch, home="/root", environment={}, login="root", node="box",
                  hostname="box")
    assert "/root" in known.homes


def test_here_reads_on_when_the_system_knows_no_login(monkeypatch):
    def no_login():
        raise KeyError("no entry for this user id")

    monkeypatch.setattr(getpass, "getuser", no_login)
    monkeypatch.setattr(os.path, "expanduser", lambda path: "/home/quill")
    for name in ("USERPROFILE", "HOME", "USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USERNAME", "quill")
    monkeypatch.setattr(platform, "node", lambda: "box")
    monkeypatch.setattr(socket, "gethostname", lambda: "box")
    assert "quill" in Known.here().user_names


def test_redact_reads_nothing_of_the_host(monkeypatch):
    def host(*_args):
        raise AssertionError("redact read the host")

    for module, name in ((os.path, "expanduser"), (getpass, "getuser"), (platform, "node"),
                         (socket, "gethostname"), (os.path, "realpath")):
        monkeypatch.setattr(module, name, host)
    monkeypatch.setattr(os, "environ", {})
    done = redact("nothing private in this line", Known())
    assert done == Redacted("nothing private in this line", {}, {}, ())


def test_a_text_with_nothing_to_take_out_comes_back_whole():
    text = "flash done: 4 regions written and verified\n"
    assert redact(text, Known()).text == text
    assert redact("", Known()).text == ""
    assert redaction.redact(text, Known()).removed == {}


#: A mark in a text: its kind, from ``<kind>`` or ``<port-N>``, and ``~`` for the home folder.
_MARK = re.compile(r"<(?P<kind>[a-z]+(?:-[a-z]+)*?)(?:-\d+)?>|(?P<home>~)")
GH_TOKEN = "ghp_" + "Zq7" * 9


def marks_in(text: str) -> dict[str, int]:
    return dict(Counter("home" if found["home"] else found["kind"]
                        for found in _MARK.finditer(text)))


def check(text: str, known: Known, out: str, counts: dict[str, int]) -> Redacted:
    done = redact(text, known)
    assert done.text == out
    assert done.removed == counts
    assert marks_in(done.text) == counts
    return done


@pytest.mark.parametrize("text, out, counts", [
    (f"auth with {GH_TOKEN} failed", "auth with <github-token> failed", {"github-token": 1}),
    ("github_pat_" + "x1" * 15, "<github-token>", {"github-token": 1}),
    ("Authorization: Bearer eyJ0.eyJz.c2ln", "Authorization: <secret>", {"secret": 1}),
    ("write to dana.ortiz@example.org now", "write to <email> now", {"email": 1}),
    ("token=abc123 sent", "token=<secret> sent", {"secret": 1}),
    ("ap AA:BB:CC:0D:0E:0F and a0-b1-c2-d3-e4-f5", "ap <mac> and <mac>", {"mac": 2}),
])
def test_each_kind_has_its_own_mark_and_is_counted(text, out, counts):
    check(text, Known(), out, counts)


NETWORK = Known(network_names=("Lantern Cove",))
#: A token of the form WiGLE hands out for its API, made up: base64 of a name and a key.
WIGLE = "QUlEMDAwZmFrZTEyMzQ6MDAwZmFrZWtleTk4NzY="
SECRETS = Known(secrets=(WIGLE, GH_TOKEN))


@pytest.mark.parametrize("text, out, counts", [
    ("joined Lantern Cove at -61 dBm", "joined <network-name> at -61 dBm", {"network-name": 1}),
    ("ssid -a -n Lantern Cove", "ssid -a -n <network-name>", {"network-name": 1}),
    ("LANTERN COVE and lantern cove", "<network-name> and <network-name>",
     {"network-name": 2}),
    ('{"ssid":"Lantern Cove"}', '{"ssid":"<network-name>"}', {"network-name": 1}),
    ("Lantern Coves and xLantern Cove stay", "Lantern Coves and xLantern Cove stay", {}),
])
def test_a_network_name_handed_in_is_taken_out_where_it_stands_as_a_name(text, out, counts):
    check(text, NETWORK, out, counts)


@pytest.mark.parametrize("text, out, counts", [
    (f"Authorization: Basic {WIGLE}", "Authorization: Basic <secret>", {"secret": 1}),
    (f'{{"wigle":"{WIGLE}","gh":"{GH_TOKEN}"}}', '{"wigle":"<secret>","gh":"<secret>"}',
     {"secret": 2}),
    (f"x{WIGLE}y and {GH_TOKEN}s", "x<secret>y and <secret>s", {"secret": 2}),
])
def test_a_secret_handed_in_is_taken_out_wherever_it_stands(text, out, counts):
    check(text, SECRETS, out, counts)


def test_each_name_handed_in_is_marked_by_its_kind():
    known = Known(user_names=("quill",), computer_names=("QUILL-DESK",),
                  network_names=("Lantern Cove",), device_names=("Tide Gauge",))
    check("quill on quill-desk saw Lantern Cove from tide gauge", known,
          "<user> on <computer> saw <network-name> from <device-name>",
          {"user": 1, "computer": 1, "network-name": 1, "device-name": 1})


def test_a_longer_value_goes_first_so_a_name_inside_it_is_not_cut_in_two():
    known = Known(device_names=("Harbor",), network_names=("Harbor Light 5G",),
                  secrets=("pass", "passage-key"))
    check("Harbor Light 5G near Harbor", known, "<network-name> near <device-name>",
          {"network-name": 1, "device-name": 1})
    check("passage-key then pass", known, "<secret> then <secret>", {"secret": 2})


def test_a_value_under_its_limit_is_not_looked_for_and_is_counted():
    known = Known(user_names=("qd", "Robin"), network_names=("ab",), secrets=("xyz", "wxyz"),
                  device_names=("",))
    done = check("qd and ab and xyz and wxyz and Robin", known,
                 "qd and ab and xyz and <secret> and <user>", {"secret": 1, "user": 1})
    assert done.not_looked_for == {"user": 1, "network-name": 1, "secret": 1}


def test_values_past_the_most_that_are_looked_for_are_counted():
    names = tuple(f"Cove {number:04}" for number in range(redaction.MOST_VALUES + 1))
    done = redact(f"{names[0]} and {names[-2]} and {names[-1]}", Known(network_names=names))
    assert done.text == f"<network-name> and <network-name> and {names[-1]}"
    assert done.not_looked_for == {"network-name": 1}


def test_a_value_handed_in_twice_is_looked_for_once():
    done = redact("Lantern Cove", Known(network_names=("Lantern Cove", "lantern cove"),
                                        device_names=("LANTERN COVE",)))
    assert (done.text, done.removed, done.not_looked_for) == (
        "<network-name>", {"network-name": 1}, {})


def test_a_name_is_found_after_a_letter_that_is_longer_in_small_letters():
    known = Known(network_names=("Çay İstasyonu",), device_names=("Kite",))
    check("İİ joined ÇAY İSTASYONU with kite", known, "İİ joined <network-name> with <device-name>",
          {"network-name": 1, "device-name": 1})


@pytest.mark.parametrize("text, known, out, counts", [
    ("token=abc", Known(network_names=("secret",)), "token=<secret>", {"secret": 1}),
    ("mail dana@example.org", Known(device_names=("email",)), "mail <email>", {"email": 1}),
    ("token=k3y-9", Known(secrets=("k3y-9",)), "token=<secret>", {"secret": 1}),
    ("ping cove@example.org", Known(network_names=("cove",)), "ping <email>", {"email": 1}),
])
def test_a_mark_is_never_matched_again(text, known, out, counts):
    check(text, known, out, counts)
