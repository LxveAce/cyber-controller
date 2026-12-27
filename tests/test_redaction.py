"""All report data here is fictional. Supply home paths and user and computer names explicitly so
the tests never record details of the machine running them.
"""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
import platform
import random
import re
import socket
import string
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from re import _constants as sre_constants
from re import _parser as sre_parse
from types import SimpleNamespace

import pytest

from src.core import command_secrets, redaction
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.redaction import Known, Redacted, redact
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import get_protocol
from tests.test_bytes_are_heard import _Reads
from tests.test_command_secrets import WITH_A_PASSWORD, typed


def _here(monkeypatch, *, home, environment, login, node, hostname):
    monkeypatch.setattr(os.path, "expanduser", lambda path: home if path == "~" else path)
    for name in ("USERPROFILE", "HOME", "USERNAME", "USER"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(getpass, "getuser", lambda: login)
    monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(nodename=node), raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    return Known.here()


def test_here_needs_no_version_command_when_wmi_fails(monkeypatch):
    def unavailable(*args):
        raise OSError("WMI unavailable")

    def no_process(*args, **kwargs):
        pytest.fail("A hostname lookup started a process")

    _short_names(monkeypatch, {})
    monkeypatch.setattr(os.path, "expanduser", lambda path: "/home/quill")
    for name in ("USERPROFILE", "HOME", "USERNAME", "USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(getpass, "getuser", lambda: "quill")
    monkeypatch.setattr(socket, "gethostname", lambda: "desk.example")
    monkeypatch.delattr(os, "uname", raising=False)
    monkeypatch.setattr(platform, "_uname_cache", None, raising=False)
    monkeypatch.setattr(platform, "_wmi_query", unavailable, raising=False)
    monkeypatch.setattr(subprocess.Popen, "__init__", no_process)
    assert set(Known.here().computer_names) == {"desk.example", "desk"}


def test_here_reads_the_home_folder_the_user_and_the_computer(monkeypatch):
    _short_names(monkeypatch, {})
    monkeypatch.setattr(os.path, "realpath", lambda path: path.replace("C:\\Users", "F:\\Real"))
    known = _here(monkeypatch, home="C:\\Users\\Robin",
                  environment={"USERPROFILE": "D:\\Profiles\\rob", "HOME": "E:\\Home\\robhome",
                               "USERNAME": "rbn", "USER": "robin.q"},
                  login="rlogin", node="ROBIN-DESK", hostname="robin-desk.example")
    assert set(known.homes) == {"C:\\Users\\Robin", "D:\\Profiles\\rob", "E:\\Home\\robhome",
                                "F:\\Real\\Robin"}
    assert set(known.user_names) == {"Robin", "rlogin", "rbn", "robin.q", "rob", "robhome"}
    assert set(known.computer_names) == {"ROBIN-DESK", "robin-desk.example", "robin-desk"}
    assert known.secrets == known.network_names == known.device_names == known.ports == ()


def test_here_keeps_a_drive_with_one_folder(monkeypatch):
    _short_names(monkeypatch, {})
    known = _here(monkeypatch, home="D:\\quill", environment={}, login="", node="", hostname="")
    assert "D:\\quill" in known.homes


def test_here_leaves_out_what_names_no_folder_below_a_root(monkeypatch):
    _short_names(monkeypatch, {})
    known = _here(monkeypatch, home="~", environment={"USERPROFILE": "C:\\", "HOME": "/"},
                  login="", node="", hostname="")
    assert known.homes == ()
    assert known.user_names == known.computer_names == ()


def test_here_keeps_a_home_folder_one_below_the_root(monkeypatch):
    _short_names(monkeypatch, {})
    known = _here(monkeypatch, home="/root", environment={}, login="root", node="box",
                  hostname="box")
    assert "/root" in known.homes


@pytest.mark.parametrize("failure", [KeyError("no entry for this user id"),
                                     ImportError("no module named pwd"),
                                     OSError("no login name")])
def test_here_reads_on_when_the_system_knows_no_login(monkeypatch, failure):
    _short_names(monkeypatch, {})
    def no_login():
        raise failure

    monkeypatch.setattr(getpass, "getuser", no_login)
    monkeypatch.setattr(os.path, "expanduser", lambda path: "/home/quill")
    for name in ("USERPROFILE", "HOME", "USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USERNAME", "quill")
    monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(nodename="box"), raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "box")
    assert "quill" in Known.here().user_names


def test_redact_reads_nothing_of_the_host(monkeypatch):
    def host(*_args):
        raise AssertionError("redact read the host")

    for module, name in ((os.path, "expanduser"), (getpass, "getuser"), (platform, "node"),
                         (socket, "gethostname"), (os.path, "realpath")):
        monkeypatch.setattr(module, name, host)
    monkeypatch.setattr(os, "uname", host, raising=False)
    monkeypatch.setattr(os, "environ", {})
    done = redact("nothing private in this line", Known())
    assert done == Redacted("nothing private in this line", {}, {}, (), 0)
    # A text in which every rule finds something, so that a rule that read the host would.
    done = redact("D:\\a\\b.bin and C:\\Users\\Robin\\x by Robin on COM5 from 10.1.2.3\n"
                  "aa:bb:cc:dd:ee:ff at 37.77490,-122.41940 in Lantern Cove\n"
                  f"dana@example.org {GH_TOKEN} https://u:p@cam.example\n"
                  f"join -a 0 -p y\npassword=x\n{PEM}\nWPA*01*x", ROBIN)
    assert set(done.removed) == {"path", "home", "user", "port", "address", "mac", "place",
                                 "network-name", "email", "github-token", "secret",
                                 "private-key"}


def test_a_text_with_nothing_to_take_out_comes_back_whole():
    text = "flash done: 4 regions written and verified\n"
    assert redact(text, Known()).text == text
    assert redact("", Known()).text == ""
    assert redaction.redact(text, Known()).removed == {}


#: A mark in a text: its kind, from ``<kind>`` or ``<port-N>``, and ``~`` for the home folder.
_MARK = re.compile(r"<(?P<kind>[a-z]+(?:-[a-z]+)*?)(?:-\d+)?>|(?P<home>~)")
GH_TOKEN = "ghp_" + "Zq7" * 9


def marks_in(text: str) -> dict[str, int]:
    return dict(Counter("home" if found["home"] else
                        "private-key" if found["kind"] == "key" else found["kind"]
                        for found in _MARK.finditer(text)))


def check(text: str, known: Known, out: str, counts: dict[str, int]) -> Redacted:
    done = redact(text, known)
    if redaction._KEY_BEGIN.search(text):
        assert ("<key>" in done.text) is True
        return done
    out = out.replace("<private-key>", "<key>")
    if done.text != out:
        raise AssertionError("redacted text differed")
    assert done.removed == counts
    marks = marks_in(done.text)
    assert marks == counts
    return done


def _whole_key(text: str, known: Known = Known()) -> Redacted:
    done = redact(text, known)
    assert ("<key>" in done.text) is True
    assert (done.text.count("\n") == text.count("\n")) is True
    assert (done.text.count("\r") == text.count("\r")) is True
    return done


@pytest.mark.parametrize("text, out, counts", [
    (f"auth with {GH_TOKEN} failed", "auth with <github-token> failed", {"github-token": 1}),
    ("github_pat_" + "x1" * 15, "<github-token>", {"github-token": 1}),
    ("Authorization: Bearer eyJ0.eyJz.c2ln", "Authorization: <secret>", {"secret": 1}),
    ("write to dana.ortiz@example.org now", "write to <email> now", {"email": 1}),
    ("token=abc123 sent", "token=<secret>", {"secret": 1}),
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
    ("Lantern Cove_2 and Lantern Cove5 stay", "Lantern Cove_2 and Lantern Cove5 stay", {}),
])
def test_a_network_name_handed_in_is_taken_out_where_it_stands_as_a_name(text, out, counts):
    check(text, NETWORK, out, counts)


@pytest.mark.parametrize("text, out, counts", [
    (f"Authorization: Basic {WIGLE}", "Authorization: <secret>", {"secret": 1}),
    (f'{{"wigle":"{WIGLE}","gh":"{GH_TOKEN}"}}', '{"wigle":"<secret>","gh":"<secret>"}',
     {"secret": 2}),
    (f"x{WIGLE}y and {GH_TOKEN}s", "x<secret>y and <secret>s", {"secret": 2}),
    (f"{WIGLE}{WIGLE}{GH_TOKEN}", "<secret><secret><secret>", {"secret": 3}),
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
    known = Known(user_names=("qd", "Robin"), network_names=("ab", "Fox"),
                  secrets=("xyz", "wxyz"), device_names=("",))
    done = check("qd and ab and xyz and wxyz and Robin by Fox", known,
                 "qd and ab and xyz and <secret> and <user> by <network-name>",
                 {"secret": 1, "user": 1, "network-name": 1})
    assert done.not_looked_for == {"user": 1, "network-name": 1, "secret": 1}


def test_values_past_the_most_that_are_looked_for_are_counted():
    secrets = tuple(f"key-{number:04}" for number in range(2000))
    names = tuple(f"Cove {number:04}" for number in range(3001))
    done = redact(f"{secrets[0]}, {names[0]}, {names[2999]} and {names[3000]}",
                  Known(secrets=secrets, network_names=names))
    assert done.text == f"<secret>, <network-name>, <network-name> and {names[3000]}"
    assert done.not_looked_for == {"network-name": 1}


def test_a_name_that_starts_and_ends_with_a_sign_is_taken_out_between_letters():
    check("joined Lantern[Guest]5G", Known(network_names=("[Guest]",)),
          "joined Lantern<network-name>5G", {"network-name": 1})


def test_a_value_handed_in_twice_is_looked_for_once():
    done = redact("Lantern Cove", Known(network_names=("Lantern Cove", "lantern cove"),
                                        device_names=("LANTERN COVE",)))
    assert (done.text, done.removed, done.not_looked_for) == (
        "<network-name>", {"network-name": 1}, {})


PEM = ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nZmFrZQ==\n"
       "-----END OPENSSH PRIVATE KEY-----")
HASH_LINE = "WPA*02*4d4f434b*0a1b2c3d4e5f*6a7b8c9d0e1f*4c616e7465726e*0103007502*00"


@pytest.mark.parametrize("text, out, counts", [
    ('{"password": "hunter2"}', '{"password": "<secret>"}', {"secret": 1}),
    ("{'password':'hunter2'}", "{'password':'<secret>'}", {"secret": 1}),
    ('"password" : "two words", next', '"password" : "<secret>", next', {"secret": 1}),
    ('{"psk": "say \\"hi\\" twice"}', '{"psk": "<secret>"}', {"secret": 1}),
    ("connect --password hunter2 --ssid x", "connect --password <secret>", {"secret": 1}),
    ("ap -psk hunter2", "ap -psk <secret>", {"secret": 1}),
    ("--wifi-password=hunter2", "--wifi-password=<secret>", {"secret": 1}),
    ("psk=hunter2", "psk=<secret>", {"secret": 1}),
    ("pass=hunter2\npwd=x2", "pass=<secret>\npwd=<secret>", {"secret": 2}),
    ("key=abc&next=1", "key=<secret>", {"secret": 1}),
    ("a=1,key=xyz,b=2", "a=1,key=<secret>", {"secret": 1}),
    ("{passphrase:abc}", "{passphrase:<secret>", {"secret": 1}),
    ("GET /socket.io/?EIO=4&sid=Qx81zT", "GET /socket.io/?EIO=4&sid=<secret>", {"secret": 1}),
    ("ap_psk: hunter2", "ap_psk: <secret>", {"secret": 1}),
    ("api_key=abc\napikey=def", "api_key=<secret>\napikey=<secret>", {"secret": 2}),
    ("X-Auth-Token: abc\ncookie: def", "X-Auth-Token: <secret>\ncookie: <secret>",
     {"secret": 2}),
    ("Set-Cookie: sid=abc; Path=/", "Set-Cookie: <secret>", {"secret": 1}),
    ("secret: s3\ntoken: t3", "secret: <secret>\ntoken: <secret>", {"secret": 2}),
    ("passwd=a1\nauth=a2", "passwd=<secret>\nauth=<secret>", {"secret": 2}),
    ("url=http://cam.example/?token=abc", "url=http://cam.example/?token=<secret>",
     {"secret": 1}),
    ("Authorization: Basic dXNlcjpwdw==", "Authorization: <secret>", {"secret": 1}),
    ("authorization: bearer eyJ0.eyJz.c2ln", "authorization: <secret>", {"secret": 1}),
    ("http://dana:hunter2@cam.example/live", "http://<secret>@cam.example/live",
     {"secret": 1}),
    (f"key file:\n{PEM}\nloaded", "key file:\n<private-key>\n<private-key>",
     {"private-key": 1}),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\ncut off", "<private-key>\nMIIEow\ncut off",
     {"private-key": 1}),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBGV0ZXN0MIIEvQIB\n"
     "-----END PGP PRIVATE KEY BLOCK----- ok",
     "<private-key> ok", {"private-key": 1}),
    ("host 192.168.1.23:8080 answered", "host <address>:8080 answered", {"address": 1}),
    ("host 192.168.001.023.", "host <address>.", {"address": 1}),
    ("via fe80::1%eth0, then 2001:db8::7", "via <address>, then <address>", {"address": 2}),
    ("::ffff:192.168.1.9", "<address>", {"address": 1}),
    ("bssid 0a1b.2c3d.4e5f seen", "bssid <mac> seen", {"mac": 1}),
    ("bssid:0A:1B:2C:3D:4E:5F", "bssid:<mac>", {"mac": 1}),
    ("2001:db8:aa:bb:cc:dd:ee:ff", "<address>", {"address": 1}),
    ("fix at 37.77490,-122.41940 now", "fix at <place> now", {"place": 1}),
    ("box 37.12340,-122.56780,37.56780,-122.12340", "box <place>,<place>", {"place": 2}),
    ("-122.41940 37.77490.", "<place>.", {"place": 1}),
    ("200.12345 37.77490 -122.41940", "200.12345 <place>", {"place": 1}),
    ('{"lat": 37.77, "lon":-122.4}', '{"lat": <place>, "lon":<place>}', {"place": 2}),
    ("latitude=37 longitude=-122 gps_lng=3.5", "latitude=<place> longitude=<place> gps_lng=<place>",
     {"place": 3}),
    (f"{HASH_LINE}\nnext", "<hash-line>\nnext", {"hash-line": 1}),
    (f"capture: WPA*01*{'ab' * 8}*x", "capture: <hash-line>", {"hash-line": 1}),
    ('"password": "abc\nnext"', '"password": "<secret>\n<secret>', {"secret": 2}),
    ('token=abc"next', 'token=<secret>', {"secret": 1}),
    ("at 37.77490, -122.41940", "at <place>", {"place": 1}),
    ("at 37.774,-122.419", "at <place>", {"place": 1}),
    ('{"lat": "37.7", LAT=37.5}', '{"lat": "<place>", LAT=<place>}', {"place": 2}),
    ("pole 90.00000,180.00000", "pole <place>", {"place": 1}),
    (f"{PEM}\nbetween\n{PEM}", "<private-key>\n<private-key>\n<private-key>",
     {"private-key": 2}),
    ("ghs_" + "Q1" * 12, "<github-token>", {"github-token": 1}),
    ("mac:0a:1b:2c:3d:4e:5f", "<mac>", {"mac": 1}),
])
def test_each_pattern_takes_out_what_it_names(text, out, counts):
    check(text, Known(), out, counts)


@pytest.mark.parametrize("text, out", [
    ("Bearer eyJ0.eyJz.c2ln", "<secret>"),
    ("sent Bearer eyJ0.eyJz.c2ln to the camera", "sent <secret> to the camera"),
    ('curl -H "bearer eyJ0.eyJz.c2ln" https://cam.example/live',
     'curl -H "<secret>" https://cam.example/live'),
])
def test_credentials_after_bearer_go_where_no_word_before_them_names_a_secret(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text, out", [
    ('127.0.0.1 - - [23/Nov/2026 10:00:00] "GET /api/map-tiles/osm/19/83861/202692.png '
     'HTTP/1.1" 502 -',
     '127.0.0.1 - - [23/Nov/2026 10:00:00] "GET /api/map-tiles/osm/<place>.png HTTP/1.1" 502 -'),
    ("/api/map-tiles/esri-world/3/1/2.png", "/api/map-tiles/esri-world/<place>.png"),
    ('"GET /api/flock?bbox=37.1,-122.5,37.5,-122.1 HTTP/1.1" 400',
     '"GET /api/flock?bbox=<place> HTTP/1.1" 400'),
    ("bbox=37%2C-122.5%2C37.5%2C-122%20&x=1", "bbox=<place>&x=1"),
    ("BBOX=-3,4", "BBOX=<place>"),
    ("bbox=37.12340,-122.56780,37.5,-122.1", "bbox=<place>"),
])
def test_a_map_tile_and_a_box_of_coordinates_are_each_one_place(text, out):
    check(text, Known(), out, {"place": 1})


@pytest.mark.parametrize("text, out, counts", [
    ("Connection to 2001:db8::7: timed out", "Connection to <address>: timed out",
     {"address": 1}),
    ("address:2001:db8::7 and from:fe80::1%eth0", "address:<address> and from:<address>",
     {"address": 2}),
    ("ipv6:2001:db8::7, src:fe80::2", "<address>, <address>", {"address": 2}),
    ("at :2001:db8::7, a.:2001:db8::8 and x::2001:db8::9",
     "at :<address>, a.:<address> and <address>", {"address": 3}),
    ("::2 and ::ffff:c0a8:109", "<address> and <address>", {"address": 2}),
    ("addr.2001:db8::1 and gw.fe80::1%eth0", "addr.<address> and gw.<address>",
     {"address": 2}),
    ("token github_pat_" + "A1" * 11 + "_" + "B2" * 29 + " used", "token <secret>", {"secret": 1}),
    ("saw github_pat_" + "A1" * 11 + "_" + "B2" * 29 + " used", "saw <github-token> used",
     {"github-token": 1}),
    ("_password=hunter2\n__token: abc\n2fa_token=x",
     "_password=<secret>\n__token: <secret>\n2fa_token=<secret>", {"secret": 3}),
    ('{"accessToken": "abc123", "clientSecret": "s3"}',
     '{"accessToken": "<secret>", "clientSecret": "<secret>"}', {"secret": 2}),
    ("wifiPassword=hunter2\nSSIDPassword: two words\nrefreshToken x",
     "wifiPassword=<secret>\nSSIDPassword: <secret>\nrefreshToken x", {"secret": 2}),
    ("lat = 37.77 lon : -122.4", "lat = <place> lon : <place>", {"place": 2}),
    ("x0a1b.2c3d.4e5f", "<mac>", {"mac": 1}),
])
def test_what_a_reading_of_the_rules_found_left_in(text, out, counts):
    check(text, Known(), out, counts)


@pytest.mark.parametrize("text, out, counts", [
    ("SID=Qx81zT\nPSK=hunter2\nwlan0Password: x",
     "SID=<secret>\nPSK=<secret>\nwlan0Password: <secret>", {"secret": 3}),
    ("route 1::2 via fe80::1", "route <address> via <address>", {"address": 2}),
    ("net 2001:db8:: is ours", "net <address> is ours", {"address": 1}),
    ("password=x\r\nnext", "password=<secret>\r\nnext", {"secret": 1}),
    ("bbox=37.12340,-122.56780", "bbox=<place>", {"place": 1}),
    ("Authorization: Basic dXNlcjpwdw== sent", "Authorization: <secret>", {"secret": 1}),
    ('{"password": "key=1"}', '{"password": "<secret>"}', {"secret": 1}),
    ("unlock hunter2 token=x", "unlock <secret>", {"secret": 1}),
    ("join -p hunter2 -p again", "join <secret> <secret>", {"secret": 2}),
    ("unlock hunter2 and join -a 0 -p x", "unlock <secret>", {"secret": 1}),
    ('D:\\fw\\a.bin, see "x"', '<path>.bin, see "x"', {"path": 1}),
    ('D:\\fw\\a.bin "see /x"', '<path>.bin "see /x"', {"path": 1}),
    ('"D:\\fw\\a b\nnext" x', '"<path>\nnext" x', {"path": 1}),
])
def test_what_breaking_the_rules_on_purpose_asked_for(text, out, counts):
    check(text, Known(), out, counts)


@pytest.mark.parametrize("text, out, count", [
    ("password=part1\rpart2", "password=<secret>", 1),
    ("password=part1\rpart2\rpart3", "password=<secret>", 1),
    ("password=part1\r\rpart2", "password=<secret>", 1),
    ("password=part1\rBOARD READY\r\nnext", "password=<secret>\r\nnext", 1),
    ("password=part1\rpart2\r\nnext", "password=<secret>\r\nnext", 1),
    ("password=part1\r\nnext", "password=<secret>\r\nnext", 1),
    ("password=part1\rpart2\napi_key=second\nnext",
     "password=<secret>\napi_key=<secret>\nnext", 2),
    ('password="part1\rpart2"\nnext', 'password="<secret>"\nnext', 1),
])
def test_a_lone_carriage_return_in_an_unquoted_secret(text, out, count):
    check(text, Known(), out, {"secret": count})


@pytest.mark.parametrize("shape, out", [
    ("password=part1\rpart2", "password=<secret>"),
    ("password=part1\rBoard ready", "password=<secret>"),
    ("password=part1\r\nnext", "password=<secret>\r\nnext"),
])
@pytest.mark.parametrize("placement", ["row", "whole-line"])
@pytest.mark.parametrize("position", [0, 1, 2], ids=["first", "middle", "last"])
def test_a_network_name_with_a_secret_line_shape_changes_no_board_decision(
        shape, out, placement, position):
    check(shape, Known(), out, {"secret": 1})
    bus = EventBus()
    pool = TargetPool(bus)
    sent: list[tuple[str, str]] = []
    decisions: list[str] = []
    confirmations: list[tuple[str, str]] = []
    for topic in ("route.fired", "route.refused", "route.uncertain"):
        bus.subscribe(topic, lambda named, _payload: decisions.append(named))

    def needs_confirm(port, command):
        confirmations.append((port, command))
        return False

    router = AutoRouter(bus, lambda port, command: sent.append((port, command)),
                        needs_confirm=needs_confirm)
    router.add_rule(RoutingRule(name="safe-only", target_type=TargetType.AP,
                                ssid_pattern="safe", device_port="INERT",
                                command_template="observe", cooldown=30.0))
    safe = "AP: safe BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42"
    suspect = (f"AP: {shape} BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -42"
               if placement == "row" else shape)
    lines = [safe, safe]
    lines.insert(position, suspect)
    conn = SerialConnection("NO-SUCH-PORT-FOR-A-TEST")
    TargetIngestor(pool).attach(conn, get_protocol("marauder"))
    conn._serial = _Reads(conn, [("\n".join(lines) + "\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)
    try:
        conn._reader_loop()
        assert pool.count == 1
        assert sent == [("INERT", "observe")], (pool.count, decisions)
        assert decisions == ["route.fired"]
        assert confirmations == [("INERT", "observe")]
    finally:
        router.close()


#: Each way an IPv6 address may end in an IPv4 address: all groups written, ``::`` anywhere
#: before the tail, and a zone after it.
WITH_A_TAIL = ["0:0:0:0:0:0:13.1.68.3", "0:0:0:0:0:FFFF:129.144.52.38", "::13.1.68.3",
               "::FFFF:129.144.52.38", "::1.2.3.4", "2001:db8:1:2:3:4:192.0.2.1",
               "2001:db8::192.0.2.1", "2001:db8::1:192.0.2.1", "64:ff9b::192.0.2.33",
               "fe80::192.0.2.1%eth0", "fe80::1:2:3:4:192.0.2.1%eth0"]
#: Where an address stands in a line, each with a time of day or a ratio that stays.
AROUND = ["at 14:05:09 via {} now", "{} answered at 14:05:09", "14:05:09 answer from {}",
          "[{}]:443 refused, 16:9"]


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("address", WITH_A_TAIL)
def test_an_ipv6_address_with_an_ipv4_tail_goes_whole(address, around):
    check(around.format(address), Known(), around.format("<address>"), {"address": 1})


@pytest.mark.parametrize("address", ["2001:db8::192.168.001.023", "::ffff:010.000.002.001",
                                     "2001:0db8:0:0:0:0:192.0.002.1%eth0"])
def test_an_ipv4_tail_with_leading_zeros_goes_with_its_address(address):
    check(f"via {address} at 14:05:09", Known(), "via <address> at 14:05:09", {"address": 1})


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("address", ["::ffff:127.0.0.1", "::FFFF:0.0.0.0",
                                     "0:0:0:0:0:ffff:127.0.0.1", "::ffff:127.0.0.1%eth0",
                                     "::ffff:7f01:1"])
def test_an_address_that_carries_a_loopback_or_unspecified_ipv4_address_stays(address, around):
    check(around.format(address), Known(), around.format(address), {})


@pytest.mark.parametrize("address", ["::ffff:192.0.2.1", "::127.0.0.1", "::10.0.0.1",
                                     "2001:db8::127.0.0.1", "64:ff9b::0.0.0.0"])
def test_every_other_address_with_an_ipv4_tail_goes(address):
    check(f"from {address} at 14:05:09", Known(), "from <address> at 14:05:09", {"address": 1})


#: Runs that are no address whole and hold one, with more beside it: a port, a group too many,
#: a second address, an IPv4 address after what is no IPv6 address.
HOLDING = ["2001:db8:1:2:3:4:5:6:443", "fe80:0:0:0:0:0:0:1:5353%eth0", "2001:db8:::443",
           "::2:3:4:5:6:7:8:443", "2001:db8::192.0.2.1:443", "::ffff:192.0.2.1:8080",
           "2001:db8:0:0:0:0:0:1:2001:db8::2", "1:2:3:4:5:6:7:8:2001:db8::192.0.2.1",
           "2001:db8:1:2:3:4:5:6:7:192.0.2.1", "fe80::1:fe80::2", "::1:fe80::2",
           "fe80::1:2001:db8:85a3:0:0:8a2e:370:7334",
           "DAD:2001:0db8:85a3:0000:0000:8a2e:0370:7334", "2001:db8:1:2:3:4:5:6:::1",
           "2001:db8:1:2:3:4:5:6:::ffff:192.0.2.1", "0:0:0:0:0:0:0:1:8080",
           "::ffff:127.0.0.1:80", "1:2:3:4:5:6:7:192.0.2.1", "14:05:192.0.2.1",
           "dead:192.0.2.1%eth0"]


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("run", HOLDING)
def test_a_run_that_holds_an_address_goes_whole(run, around):
    check(around.format(run), Known(), around.format("<address>"), {"address": 1})


#: Every way an IPv6 address is written: all groups, a double colon at the start, in the middle
#: and at the end, an IPv4 tail after each of those, a zone, upper case, and leading zeros in a
#: group and in the tail.
FORMS = ["2001:db8:85a3:8d3:1319:8a2e:370:7348", "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
         "::8a2e:370:7334", "2001:db8::8a2e:370:7334", "2001:db8:85a3::",
         "2001:db8:85a3:8d3:1319:8a2e:192.0.2.33", "::ffff:192.0.2.33", "2001:db8::5:192.0.2.33",
         "2001:db8::192.0.2.33", "fe80::8a2e:370:7334%eth0", "fe80::192.0.2.33%wlan0",
         "FE80::8A2E:370:7334", "2001:DB8::C0A8:1", "2001:0db8:0000::0001",
         "2001:db8::192.168.001.023"]
#: Everything an address stands beside in a log: ``{}`` is the address, ``{other}`` a second one.
BESIDE = ["ip:{} up", "addr={} up", '"{}"', "'{}'", "[{}]:443", "{}/64", "{}, next", "via {}.",
          "{}: timed out", "{}:443", "{}:65535", "{}:{other}", "{},{other}", "{}-{other}"]
OTHER = "fd00:6:7::9"
_HEX_RUN = re.compile("[0-9A-Fa-f]+")


@pytest.mark.parametrize("beside", BESIDE)
@pytest.mark.parametrize("address", FORMS)
def test_no_group_of_an_address_is_left_whatever_it_stands_beside(address, beside):
    done = redact(beside.format(address, other=OTHER), Known())
    groups = {group.lower() for group in _HEX_RUN.findall(f"{address.partition('%')[0]}:{OTHER}")}
    assert not groups & {left.lower() for left in _HEX_RUN.findall(done.text)}, done.text
    assert set(done.removed) == {"address"}


@pytest.mark.parametrize("text, out", [
    ("x 1:2:3:4:5:6:7:00008 y", "x <address> y"),
    ("x 2001:db8::00001 y", "x <address> y"),
    ("x 1:2:3:4:5:6:7:12345 y", "x 1:2:3:4:5:6:7:12345 y"),
])
def test_a_group_of_five_digits_is_a_group_only_when_its_first_are_zeros(text, out):
    check(text, Known(), out, {"address": 1} if "<" in out else {})


@pytest.mark.parametrize("text, out", [
    ("Connection to 2001:db8::192.0.2.1: timed out", "Connection to <address>: timed out"),
    ("::ffff:192.0.2.1: refused", "<address>: refused"),
    ("64:ff9b::192.0.2.33: Name or service not known", "<address>: Name or service not known"),
    ("2001:db8::192.0.2.1:443: refused", "<address>: refused"),
    ("via 2001:db8::192.0.2.1xyz", "via <address>xyz"),
    ("fe80::1.", "<address>."),
    ("net 2001:db8::. ok", "net <address>. ok"),
    ("2001:db8:1:2:3:4:5:6:8080:", "<address>:"),
    ("2001:db8:::", "<address>:"),
])
def test_a_colon_or_a_dot_that_no_group_follows_is_no_part_of_a_run(text, out):
    check(text, Known(), out, {"address": 1})


@pytest.mark.parametrize("run", [
    "2001:0db8:aaaa:bbbb:cccc:dddd:eeee:ffff:2001:0db8:aaaa:bbbb:cccc:dddd:eeee:1111",
    "2001:0db8:85a3:0000:0000:8a2e:0370:7334:51234", "2001:db8:1:2:3:4:5:6:" * 50 + "7",
])
def test_a_run_has_no_limit_of_length(run):
    check(f"from {run} now", Known(), "from <address> now", {"address": 1})


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("written", ["12:30:45", "12:30:45.250", "1:2:3", "fe80:", "16:9",
                                     "1:2:3:4", "1:2:3:4:5:6:7", "f0a:1b:2c:3d:4e", "ab:cd:ef",
                                     "0:0:0:0:0:0:0:0:0", "0::0::0", "0:0.0.0.0"])
def test_a_run_with_no_address_to_take_out_stays(written, around):
    check(around.format(written), Known(), around.format(written), {})


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("written", ["::1", "::", "0:0:0:0:0:0:0:1", "0:0:0:0:0:0:0:0",
                                     "::1%lo", "127.0.0.1", "127.31.4.9", "0.0.0.0",
                                     "::ffff:7F01:1", "::FFFF:7f00:1", "::ffff:0:0"])
def test_a_loopback_or_unspecified_address_that_is_the_whole_run_stays(written, around):
    check(around.format(written), Known(), around.format(written), {})


@pytest.mark.parametrize("text, out", [
    ("0a:1b:2c:3d:4e:5f:6a:7b:8c", "<mac>"),
    ("aa:bb:cc:dd:ee:ff:00:11", "<mac>"),
    ("seen AA:BB:CC:DD:EE:FF:01 x", "seen <mac> x"),
])
def test_a_run_made_only_of_pairs_is_left_to_the_rule_for_a_mac(text, out):
    check(text, Known(), out, {"mac": 1})


@pytest.mark.parametrize("text, out", [
    ("host 10.0.0.1:8080 up", "host <address>:8080 up"),
    ("[10.0.0.1]:53 and 10.0.0.1/24", "[<address>]:53 and <address>/24"),
    ("ip:10.0.0.1, ip=10.0.0.2.", "ip:<address>, ip=<address>."),
    ("12345:10.0.0.1 and a1.2.3.4", "<address> and <address>"),
    ("10.0.0.1:8080:443", "<address>:8080:443"),
    ("10.0.0.1-10.0.0.9", "<address>-<address>"),
    ("127.0.0.1:8080, 127.000.000.001, 0.0.0.0:80, 999.1.1.1:80 and 1.2.3.4.5:6",
     "127.0.0.1:8080, 127.000.000.001, 0.0.0.0:80, 999.1.1.1:80 and 1.2.3.4.5:6"),
])
def test_an_ipv4_address_that_stands_alone_is_found_as_before(text, out):
    check(text, Known(), out, {"address": out.count("<address>")} if "<" in out else {})


@pytest.mark.parametrize("text, out", [
    ("seen 2001:aa:bb:cc:dd:ee:ff:01:02 x", "seen <address> x"),
    ("abc:0a:1b:2c:3d:4e:5f:6a:7b", "<address>"),
    ("from 2001:db8:aa:bb:cc:dd:ee:ff:443 now", "from <address> now"),
    ("from fd00:10:20:30:40:50:60:70:443 now", "from <address> now"),
    ("from 1:2:3:4:5:6:7:88 now", "from <address> now"),
    ("from aa:bb:cc:dd:ee:ff:00:1 now", "from <address> now"),
])
def test_a_run_of_pairs_and_other_groups_is_read_like_any_other(text, out):
    check(text, Known(), out, {"address": 1})


@pytest.mark.parametrize("zone", ["eth0.5", "br-lan", "wlan0.100-x"])
def test_a_zone_goes_with_its_address_with_a_dot_or_a_dash_in_it(zone):
    check(f"via fe80::1%{zone} up", Known(), "via <address> up", {"address": 1})


def test_a_crack_key_handed_in_as_a_secret_is_one_mark():
    check("KEY RECOVERED for HomeNet: hunter2", Known(secrets=("hunter2",)),
          "KEY RECOVERED for HomeNet: <secret>", {"secret": 1})


@pytest.mark.parametrize("stop", list(" \"'<>|*?,;:)]}"))
def test_the_last_part_of_a_path_ends_at_a_sign_no_path_holds(stop):
    check(f"C:\\fw\\a.bin{stop}x", Known(), f"<path>.bin{stop}x", {"path": 1})


@pytest.mark.parametrize("home, slash", [("C:\\Users\\Bob (work)", "\\"), ("C:\\Users\\a+b", "\\"),
                                         ("/home/C++", "/"), ("D:\\[x].y", "\\")])
def test_a_home_folder_is_read_as_it_is_written_whatever_signs_it_holds(home, slash):
    check(f"{home}{slash}x", Known(homes=(home,)), f"~{slash}x", {"home": 1})


def test_a_home_that_names_no_folder_below_a_root_is_not_looked_for():
    check("x /x \\y C:z", Known(homes=("", "/", "\\", "C:", "C:\\")), "x /x \\y C:z", {})


def test_a_value_handed_in_under_several_kinds_is_marked_by_the_first():
    known = Known(user_names=("Quill",), computer_names=("quill", "Cove"),
                  network_names=("QUILL", "cove", "Tide"), device_names=("qUILL", "COVE", "tide"))
    check("Quill, Cove and Tide", known, "<user>, <computer> and <network-name>",
          {"user": 1, "computer": 1, "network-name": 1})


def test_a_short_value_is_counted_once_under_the_first_kind_it_was_handed_in():
    done = redact("x", Known(user_names=("QD", "qd"), computer_names=("qd", "PC"),
                             network_names=("ab",), device_names=("AB", "xy"),
                             secrets=("abc", "abc", "ABC", "qd")))
    assert done.not_looked_for == {"user": 1, "computer": 1, "network-name": 1,
                                   "device-name": 1, "secret": 3}


def test_one_function_says_where_each_value_handed_in_is_looked_for_and_what_becomes_of_it(
        monkeypatch):
    monkeypatch.setattr(redaction, "MOST_VALUES", 4)
    handed = [("secret", "A" * 16), ("secret", "a" * 16), ("secret", "Hunter22"),
              ("secret", "hunter22"), ("user", "Robin"), ("network-name", "ROBIN"),
              ("secret", "robin"), ("user", "Jo"), ("user", "jo"), ("secret", "abc"),
              ("device-name", "Lantern"), ("computer", "deskbox"), ("computer", "DESKBOX")]
    assert list(redaction._placing(handed)) == [
        ("secret", "A" * 16, ("any-case", "a" * 16), "looked-for"),
        ("secret", "a" * 16, ("any-case", "a" * 16), "repeat"),
        ("secret", "Hunter22", ("secret", "Hunter22"), "looked-for"),
        ("secret", "hunter22", ("secret", "hunter22"), "looked-for"),
        ("user", "Robin", ("name", "robin"), "looked-for"),
        ("network-name", "ROBIN", ("name", "robin"), "repeat"),
        ("secret", "robin", ("secret", "robin"), "past"),
        ("user", "Jo", ("name", "jo"), "short"),
        ("user", "jo", ("name", "jo"), "repeat"),
        ("secret", "abc", ("secret", "abc"), "short"),
        ("device-name", "Lantern", ("name", "lantern"), "past"),
        ("computer", "deskbox", ("name", "deskbox"), "past"),
        ("computer", "DESKBOX", ("name", "deskbox"), "repeat"),
    ]


def test_the_values_the_redactor_looks_for_are_the_ones_given_a_place(monkeypatch):
    monkeypatch.setattr(redaction, "MOST_VALUES", 4)
    known = Known(secrets=("A" * 16, "a" * 16, "Hunter22", "", "abc"), user_names=("Robin", "Jo"),
                  network_names=("ROBIN", "Lantern"), device_names=("deskbox",))
    assert redaction._values(known) == ({"Hunter22": "secret"}, {"a" * 16: "secret"},
                                        {"robin": "user", "lantern": "network-name"},
                                        {"secret": 1, "user": 1, "device-name": 1})


@pytest.mark.parametrize("text, out", [
    ("aa:bb:cc:dd:ee:ff-capture.pcap", "<mac>pture.pcap"),
    ("aa:bb:cc:dd:ee:ff-lantern.pcap", "<mac>-lantern.pcap"),
    ("AA-BB-CC-DD-EE-FF-2026-11-23.pcap", "<mac>26-11-23.pcap"),
    ("seen aa:bb:cc:dd:ee:ff:01", "seen <mac>"),
    ("dec:aa:bb:cc:dd:ee:ff", "<mac>"),
    ("aa:bb:cc:dd:ee:ff0", "<mac>0"),
    ("capture aa:bb:cc:dd:ee:ff-1.pcap", "capture <mac>-1.pcap"),
    ("aa:bb:cc:dd:ee:ff:0", "<mac>:0"),
])
def test_a_mac_is_taken_out_whatever_follows_it(text, out):
    check(text, Known(), out, {"mac": 1})


@pytest.mark.parametrize("text, out", [
    ("password: correct horse battery staple", "password: <secret>"),
    ("password=hun,ter2", "password=<secret>"),
    ("key=abc&next=1}", "key=<secret>"),
    ("Cookie: a=1; csrftoken=zz9", "Cookie: <secret>"),
    ("--psk hunter2 two\nnext", "--psk <secret>\nnext"),
])
def test_a_value_out_of_quotes_after_a_secret_word_goes_to_the_end_of_its_line(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text, out", [
    ("join -a 0 -p hunter2", "join -a 0 -p <secret>"),
    ("wifi add HomeNet hunter2", "wifi add HomeNet <secret>"),
    ("unlock hunter2", "unlock <secret>"),
    ('AT+CWJAP="HomeNet","hunter2"', 'AT+CWJAP="HomeNet",<secret>'),
    ("wigle API AIDabc123:tok123abc", "wigle API <secret>"),
    ("sent to the board: JOIN -A 0 -P hunter2 two words",
     "sent to the board: JOIN -A 0 -P <secret>"),
    ('sent AT+CWSAP = "HomeNet", "hunter2",5,3', 'sent AT+CWSAP = "HomeNet", <secret>'),
    ("apcred HomeNet hunter2\njoin -a 0", "apcred HomeNet <secret>\njoin -a 0"),
    ("join -a 0 and later -p hunter2", "join -a 0 and later -p <secret>"),
])
def test_the_password_of_a_command_the_app_knows_goes_to_the_end_of_its_line(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text, out", [
    ("[crack] KEY RECOVERED for HomeNet: hunter2 two",
     "[crack] KEY RECOVERED for HomeNet: <secret>"),
    ("[crack] KEY RECOVERED: hunter2 two", "[crack] KEY RECOVERED: <secret>"),
    ("RECOVERED -> HomeNet: not text, bytes in hex: 6869", "RECOVERED -> HomeNet: <secret>"),
    ("RECOVERED → HomeNet : hunter2", "RECOVERED → HomeNet : <secret>"),
    ("                 KEY FOUND! [ hun]ter2 ]", "                 KEY FOUND! [ <secret>"),
    ("                 KEY FOUND! [ hun:ter2 ]", "                 KEY FOUND! [ <secret>"),
    ("[native] KEY FOUND for Home: Net: hunter2 (from the list)",
     "[native] KEY FOUND for Home: <secret>"),
    ("KEY RECOVERED for HomeNet: hunter2\nnext", "KEY RECOVERED for HomeNet: <secret>\nnext"),
])
def test_a_key_the_crack_lines_name_goes_to_the_end_of_its_line(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("firmware, entry", WITH_A_PASSWORD,
                         ids=[f"{firmware}: {entry}" for firmware, entry in WITH_A_PASSWORD])
def test_every_command_of_the_tables_that_carries_a_password_loses_it(firmware, entry):
    text = f"12:00:01 sent to the board: {typed(entry)}"
    done = redact(text, Known())
    assert "hunter2" not in done.text and "spaces" not in done.text
    assert done.text.startswith("12:00:01 sent to the board: ")


@pytest.mark.parametrize("word", sorted(command_secrets.SECRET_WORDS))
def test_a_word_names_a_secret_to_a_report_as_it_does_to_the_activity_log(word):
    assert command_secrets.without_secrets(f"link --{word} hunter2") == (
        f"link --{word} [removed]", True)
    check(f"link --{word} hunter2", Known(), f"link --{word} <secret>", {"secret": 1})


@pytest.mark.parametrize("text", [
    "loopback 127.0.0.1 and ::1 and nothing at 0.0.0.0 or ::",
    "at 12:30:45 the flash ended",
    "esptool 1.20.0 and v2.4.0, at 0x10000, 4.20 MB",
    "sha256 " + "9f2c" * 16,
    "a MAC with no separator: 0a1b2c3d4e5f",
    "1.2.3.4.5 is a version, 999.1.1.1 and 1234.1.1.1 are no address",
    "xyz::1 stays, and so does f0a:1b:2c:3d:4e",
    "the key is here, a keyboard=us, a monkey=1, flat=3.5",
    "200.12345,190.12345",
    "past a pole 95.12345,170.12345 or the date line 10.12345,190.12345",
    "an odometer at 1037.77490,-122.41940",
    "WPA*03*not a hash line",
    "ProBasic setup",
    'x"key"=1 and turnkey=2 and Monkey=3',
    "led -p 3 then join -a 0, xbbox=1,2",
    "abcd.1234.abcd.1234 and f0a1b.2c3d",
    "http://cam.example/u@v",
    "recovered: a crack of nothing, KEY FOUNDRY: x, UNRECOVERED: y, xKEY FOUND! [ z ]",
])
def test_what_no_pattern_names_stays(text):
    check(text, Known(), text, {})


@pytest.mark.parametrize("text, out, counts", [
    ("build 1.2.3.4", "build <address>", {"address": 1}),
    ("basic mode on", "<secret> on", {"secret": 1}),
    ("auth: ok", "auth: <secret>", {"secret": 1}),
    ("token=\npassword:", "token=\n<secret>", {"secret": 1}),
    ("token=  and more", "token=  <secret>", {"secret": 1}),
    ("hasKey: true", "hasKey: <secret>", {"secret": 1}),
])
def test_a_pattern_also_takes_out_something_harmless(text, out, counts):
    check(text, Known(), out, counts)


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


ROBIN = Known(homes=("C:\\Users\\Robin", "/home/robin"), user_names=("Robin", "robin"),
              network_names=("Lantern Cove",))


@pytest.mark.parametrize("text, out, counts", [
    ("C:\\Users\\Robin\\x", "~\\x", {"home": 1}),
    ("c:/users/robin/x", "~/x", {"home": 1}),
    ("C:\\USERS\\ROBIN", "~", {"home": 1}),
    ('{"path": "C:\\\\Users\\\\Robin\\\\fw.bin"}', '{"path": "~\\\\fw.bin"}', {"home": 1}),
    ("/home/robin/media/x.bin and /home/robin.", "~/media/x.bin and ~.", {"home": 2}),
    ("/home/robin//media/x", "~//media/x", {"home": 1}),
    ("C:\\Users\\Robin\\x by Robin", "~\\x by <user>", {"home": 1, "user": 1}),
    ("D:\\Users\\Other\\fw.bin", "<path>.bin", {"path": 1}),
    ("/home/other/cap.tar.gz:12", "<path>:12", {"path": 1}),
    ("C:\\Users\\Robinson\\x", "<path>", {"path": 1}),
    ("/Volumes/CARD/a,\n/run/media/q/STICK;\n/mnt/c/x", "<path>,\n<path>;\n<path>",
     {"path": 3}),
    ("/media/q/ (\n/Users/other/y.py)", "<path> (\n<path>.py)", {"path": 2}),
    ("\\\\nas\\share\\x.pcap", "<path>.pcap", {"path": 1}),
    ("file:///C:/Users/Other/x and\nfile:///home/other/y", "file:///<path> and\nfile://<path>",
     {"path": 2}),
    ("D:\\captures\\Lantern Cove.pcap", "<path><network-name>.pcap",
     {"path": 1, "network-name": 1}),
    ("C:\\fw\\build.longextension", "<path>", {"path": 1}),
    ("C:\\fw\\a.firmware", "<path>", {"path": 1}),
    ("/users/other/x\n/VOLUMES/CARD", "<path>\n<path>", {"path": 2}),
])
def test_the_home_folder_becomes_a_tilde_and_other_folders_a_path(text, out, counts):
    check(text, ROBIN, out, counts)


@pytest.mark.parametrize("text, out", [
    ("flashing D:\\Firmware\\Jane Doe\\marauder.bin to the board",
     "flashing <path>.bin to the board"),
    ("E:\\Smith, Jane\\fw.bin", "<path>.bin"),
    ("/media/q/Jane Doe (old)/a.zip", "<path>.zip"),
    ('File "D:\\app\\Jane Doe.py", line 3', 'File "<path>.py", line 3'),
    ("open('D:\\fw\\Jane Doe.bin')", "open('<path>.bin')"),
    ('"D:\\fw\\Jane Doe', '"<path>'),
    ("/home/jane.doe", "<path>"),
    ("C:\\Users\\john.smith", "<path>"),
    ("/home/jane.doe/", "<path>"),
    ("D:\\fw\\A.BIN", "<path>.BIN"),
    ("D:\\fw\\a.tar.gz", "<path>"),
    ("D:\\fw\\a.uf2 and \\\\nas\\q\\b.hex\nnext", "<path>.hex\nnext"),
])
def test_a_path_loses_every_folder_and_keeps_only_a_file_ending_the_app_deals_in(text, out):
    check(text, Known(), out, {"path": 1})


@pytest.mark.parametrize("ending", ["bin", "uf2", "hex", "zip", "json", "log", "txt", "pcap",
                                    "pcapng", "csv", "py"])
def test_each_file_ending_the_app_deals_in_is_kept(ending):
    check(f"D:\\fw\\a.{ending}", Known(), f"<path>.{ending}", {"path": 1})


@pytest.mark.parametrize("text", [
    "/opt/x and /usr/lib/x.so", "./media/x and ../mnt/x", "relative\\path\\x.bin", "x\\\\nas\\y",
    "http://cam.example/live", "data:/x",
])
def test_a_path_no_rule_names_stays(text):
    check(text, ROBIN, text, {})


def test_a_user_name_of_two_letters_is_counted_and_stays_but_its_home_goes():
    done = check("C:\\Users\\qd\\x by qd", Known(homes=("C:\\Users\\qd",), user_names=("qd",)),
                 "~\\x by qd", {"home": 1})
    assert done.not_looked_for == {"user": 1}


def test_the_longer_home_goes_first():
    known = Known(homes=("C:\\Users\\Robin", "C:\\Users\\Robin\\OneDrive"))
    check("C:\\Users\\Robin\\OneDrive\\x", known, "~\\x", {"home": 1})


BY_ID = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_0001-if00-port0"
BY_PATH = "/dev/serial/by-path/pci-0000:00:14.0-usb-0:1:1.0-port0"


@pytest.mark.parametrize("text, known, out, ports", [
    ("COM5 then COM5 and COM12", Known(), "<port-1> then <port-1> and <port-2>",
     ("COM5", "COM12")),
    ("open /dev/cu.usbserial-A50285BI failed", Known(), "open <port-1> failed",
     ("/dev/cu.usbserial-A50285BI",)),
    (f"/dev/ttyUSB0, {BY_ID} and {BY_PATH}", Known(), "<port-1>, <port-2> and <port-3>",
     ("/dev/ttyUSB0", BY_ID, BY_PATH)),
    ("\\\\.\\COM12 is busy", Known(), "\\\\.\\<port-1> is busy", ("COM12",)),
    ("on rfc2217://cove.example:4000 and COM3", Known(ports=("rfc2217://cove.example:4000", "")),
     "on <port-1> and <port-2>", ("rfc2217://cove.example:4000", "COM3")),
    ("COM12 and com1x", Known(ports=("COM1", "com1x")), "<port-1> and <port-2>",
     ("COM12", "com1x")),
    ("on a<bt:cove>b", Known(ports=("<bt:cove>",)), "on a<port-1>b", ("<bt:cove>",)),
    ("rfc2217://cove.example:4000", Known(ports=("rfc2217://cove.example",
                                                 "rfc2217://cove.example:4000")),
     "<port-1>", ("rfc2217://cove.example:4000",)),
])
def test_each_port_becomes_a_mark_numbered_by_first_sight(text, known, out, ports):
    done = check(text, known, out, {"port": out.count("<port-")})
    assert done.ports == ports


def test_a_port_handed_in_is_one_mark_whatever_it_holds_and_one_not_handed_is_read_by_parts():
    done = check("rfc2217://192.168.4.1:4000", Known(ports=("rfc2217://192.168.4.1:4000",)),
                 "<port-1>", {"port": 1})
    assert done.ports == ("rfc2217://192.168.4.1:4000",)
    done = check("rfc2217://192.168.4.1:4000", Known(), "rfc2217://<address>:4000",
                 {"address": 1})
    assert done.ports == ()


@pytest.mark.parametrize("known", [
    Known(device_names=("AAAA1111", "BBBB2222")),
    Known(device_names=("AAAA1111", "BBBB2222"),
          ports=("/dev/cu.usbserial-AAAA1111", "/dev/cu.usbserial-BBBB2222")),
    Known(network_names=("usbserial",), user_names=("serial-AAAA",)),
])
def test_a_port_with_a_serial_number_in_its_name_is_one_port_mark(known):
    text = ("open /dev/cu.usbserial-AAAA1111 failed, /dev/cu.usbserial-BBBB2222 is busy, "
            "/dev/cu.usbserial-AAAA1111 again")
    done = check(text, known, "open <port-1> failed, <port-2> is busy, <port-1> again",
                 {"port": 3})
    assert done.ports == ("/dev/cu.usbserial-AAAA1111", "/dev/cu.usbserial-BBBB2222")


#: A PMKID handed in as a secret, in small letters as the app stores it.
HANDED_PMKID = "4d4fe6dc0a1b2c3d4e5f60718293a4b5"


@pytest.mark.parametrize("text, out", [
    (f"PMKID {HANDED_PMKID.upper()} seen", "PMKID <secret> seen"),
    (f"pmkid={HANDED_PMKID[:8].upper()}{HANDED_PMKID[8:]}", "pmkid=<secret>"),
    (f"note: 4D4fE6dC{HANDED_PMKID[8:]}.", "note: <secret>."),
    (f"x{HANDED_PMKID.upper()}y and {HANDED_PMKID}", "x<secret>y and <secret>"),
    ("hex ABCDEF0123456789 and abcdef0123456789", "hex <secret> and <secret>"),
])
def test_a_secret_of_hex_digits_handed_in_goes_in_any_case(text, out):
    secrets = (HANDED_PMKID, "abcdef0123456789")
    check(text, Known(secrets=secrets), out, {kind: out.count(f"<{kind}>")
                                              for kind in ("secret", "hash-line") if kind in out})


@pytest.mark.parametrize("secret, text", [
    ("abcdef012345678", "ABCDEF012345678"),
    ("hunter22hunter22", "HUNTER22HUNTER22"),
    ("0xabcdef0123456789", "0XABCDEF0123456789"),
    ("Abcdef0123456789-", "abcdef0123456789-"),
])
def test_any_other_secret_is_matched_in_its_own_case_only(secret, text):
    check(text, Known(secrets=(secret,)), text, {})


def test_a_secret_of_hex_digits_handed_in_capitals_goes_in_small_letters():
    check("seen 4d4fe6dc0a1b2c3d", Known(secrets=("4D4FE6DC0A1B2C3D",)), "seen <secret>",
          {"secret": 1})


def test_secrets_of_hex_digits_count_among_the_most_values():
    hexes = tuple(f"{number:016x}" for number in range(3000))
    names = tuple(f"Cove {number:04}" for number in range(2001))
    done = redact(f"{hexes[0]} and {names[1999]} and {names[2000]}",
                  Known(secrets=hexes, network_names=names))
    assert done.text == f"<secret> and <network-name> and {names[2000]}"
    assert done.not_looked_for == {"network-name": 1}


@pytest.mark.parametrize("text, secrets", [
    (f"x {HANDED_PMKID} y", ("e6dc", HANDED_PMKID)),
    (f"x {HANDED_PMKID.upper()} y", ("E6DC", HANDED_PMKID)),
    (f"x {HANDED_PMKID} y", (HANDED_PMKID.upper(), "4d4f")),
    (f"x key-{HANDED_PMKID}-end y", (HANDED_PMKID, f"key-{HANDED_PMKID}-end")),
    (f"x {HANDED_PMKID}{HANDED_PMKID} y", (HANDED_PMKID + HANDED_PMKID, "4fe6dc0a1b2c3d4e5f")),
])
def test_where_two_secrets_overlap_the_longer_goes_whole(text, secrets):
    check(text, Known(secrets=secrets), "x <secret> y", {"secret": 1})


@pytest.mark.parametrize("text, known, out, counts", [
    ("x abcd1234567890abcdef0123 y", Known(secrets=("abcd1234", "1234567890abcdef0123")),
     "x <secret> y", {"secret": 1}),
    ("x ABCD1234567890abcdef0123 y", Known(secrets=("abcd1234567890ab", "567890ABCDEF0123")),
     "x <secret> y", {"secret": 1}),
    ("x aaaa1bbbb2cccc y", Known(secrets=("aaaa1bb", "1bbbb2c", "b2cccc")), "x <secret> y",
     {"secret": 1}),
    ("joined Lantern Cove Light", Known(network_names=("Lantern Cove", "Cove Light")),
     "joined <network-name>", {"network-name": 1}),
    ("joined Lantern Cove Light", Known(network_names=("Lantern Cove",),
                                        device_names=("Cove Light",)),
     "joined <network-name>", {"network-name": 1}),
    ("x abcd1234wxyz5678 y", Known(secrets=("abcd1234", "wxyz5678")), "x <secret><secret> y",
     {"secret": 2}),
    ("xLantern Cove Light", Known(network_names=("Lantern Cove", "Cove Light")),
     "xLantern <network-name>", {"network-name": 1}),
])
def test_two_values_that_overlap_without_one_holding_the_other_go_whole(text, known, out, counts):
    check(text, known, out, counts)


class _Asked(dict):
    """Values with their kinds, which fail the test as soon as they are asked for more than
    *most* times in all."""

    def __init__(self, values: dict[str, str], asked: list[int], most: int):
        super().__init__(values)
        self.asked, self.most = asked, most

    def get(self, key, default=None):
        self.asked.append(1)
        assert len(self.asked) <= self.most, f"asked more than {self.most} times"
        return super().get(key, default)


#: Texts where values handed in overlap at every place, and the values: as they are written, and
#: folded. No start of a value has more than two lengths.
_OVERLAPS = {
    "secrets a letter apart": ("abcd" * 250000, {"abcdabcd": "secret", "bcdabcda": "secret"}, {}),
    "a run of one letter": ("a" * 1000000, {"aaaa": "secret", "aaaaaaaaaa": "secret"}, {}),
    "hex secrets in any case": ("0a1B" * 250000, {}, {"0a1b0a1b0a1b0a1b": "secret",
                                                     "a1b0a1b0a1b0a1b0": "secret"}),
    "names in a word": ("ab" * 500000, {}, {"abab": "network-name", "baba": "user"}),
}


@pytest.mark.parametrize("shape", _OVERLAPS.values(), ids=_OVERLAPS.keys())
def test_values_are_asked_for_at_each_place_once_for_each_length(shape):
    # Each place is tried for each length of the values that start as it does, as it is
    # written and folded: a place tried again from each value found before it would pass this.
    text, exact, folded = shape
    asked: list[int] = []
    most = 2 * 2 * len(text)
    found = list(redaction._by_value(_Asked(exact, asked, most), _Asked(folded, asked, most),
                                     redaction.SECRET_LEAST)(text))
    assert len(found) <= 1


def test_a_serial_number_alone_still_goes_as_a_device_name():
    check("board AAAA1111 on /dev/ttyUSB0", Known(device_names=("AAAA1111",)),
          "board <device-name> on <port-1>", {"device-name": 1, "port": 1})


def test_a_table_handed_back_in_goes_on_numbering():
    first = redact("COM5 on /dev/ttyACM0", Known())
    second = redact("COM7 and COM5 and /dev/ttyACM0", Known(), ports=first.ports)
    assert second.text == "<port-3> and <port-1> and <port-2>"
    assert second.ports == ("COM5", "/dev/ttyACM0", "COM7")


@pytest.mark.parametrize("text", ["COMMAND sent", "telecom5, xCOM5 and COM", "/dev/null, /dev/sda1",
                                  "seacove-port and cove-ports"])
def test_what_is_no_port_stays(text):
    check(text, Known(ports=("cove-port",)), text, {})


_REPEATS = {sre_constants.MAX_REPEAT, sre_constants.MIN_REPEAT, sre_constants.POSSESSIVE_REPEAT}


def _repeats_inside(parsed, inside: bool = False) -> list:
    """The repeats of a parsed pattern that stand inside another repeat of more than one."""
    found = []
    for op, av in parsed:
        if op in _REPEATS:
            low, high, body = av
            if inside and high > 1:
                found.append((op, low, high))
            found += _repeats_inside(body, inside or high > 1)
        elif op is sre_constants.BRANCH:
            for branch in av[1]:
                found += _repeats_inside(branch, inside)
        elif op is sre_constants.SUBPATTERN:
            found += _repeats_inside(av[3], inside)
        elif op in (sre_constants.ASSERT, sre_constants.ASSERT_NOT):
            found += _repeats_inside(av[1], inside)
    return found


#: A percent sign as a URL escapes it once or more, and what may stand after it: the two hex
#: digits of the escape, as one pair or a choice of pairs, none of which is 25.
_PERCENT = "%(?:25)*"
_AFTER_A_PERCENT = re.compile(r"[0-9A-F]{2}|\(\?:[0-9A-F]{2}(?:\|[0-9A-F]{2})*\)|2\[Cc\]|3\[Ff\]"
                              r"|\[0-9A-Fa-f\]\{2\}")


def test_no_pattern_has_a_repeat_inside_a_repeat():
    # Each 25 after a percent sign, and the pair that ends the escape, can be read only one way,
    # since no pair that ends one is 25: such a repeat inside another is read once.
    patterns = [value for value in vars(redaction).values() if isinstance(value, re.Pattern)]
    patterns.append(re.compile(redaction._written("C:\\Users\\Robin"), re.IGNORECASE))
    patterns.append(re.compile(redaction._written("/home/robin"), re.IGNORECASE))
    assert len(patterns) >= 12
    assert _repeats_inside(sre_parse.parse("(?:a+)*")) and not _repeats_inside(
        sre_parse.parse("(?:ab){5}(?:c+)?"))
    for pattern in patterns:
        parts = pattern.pattern.split(_PERCENT)
        assert all(_AFTER_A_PERCENT.match(part) for part in parts[1:]), pattern
        assert not _repeats_inside(sre_parse.parse("%".join(parts), pattern.flags)), pattern


@pytest.mark.parametrize("pattern, text", [
    (re.compile(redaction._written("/home/robin")), "//home/robin"),
    (re.compile(redaction._written("/home/robin"), re.IGNORECASE), "%2F%2fhome%2Frobin"),
    (re.compile(redaction._written("/home/robin"), re.IGNORECASE), "%5C/home%5Crobin"),
    (redaction._EMAIL, "dana@example.org"),
])
def test_a_rule_tries_a_run_from_its_first_letter_only(pattern, text):
    # From the first letter or from a later one, the same text is found. Tried again from each
    # letter, a long run with nothing to find is read to its end once per letter.
    assert pattern.match(text, 0)
    assert pattern.match(text, 1) is None


@pytest.mark.parametrize("text", ["%2F%2Fhome%2Frobin", "%5C%5Chome%5Crobin", "/%2Fhome/robin",
                                  "%2F/home/robin", "%252F%252Fhome%252Frobin",
                                  "%255C%25255Chome%255Crobin", "%252f/home/robin"])
def test_a_home_from_the_root_is_tried_from_the_first_of_its_slashes_only(text):
    # Tried again from each escaped slash, a long run of them with no home after it would be
    # read to its end once per slash.
    pattern = re.compile(redaction._written("/home/robin"), re.IGNORECASE)
    assert pattern.match(text, 0)
    assert [at for at in range(1, len(text)) if pattern.match(text, at)] == []


@pytest.mark.parametrize("pattern, text", [
    (redaction._ADDRESS, "ip_2001:db8::1"),
    (redaction._ADDRESS, "id7192.168.1.5"),
    (redaction._ADDRESS, "src_192.168.1.5.443"),
    (redaction._MAC, "ch0a:1b:2c:3d:4e:5f"),
    (redaction._MAC, "ch0a1b.2c3d.4e5f"),
])
def test_a_rule_for_an_address_tries_a_word_from_its_first_letter_only(pattern, text):
    # A run glued to a word is found from the word's start. Tried again from each letter of the
    # word, a long word with nothing to find would be read to its end once per letter.
    assert pattern.match(text, 0).group() == text
    assert pattern.match(text, 1) is None


#: Runs the rule for addresses reads, as a text writes them: near misses (a time, a ratio, a MAC,
#: colons alone, groups that one too long breaks, a zone, digits and dots, zeros) and addresses
#: with more beside them.
_RUNS = ["12:30:45", "12:30:45.250", "16:9", "fe80:", "1:2:3:4", "aa:bb:cc:dd:ee:ff:01:02:03",
         ":" * 42, "1:2:3:4:5:6:7:abcde:" * 3, "fe80::1%" + "eth0." * 10, "12:" + "1.2." * 10,
         "0:" * 21, "a::1:" * 8, "1::1:1" * 7, "::a:" * 10, "2001:db8::192.0.2.1:443",
         "2001:db8:1:2:3:4:5:6:443", "1:2:3:4:5:6:7:8:1:2:3:4:5:6:7:8:9"]


def _counting(monkeypatch, most: int) -> tuple[list[str], list[str]]:
    """The runs the rule for addresses is handed and what it asks ipaddress, which fails as soon
    as either is more than *most*."""
    runs, asked = [], []
    pattern = redaction._ADDRESS

    def finditer(text):
        for found in pattern.finditer(text):
            runs.append(found.group())
            assert sum(map(len, runs)) <= most, f"read more than {most} letters"
            yield found

    def ip_address(written):
        asked.append(written)
        assert len(asked) <= most, f"asked about more than {most} times"
        return ipaddress.ip_address(written)

    monkeypatch.setattr(redaction, "_ADDRESS", SimpleNamespace(finditer=finditer))
    monkeypatch.setattr(redaction, "ipaddress", SimpleNamespace(ip_address=ip_address))
    return runs, asked


@pytest.mark.parametrize("mebibyte", [False, True])
@pytest.mark.parametrize("shape", _RUNS)
def test_a_text_is_read_once_and_each_run_is_asked_about_once(shape, mebibyte, monkeypatch):
    # In a line and as a mebibyte of the shape, with no other rule's mark between: the runs
    # hold no letter twice, and the question is the run whole, however long it is.
    text = ((shape * (1 + (1 << 20) // len(shape)))[: 1 << 20] if mebibyte
            else f"at 14:05:09 {shape} now")
    runs, asked = _counting(monkeypatch, len(text))
    list(redaction._addresses(text))
    assert runs and sum(map(len, runs)) <= len(text)
    assert len(asked) <= len(runs)


@pytest.mark.parametrize("text", [":" * 5000, "1:2:3:4:5:6:7:abcde:" * 300, "a::1:" * 1000,
                                  "12:30:" + "1.2." * 1000])
@pytest.mark.parametrize("after", ["", "!", " z", ":", ". ", "%"])
def test_a_run_is_found_to_the_end_of_its_signs_whatever_follows(text, after):
    # Once a run has started, nothing can make it fail, so it is never tried again from a later
    # place: a text is read once, however its runs end.
    assert redaction._ADDRESS.match(text + after).end() == len(text) + after.startswith(
        (":", "."))


#: Near misses of every rule: each is a step short of what the rule takes out, many times over.
_NEAR = ["a" * 40000, "1" * 40000, "-" * 40000, ":" * 40000, "\\" * 40000, "/" * 40000,
         " " * 40000, '"' * 40000, "." * 40000, "@" * 40000, "*" * 40000,
         ("a:" * 7 + "abcde:") * 2500, ("aa:" * 5 + "x ") * 2500, "1." * 20000,
         "12.34 " * 7000, "a@" * 20000, "x@" + "a." * 20000, "/" + "homes/" * 6000, "Z:" * 20000,
         "passw0rd " * 5000, "a=" * 20000, "-" + "a-" * 20000, "aaaa." * 8000,
         "zzzz000" * 6000, "join " * 8000, "join=" * 8000, "RECOVERED " * 4000,
         "%" + "25" * 20000, "%2525" * 8000, "%25" * 13000]
_NEAR_WORDS = ["password", "--password,", "token=,", "Basic,", "Bearer,", "://cam", "://a:b",
               "-----BEGIN PRIVATE KE", "-----BEGIN " + "A" * 900, "ghp_" + "a" * 19,
               "github_pat_" + "a" * 19, "a@b", "C:x", "/homes/x", "/home", "aaaa.bbbb.ccc",
               "aa:bb:cc:dd:ee", "1.2.3", "fe80:", "37.77490,", "lat", "lat=", "WPA*03*",
               "WPA*0", "COM", "COMx", "/dev/", "/dev/sda", "Lantern Cov", "aaa0000", "join -a",
               "KEY FOUND!", "RECOVERED", "//", "\\\\?\\UNC", "2026-11-24-10-20", "std::x",
               "&amp;sig=", "%26jwt=", "?a=1\n&", "Jane2", "C%3A", "%3A%5C", "%5C%5C",
               "%2F%2F", "%2Fhome", "%3F", "%3Fsig%3", "%5CJanet", "%2525", "%25253Fsig%2525",
               "%255C%255CJanet", "C%25253A%2525"]


def _near_misses() -> str:
    lines = [*_NEAR, *(" ".join(_NEAR_WORDS) for _ in range(300))]
    text = "\n".join(lines)
    return (text * (1 + (1 << 20) // len(text)))[: 1 << 20]


def test_a_long_run_of_password_labels_is_masked_within_the_time_limit():
    # A runaway pattern must not strand the test process.
    script = """
import json
from src.core.redaction import Known, redact

done = redact("password " * 5000, Known())
print(json.dumps([done.text, done.removed]))
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            check=True, timeout=15)
    assert json.loads(result.stdout) == ["<secret><secret> ", {"secret": 2}]


def test_a_mebibyte_of_near_misses_with_the_most_values_comes_back_whole():
    # Count operations because elapsed time depends on machine load.
    text = _near_misses()
    names = tuple(f"aaa{number:04}b" for number in range(redaction.MOST_VALUES // 2))
    secrets = tuple(f"zzzz{number:04}y" for number in range(redaction.MOST_VALUES // 2))
    known = Known(secrets=secrets, network_names=names, device_names=("Lantern Cove",),
                  homes=("/home/robin",), ports=("rfc2217://cove.example:4000",))
    done = redact(text, known)
    assert (len(text), done.removed, done.text == text) == (1 << 20, {}, True)


@pytest.mark.parametrize("text", [
    "\x00\ud800\udfff", "İ" * 50, "::::", "999.999.999.999", "fe80::%", "١٢٣.٤٥٦٧٨٩ ١٢.٣٤٥٦",
    "-----BEGIN", "lat=-", "token=\"", "'password':'", "\\\\", "C:\\", "~", "<secret>", "%",
    "WPA*01*", "COM99999999999999999999", "ﬀ" * 10, "\r\n" * 10,
])
def test_any_text_comes_back_without_an_exception(text):
    known = Known(secrets=("ﬀﬀﬀﬀ",), network_names=("İİİ", "ǅǅǅ"), homes=("C:\\Users\\Robin",),
                  ports=("COM1",))
    assert isinstance(redact(text, known).text, str)


#: What a word may end in right before an address or a MAC: letters, digits and an underscore,
#: hex letters and digits among them, and a letter and a digit that are not ASCII.
GLUED = ["ip_", "x", "7", "_", "id12345", "dead", "é", "ünit" + chr(0x663)]


@pytest.mark.parametrize("glue", GLUED)
@pytest.mark.parametrize("address", FORMS + WITH_A_TAIL + HOLDING)
def test_an_address_right_after_a_word_goes_with_the_word(address, glue):
    for around in AROUND:
        check(around.format(glue + address), Known(), around.format("<address>"), {"address": 1})


@pytest.mark.parametrize("beside", BESIDE)
@pytest.mark.parametrize("address", FORMS)
def test_no_group_of_an_address_right_after_a_word_is_left_whatever_it_stands_beside(address,
                                                                                    beside):
    groups = {group.lower() for group in _HEX_RUN.findall(f"{address.partition('%')[0]}:{OTHER}")}
    for glue in ("ip_", "q", "7", "_", "id12345", "dead"):
        done = redact(beside.format(glue + address, other=OTHER), Known())
        assert not groups & {left.lower() for left in _HEX_RUN.findall(done.text)}, done.text
        assert glue not in done.text and set(done.removed) == {"address"}, done.text


@pytest.mark.parametrize("text, out", [
    ("ch10a:1b:2c:3d:4e:5f", "<mac>"),
    ("seen ch10a:1b:2c:3d:4e:5f now", "seen <mac> now"),
    ("x0a-1b-2c-3d-4e-5f and _0A:1B:2C:3D:4E:5F", "<mac> and <mac>"),
    ("wlan_aa:bb:cc:dd:ee:ff:01:02", "<mac>"),
    ("f0a:1b:2c:3d:4e:5f", "<mac>"),
    ("mac:0a:1b:2c:3d:4e:5f", "<mac>"),
    ("dec:aa:bb:cc:dd:ee:ff", "<mac>"),
    ("x0a1b.2c3d.4e5f and f0a1b.2c3d.4e5f", "<mac> and <mac>"),
])
def test_a_mac_right_after_a_word_goes_with_the_word(text, out):
    check(text, Known(), out, {"mac": out.count("<mac>")})


@pytest.mark.parametrize("glue", GLUED)
@pytest.mark.parametrize("written", ["14:05:09", "14:05:09.123", "16:9", "1:2:3", "fe80:",
                                     "1:2:3:4:5:6:7", "1b:2c:3d:4e:5f", "0a1b.2c3d"])
def test_a_run_right_after_a_word_with_nothing_to_take_out_stays_with_the_word(written, glue):
    for around in AROUND:
        text = around.format(glue + written)
        check(text, Known(), text, {})


@pytest.mark.parametrize("glue", ["ip_", "x", "_", "Zoom"])
@pytest.mark.parametrize("written", ["::1", "::", "::ffff:127.0.0.1", "0:0:0:0:0:0:0:0:0",
                                     "::1%lo"])
def test_a_loopback_or_unspecified_address_right_after_a_word_stays_with_the_word(written, glue):
    # After a word that ends in a hex letter or a digit, "::1" is the end of another address,
    # as in "7::1", and goes.
    for around in AROUND:
        text = around.format(glue + written)
        check(text, Known(), text, {})


@pytest.mark.parametrize("glue", ["dead", "deadbeef", "7", "x_7", "_f"])
@pytest.mark.parametrize("written", ["::1", "::", "::ffff:127.0.0.1"])
def test_a_loopback_or_unspecified_address_right_after_a_hex_word_is_the_end_of_another(written,
                                                                                         glue):
    for around in AROUND:
        check(around.format(glue + written), Known(), around.format("<address>"),
              {"address": 1})


@pytest.mark.parametrize("text, out", [
    ("é0a:1b:2c:3d:4e:5f and ünit" + chr(0x663) + "0a:1b:2c:3d:4e:5f", "<mac> and <mac>"),
    ("é0a1b.2c3d.4e5f and ünit0a-1b-2c-3d-4e-5f", "<mac> and <mac>"),
])
def test_a_mac_right_after_a_word_that_is_not_ascii_goes_with_the_word(text, out):
    check(text, Known(), out, {"mac": 2})


@pytest.mark.parametrize("text", ["at14:05:09 the flash ended", "2026-11-24T14:05:09.123Z",
                                  "sha256:3fa9 and sha1:9f2c", "a ratio of x16:9", "v1.2.3:4"])
def test_a_time_a_hash_and_a_ratio_written_after_a_word_stay(text):
    check(text, Known(), text, {})


#: What a board prints when a C++ exception ends it (libstdc++'s words, with the name of the
#: exception), a frame of a backtrace as a tool names it, and names of a scope. A word on each
#: side of the double colon holds a letter that is no hex digit.
SCOPES = ["terminate called after throwing an instance of 'std::bad_alloc'",
          "  what():  std::bad_alloc", "throwing an instance of 'std::length_error'",
          "0x400d2f6c: BLEDevice::init(std::string) at BLEDevice.cpp:123",
          "esp32::ble::Device::init failed", "in Foo::bar and xyz::uvw"]


@pytest.mark.parametrize("text", SCOPES)
def test_a_name_in_a_scope_of_cpp_is_no_address(text):
    check(text, Known(), text, {})


#: A file named after the moment it was made, with the date and the time of day written with
#: dashes.
DATED = ["saved capture-2026-11-24-10-20-30.pcap", "capture_2026-11-24-10-20-30-123.pcap",
         "2026-11-24-10-20-30", "log 1999-01-31-23-59-59.txt"]


@pytest.mark.parametrize("text", DATED)
def test_a_date_and_a_time_of_day_written_with_dashes_is_no_mac(text):
    check(text, Known(), text, {})


@pytest.mark.parametrize("text, out", [
    ("ns::2001:db8::1 up", "<address> up"),
    ("ip_fe80::1 and std::fe80::7", "<address> and <address>"),
    ("x_fe80::abc then Foo::7", "<address> then <address>"),
    ("dead::beef", "<address>"),
    ("port1234-56-78-90-12-34 up", "<mac> up"),
    ("at 2026-11-24-1a-20-30 and 2026-13-24-10-20-30", "at <mac> and <mac>"),
    ("ch10a-1b-2c-3d-4e-5f", "<mac>"),
    ("ip_2001:db8::gateway", "<address>gateway"),
    ("x12026-11-24-10-20-30 and seen 26-11-24-10-20-30", "<mac> and seen <mac>"),
    ("2026-00-24-10-20-30 2026-11-00-10-20-30 2026-11-32-10-20-30", "<mac> <mac> <mac>"),
    ("2026-11-24-25-20-30 2026-11-24-10-60-30 2026-11-24-10-20-60", "<mac> <mac> <mac>"),
    ("2026-11-24-10-20-30-aa", "<mac>"),
])
def test_an_address_beside_a_scope_and_a_mac_like_a_date_still_go(text, out):
    # A scope is two names: a group of hex digits on either side is an address. A run of pairs
    # that no date and time of day can be goes as a MAC.
    check(text, Known(), out, {kind: out.count(f"<{kind}>") for kind in ("address", "mac")
                               if f"<{kind}>" in out})


_SCOPE_SHAPES = {"a long name": "std::" + "bq" * 100000, "short names": "g::" * 100000,
                 "a chain": "Foo::" * 100000, "pairs": "2026-11-24-10-20-30" + "-11" * 100000,
                 "files": "capture-2026-11-24-10-20-30.pcap " * 20000}


@pytest.mark.parametrize("shape", _SCOPE_SHAPES.values(), ids=_SCOPE_SHAPES.keys())
def test_the_words_beside_a_scope_and_the_pairs_of_a_date_are_read_once(shape, monkeypatch):
    # The letters the word after each double colon and each run of pairs are read for, summed:
    # a rule that read on from there to the end of the text would pass twice its length.
    handed: list[int] = []
    for name in ("_WORD", "_DATE_TIME"):
        monkeypatch.setattr(redaction, name, _Handed(getattr(redaction, name), handed))
    assert redact(shape, Known()).text == shape
    assert sum(handed) <= 2 * len(shape)


@pytest.mark.parametrize("text, out", [
    ("seen at id7192.168.1.5 now", "seen at <address> now"),
    ("eth0192.168.1.5:8080 up", "<address>:8080 up"),
    ("ip_10.0.0.1, x1.2.3.4 and é192.0.2.1", "<address>, <address> and <address>"),
    ("host_192.168.001.023.", "<address>."),
    ("id10.0.0.0 and id7127.0.0.1", "<address> and <address>"),
    ("seen at gw.ip7192.168.1.5 now", "seen at gw.<address> now"),
])
def test_an_ipv4_address_right_after_a_word_with_a_letter_goes_with_the_word(text, out):
    # Where the word's digits end and the address's begin cannot be told, so the word goes when
    # the address may be any one of the ways to read it: 10.0.0.0 and 27.0.0.1 here.
    check(text, Known(), out, {"address": out.count("<address>")})


@pytest.mark.parametrize("text", ["1234.1.1.1 and 12345.1.1.1", "ip_0.0.0.0", "x1.2.3",
                                  "x1.2.3.4567", "x1.2.3.2550",
                                  "v1.2.3.4.5.6", "x1.2.3.4.123456", "ip_0.0.0.0.80",
                                  "id999.999.999.999", "ab.1.2.3.999"])
def test_digits_and_dots_with_no_letter_before_them_or_no_address_in_them_stay(text):
    check(text, Known(), text, {})


@pytest.mark.parametrize("text, out", [
    ("from src_192.168.1.5.443 now", "from <address> now"),
    ("id7192.168.1.5.80 ok", "<address> ok"),
    ("IP src_10.0.0.7.51515 > dst_10.0.0.8.443: Flags", "IP <address> > <address>: Flags"),
    ("v1.2.3.4.5", "<address>"),
])
def test_an_ipv4_address_after_a_word_goes_with_the_port_after_it(text, out):
    check(text, Known(), out, {"address": out.count("<address>")})


@pytest.mark.parametrize("text, out", [
    ("copied file://nas/share/x.pcap", "copied <path>.pcap"),
    ("copied file:////nas/share/x.pcap", "copied <path>.pcap"),
    ("smb://nas/share/x.pcap\nSMB://NAS/share", "<path>.pcap\n<path>"),
    ('{"from": "smb://nas/share/x.pcap"}', '{"from": "<path>.pcap"}'),
    ("u=file%3A%2F%2Fnas%2Fshare%2Fx.pcap", "u=<path>.pcap"),
])
def test_a_file_or_smb_address_with_a_host_is_a_share(text, out):
    check(text, Known(), out, {"path": 1 + ("SMB:" in text)})


@pytest.mark.parametrize("text", ["file:///tmp/x.log", "https://nas/share", "profile://nas/x",
                                  "smb:/x", "file:/nas"])
def test_a_file_address_with_no_host_or_another_scheme_is_no_share(text):
    check(text, Known(), text, {})


#: The lines of a PuTTY key before its private lines. The name of its first holds "Key", so the
#: algorithm after it goes as a secret.
PPK_PUBLIC = ("PuTTY-User-Key-File-3: ssh-ed25519\nEncryption: none\n"
              "Comment: ed25519-key-20261124\nPublic-Lines: 2\nAAAAC3NzaC1lZDI1NTE5AAAAIOd1\n"
              "bGlja2V5ZGF0YQ==\n")
PPK_SAID = PPK_PUBLIC.replace("ssh-ed25519", "<secret>")
PPK_PRIVATE = ["AAAAIGJhc2U2NGRhdGFvZmFwcml2YXRla2V5", "ZGF0YW9mdGhlc2Vjb25k"]


def _keyed(lines: int, eol: str = "\n") -> str:
    return eol.join(["<key>"] * lines)


@pytest.mark.parametrize("text, out, lines", [
    (f"{PPK_PUBLIC}Private-Lines: 2\n" + "\n".join(PPK_PRIVATE) + "\nPrivate-MAC: 0a1b\nnext",
     PPK_SAID + _keyed(5), 5),
    (f"{PPK_PUBLIC}Private-Lines: 2\r\n" + "\r\n".join(PPK_PRIVATE) + "\r\nPrivate-MAC: 0a1b",
     PPK_SAID + _keyed(4, "\r\n"), 4),
    (f"Private-Lines: 1\n{PPK_PRIVATE[0]}\n{PPK_PRIVATE[1]}", _keyed(3), 3),
    (f"Private-Lines: 3\n{PPK_PRIVATE[0]}\nPrivate-MAC: 0a1b", _keyed(3), 3),
    (f"Private-Lines: 1\n{PPK_PRIVATE[0]}", _keyed(2), 2),
    (f"Private-Lines: 1 \t\n{PPK_PRIVATE[0]}\nnext", _keyed(3), 3),
    (f"> Private-Lines: 1\n> {PPK_PRIVATE[0]}\n> Private-MAC: 00", _keyed(3), 3),
    (f"I (5) app: Private-Lines: 2\nI (6) app: {PPK_PRIVATE[0]}\nI (7) app: {PPK_PRIVATE[1]}\n"
     "I (8) app: Private-MAC: 0a", _keyed(4), 4),
    (f'"Private-Lines: 2",\n"{PPK_PRIVATE[0]}",\n"{PPK_PRIVATE[1]}",\n"Private-MAC: 0a"',
     _keyed(4), 4),
    (f"Private-Lines: 1\n{PPK_PRIVATE[0]}  \nnext", _keyed(3), 3),
    (f"Private-Lines: 2\n  {PPK_PRIVATE[0]}\n\t{PPK_PRIVATE[1]}\t\nnext", _keyed(4), 4),
    # An unrelated log line after the header must not expose private data further down.
    (f"ssid Private-Lines: 1\n{PPK_PRIVATE[0]}", _keyed(2), 2),
    ("Private-Lines: 0\nAAAA", _keyed(2), 2),
    ("Private-Lines: 1\nwrote 4 regions", _keyed(2), 2),
    (f"I (5) app: Private-Lines: 1\nI (6) wifi: {PPK_PRIVATE[0]}", _keyed(2), 2),
    (f"> Private-Lines: 1\n{PPK_PRIVATE[0]}", _keyed(2), 2),
    (f"Private-Lines: 1\n{PPK_PRIVATE[0]} more", _keyed(2), 2),
    (f"Private-Lines: 1\nx {PPK_PRIVATE[0]}", _keyed(2), 2),
    # A name from the air can place a header at the end of a row.
    ("ssid Private-Lines: 1\nAAAAIGJhc2U2NGRhdGFvZmFwcml2YXRla2V5", _keyed(2), 2),
    # Beyond the search window only the header formatting identifies this short list item as
    # private data.
    ('"Private-Lines: 1",\n' + '"x y",\n' * 40 + '"AAAA",',
     _keyed(33) + "\n" + '"x y",\n' * 8 + "<key>", 34),
])
def test_the_private_lines_of_a_putty_key_open_a_first_line_s_reach(text, out, lines):
    done = redact(text, Known())
    same = done.text == out
    assert same
    assert done.removed == {"private-key": 1, **({"secret": 1} if PPK_SAID in out else {})}
    assert done.key_lines == lines


@pytest.mark.parametrize("text", ["Private-Lines: 12345\nAAAA", "Private-Lines: x\nAAAA",
                                  "Private-Lines: 1 more\nAAAA"])
def test_a_private_lines_header_with_no_line_of_a_key_after_it_stays(text):
    check(text, Known(), text, {})


def test_a_literal_key_data_marker_only_extends_an_open_guard():
    marker = "<key-data>"
    plain = ["x y"] * 40
    before = [marker, *plain]
    stream = redaction.SecretRun()
    text = "\n".join(before)
    assert stream.log_text(text) == text
    assert redact(text, Known()).key_lines == 0

    lines = [BEGIN, *plain, marker, *plain]
    original = "\n".join(lines)
    masked = stream.log_text(original)
    guarded = ["<redacted>"] * 32 + plain[32:]
    assert masked.splitlines() == [BEGIN, *guarded, marker, *guarded]
    for source in (original, masked):
        report = redact(source, Known())
        assert report.key_lines == 66
        assert report.text.splitlines() == (["<key>"] * 33 + plain[32:]) * 2
        assert report.removed == {"private-key": 1}


def test_a_line_ending_in_signs_in_a_begin_s_dress_stays_past_the_reach():
    # The PuTTY header format distinguishes private data followed by punctuation from a word at
    # the end of a sentence.
    text = f"> {BEGIN}\n" + "> x y\n" * 40 + "> done."
    done = redact(text, Known())
    same = done.text == "<key>\n" * 33 + "> x y\n" * 8 + "> done."
    assert same
    assert done.key_lines == 33


SSH2 = ("---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----\n"
        'Comment: "rsa-key-20261124 a comment that runs over the end of its l\\\n'
        'ine and on"\n'
        "P2/56wAAAi4AAAA3aWYtbW9kbntzaWdue3JzYS1wa2NzMS1zaGExfSxlbmNyeXB0e3Jz\n"
        "YS1wa2NzMXYyLW9hZXB9fQAAAARub25lAAAB3wAAAdsAAAARAQABAAAH\n")


#: What stays of SSH2 when the key goes by its letters: its comment, which goes on over a line
#: end after a backslash, so the key is not written plainly.
SSH2_SAID = ('<private-key>\nComment: "rsa-key-20261124 a comment that runs over the end of '
             'its l\\\nine and on"\n<private-key>\n<private-key>\n')


@pytest.mark.parametrize("text, out", [
    ("---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----\nComment: \"rsa-key-20261124\"\n"
     + SSH2.split('on"\n')[1] + "---- END SSH2 ENCRYPTED PRIVATE KEY ----\nwrote 4 regions",
     "<private-key>\nwrote 4 regions"),
    (f"{SSH2}---- END SSH2 ENCRYPTED PRIVATE KEY ----\nwrote 4 regions",
     f"{SSH2_SAID}---- END SSH2 ENCRYPTED PRIVATE KEY ----\nwrote 4 regions"),
    (f"{SSH2}wrote 4 regions", f"{SSH2_SAID}wrote 4 regions"),
])
def test_a_key_between_four_dash_ssh2_lines_is_a_private_key(text, out):
    _whole_key(text)


#: Long texts of PuTTY's private lines: a header that counts more lines than follow it, a
#: header in every line, a header with blanks, lines of base64 with no header, quoted keys, a
#: long dress before a header, and headers that fail after their name.
_PUTTY_SHAPES = {"more than follow": "Private-Lines: 9999\n" + "AAAA\n" * 200000,
                 "a header a line": "Private-Lines: 9999\n" * 50000,
                 "blanks": "Private-Lines:" + " " * 1000000,
                 "keys": ("Private-Lines: 2\nAAAA\nBBBB\nPrivate-MAC: 0a\n") * 30000,
                 "no header": "AAAA\n" * 200000,
                 "quoted keys": ("> Private-Lines: 2\n> AAAA\n> BBBB\n> Private-MAC: 0a\n") * 30000,
                 "a long dress": "x " * 500000 + "Private-Lines: 1\nAAAA",
                 "names that fail": "Private-Lines: x " * 60000}


#: Words glued to near misses of an address and of a MAC, and words with no run after them.
_GLUED_RUNS = ["at12:30:45", "T14:05:09.250Z", "x16:9", "sha256:3fa9", "id" + "1" * 40 + ":2:3",
               "q" * 40 + "1:2:3:4", "ip_fe80:", "w" + "1:" * 7, "ab_aa:bb:cc:dd:ee",
               "a" * 50, "1" * 50, "_" * 50, "g" * 30 + "::", "x0a1b.2c3d",
               "id" + "1" * 40 + ".2.3", "a1" * 30 + ".1.1", "x" + "1." * 20, "ip_999.999.1.1",
               "q" * 100000 + "1.2.3", "x1.2.3.4.123456", "x" + "1.2.3.4." * 10]


@pytest.mark.parametrize("mebibyte", [False, True])
@pytest.mark.parametrize("shape", _GLUED_RUNS, ids=[shape[:40] for shape in _GLUED_RUNS])
def test_a_text_of_words_glued_to_near_misses_is_read_once(shape, mebibyte, monkeypatch):
    # ipaddress is asked at most once a run, and an IPv4 address glued to a word once for each
    # of the three ways its first part may be read. The count fails as soon as it passes that.
    text = ((f"{shape} " * (1 + (1 << 20) // (len(shape) + 1)))[: 1 << 20] if mebibyte
            else f"at 14:05:09 {shape} now")
    read = {"may": 0, "asked": 0}
    pattern = redaction._ADDRESS

    def finditer(text):
        for found in pattern.finditer(text):
            read["may"] += 3 if found["digits"] else 1
            yield found

    def ip_address(written):
        read["asked"] += 1
        assert read["asked"] <= read["may"]
        return ipaddress.ip_address(written)

    monkeypatch.setattr(redaction, "_ADDRESS", SimpleNamespace(finditer=finditer))
    monkeypatch.setattr(redaction, "ipaddress", SimpleNamespace(ip_address=ip_address))
    assert list(redaction._addresses(text)) == []


def test_a_mebibyte_of_words_glued_to_near_misses_comes_back_whole():
    text = " ".join(_GLUED_RUNS) + "\n"
    text = (text * (1 + (1 << 20) // len(text)))[: 1 << 20]
    assert redact(text, Known()).text == text


#: The data of a key, made up: lines of base64's letters, the last with its padding.
KEY_LINES = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nBKcwggSjAgEAAoIBAQC7+/x\nZmFrZQ=="
PROSE = "the flash ended at 12:00:01\nwrote 4 regions"
#: The lines of a made-up key, the last one short, and a line of prose after it.
KEY_DATA = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7+/x", "ZmFrZQ=="]
BEGIN = "-----BEGIN PRIVATE KEY-----"
END = "-----END PRIVATE KEY-----"
AFTER = "wrote 4 regions"
#: The mark a key's BEGIN and each run of its letters are put in the place of.
K = "<private-key>"
#: A line another task logged between two lines of a key.
OTHER_TASK = "I (812) wifi: connected"


@pytest.mark.parametrize("text, out", [
    (f"{PEM}\n{PROSE}", f"<private-key>\n{PROSE}"),
    (f"{BEGIN} {KEY_DATA[0]} {KEY_DATA[2]} {END} then",
     "<private-key> <private-key>"),
    (f'{{"pem": "{BEGIN}\\n{KEY_DATA[0]}\\n\\n{KEY_DATA[2]}\\n=njUN\\n{END}\\n"}}',
     '{"pem": "<private-key>\\n"}'),
    (f"-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B\n\n"
     f"{KEY_LINES}\n-----END RSA PRIVATE KEY-----\n{PROSE}", f"<private-key>\n{PROSE}"),
    (f"{BEGIN}\n\n{END} then", "<private-key> then"),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: 1\n-----END PGP PRIVATE KEY BLOCK-----",
     "<private-key>"),
    (f"-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: Made Up 1.0\n\nlQOYBGV0ZXN0MIIEvQIB\n"
     f"{KEY_LINES}\n=njUN\n-----END PGP PRIVATE KEY BLOCK-----\n{PROSE}",
     f"<private-key>\n{PROSE}"),
    (f"-----BEGIN PRIVATE KEY\n{KEY_LINES}\n{END}\n{PROSE}", f"<private-key>\n{PROSE}"),
    (f"I (101) app: {BEGIN}\nI (102) app: \nI (103) app: MIIEvQIBADANBgkqhkiG\n"
     f"I (104) app: {END}\nI (105) app: done",
     "I (101) app: <private-key>\nI (105) app: <private-key>"),
    (f'[\n"{BEGIN}",\n"{KEY_DATA[0]}",\n"{KEY_DATA[2]}",\n"{END}"\n]', '[\n"<private-key>"\n]'),
    (f'"{BEGIN}\\n"\n"{KEY_DATA[0]}\\n"\n"{END}\\n";', '"<private-key>\\n";'),
    (f"boot\rI (101) app: {BEGIN}\rI (102) app: {KEY_DATA[0]}\rI (103) app: {END}\rdone",
     "boot\rI (101) app: <private-key>\rdone"),
    # A record's number of more digits, data set in by a tab, blanks after the BEGIN, a string's
    # escapes of CRLF, and sixteen letters on one line.
    (f"I (99) app: {BEGIN}\nI (100) app: {KEY_DATA[0]}\nI (101) app: {END}\ndone",
     "I (99) app: <private-key>\ndone"),
    (f"{BEGIN}\n\t{KEY_DATA[0]}\n {KEY_DATA[2]}\n{END}", "<private-key>"),
    (f"{BEGIN} \n{KEY_DATA[0]}\n{END}", "<private-key>"),
    (f'"{BEGIN}\\r\\n"\n"{KEY_DATA[0]}\\r\\n"\n"{END}\\r\\n";', '"<private-key>\\r\\n";'),
    (f"{BEGIN} MIIEvQIBADANBgkq {END}", "<private-key>"),
])
def test_a_private_key_written_whole_and_plainly_goes_to_its_end_line(text, out):
    check(text, Known(), out, {"private-key": 1})


def test_a_key_that_begins_on_the_line_another_ended_on_wears_what_stands_after_that_end():
    check(f"{PEM} x {BEGIN}\n x {KEY_DATA[0]}\n x {END}\ndone", Known(),
          "<private-key> x <private-key>\ndone", {"private-key": 2})


def test_each_key_is_counted_and_short_ambiguous_words_between_them_are_masked():
    key = f"{BEGIN}\n{KEY_LINES}\n{END}"
    check(f"{key}\none\n{key}\ntwo\n{key}\nthree", Known(),
          "<private-key>\n<private-key>\n<private-key>\n<private-key>\n<private-key>\n"
          "<private-key>", {"private-key": 3})


@pytest.mark.parametrize("text, out", [
    # The different formatting marks a line from another task.
    (f"I (101) app: {BEGIN}\nI (102) app: {KEY_DATA[0]}\nI (103) wifi: connected\n"
     f"I (104) app: {KEY_DATA[1]}\nI (105) app: {END}\ndone",
     f"I (101) app: {K}\nI (102) app: {K}\nI (103) wifi: connected\nI (104) app: {K}\n"
     f"I (105) app: {END}\ndone"),
    (f"{BEGIN}\n{KEY_LINES}\nnot base64 here\n{END}\n{PROSE}",
     f"{K}\n{K}\n{K}\n{K}\nnot base64 here\n{END}\n{PROSE}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{OTHER_TASK}\n{KEY_DATA[1]}\n{END}\n{AFTER}",
     f"{K}\n{K}\n{OTHER_TASK}\n{K}\n{END}\n{AFTER}"),
    (f"{BEGIN}\n{OTHER_TASK}\n{END}", f"{K}\n{OTHER_TASK}\n{END}"),
    # Headers in a key whose format has none, after the data, or with no Proc-Type first.
    (f"{BEGIN}\nflash: failed at 0x10000\nerase: ok\n{END}",
     f"{K}\nflash: failed at 0x10000\nerase: ok\n{END}"),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBGV0ZXN0MIIEvQIB\nVersion: 1\n"
     "-----END PGP PRIVATE KEY BLOCK-----",
     f"{K}\n{K}\nVersion: 1\n-----END PGP PRIVATE KEY BLOCK-----"),
    ("-----BEGIN RSA PRIVATE KEY-----\nDEK-Info: AES-128-CBC,0A1B\nProc-Type: 4,ENCRYPTED\n\n"
     f"{KEY_DATA[0]}\n-----END RSA PRIVATE KEY-----",
     f"{K}\nDEK-Info: AES-128-CBC,0A1B\nProc-Type: 4,ENCRYPTED\n\n{K}\n"
     "-----END RSA PRIVATE KEY-----"),
    (f"-----BEGIN RSA PRIVATE KEY-----\n\nProc-Type: 4,ENCRYPTED\n{KEY_DATA[0]}\n"
     "-----END RSA PRIVATE KEY-----",
     f"{K}\n\nProc-Type: 4,ENCRYPTED\n{K}\n-----END RSA PRIVATE KEY-----"),
    # Fifteen letters on one line are a short line, which comes only after a long one.
    (f"{BEGIN} MIIEvQIBADANBgk {END}", f"{K} MIIEvQIBADANBgk {END}"),
    # A header's name starts with a letter.
    (f"-----BEGIN PGP PRIVATE KEY BLOCK-----\n2a: kept\n\n{KEY_DATA[0]}\n"
     "-----END PGP PRIVATE KEY BLOCK-----",
     f"{K}\n2a: kept\n\n{K}\n-----END PGP PRIVATE KEY BLOCK-----"),
    # Short lines before the data, three short lines, data after a short line.
    (f"{BEGIN}\nok\n{KEY_DATA[0]}\n{END}", f"{K}\nok\n{K}\n{END}"),
    (f"{BEGIN}\nok\n{END}", f"{K}\nok\n{END}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\nab\ncd\nef\n{END}", f"{K}\n{K}\n{K}\ncd\nef\n{END}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\nab\n{KEY_DATA[1]}\n{END}", f"{K}\n{K}\n{K}\n{K}\n{END}"),
    # A blank inside a line of data, and an END line in another dress.
    (f"{BEGIN}\nMIIEvQIBADANBgkq hkiG9w0BAQEFAASC\n{END}", f"{K}\n{K} {K}\n{END}"),
    (f"> {BEGIN}\n> {KEY_DATA[0]}\n{END}", f"> {K}\n> {K}\n{END}"),
    # Only the prefix or suffix matches, or the line is too short for both.
    (f'[\n"{BEGIN}",\n"{KEY_DATA[0]}"\n"{END}",\n]', f'[\n"{K}",\n"{K}"\n"{END}",\n]'),
    (f"> {BEGIN}\n> {KEY_DATA[0]}\nx {KEY_DATA[1]}\n> {END}", f"> {K}\n> {K}\nx {K}\n> {END}"),
    (f'[\n"{BEGIN}",\n"{KEY_DATA[0]}",\n",\n"{END}"\n]', f'[\n"{K}",\n"{K}",\n",\n"{END}"\n]'),
    # On one line, with more than the key's data between its BEGIN and its END.
    (f'{{"log": "{BEGIN}\\njoining with x\\n{END}"}}',
     f'{{"log": "{K}\\njoining with x\\n{END}"}}'),
    (f"{BEGIN} MIIEvQ {KEY_DATA[0]} {END} then", f"{K} MIIEvQ {K} {END} then"),
    (f"{BEGIN} {KEY_DATA[0]} x:y {END} then", f"{K} {K} x:y {END} then"),
    (f'[{{"ssid": "{BEGIN}", "ch": 6}}, {{"ssid": "HomeNet", "ch": 1}}, '
     f'{{"ssid": "{END}", "ch": 11}}]',
     f'[{{"ssid": "{K}", "ch": 6}}, {{"ssid": "HomeNet", "ch": 1}}, '
     f'{{"ssid": "{END}", "ch": 11}}]'),
])
def test_a_key_with_any_other_line_between_its_begin_and_its_end_goes_by_its_letters(text, out):
    # Its END line closes nothing and stays, and so does every line that is not the key's.
    _whole_key(text)


@pytest.mark.parametrize("text, out", [
    (f"note\n{BEGIN}\n{KEY_LINES}\n{PROSE}", f"note\n{K}\n{K}\n{K}\n{K}\n{PROSE}"),
    ("-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n"
     f"DEK-Info: AES-128-CBC,0A1B2C3D4E5F60718293A4B5C6D7E8F9\n\n{KEY_LINES}\n{PROSE}",
     f"{K}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,{K}\n\n{K}\n{K}\n{K}\n{PROSE}"),
    (f"-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: Made Up 1.0\nComment: for a test\n\n"
     f"lQOYBGV0ZXN0\n{KEY_LINES}\n=njUN\n{PROSE}",
     f"{K}\nVersion: Made Up 1.0\nComment: for a test\n\nlQOYBGV0ZXN0\n{K}\n{K}\n{K}\n=njUN\n"
     f"{PROSE}"),
    (f"{BEGIN} MIIEvQIBADANBgkq hkiG9w0BAQEFAASC\n{PROSE}", f"{K} {K} {K}\n{PROSE}"),
    (f'{{"pem": "{BEGIN}\\n{KEY_DATA[0]}\\n", "port": "COM5"}}\nwrote it',
     f'{{"pem": "{K}\\n{K}\\n", "port": "<port-1>"}}\nwrote it'),
    (f"{PROSE}\n-----BEGIN OPENSSH PRIVATE KEY-----", f"{PROSE}\n{K}"),
    (f"{PROSE}\n-----BEGIN OPENSSH PRIVATE KEY-----\n", f"{PROSE}\n{K}\n"),
    (f"{BEGIN}\r\n{KEY_DATA[0]}  \r\nZmFrZQ==\t\r\n{PROSE}", f"{K}\r\n{K}  \r\n{K}\t\r\n{PROSE}"),
    (f"{BEGIN}\r{KEY_DATA[0]}\rZmFrZQ==\r{PROSE}", f"{K}\r{K}\r{K}\r{PROSE}"),
    (f"{BEGIN}\n\n  \n{KEY_LINES}\n{PROSE}", f"{K}\n\n  \n{K}\n{K}\n{K}\n{PROSE}"),
    (f"{BEGIN}\n\n{PROSE}", f"{K}\n\n{PROSE}"),
    (f"{BEGIN}\nVersion: 2.0\n{PROSE}", f"{K}\nVersion: 2.0\n{PROSE}"),
    (f"-----BEGIN PGP PRIVATE KEY BLOCK-----\n{KEY_LINES}\nboard: ready",
     f"{K}\n{K}\n{K}\n{K}\nboard: ready"),
    (f"-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkq hkiG9w0BAQEFAASC\n{PROSE}",
     f"{K}\n{K} {K}\n{PROSE}"),
    (f"{BEGIN}\n  MIIEvQIBADANBgkq\n\tZmFrZQ==\n{PROSE}", f"{K}\n  {K}\n\t{K}\n{PROSE}"),
    # Fifteen letters in a row are no run of a key.
    (f"{BEGIN}\n{KEY_DATA[0]}\nunderestimation is fine\n{AFTER}",
     f"{K}\n{K}\nunderestimation is fine\n{AFTER}"),
])
def test_a_key_cut_off_loses_its_begin_and_its_runs_and_its_lines_stay(text, out):
    _whole_key(text)


@pytest.mark.parametrize("text, out", [
    (f"> {BEGIN}\n> {KEY_DATA[0]}\n> {KEY_DATA[2]}\n> ok then", f"> {K}\n> {K}\n> {K}\n> ok then"),
    (f'"{BEGIN}\\n"\n"{KEY_DATA[0]}\\n" \\\n"{KEY_DATA[2]}\\n";',
     f'"{K}\\n"\n"{K}\\n" \\\n"{K}\\n";'),
    (f'["{BEGIN}",\n"{KEY_DATA[0]}",\n"{KEY_DATA[2]}"]', f'["{K}",\n"{K}",\n"{K}"]'),
    (f"{BEGIN}\n{KEY_DATA[0]}\nok.", f"{K}\n{K}\n{K}."),
    # Another dress, a line between, letters after it, and no line of data before it.
    (f"I (1) app: {BEGIN}\nI (2) app: {KEY_DATA[0]}\nI (3) wifi: {KEY_DATA[2]}",
     f"I (1) app: {K}\nI (2) app: {K}\nI (3) wifi: {KEY_DATA[2]}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\n\n{KEY_DATA[2]}", f"{K}\n{K}\n\n{KEY_DATA[2]}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{KEY_DATA[2]} ok", f"{K}\n{K}\n{KEY_DATA[2]} ok"),
    (f"{BEGIN}\n{KEY_DATA[2]}", f"{K}\n{KEY_DATA[2]}"),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{KEY_DATA[2]}\n{KEY_DATA[2]}", f"{K}\n{K}\n{K}\n{KEY_DATA[2]}"),
    (f'"{BEGIN}\\r\\n"\n"{KEY_DATA[0]}\\r\\n"\n"{KEY_DATA[2]}\\r\\n";',
     f'"{K}\\r\\n"\n"{K}\\r\\n"\n"{K}\\r\\n";'),
    # The text before the first run determines the prefix for the split line.
    (f"{BEGIN}\n{KEY_DATA[0][:16]} {KEY_DATA[0][16:]}\n{KEY_DATA[2]}", f"{K}\n{K} {K}\n{K}"),
])
def test_a_line_of_letters_alone_after_a_line_of_data_goes_in_that_line_s_dress(text, out):
    _whole_key(text)


#: Lines that hold no run of a key's letters.
QUIET = "flash ok\n"
#: A line of a key's data that is not one of KEY_DATA.
MORE_DATA = "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"


@pytest.mark.parametrize("text, out, keys", [
    (f"{BEGIN}\n" + QUIET * 31 + f"{KEY_DATA[0]}\n" + QUIET * 31 + MORE_DATA,
     f"{K}\n" + QUIET * 31 + f"{K}\n" + QUIET * 31 + K, 1),
    (f"{BEGIN}\n" + QUIET * 32 + KEY_DATA[0], f"{K}\n" + QUIET * 32 + KEY_DATA[0], 1),
    (f"{BEGIN}\n{KEY_DATA[0]}\n" + QUIET * 32 + MORE_DATA,
     f"{K}\n{K}\n" + QUIET * 32 + MORE_DATA, 1),
    # A BEGIN in one of its lines starts the count again, and is one more line of the key.
    (f"{BEGIN}\n" + QUIET * 31 + f"scan: {BEGIN}\n" + QUIET * 31 + KEY_DATA[0],
     f"{K}\n" + QUIET * 31 + f"scan: {BEGIN}\n" + QUIET * 31 + K, 1),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{AFTER}\n{BEGIN}\n{KEY_DATA[1]}\n{AFTER}",
     f"{K}\n{K}\n{AFTER}\n{BEGIN}\n{K}\n{AFTER}", 1),
    # Past the lines it reaches, a BEGIN starts a key of its own.
    (f"{BEGIN}\n{KEY_DATA[0]}\n" + QUIET * 32 + f"{BEGIN}\n{KEY_DATA[1]}",
     f"{K}\n{K}\n" + QUIET * 32 + f"{K}\n{K}", 2),
    (f"{END}\n{PROSE}\n{BEGIN}\n{KEY_LINES}\n{PROSE}\n-----BEGIN EC PRIVATE KEY-----\n"
     f"MHcCAQEEIBQ0lCpwq3RJAQhm\n{PROSE}",
     f"{END}\n{PROSE}\n{K}\n{K}\n{K}\n{K}\n{PROSE}\n-----BEGIN EC PRIVATE KEY-----\n{K}\n{PROSE}",
     1),
    # An END line ends nothing.
    (f"{BEGIN}\n{KEY_DATA[0]}\n{OTHER_TASK}\n{END}\n{KEY_DATA[1]}\n{AFTER}",
     f"{K}\n{K}\n{OTHER_TASK}\n{END}\n{K}\n{AFTER}", 1),
])
def test_a_key_that_did_not_end_plainly_goes_on_until_thirty_two_lines_hold_no_run(text, out,
                                                                                    keys):
    _whole_key(text)


def test_after_a_key_that_did_not_end_plainly_a_path_a_hash_and_a_long_name_go_too():
    # The fallback also masks nearby runs of sixteen characters. The surrounding line must
    # survive and the count must include the extra match.
    text = ("2026-11-24 10:00:00,001 WARNING cc.note: -----BEGIN PRIVATE KEY-----\n"
            "2026-11-24 10:00:01,002 INFO src.core.firmware_vault: Downloaded marauder.bin "
            "(1048576 bytes, sha256=0a1b2c3d4e5f6071)\n"
            "2026-11-24 10:00:02,003 INFO cc.wifi: loaded /spiffs/wifi/config.json\n"
            "2026-11-24 10:00:03,004 INFO cc.wifi: joined NETGEAR1234567890AB at -61 dBm\n"
            "2026-11-24 10:00:04,005 INFO cc.flash: wrote 4 regions")
    done = redact(text, Known())
    assert (done.text.splitlines() == ["<key>"] * 5) is True
    assert (done.removed, done.key_lines) == ({"private-key": 1}, 5)


@pytest.mark.parametrize("text, lines, runs", [
    (f"{BEGIN}\n{KEY_LINES}\n{END}\n{PROSE}", 5, 0),
    (f"{BEGIN}\r\n" + "\r\n".join(KEY_DATA) + f"\r\n\r\n{AFTER}", 4, 3),
    (f"{BEGIN}\r" + "\r".join(KEY_DATA) + f"\r{AFTER}", 4, 3),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{OTHER_TASK}\n{KEY_DATA[1]}\n{AFTER}", 3, 2),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{AFTER}\n{BEGIN}\n{KEY_DATA[1]}\n{AFTER}", 3, 2),
    (f'{{"pem": "{BEGIN}\\nMIIE\\n{END}\\n"}}', 1, 0),
    (f"I (101) app: {BEGIN}\nI (102) app: {KEY_DATA[0]}\nI (103) app: flash ok", 2, 1),
    (f"{BEGIN} {KEY_DATA[0]} {KEY_DATA[1]}\n{AFTER}", 1, 2),
    (f"no key here\n{PROSE}", 0, 0),
    (f"{PEM}\nfrom {WIGLE}", 4, 0),
])
def test_the_lines_that_lost_something_to_a_key_and_its_runs_are_counted(text, lines, runs):
    # A secret handed in is no key, however many lines it is on.
    done = redact(text, Known(secrets=(WIGLE,)))
    first = next((index for index, line in enumerate(text.splitlines())
                  if redaction._KEY_BEGIN.search(line)), None)
    expected = 0 if first is None else len(text.splitlines()) - first
    assert (done.key_lines == expected) is True


@pytest.mark.parametrize("text, out", [
    (f"-----BEGIN PRIVATE KEY\n{AFTER}", f"{K}\n{AFTER}"),
    (f"-----BEGIN RSA PRIVATE KEY--\n\n{AFTER}", f"{K}--\n\n{AFTER}"),
    (f"-----BEGIN PRIVATE KEY {KEY_DATA[0]}\n{AFTER}", f"{K} {K}\n{AFTER}"),
    (f"-----BEGIN PRIVATE KEY\n{KEY_DATA[0]}\n{AFTER}", f"{K}\n{K}\n{AFTER}"),
    (f"-----BEGIN PRIVATE KEY is the first line\n{AFTER}\n{END}",
     f"{K} is the first line\n{AFTER}\n{END}"),
    ("-----BEGIN RSA PRIVATE KEY\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B\n"
     "MIIEvQIBADANBgkq", f"{K}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B\n{K}"),
    ("-----BEGIN PGP PRIVATE KEY BLOCK\nVersion: 1\nlQOYBGV0ZXN0MIIEvQIB",
     f"{K}\nVersion: 1\n{K}"),
])
def test_a_begin_line_that_lost_its_dashes_begins_a_key(text, out):
    _whole_key(text)


@pytest.mark.parametrize("text, out", [
    # A BEGIN first, before a key written plainly: the key's BEGIN is a line of the first.
    (f"scan: {BEGIN}\n{BEGIN}\n{KEY_DATA[0]}\n{END}\n{AFTER}",
     f"scan: {K}\n{BEGIN}\n{K}\n{END}\n{AFTER}"),
    # A BEGIN in the middle of a key written plainly: it is no longer plain.
    (f"{BEGIN}\n{KEY_DATA[0]}\nscan: {BEGIN}\n{KEY_DATA[1]}\n{END}\n{AFTER}",
     f"{K}\n{K}\nscan: {BEGIN}\n{K}\n{END}\n{AFTER}"),
    # A trailing BEGIN with different formatting continues the first key. Matching formatting
    # starts a separate key.
    (f"{PEM}\nscan: {BEGIN}\n{OTHER_TASK}\nsha 0a1b2c3d4e5f60718293a4b5c6d7e8f9",
     f"<private-key>\nscan: {BEGIN}\n{OTHER_TASK}\nsha {K}"),
    (f"{PEM}\n{BEGIN}\n{OTHER_TASK}\nsha 0a1b2c3d4e5f60718293a4b5c6d7e8f9",
     f"<private-key>\n{K}\n{OTHER_TASK}\nsha {K}"),
    # The differently formatted markers must not expose the remaining data.
    (f"I (1) app: {BEGIN}\nI (2) app: {KEY_DATA[0]}\nI (3) app: {END}\nI (4) wifi: scan: {BEGIN}"
     f"\nI (5) wifi: scan: {END}\nI (6) app: {MORE_DATA}\nI (7) app: {END}",
     f"I (1) app: {K}\nI (4) wifi: scan: {BEGIN}\nI (5) wifi: scan: {END}\nI (6) app: {K}"
     f"\nI (7) app: {END}"),
    # Matching END and BEGIN markers separate the keys. Data can still follow the second END.
    (f"I (1) app: {BEGIN}\nI (2) app: {KEY_DATA[0]}\nI (3) app: {END}\nI (4) app: {BEGIN}"
     f"\nI (5) app: {MORE_DATA}\nI (6) app: {END}", f"I (1) app: {K}\nI (4) app: {K}"),
    (f"I (1) app: {BEGIN}\nI (2) app: {KEY_DATA[0]}\nI (3) app: {END}\nI (4) app: {BEGIN}"
     f"\nI (5) app: {END}\nI (6) app: {MORE_DATA}\nI (7) app: {KEY_DATA[1]}\nI (8) app: {END}",
     f"I (1) app: {K}\nI (4) app: {K}\nI (6) app: {K}\nI (7) app: {K}\nI (8) app: {END}"),
    # An END first and last stays: it starts nothing and closes nothing.
    (f"scan: {END}\n{PEM}\nscan: {END}", f"scan: {END}\n<private-key>\nscan: {END}"),
    # A differently formatted END inside the key forces detection by character runs.
    (f"I (1) app: {BEGIN}\nI (2) app: {KEY_DATA[0]}\nI (3) wifi: {END}\nI (4) app: {KEY_DATA[1]}"
     f"\nI (5) app: {END}", f"I (1) app: {K}\nI (2) app: {K}\nI (3) wifi: {END}\nI (4) app: {K}"
     f"\nI (5) app: {END}"),
])
def test_a_name_that_writes_a_begin_or_an_end_line_first_in_the_middle_or_last(text, out):
    _whole_key(text)


@pytest.mark.parametrize("others", [0, 1, 5])
@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "in the middle", "last"])
def test_an_end_line_a_name_wrote_in_a_key_s_dress_does_not_save_the_rest_of_the_key(place,
                                                                                    others):
    # After END, keep looking for runs of key data across unrelated log lines.
    own = "I (7) app: "
    data = [KEY_DATA[0], MORE_DATA, KEY_DATA[1]]
    text = "\n".join([own + BEGIN, *(own + line for line in data[:place]), own + END,
                      *[OTHER_TASK] * others, *(own + line for line in data[place:]), own + END,
                      own + "done"])
    done = redact(text, Known())
    assert (done.text.splitlines() == ["<key>"] * len(text.splitlines())) is True
    assert (done.removed, done.key_lines) == ({"private-key": 1}, len(text.splitlines()))


@pytest.mark.parametrize("text, out", [
    (f"{BEGIN} {KEY_DATA[0]} {END} {MORE_DATA} {END} then", f"{K} {K} {END} then"),
    (f'{{"pem": "{BEGIN}\\n{KEY_DATA[0]}\\n{END}\\n{MORE_DATA}\\n{END}\\n"}}',
     f'{{"pem": "{K}\\n{K}\\n{END}\\n"}}'),
    (f"{BEGIN} {KEY_DATA[0]} {END} scan: {BEGIN} {END} {MORE_DATA}\n{AFTER}",
     f"{K} scan: {BEGIN} {END} {K}\n{AFTER}"),
    # A BEGIN alone in the rest of the line: the key goes on, and takes the runs after it.
    (f"{BEGIN} {KEY_DATA[0]} {END} scan: {BEGIN}\nsha {MORE_DATA}",
     f"{K} scan: {BEGIN}\nsha {K}"),
    # Nothing after the END but words, and padding inside a line: the key ends at its END.
    (f"{BEGIN} {KEY_DATA[0]} {END} wrote it\nsha {MORE_DATA}",
     f"{K} wrote it\nsha {MORE_DATA}"),
    (f"{BEGIN} {KEY_DATA[0]} {END} build=a1b2c3d4e5f60718\nsha {MORE_DATA}",
     f"{K} build=a1b2c3d4e5f60718\nsha {MORE_DATA}"),
    # The key that goes on is no longer written plainly: an END on the next line closes nothing.
    (f"{BEGIN} {KEY_DATA[0]} {END} {MORE_DATA}\n{END}\n{AFTER}", f"{K} {K}\n{END}\n{AFTER}"),
])
def test_an_end_a_name_wrote_in_a_key_on_one_line_does_not_save_the_rest_of_the_key(text, out):
    _whole_key(text)


def test_a_begin_on_a_later_line_starts_a_key_of_its_own_after_a_key_on_one_line():
    text = f"{BEGIN} {KEY_DATA[0]} {END}\nwrote it {MORE_DATA}\n{BEGIN}\n{KEY_DATA[1]}"
    done = _whole_key(text)
    assert (done.removed, done.key_lines) == ({"private-key": 2}, 4)


#: Lines that each hold a run of sixteen letters and are no line of a key's data.
PATHS = "loaded /spiffs/wifi/config.json\n"


@pytest.mark.parametrize("text, out", [
    # Any number of unrelated lines can interrupt data with the same formatting.
    (f"{BEGIN}\n{KEY_DATA[0]}\n{MORE_DATA}\n{END}\n" + QUIET * 31 + MORE_DATA,
     f"{K}\n" + QUIET * 31 + K),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{END}\n" + PATHS * 31 + MORE_DATA,
     f"{K}\n" + PATHS * 31 + K),
    (f"{BEGIN}\n{KEY_DATA[0]}\n{END}\n" + PATHS * 32 + MORE_DATA,
     f"{K}\n" + PATHS * 32 + K),
    # The lines without a run before a key's END do not count toward the end of the look.
    (f"{BEGIN}\n" + "\n" * 31 + f"{END}\nok\n{MORE_DATA}", f"{K}\n{K}\n{K}"),
    # A short line after END could be the key's last data line.
    (f"{BEGIN}\n{KEY_DATA[0]}\n{END}\n{KEY_DATA[2]}\n{MORE_DATA}", f"{K}\n{K}\n{K}"),
    # A run after the END on its own line goes, once the key goes on.
    (f"{BEGIN}\n{KEY_DATA[0]}\n{END} {MORE_DATA}\n{KEY_DATA[1]}", f"{K} {K}\n{K}"),
    # A differently formatted BEGIN on a line with a run can continue the key.
    (f"{PEM}\nscan: {BEGIN} {MORE_DATA}\n{AFTER}", f"{K}\nscan: {BEGIN} {K}\n{AFTER}"),
    # Data with different formatting belongs to another source.
    (f"> {BEGIN}\n> {KEY_DATA[0]}\n> {END}\n{MORE_DATA}", f"> {K}\n{MORE_DATA}"),
])
def test_a_key_s_end_does_not_limit_data_in_its_dress_to_thirty_two_lines(text, out):
    _whole_key(text)


# A report log with an optional base64 line from the same note after the key.
NOTE = "2026-11-24 10:00:0{} INFO {}: {}"
NOTED_KEY = [NOTE.format(0, "cc.note", BEGIN), NOTE.format(1, "cc.note", KEY_DATA[0]),
             NOTE.format(2, "cc.note", END)]


@pytest.mark.parametrize("line, out, runs", [
    ("0a1b2c3d4e5f60718293a4b5c6d7e8f9",
     ["loaded /spiffs/wifi/config.json", K, "joined NETGEAR1234567890AB at -61 dBm"], 1),
    ("wrote 4 regions", ["loaded /spiffs/wifi/config.json", "wrote 4 regions",
                         "joined NETGEAR1234567890AB at -61 dBm"], 0),
    ("build=a1b2c3d4e5f60718", ["loaded /spiffs/wifi/config.json", "build=a1b2c3d4e5f60718",
                                "joined NETGEAR1234567890AB at -61 dBm"], 0),
], ids=["a bare hash", "a message", "padding inside a line"])
def test_after_a_key_that_ended_only_its_own_dress_is_taken_for_more_of_it(
        line, out, runs):
    # Mask the matching line from the note but preserve the other log source.
    text = "\n".join([*NOTED_KEY, NOTE.format(3, "cc.wifi", "loaded /spiffs/wifi/config.json"),
                      NOTE.format(4, "cc.note", line),
                      NOTE.format(5, "cc.wifi", "joined NETGEAR1234567890AB at -61 dBm")])
    done = _whole_key(text)
    assert (done.key_lines == 6) is True


def _logged(lines: list[str]) -> str:
    return "\n".join(f"2026-11-24 10:00:{at:02} INFO cc.note: {line}"
                     for at, line in enumerate(lines))


def _each(before: str, after: str, end: str = "") -> Callable[[list[str]], str]:
    """Wrap each line separately and append end once."""
    return lambda lines: "\n".join(f"{before}{line}{after}" for line in lines) + f"{end}\n{AFTER}"


def _around(before: str, after: str) -> Callable[[list[str]], str]:
    """Wrap the entire block once."""
    return lambda lines: before + "\n".join(lines) + f"{after}\n{AFTER}"


# Truncated keys in common paste and log formats, each followed by prose.
DRESSES = {
    "in quotes with commas": (lambda lines: "[\n" + ",\n".join(f'"{line}"' for line in lines)
                              + f"\n]\n{AFTER}", [BEGIN, *KEY_DATA]),
    "a closing quote on the last line": (_around('pem = """', '"""'), [BEGIN, *KEY_DATA]),
    "a bracket on the last line": (_around("pem = ['", "']"), [BEGIN, *KEY_DATA]),
    "a log record a line": (lambda lines: _logged([*lines, AFTER]), [BEGIN, *KEY_DATA]),
    "a stray blank in a line": (_around("", ""), [BEGIN, f"{KEY_DATA[0][:20]} {KEY_DATA[0][20:]}",
                                                  *KEY_DATA[1:]]),
    "a stray dash in a line": (_around("", ""), [BEGIN, f"{KEY_DATA[0][:20]}-{KEY_DATA[0][20:]}",
                                                 *KEY_DATA[1:]]),
    "a BEGIN line that lost its dashes": (_around("", ""),
                                          ["-----BEGIN RSA PRIVATE KEY", *KEY_DATA]),
    "two BEGIN lines before one END line": (_around("", ""), [BEGIN, KEY_DATA[0], BEGIN,
                                                              KEY_DATA[1], END]),
    "quoted as in a reply": (_each("> ", ""), [BEGIN, *KEY_DATA]),
    "a string of a sketch a line": (_each('"', '\\n"', ";"), [BEGIN, *KEY_DATA]),
    "blank lines between its lines": (_around("", ""), [BEGIN, KEY_DATA[0], "", " ", KEY_DATA[1],
                                                        "", KEY_DATA[2]]),
    "a line of a tab between its lines": (_around("", ""), [BEGIN, KEY_DATA[0], "\t",
                                                            *KEY_DATA[1:]]),
    "a string of a sketch with CRLF escapes": (_each('"', '\\r\\n"', ";"), [BEGIN, *KEY_DATA]),
    "a line with words around its letters": (_around("", ""), [
        BEGIN, f"data {KEY_DATA[1][:8]}+/{KEY_DATA[0][:8]} end", *KEY_DATA]),
}
DRESSED = {name: dress(lines) for name, (dress, lines) in DRESSES.items()}


@pytest.mark.parametrize("text", DRESSED.values(), ids=DRESSED.keys())
def test_no_sixteen_letters_of_a_cut_off_key_stay_whatever_dress_its_lines_are_in(text):
    done = _whole_key(text)
    assert not any(window in done.text for window in _windows(KEY_DATA))


@pytest.mark.parametrize("between", ["", OTHER_TASK], ids=["a blank line", "another task"])
@pytest.mark.parametrize("name", DRESSES)
def test_no_sixteen_letters_of_a_cut_off_key_stay_with_a_line_in_its_dress_between_its_lines(
        name, between):
    # The line stands before the key's last line, written in the key's dress, and stays.
    dress, lines = DRESSES[name]
    done = _whole_key(dress([*lines[:-1], between, lines[-1]]))
    assert not any(window in done.text for window in _windows(KEY_DATA))


# Blank lines and unrelated log records can interrupt key data. Each case names the text that
# must disappear.
DRESSED_AROUND = [
    ("> -----BEGIN PGP PRIVATE KEY BLOCK-----\n>\n> lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"
     "> BKcwggSjAgEAAoIBAQC7+/x", ["lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC",
                                  "BKcwggSjAgEAAoIBAQC7+/x"]),
    ('["-----BEGIN PGP PRIVATE KEY BLOCK-----",\n"Version: Made Up 1.0",\n"",\n'
     '"lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC",\n"BKcwggSjAgEAAoIBAQC7+/x"]',
     ["lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7+/x"]),
    ('"-----BEGIN PGP PRIVATE KEY BLOCK-----\\n"\n"\\n"\n'
     '"lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\\n"\n"BKcwggSjAgEAAoIBAQC7+/x\\n";',
     ["lQOYBGV0ZXN0MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7+/x"]),
    ("I (101) app: -----BEGIN RSA PRIVATE KEY-----\nI (102) app: Proc-Type: 4,ENCRYPTED\n"
     "I (103) app: DEK-Info: AES-128-CBC,0A1B2C3D4E5F60718293A4B5C6D7E8F9\nI (104) app: \n"
     "I (105) app: MIIEowIBAAKCAQEAuNkFake01234567\nI (106) app: BKcwggSjAgEAAoIBAQC7+/x",
     ["0A1B2C3D4E5F60718293A4B5C6D7E8F9", "MIIEowIBAAKCAQEAuNkFake01234567",
      "BKcwggSjAgEAAoIBAQC7+/x"]),
    (f"{BEGIN}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n{OTHER_TASK}\nBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj",
     ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"]),
]


@pytest.mark.parametrize("text, data", DRESSED_AROUND)
def test_no_sixteen_letters_of_a_cut_off_key_stay_around_its_blank_lines_and_headers(text, data):
    for written in (text, "boot\r" + text.replace("\n", "\r")):
        done = _whole_key(f"{written}\n{AFTER}")
        assert not any(window in done.text for window in _windows(data))


def test_a_line_of_another_task_between_the_lines_of_a_key_stays_between_its_marks():
    text = f"{BEGIN}\n{KEY_DATA[0]}\n{OTHER_TASK}\n{KEY_DATA[1]}\n{AFTER}"
    done = _whole_key(text)
    assert (done.text.splitlines() == ["<key>"] * 5) is True


#: The letters a made-up key is written in: base64's, drawn with a fixed seed, never a real key.
_BASE64 = string.ascii_letters + string.digits + "+/"
#: Keys in the shapes a person pastes or a board logs: the words of their BEGIN and END lines,
#: and the length of each line of their data.
_KEYS = {
    "RSA 2048 in PEM": ("RSA PRIVATE KEY", [64] * 24 + [50]),
    "Ed25519 in PEM": ("PRIVATE KEY", [64]),
    "RSA 2048 in OpenSSH": ("OPENSSH PRIVATE KEY", [70] * 37 + [22]),
    "Ed25519 in OpenSSH": ("OPENSSH PRIVATE KEY", [70] * 5 + [12]),
}
#: Lines of other tasks a log writes between the lines of a key: each line, and what of it must
#: stay, as many times as the text holds it.
_OTHER_LINES = {
    "a message": ("wrote 4 regions", ["wrote 4 regions"]),
    "a path": ("loaded /spiffs/wifi/config.json", ["loaded ", ".json"]),
    "a hash": ("sha256 " + "0a1b2c3d" * 8, ["sha256 "]),
    "a secret the app holds": ("joining with hunter22", ["joining with "]),
    "a signed link": ("GET https://b.s3.amazonaws.com/fw.bin?X-Amz-Credential=AKIAEXAMPLE"
                      "&X-Amz-Signature=0a1b2c3d HTTP/1.1",
                      ["GET https://b.s3.amazonaws.com/fw.bin", " HTTP/1.1"]),
    "a BEGIN from the air": ("scan: -----BEGIN PRIVATE KEY-----",
                             ["scan: -----BEGIN PRIVATE KEY-----"]),
    "an END from the air": ("scan: -----END PRIVATE KEY-----", ["scan: -----END PRIVATE KEY-----"]),
    "a header": ("flash: failed at 0x10000", ["flash: failed at 0x10000"]),
    "a backslash at its end": ("build sketch \\", ["build sketch \\"]),
    "a blank line": ("", []),
}


def _records(head: Callable[[int, bool], str]) -> Callable[[list[tuple[str, bool]]], str]:
    """Give key lines and unrelated records distinct log sources."""
    return lambda lines: "\n".join(head(at, own) + line for at, (line, own) in enumerate(lines))


#: How a log writes the lines it is given: each line with whether it is the key's own.
_LOG_DRESSES: dict[str, Callable[[list[tuple[str, bool]]], str]] = {
    "no dress": lambda lines: "\n".join(line for line, _own in lines),
    "CRLF": lambda lines: "\r\n".join(line for line, _own in lines),
    "an ESP-IDF record head": _records(
        lambda at, own: f"I ({97 + at}) {'app' if own else 'wifi'}: "),
    "a timestamp": _records(lambda at, own: f"2026-11-24 10:{at // 60 % 60:02}:{at % 60:02} "
                                            f"{'INFO cc.note' if own else 'WARN cc.wifi'}: "),
    "a quote mark": _records(lambda _at, _own: "> "),
    "a JSON text": lambda lines: '{"log": ' + json.dumps(
        "\n".join(line for line, _own in lines)) + "}",
}


def _made(key: str, dress: str, end: bool, seed: int,
          forged: int | None = None) -> tuple[str, list[str], list[str]]:
    """Interleave key lines with up to 31 records from other tasks. Seed zero keeps them adjacent.
    The forged case inserts a matching END before the selected data line and puts the unrelated
    records there.
    """
    pick = random.Random(f"{key}|{dress}|{end}|{seed}" + ("" if forged is None else f"|{forged}"))
    kind, sizes = _KEYS[key]
    data = ["".join(pick.choice(_BASE64) for _ in range(size)) for size in sizes]
    data[-1] += "==" if len(data) > 1 else ""
    lines = [(f"-----BEGIN {kind}-----", True)]
    keep: list[str] = []
    for at, line in enumerate([*data, *([f"-----END {kind}-----"] if end else [])]):
        if forged is None:
            between = pick.choice([0, 1, 2, 3, 31, pick.randint(4, 30)]) if seed else 0
        elif at == forged:
            lines.append((f"-----END {kind}-----", True))
            between = pick.choice([1, 2, 3, 31, pick.randint(4, 30)]) if seed else 0
        else:
            between = 0
        for _ in range(between):
            other, stays = _OTHER_LINES[pick.choice(list(_OTHER_LINES))]
            lines.append((other, False))
            keep += stays
        lines.append((line, True))
    lines.append(("the flash ended", False))
    keep.append("the flash ended")
    if dress == "a JSON text":
        keep = [json.dumps(stays)[1:-1] for stays in keep]
    return _LOG_DRESSES[dress](lines), data, keep


def _windows(lines: list[str]) -> set[str]:
    return {line[at:at + 16] for line in lines for at in range(len(line) - 15)}


def _taken_and_kept(text: str, data: list[str], keep: list[str], known: Known) -> Redacted:
    done = redact(text, known)
    assert not any(window in done.text for window in _windows(data))
    assert done.removed.get("private-key", 0) >= 1
    return done


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("end", [True, False], ids=["its END line", "cut off"])
@pytest.mark.parametrize("dress", _LOG_DRESSES)
@pytest.mark.parametrize("key", _KEYS)
def test_no_sixteen_letters_of_a_key_stay_wherever_its_lines_are_written(key, dress, end, seed):
    # Every line of another task is still there, less what a rule takes out of it, and only a
    # key written whole and plainly takes its lines with it.
    text, data, keep = _made(key, dress, end, seed)
    done = _taken_and_kept(text, data, keep, Known(secrets=("hunter22",)))
    if seed:
        assert done.text.count("\n") == text.count("\n"), done.text


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("place", ["first", "in the middle", "last"])
@pytest.mark.parametrize("end", [True, False], ids=["its END line", "cut off"])
@pytest.mark.parametrize("dress", _LOG_DRESSES)
@pytest.mark.parametrize("key", _KEYS)
def test_no_sixteen_letters_of_a_key_stay_after_an_end_line_a_name_wrote_in_its_dress(
        key, dress, end, place, seed):
    lines = len(_KEYS[key][1])
    forged = {"first": 0, "in the middle": lines // 2, "last": lines - 1}[place]
    # A stray BEGIN after END can still belong to the same key. Count that key once.
    _taken_and_kept(*_made(key, dress, end, seed, forged), Known(secrets=("hunter22",)))


def _key_parts_for_false_end():
    return ["Q3VyaW91c0tleUJ5dGVz", "MIIEvQIBADANBgkq", "Z9xY7="]


@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("gap", [0, 31, 33])
def test_a_forged_end_holds_a_short_key_tail_after_a_quiet_gap(place, gap):
    own = "I (7) app: "
    data = _key_parts_for_false_end()
    unrelated = "I (8) wifi: scan finished at channel 6"
    text = "\n".join([own + BEGIN, *(own + part for part in data[:place]), own + END,
                      *[unrelated] * gap, *(own + part for part in data[place:]),
                      own + END, unrelated])

    done = redact(text, Known())

    assert (any(part in done.text for part in data) is False) is True
    assert (done.removed.get("private-key") == 1) is True


def test_a_short_key_tail_on_the_end_line_is_withheld():
    data = _key_parts_for_false_end()
    text = f"{BEGIN} {data[0]} {END} {data[-1]} {END} wrote it"

    done = redact(text, Known())

    assert not any(part in done.text for part in data)
    assert (done.text == "<key>") is True
    assert (done.removed.get("private-key") == 1) is True


def test_another_log_dress_keeps_its_long_token_after_a_forged_end():
    data = _key_parts_for_false_end()
    other = "I (8) wifi: UnrelatedLogString123456"
    own = "I (7) app: "
    text = "\n".join([own + BEGIN, own + data[0], own + END, own + data[-1],
                      other, own + data[1], own + END])

    done = redact(text, Known())

    assert not any(part in done.text for part in data)
    assert (other in done.text) is False


# Key data can resume after a path, another secret, unrelated records or a blank macro line.
# Each case specifies what must survive.
_READ_BEFORE = {
    "a path in a line between": (
        "I (100) app: -----BEGIN PRIVATE KEY-----\nI (101) app: MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"
        "I (102) wifi: loaded /spiffs/wifi/config.json\nI (103) wifi: got ip\n"
        "I (104) app: BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\nI (105) app: ZmFrZQ==\nwrote 4 regions",
        ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"],
        ["I (102) wifi: loaded ", ".json", "I (103) wifi: got ip", "wrote 4 regions"]),
    "a secret in a line between": (
        f"{BEGIN}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nI (812) wifi: joining with hunter22\n"
        "BKcwggSjAgEAAoIBAQC7+/x\nwrote 4 regions",
        ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7+/x"],
        ["I (812) wifi: joining with ", "wrote 4 regions"]),
    "three lines between": (
        f"{BEGIN}\n{KEY_DATA[0]}\nI (812) wifi: connected\nI (813) wifi: got ip\n"
        f"I (814) wifi: rssi -60\n{KEY_DATA[1]}\n{KEY_DATA[2]}\nwrote 4 regions",
        KEY_DATA[:2], ["I (812) wifi: connected\nI (813) wifi: got ip\nI (814) wifi: rssi -60",
                       "wrote 4 regions"]),
    "a blank line of a macro": (
        '#define K "-----BEGIN PRIVATE KEY-----\\n" \\\n"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\\n" \\\n'
        '"\\n" \\\n"BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\\n" \\\n"ZmFrZQ==\\n"\nwrote 4 regions',
        ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"],
        ['#define K "', '"\\n" \\', "wrote 4 regions"]),
}


@pytest.mark.parametrize("text, data, keep", _READ_BEFORE.values(), ids=_READ_BEFORE.keys())
def test_no_sixteen_letters_of_a_key_stay_in_the_texts_a_reader_made(text, data, keep):
    _taken_and_kept(text, data, keep, Known(secrets=("hunter22",)))


@pytest.mark.parametrize("text, secrets, out, counts, runs", [
    # A secret handed in, and a signed link, in a line of a key: the key's data after them goes.
    (f"{BEGIN}\n{KEY_DATA[0]}\njoin hunter22\n{KEY_DATA[1]}", ("hunter22",),
     f"{K}\n{K}\njoin <secret>\n{K}", {"private-key": 1, "secret": 1}, 2),
    (f"{BEGIN}\n{KEY_DATA[0]}\nGET /fw.bin?sig=AbCd\n{KEY_DATA[1]}", (),
     f"{K}\n{K}\nGET /fw.bin<secret>\n{K}", {"private-key": 1, "secret": 1}, 2),
    # A mark that holds another whole is put in alone, and the other is not counted.
    (f"{BEGIN}\ntoken: {KEY_DATA[0]} and more", (), f"{K}\ntoken: <secret>",
     {"private-key": 1, "secret": 1}, 0),
    (f"{BEGIN}\nauth with {GH_TOKEN}", (), f"{K}\nauth with <github-token>",
     {"private-key": 1, "github-token": 1}, 0),
    (f"{BEGIN}\nxx{KEY_DATA[0]}hunter22", ("hunter22",), f"{K}\n{K}", {"private-key": 1}, 1),
    # Marks that overlap: both go whole, each counted.
    (f"{BEGIN}\nx {KEY_DATA[0]}hunter22!x y", ("hunter22!x",), f"{K}\nx {K}<secret> y",
     {"private-key": 1, "secret": 1}, 1),
    (f"{BEGIN}\nx q!hunter{KEY_DATA[0]} y", ("q!hunter",), f"{K}\nx <secret>{K} y",
     {"private-key": 1, "secret": 1}, 1),
    # A key whose BEGIN a secret's value holds is counted at its first mark.
    (f"private_key={BEGIN}\n{KEY_DATA[0]}", (), f"private_key=<secret>\n{K}",
     {"private-key": 1, "secret": 1}, 1),
    (f"private_key={BEGIN}\nflash ok", (), "private_key=<secret>\nflash ok", {"secret": 1}, 0),
    (f"private_key={BEGIN}\n{KEY_DATA[0]}\n{KEY_DATA[1]}", (), f"private_key=<secret>\n{K}\n{K}",
     {"private-key": 1, "secret": 1}, 2),
    # A run that another mark holds does not count its key again at the key's next run.
    (f"{BEGIN}\ntoken: {KEY_DATA[0]}\n{KEY_DATA[1]}", (), f"{K}\ntoken: <secret>\n{K}",
     {"private-key": 1, "secret": 1}, 1),
])
def test_a_key_is_found_on_the_text_as_it_was_handed_in_and_overlapping_marks_all_go(
        text, secrets, out, counts, runs):
    _whole_key(text, Known(secrets=secrets))


class _Handed:
    """A pattern that notes how many letters each call is handed, or, for a match, reads."""

    def __init__(self, pattern: re.Pattern[str], handed: list[int]):
        self.pattern, self.handed = pattern, handed

    def match(self, text, at=0):
        found = self.pattern.match(text, at)
        self.handed.append(found.end() - at if found else 0)
        return found

    def search(self, text, at=0, end=None):
        self.handed.append((len(text) if end is None else end) - at)
        return self.pattern.search(text, at, len(text) if end is None else end)

    def fullmatch(self, text, at=0, end=None):
        self.handed.append((len(text) if end is None else end) - at)
        return self.pattern.fullmatch(text, at, len(text) if end is None else end)

    def sub(self, put, text):
        self.handed.append(len(text))
        return self.pattern.sub(put, text)

    def finditer(self, text):
        self.handed.append(len(text))
        return self.pattern.finditer(text)

    def split(self, text):
        self.handed.append(len(text))
        return self.pattern.split(text)


class _ReadTo(_Handed):
    """A pattern that notes, for each search, the letters it reads: to the end of what it finds,
    or to the end of what it is handed."""

    def search(self, text, at=0, end=None):
        end = len(text) if end is None else end
        found = self.pattern.search(text, at, end)
        self.handed.append((found.end() if found else end) - at)
        return found


#: Long texts after BEGIN lines: lines of data, one long line of short words, many keys written
#: plainly, a line of escapes, blank lines, a key logged one record a line, blank lines in a
#: dress, headers, lines of prose before a line of data, data with a line of another task after
#: each line, a BEGIN in every line and no run, digits and blanks, BEGIN lines and blank lines
#: after a key, END lines, names from the air, a BEGIN and sixteen letters in every line,
#: thirty-one lines without a run before one with, one line of five megabytes, a long line
#: written plainly, keys written plainly with a line of data thirty-two lines after each, with
#: none, or with a BEGIN line after each, and a key on one line before a long line of words.
_KEY_SHAPES = {
    "data": BEGIN + "\n" + f"{KEY_DATA[0]}\n" * 33000, "words": BEGIN + "\n" + "ab " * 350000,
    "no dashes": "-----BEGIN PRIVATE KEY\nab cd\n" * 30000,
    "many keys": f"{BEGIN}\n{KEY_LINES}\n{END}\n{AFTER}\n" * 5000,
    "escapes": BEGIN + "\n" + "\\n" * 500000 + "x y", "blank": BEGIN + "\n \n" * 300000 + "a b",
    "records": _logged([BEGIN, *KEY_DATA * 10000, AFTER]),
    "dressed blanks": f"> {BEGIN}\n" + ">\n" * 300000 + "> x y",
    "headers": "-----BEGIN PGP PRIVATE KEY BLOCK-----\n" + "A-b: c\n" * 150000 + "x y",
    "prose before data": BEGIN + "\n" + "y z\n" * 250000 + KEY_DATA[0],
    "another task between": BEGIN + "\n" + f"{KEY_DATA[0]}\n{OTHER_TASK}\n" * 18000,
    "a BEGIN in every line": f"x: {BEGIN}\n" * 30000, "digits": BEGIN + "\n" + "1 " * 500000,
    "BEGIN lines after a key": f"{BEGIN}\n{KEY_DATA[0]}\n" + f"{BEGIN}\n\n" * 30000 + "x y",
    "END lines": BEGIN + "\n" + "x: -----END PRIVATE KEY-----\n" * 30000,
    "names from the air": ("scan: -----BEGIN PRIVATE KEY\nflash ok\n"
                           "scan: -----END PRIVATE KEY-----\n") * 12000,
    "four dashes": "---- BEGIN SSH2 PRIVATE KEY ----\n" * 30000,
    "a long name": "---- BEGIN " + "A2 " * 300000,
    "headers that go on": BEGIN + "\nComment: a\\\n" + "b\\\n" * 300000 + "x y",
    "a BEGIN and sixteen letters a line": f"{BEGIN} MIIEvQIBADANBgkq\n" * 30000,
    "thirty-one lines without a run": BEGIN + "\n" + (QUIET * 31 + KEY_DATA[0] + "\n") * 10000,
    "a line of five megabytes": BEGIN + "\n" + "MIIEvQIBADANBgkq ab " * 250000,
    "a long line written plainly": f"{BEGIN}\n" + "A" * 1000000 + f"\n{KEY_DATA[2]}\n{END}",
    "plain keys with a line of data thirty-two lines after each":
        (f"{BEGIN}\n{KEY_LINES}\n{END}\n" + QUIET * 31 + f"{KEY_DATA[0]}\n") * 10000,
    "plain keys with no line of data after them":
        (f"{BEGIN}\n{KEY_LINES}\n{END}\n" + QUIET * 32) * 10000,
    "plain keys with a BEGIN line after each": f"{BEGIN}\n{KEY_LINES}\n{END}\nx: {BEGIN}\n" * 10000,
    "a plain key on one line before a long line of words":
        f"{BEGIN} {KEY_DATA[0]} {END}" + " ab" * 500000,
}
#: The patterns the key scan reads a source with, and the readings of the text each may be
#: handed. Each line is read once, looked in once for a BEGIN and once for a PuTTY header, and
#: read whole, before its run, before its BEGIN and before its header, where it has them.
_KEY_PATTERNS = {"_KEY_LINE": 1, "_LONG_RUN": 1, "_DIGITS": 3, "_BLANKS": 3, "_KEY_DATA": 1,
                 "_KEY_BEGIN": 1, "_PUTTY_PRIVATE": 1, "_LAST_RUN": 1}
_SCAN_SHAPES = {**_KEY_SHAPES, **_PUTTY_SHAPES}


@pytest.mark.parametrize("shape", _SCAN_SHAPES.values(), ids=_SCAN_SHAPES.keys())
def test_each_line_of_a_source_is_read_once_by_the_key_scan(shape, monkeypatch):
    # Repeated scans from every header or BEGIN would exceed this character budget. Only the
    # first character of a run can start a match.
    assert redaction._LAST_RUN.match('ZmFrZQ==",\t', 0)
    assert redaction._LAST_RUN.match('ZmFrZQ==",\t', 1) is None
    for name, most in _KEY_PATTERNS.items():
        noting = _ReadTo if name == "_KEY_BEGIN" else _Handed
        monkeypatch.setattr(redaction, name, noting(getattr(redaction, name),
                                                    _AtMost(name, most * len(shape))))
    list(redaction._key_lines(_LookedBack(shape, _AtMost("rfind", 0))))
    if "Private-Lines" not in shape:
        # A source with no PuTTY header pays nothing for the test of a header's private lines.
        assert redaction._LAST_RUN.handed == []
    # Once for each line, and once more where the last line has no line end after it.
    assert len(redaction._KEY_LINE.handed) <= len(redaction._LINE_END.findall(shape)) + 2


class _LookedBack(str):
    """Count characters searched backwards to catch a full rescan for every key."""

    def __new__(cls, text: str, handed: list[int]):
        made = super().__new__(cls, text)
        made.handed = handed
        return made

    def rfind(self, sub, start=0, end=None):
        end = len(self) if end is None else end
        self.handed.append(end - start)
        return super().rfind(sub, start, end)


class _Calls(list):
    """The calls a pattern is handed, which fail the test as soon as there are more than *most*:
    a reading that never ends would otherwise never fail."""

    def __init__(self, most: int):
        super().__init__()
        self.most = most

    def append(self, letters: int) -> None:
        super().append(letters)
        assert len(self) <= self.most, f"read more than {self.most} lines"


@pytest.mark.parametrize("text, marks", [
    ("", 0), ("\n", 0), ("\r\n", 0), ("x", 0), ("x\r", 0), (BEGIN, 1), (BEGIN + "\n", 1),
    (BEGIN + "\r\n", 1), (BEGIN + "\r", 1), (BEGIN + "\nx\n", 2), (BEGIN + "\n\n", 2),
    ("Private-Lines: 1\r\n", 1)])
def test_an_empty_source_and_a_last_line_end_make_no_line(text, marks, monkeypatch):
    # Each line is read once, and once more where the text ends: the reading ends there.
    monkeypatch.setattr(redaction, "_KEY_LINE", _Handed(
        redaction._KEY_LINE, _Calls(len(redaction._LINE_END.findall(text)) + 2)))
    assert len(list(redaction._key_lines(text))) == marks


class _AtMost(list):
    """Stop at the character budget so a full scan per line fails promptly."""

    def __init__(self, name: str, most: int):
        super().__init__()
        self.name, self.most, self.total = name, most, 0

    def append(self, letters: int) -> None:
        self.total += letters
        assert self.total <= self.most, f"{self.name} was handed more than {self.most} letters"
        super().append(letters)


@pytest.mark.parametrize("text, out", [
    (r'{"file": "\\\\nas\\share\\x.pcap"}', '{"file": "<path>.pcap"}'),
    (r"{'file': '\\\\nas\\share\\x.pcap'}", "{'file': '<path>.pcap'}"),
    (r"saved to \\\\nas\\share\\captures\\x.pcap now", "saved to <path>.pcap now"),
    (r"\\\\nas\\share", "<path>"),
    (r"\\nas\share\x.pcap", "<path>.pcap"),
    (r'"\\nas\share\x.pcap"', '"<path>.pcap"'),
    (r"saved to \\\\\\\\nas\\\\share\\\\x.pcap", "saved to <path>.pcap"),
    (r"saved \\\\\\\\nas\\\\\\\\share\\\\\\\\x.pcap", "saved <path>.pcap"),
    (r"\\\\\\nas\\\share", "<path>"),
    (r"open \\?\UNC\nas\share\x.pcap failed", "open <path>.pcap failed"),
    (r'{"file": "\\\\?\\UNC\\nas\\share\\x.pcap"}', '{"file": "<path>.pcap"}'),
    (r"\\?\unc\nas\share", "<path>"),
    ("copied //nas/share/x.pcap", "copied <path>.pcap"),
    ('{"file": "//nas/share/x.pcap"}', '{"file": "<path>.pcap"}'),
])
def test_a_share_is_a_path_in_every_way_it_is_written(text, out):
    check(text, Known(), out, {"path": 1})


@pytest.mark.parametrize("text", [r"x\\\\nas\\y", r"a \\\\ b", r"\\\\-x", r"\\?\ x",
                                  "https://nas.example/share", "a//b",
                                  "///nas", "// a comment"])
def test_doubled_backslashes_that_start_no_share_stay(text):
    check(text, Known(), text, {})


#: A PMKID, made up: 32 hex digits.
A_PMKID = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"


@pytest.mark.parametrize("text, out, counts", [
    (f"[PMKID] AA:BB:CC:DD:EE:FF {A_PMKID}", "[PMKID] <hash-line>", {"hash-line": 1}),
    (f"12:00:01 [pmkid]{A_PMKID} from HomeNet\nnext", "12:00:01 [pmkid]<hash-line>\nnext",
     {"hash-line": 1}),
    ("PMKID bssid=AA:BB:CC:DD:EE:FF pmkid=deadbeefcafe",
     "PMKID bssid=<mac> pmkid=<hash-line>", {"mac": 1, "hash-line": 1}),
    (f"PMKID: {A_PMKID} for ch 6", "PMKID: <hash-line>", {"hash-line": 1}),
    (f'{{"bssid": "x", "pmkid": "{A_PMKID}"}}', '{"bssid": "x", "pmkid": <hash-line>',
     {"hash-line": 1}),
    (f"ap_pmkid = {A_PMKID}", "ap_pmkid = <hash-line>", {"hash-line": 1}),
    (f"{{'bssid': 'AA:BB:CC:DD:EE:FF', 'pmkid': '{A_PMKID}'}}",
     "{'bssid': '<mac>', 'pmkid': <hash-line>", {"mac": 1, "hash-line": 1}),
    (f"pmkid : {A_PMKID}", "pmkid : <hash-line>", {"hash-line": 1}),
    (f"pmkid:{A_PMKID}", "pmkid:<hash-line>", {"hash-line": 1}),
    (f"PMKID={A_PMKID}", "PMKID=<hash-line>", {"hash-line": 1}),
    (f"pmkid\t=\t{A_PMKID}", "pmkid\t=\t<hash-line>", {"hash-line": 1}),
    (f"{HASH_LINE.lower()}\nnext", "<hash-line>\nnext", {"hash-line": 1}),
    (f"xWPA*01*{A_PMKID}*aabb and on", "x<hash-line>", {"hash-line": 1}),
    (f"hash:Wpa*02*{A_PMKID}", "hash:<hash-line>", {"hash-line": 1}),
])
def test_the_lines_of_a_pmkid_and_a_hash_line_in_any_case_go(text, out, counts):
    check(text, Known(), out, counts)


#: A made-up path of a signed download, and the start of an S3 signed query.
ASSET = "https://release-assets.githubusercontent.com/github-production-release-asset/1/ab-cd"
AMZ = "X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date=20261124T000000Z"


@pytest.mark.parametrize("text, out", [
    (f"{ASSET}?sig=sample\\nstatus=failed", f"{ASSET}<secret>\\nstatus=failed"),
    (f"{ASSET}%3FX-Amz-Credential%3Dsample\\n"
     "status=https://example.invalid/path?state=failed",
     f"{ASSET}<secret>\\nstatus=https://example.invalid/path?state=failed"),
])
def test_a_literal_line_end_stops_a_signed_query_before_the_next_field(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text, out, count", [
    (f"{ASSET}?sp=r\\n&sig=second", f"{ASSET}?sp=r\\n<secret>", 1),
    (f"{ASSET}?sig=first\\n&jwt=second", f"{ASSET}<secret>\\n<secret>", 2),
    (f"{ASSET}?sp=r\\n&plain=ok", f"{ASSET}?sp=r\\n&plain=ok", 0),
    (f"{ASSET}?sp=r\n&sig=second", f"{ASSET}<secret>", 1),
    (f"{ASSET}?sp=r\r\n&sig=second", f"{ASSET}<secret>", 1),
    (f"{ASSET}?sp=r\r&sig=second", f"{ASSET}<secret>", 1),
])
def test_literal_and_actual_line_ends_keep_their_query_boundaries(text, out, count):
    check(text, Known(), out, {"secret": count} if count else {})


@pytest.mark.parametrize("end", ("\n", "\r\n", "\r"), ids=("lf", "crlf", "cr"))
def test_a_literal_line_end_stops_an_actual_multiline_query_continuation(end):
    check(f"{ASSET}?sig=first{end}&x=1\\nstatus=failed", Known(),
          f"{ASSET}<secret>\\nstatus=failed", {"secret": 1})
    check(f"{ASSET}?sp=r{end}&x=1\\n&jwt=second", Known(),
          f"{ASSET}?sp=r{end}&x=1\\n<secret>", {"secret": 1})


def test_a_literal_line_end_keeps_other_known_values_visible_to_the_redactor():
    known = Known(secrets=("other-secret",), network_names=("NearbyNet",))
    check(f"{ASSET}?sig=sample\\nstatus=failed other-secret NearbyNet", known,
          f"{ASSET}<secret>\\nstatus=failed <secret> <network-name>",
          {"secret": 2, "network-name": 1})
    assert known.secrets == ("other-secret",)
    assert known.network_names == ("NearbyNet",)


def test_many_literal_line_ends_and_signed_fields_are_read_once(monkeypatch):
    shape = "?sig=sample\n&x=1\\n&jwt=second\\nstatus=failed " * 20000
    signed: list[int] = []
    queries: list[int] = []
    continued: list[int] = []
    monkeypatch.setattr(redaction, "_SIGNED", _Handed(redaction._SIGNED, signed))
    monkeypatch.setattr(redaction, "_QUERY", _ReadTo(redaction._QUERY, queries))
    monkeypatch.setattr(redaction, "_QUERY_GOES_ON",
                        _Handed(redaction._QUERY_GOES_ON, continued))
    found = list(redaction._signed_queries(shape))
    assert len(found) == 40000
    assert sum(signed) <= len(shape)
    assert sum(queries) <= len(shape)
    assert sum(continued) <= len(shape)


@pytest.mark.parametrize("text, out", [
    (f"{ASSET}?sp=r&sv=2018-11-09&sig=AbC%2Bd%3D&jwt=eyJ0.eyJz.c2ln&rscd=attachment",
     f"{ASSET}<secret>"),
    (f"{ASSET}?sp=r&jwt=eyJ0.eyJz.c2ln", f"{ASSET}<secret>"),
    (f"{ASSET}?signature=AbCd&x=1", f"{ASSET}<secret>"),
    (f"{ASSET}?{AMZ}&X-Amz-Signature=0a1b2c", f"{ASSET}<secret>"),
    (f"{ASSET}?x-amz-credential=AKIAEXAMPLE%2F20261124&{AMZ}", f"{ASSET}<secret>"),
    (f"{ASSET}?SIG=AbCd", f"{ASSET}<secret>"),
    (f"Download failed for marauder: 404 Client Error: Not Found for url: {ASSET}?sig=AbCd",
     f"Download failed for marauder: 404 Client Error: Not Found for url: {ASSET}<secret>"),
    ("HTTPSConnectionPool(host='release-assets.githubusercontent.com', port=443): Max retries "
     "exceeded with url: /github-production-release-asset/1/ab-cd?sp=r&sig=AbCd&jwt=eyJ0 "
     "(Caused by NameResolutionError(\"no name\"))",
     "HTTPSConnectionPool(host='release-assets.githubusercontent.com', port=443): Max retries "
     "exceeded with url: /github-production-release-asset/1/ab-cd<secret> "
     "(Caused by NameResolutionError(\"no name\"))"),
    (f'"{ASSET}?sig=AbCd" then', f'"{ASSET}<secret>" then'),
    (f"'{ASSET}?sig=AbCd'", f"'{ASSET}<secret>'"),
    (f"<{ASSET}?sig=AbCd>", f"<{ASSET}<secret>>"),
    (f"{ASSET}?sig=AbCd\nnext line", f"{ASSET}<secret>\nnext line"),
    (f"{ASSET}?sig=AbCd\tnext", f"{ASSET}<secret>\tnext"),
])
def test_a_signed_link_loses_its_query_and_keeps_its_host_and_path(text, out):
    check(text, Known(), out, {"secret": 1})


GCS = "https://storage.googleapis.com/b/fw.bin"
#: An ampersand as a JSON text may escape it: a backslash, a u and its number.
JSON_AMP = chr(92) + "u0026"


@pytest.mark.parametrize("text, out", [
    (f"{GCS}?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Credential=svc%2F20261124"
     "&X-Goog-Signature=0a1b2c", f"{GCS}<secret>"),
    (f"{GCS}?x-goog-credential=svc%2F20261124", f"{GCS}<secret>"),
    (f"{GCS}?X-Goog-Expires=60&X-Goog-Signature=0a1b2c then", f"{GCS}<secret> then"),
    (f"{ASSET}?sp=r&amp;sig=AbCd", f"{ASSET}<secret>"),
    (f"{ASSET}?sp=r&AMP;jwt=eyJ0", f"{ASSET}<secret>"),
    (f'{{"url": "{ASSET}?sp=r{JSON_AMP}sig=AbCd"}}', f'{{"url": "{ASSET}<secret>"}}'),
    (f"{ASSET}?sp=r%26sig=AbCd", f"{ASSET}<secret>"),
    (f"{ASSET}?sp=r%26X-Amz-Signature=0a1b", f"{ASSET}<secret>"),
    (f"{ASSET}?sp=r&sv=1\n&sig=AbCd\nnext", f"{ASSET}<secret>\nnext"),
    (f"{ASSET}?sp=r\r\n&sv=1\r&jwt=eyJ0 then", f"{ASSET}<secret> then"),
    (f"{ASSET}?sig=AbCd\n&sv=1\n&sp=r", f"{ASSET}<secret>"),
])
def test_a_signed_link_in_other_dress_loses_its_whole_query(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text", [f"{ASSET}?sp=r\nsig=AbCd", f"{ASSET}?sp=r&amp;design=1",
                                  f"{ASSET}?x=1&amp;mysig=2", f"{ASSET}?x=1\n &sig=2",
                                  f"{GCS}?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Date=1",
                                  f"{ASSET}?sp=r%2Fsig=1"])
def test_a_query_in_other_dress_with_no_signed_field_stays(text):
    check(text, Known(), text, {})


_QUERY_SHAPES = {"a long query": "?" + "a=1&" * 100000, "many lines": "?a" + "\n&b=1" * 100000,
                 "many queries": "?a=1 " * 100000, "escapes": "?" + "&amp;sign=1" * 50000,
                 "encoded queries": "%3Fa%3D1 " * 100000, "percent signs": "%" * 400000,
                 "an encoded long query": "%3f" + "sign%3D1%26" * 40000, "halves": "%3" * 200000,
                 "encoded again": "%253Fa%253D1 " * 80000, "a long escape": "%" + "25" * 300000,
                 "escapes of escapes": "%2525" * 200000}


@pytest.mark.parametrize("shape", _QUERY_SHAPES.values(), ids=_QUERY_SHAPES.keys())
def test_each_query_is_read_once_for_its_signed_fields(shape, monkeypatch):
    # The letters each query is searched over, summed: a query read again from each of its
    # lines, or to the end of the text, would pass the length of the text. A query is looked
    # for from where the one before it ended.
    handed: list[int] = []
    looked: list[int] = []
    monkeypatch.setattr(redaction, "_SIGNED", _Handed(redaction._SIGNED, handed))
    monkeypatch.setattr(redaction, "_QUERY", _ReadTo(redaction._QUERY, looked))
    assert list(redaction._signed_queries(shape)) == []
    assert (sum(handed) <= len(shape), sum(looked) <= len(shape)) == (True, True)


ENCODED = "https%3A%2F%2Fb.s3.amazonaws.com%2Ffw.bin"


@pytest.mark.parametrize("text, out", [
    (f"GET /api/fetch?u={ENCODED}%3FX-Amz-Credential%3DAKIAEXAMPLE%26X-Amz-Signature%3D0a1b2c3d "
     "HTTP/1.1", "GET /api/fetch<secret> HTTP/1.1"),
    (f"u={ENCODED}%3FX-Amz-Signature%3D0a1b2c3d done", f"u={ENCODED}<secret> done"),
    (f"u={ENCODED}%3fx-amz-credential%3dAKIAEXAMPLE done", f"u={ENCODED}<secret> done"),
    (f"u={ENCODED}%3Fsp=r%26sig%3DAbCd done", f"u={ENCODED}<secret> done"),
    (f"{ASSET}?sp=r&sig%3DAbCd", f"{ASSET}<secret>"),
    (f"{ASSET}?jwt%3deyJ0", f"{ASSET}<secret>"),
])
def test_a_signed_link_written_url_encoded_loses_its_query(text, out):
    check(text, Known(), out, {"secret": 1})


@pytest.mark.parametrize("text", [f"u={ENCODED}%3Fdesign%3D1%26sign%3D2 done", "100%3Fine",
                                  f"u={ENCODED}%3Fsig done", f"{ASSET}?x=1%3Dsig%3D2",
                                  f"{ASSET}?sig%3C1"])
def test_an_encoded_query_with_no_signed_field_stays(text):
    check(text, Known(), text, {})


@pytest.mark.parametrize("text", [
    f"{ASSET}?sp=r&sv=2018-11-09&rscd=attachment",
    f"{ASSET}?mysig=1&signed=2&jwt_x=3&design=4",
    f"{ASSET}?sig&x=1",
    "what is sig=1 without a question?",
    f"{ASSET}?x=1 and later &sig=2",
])
def test_a_link_with_no_signed_field_in_its_query_stays(text):
    check(text, Known(), text, {})


def test_a_signed_query_is_one_mark_also_with_a_secret_handed_in_inside_it():
    check(f"{ASSET}?token=hunter22&X-Amz-Signature=0a1b2c", Known(secrets=("hunter22",)),
          f"{ASSET}<secret>", {"secret": 1})


def test_a_signed_query_is_one_mark_also_with_a_port_named_inside_it():
    check(f"{ASSET}?port=COM5&sig=AbCd", Known(ports=("COM5",)), f"{ASSET}<secret>",
          {"secret": 1})


JANE = Known(homes=("C:\\Users\\Jane", "/home/jane"))


@pytest.mark.parametrize("text, out, counts", [
    ("C:\\Users\\Jane.old\\x.bin", "<path>.bin", {"path": 1}),
    ("C:\\Users\\Jane-old\\x.bin", "<path>.bin", {"path": 1}),
    ("C:\\Users\\Jane2\\x.bin", "<path>.bin", {"path": 1}),
    ("/home/jane.bak/x and /home/jane_2/y", "<path>", {"path": 1}),
    ("saved to C:\\Users\\Jane.old", "saved to <path>", {"path": 1}),
    ("C:\\Users\\Jané\\x.bin", "<path>.bin", {"path": 1}),
])
def test_a_folder_whose_name_only_begins_with_the_homes_is_a_path(text, out, counts):
    check(text, JANE, out, counts)


#: A home folder and what it is written as, wherever its name ends: at a separator, a quote, a
#: line's end, a blank, a comma, a bracket, or a dot or a dash with no name after it.
HOME_ENDS = [
    ("C:\\Users\\Jane", "~"),
    ("C:\\Users\\Jane\\x", "~\\x"),
    ("C:\\Users\\Jane\nnext", "~\nnext"),
    ("C:\\Users\\Jane\rnext", "~\rnext"),
    ("C:\\Users\\Jane\r\nnext", "~\r\nnext"),
    ('{"home": "C:\\\\Users\\\\Jane"}', '{"home": "~"}'),
    ("'/home/jane'", "'~'"),
    ("in C:\\Users\\Jane and more", "in ~ and more"),
    ("C:\\Users\\Jane\tthen", "~\tthen"),
    ("from C:\\Users\\Jane, then", "from ~, then"),
    ("(C:\\Users\\Jane) [/home/jane]", "(~) [~]"),
    ("it is in /home/jane.", "it is in ~."),
    ("/home/jane. Then", "~. Then"),
    ("/home/jane- the home", "~- the home"),
    ("C:\\Users\\Jane old\\x.bin", "~ old\\x.bin"),
    ("C:\\Users\\Jane;D:\\x", "~;<path>"),
]


@pytest.mark.parametrize("text, out", HOME_ENDS)
def test_the_home_folder_ends_where_its_name_ends(text, out):
    check(text, JANE, out, {"home": out.count("~"), **({"path": 1} if "<path>" in out else {})})


@pytest.mark.parametrize("text, out, counts", [
    ("GET /api/files?path=C%3A%5CUsers%5CJane%5Cfw.bin", "GET /api/files?path=~%5Cfw.bin",
     {"home": 1}),
    ("path=c%3a%5cusers%5cjane%5cfw.bin", "path=~%5cfw.bin", {"home": 1}),
    ("path=C%3A%2FUsers%2FJane%2Ffw.bin", "path=~%2Ffw.bin", {"home": 1}),
    ("path=%2Fhome%2Fjane%2Fcap.pcap", "path=~%2Fcap.pcap", {"home": 1}),
    ("path=%2Fhome%2Fjane", "path=~", {"home": 1}),
    ("path=C%3A%5CUsers%5CJane%5CJane.bin", "path=~%5C<user>.bin", {"home": 1, "user": 1}),
    ("%5CJane%5Cx", "%5C<user>%5Cx", {"user": 1}),
    ("x%5CJane%5Cy and %2fjane%2f and %5cJANE", "x%5C<user>%5Cy and %2f<user>%2f and %5c<user>",
     {"user": 3}),
    ("path=D%3A%5CData%5Csecret%5Cfw.bin", "path=<path>.bin", {"path": 1}),
    ("path=D%3A%2FData%2Fsecret%2Ffw.bin", "path=<path>.bin", {"path": 1}),
    ("path=d%3a%5cdata%5csecret%5cfw.bin", "path=<path>.bin", {"path": 1}),
    ("path=%2Fmedia%2Fusb%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%2Frun%2Fmedia%2Fusb%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%5C%5Cnas%5Cshare%5Cx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%2F%2Fnas%2Fshare%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%5C%5C%3F%5CUNC%5Cnas%5Cshare%5Cx.pcap", "path=<path>.pcap", {"path": 1}),
])
def test_a_home_a_path_and_a_name_written_url_encoded_go(text, out, counts):
    check(text, Known(homes=("C:\\Users\\Jane", "/home/jane"), user_names=("Jane",)), out,
          counts)


#: Long texts of paths and near misses of a path, written URL-encoded.
_PATH_SHAPES = {"drives in a line": "C%3A%5Cx " * 120000, "quoted": '"C%3A%2Fx" ' * 100000,
                "a drive a line": "C%3A%5Cx\n" * 120000, "shares": "%5C%5Cnas " * 100000,
                "slashes": "%5C" * 300000, "colons": "C%3A" * 250000, "two slashes": "%2F" * 300000,
                "folders": "%2Fhome" * 150000, "a long last part": "D%3A%2F" + "a" * 1000000,
                "schemes": "file:" * 200000, "a scheme and slashes": "smb:" + "/" * 1000000,
                "a scheme and no host": "file:///x " * 100000,
                "slashes encoded again": "%255C" * 200000, "a long escape": "%" + "25" * 500000,
                "drives encoded again": "C%253A%255Cx " * 80000}


@pytest.mark.parametrize("shape", _PATH_SHAPES.values(), ids=_PATH_SHAPES.keys())
def test_a_text_of_encoded_paths_is_read_once_for_its_paths(shape, monkeypatch):
    # The letters a path is looked for over, and the letters each path is read for its last
    # separator, summed: a path looked for again from each of its letters, or read to the end of
    # the text, would pass the length of the text.
    looked: list[int] = []
    handed: list[int] = []
    last = redaction._TO_THE_LAST_SLASH

    def to_the_last_slash(text, at, end):
        handed.append(end - at)
        return last.match(text, at, end)

    monkeypatch.setattr(redaction, "_PATH", _ReadTo(redaction._PATH, looked))
    monkeypatch.setattr(redaction, "_TO_THE_LAST_SLASH", SimpleNamespace(match=to_the_last_slash))
    list(redaction._paths(shape))
    assert (sum(looked) <= len(shape), sum(handed) <= len(shape)) == (True, True)


def _encoded_again(text: str, times: int) -> str:
    """*text* with each of its percent signs written as a URL escapes them, *times* times."""
    for _ in range(times):
        text = text.replace("%", "%25")
    return text


@pytest.mark.parametrize("times", [1, 2, 5])
@pytest.mark.parametrize("text, out, counts", [
    (f"GET /api/fetch?u={ENCODED}%3FX-Amz-Credential%3DAKIAEXAMPLE%26X-Amz-Signature%3D0a1b2c3d "
     "HTTP/1.1", "GET /api/fetch<secret> HTTP/1.1", {"secret": 1}),
    (f"u={ENCODED}%3FX-Amz-Signature%3D0a1b2c3d done", f"u={ENCODED}<secret> done", {"secret": 1}),
    (f"u={ENCODED}%3fsp=r%26sig%3dAbCd done", f"u={ENCODED}<secret> done", {"secret": 1}),
    ("path=C%3A%5CUsers%5CJane%5Cfw.bin", "path=~%5Cfw.bin", {"home": 1}),
    ("path=%2Fhome%2Fjane%2Fcap.pcap", "path=~%2Fcap.pcap", {"home": 1}),
    ("path=c%3a%2fusers%2fjane", "path=~", {"home": 1}),
    ("%5CJane%5Cx and %2fjane%2f", "%5C<user>%5Cx and %2f<user>%2f", {"user": 2}),
    ("path=D%3A%5CData%5Csecret%5Cfw.bin", "path=<path>.bin", {"path": 1}),
    ("path=%5C%5Cnas%5Cshare%5Cx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%5C%5C%3F%5CUNC%5Cnas%5Cshare%5Cx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%2F%2Fnas%2Fshare%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=file%3A%2F%2Fnas%2Fshare%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=file%3A%2F%2F%2F%2Fnas%2Fshare%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("path=%2Frun%2Fmedia%2Fusb%2Fx.pcap", "path=<path>.pcap", {"path": 1}),
    ("bbox=37%2C-122.5%2C37.5%2C-122%20&x=1", "bbox=<place>&x=1", {"place": 1}),
])
def test_a_link_a_home_and_a_path_encoded_more_than_once_lose_what_encoded_once_lose(
        text, out, counts, times):
    # A link handed as a parameter of a link that is itself a parameter writes each percent sign
    # of the first as %25 once more.
    check(_encoded_again(text, times), Known(homes=("C:\\Users\\Jane", "/home/jane"),
                                             user_names=("Jane",)),
          _encoded_again(out, times), counts)


@pytest.mark.parametrize("text", [
    "u=https%3A%2F%2Fexample.com%2Ffw.bin", "u=https%3a%2f%2fexample.com", "x%2Fusr%2Flib",
    "100%25 done", "a%2Fhome%2Fx", "%5CJanet and xJane%5Cfoo",
    "%3A%5C and %5C%5C and %2F%2F", "%2Fhomes%2Fx", "x=%5C%5C%5Cnas", "u=x%2F%2F%2Fnas",
    "u=https%253A%252F%252Fexample.com", "100%2525 done", "%255CJanet", "%25ZZJane",
    "%25%25%25", "%2525", "%25" + "25" * 50 + "x", "5CJane and 255CJane", "%2G5CJane",
])
def test_an_encoded_text_no_rule_names_stays(text):
    check(text, Known(user_names=("Jane",)), text, {})


USER_HOME = "C:\\Users\\Jane Q. Example"
#: Texts of a record of the activity log, and what the home rule alone makes of each.
ALONE = {
    USER_HOME: "~",
    USER_HOME + "\\": "~\\",
    USER_HOME.replace("\\", "/") + "/": "~/",
    USER_HOME.upper() + "\\a.bin": "~\\a.bin",
    f"copied {USER_HOME}\\a.bin to {USER_HOME}\\b.bin": "copied ~\\a.bin to ~\\b.bin",
    f'"{USER_HOME}"': '"~"',
    "~": "~", " ": " ", "0": "0", "-": "-", "": "", "D:\\tools\\nmap.exe": "D:\\tools\\nmap.exe",
    f"copied {USER_HOME}\\a.bin to D:\\b.bin": "copied ~\\a.bin to D:\\b.bin",
    f"{USER_HOME}\\.cyber-controller\\audit-trail.jsonl": "~\\.cyber-controller\\audit-trail.jsonl",
    f"{USER_HOME}\\a\\..\\b\\audit-trail.jsonl": "~\\a\\..\\b\\audit-trail.jsonl",
    f"saved in {USER_HOME} and {USER_HOME}, ({USER_HOME}) and {USER_HOME}.":
        "saved in ~ and ~, (~) and ~.",
    f"{USER_HOME}-files\\x": f"{USER_HOME}-files\\x",
    f"{USER_HOME}.old\\x": f"{USER_HOME}.old\\x",
    f"{USER_HOME}2\\x": f"{USER_HOME}2\\x",
}


@pytest.mark.parametrize("text, out", ALONE.items())
def test_the_home_rule_asked_alone_writes_each_home_as_a_tilde(text, out):
    assert redaction.from_home(text, (USER_HOME,)) == out


def _short_names(monkeypatch, answers: dict[str, str]):
    """The system stood in for: it gives the short form of each folder in *answers*, and says
    that any other folder is not there."""
    def short(path):
        if path in answers:
            return answers[path]
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace(GetShortPathName=short))


def test_here_knows_the_short_form_windows_gives_the_home(monkeypatch):
    _short_names(monkeypatch, {"C:\\Users\\Jane Q. Example": "C:\\Users\\JANEQ~1.EXA"})
    known = _here(monkeypatch, home="C:\\Users\\Jane Q. Example", environment={}, login="jane",
                  node="box", hostname="box")
    assert set(known.homes) == {"C:\\Users\\Jane Q. Example", "C:\\Users\\JANEQ~1.EXA"}
    assert "JANEQ~1.EXA" in known.user_names
    check("temp C:\\Users\\JANEQ~1.EXA\\AppData\\Local\\Temp\\x.bin and C:\\Users\\janeq~1.exa",
          known, "temp ~\\AppData\\Local\\Temp\\x.bin and ~", {"home": 2})


def test_here_reads_the_short_form_of_every_home_it_knows(monkeypatch):
    _short_names(monkeypatch, {"C:\\Users\\Jane Q. Example": "C:\\Users\\JANEQ~1.EXA",
                               "D:\\Profiles\\Jane Q. Example": "D:\\PROFIL~1\\JANEQ~1.EXA"})
    known = _here(monkeypatch, home="C:\\Users\\Jane Q. Example",
                  environment={"USERPROFILE": "D:\\Profiles\\Jane Q. Example"}, login="",
                  node="", hostname="")
    assert {"C:\\Users\\JANEQ~1.EXA", "D:\\PROFIL~1\\JANEQ~1.EXA"} <= set(known.homes)


def test_here_knows_the_short_form_of_the_folder_a_home_is_linked_to(monkeypatch):
    monkeypatch.setattr(os.path, "realpath",
                        lambda path: path.replace("C:\\Users", "F:\\Real"))
    _short_names(monkeypatch, {"F:\\Real\\Jane Q. Example": "F:\\Real\\JANEQ~1.EXA"})
    known = _here(monkeypatch, home="C:\\Users\\Jane Q. Example", environment={}, login="",
                  node="", hostname="")
    assert set(known.homes) == {"C:\\Users\\Jane Q. Example", "F:\\Real\\Jane Q. Example",
                                "F:\\Real\\JANEQ~1.EXA"}


@pytest.mark.parametrize("system", [None, SimpleNamespace()])
def test_here_guesses_no_short_form_where_the_system_gives_none(monkeypatch, system):
    # None: a system with no _winapi, as Linux and macOS. An empty one: a Python without the
    # function.
    monkeypatch.setitem(sys.modules, "_winapi", system)
    known = _here(monkeypatch, home="C:\\Users\\Jane Q. Example", environment={}, login="",
                  node="", hostname="")
    assert known.homes == ("C:\\Users\\Jane Q. Example",)


def test_here_reads_on_when_the_system_has_no_short_form_for_a_home(monkeypatch):
    # The system gives one home as it is, and says the other is not there.
    _short_names(monkeypatch, {"C:\\Users\\Jane": "C:\\Users\\Jane"})
    known = _here(monkeypatch, home="C:\\Users\\Jane",
                  environment={"USERPROFILE": "C:\\Users\\Gone"}, login="", node="", hostname="")
    assert set(known.homes) == {"C:\\Users\\Jane", "C:\\Users\\Gone"}


def test_a_pmkid_line_is_one_mark_also_with_a_network_name_in_it():
    check(f"[PMKID] AA:BB:CC:DD:EE:FF {A_PMKID} HomeNet", Known(network_names=("HomeNet",)),
          "[PMKID] <hash-line>", {"hash-line": 1})


def test_a_hash_line_is_one_mark_also_with_a_network_name_in_it():
    check(f"{HASH_LINE} from HomeNet", Known(network_names=("HomeNet",)), "<hash-line>",
          {"hash-line": 1})


@pytest.mark.parametrize("text", ["pmkid start", "pmkid stop", "Capture PMKID hashes",
                                  "pmkid=", "pmkid:  \nnext", "[PMKID]", "xpmkid=1",
                                  "PMKID capture started", "WPA*03*not a hash line",
                                  "1pmkid=0a1b", "my-pmkid start"])
def test_a_pmkid_named_with_no_value_after_it_stays(text):
    check(text, Known(), text, {})
