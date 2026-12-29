"""The workspace saves the report exactly as displayed. The server writes no file and sends
nothing. All identifying data and logs come from fixtures. No hardware or network access."""
from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import logging
import re
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import conftest
import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import capture_store, diagnostics, redaction
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.storage import paths
from src.core.uploads import keys as upload_keys
from src.models.capture import CaptureRecord
from src.models.device import Device
from src.models.target import Target, TargetType
from src.ui.web import diagnostics_api
from src.ui.web.app import create_app
from tests.held_clock import HeldClock
from tests.support.web_inputs import web_inputs as web_inputs
from tests.test_bytes_are_heard import _Reads
from tests.test_report_log_file import KeptWriter, Opened, free_to_another_thread

#: This computer, as the test has it.
HERE = redaction.Known(user_names=("robin",), computer_names=("deskbox",),
                       homes=("C:\\Users\\robin",))
WIGLE = "wigle-token-of-the-test"
GITHUB = "github-token-of-the-test"
GH = "gh-token-of-the-test"
TOKEN = {"X-CSRF-Token": "tok"}
#: A request from another machine of the network.
ELSEWHERE = {"REMOTE_ADDR": "192.168.1.51"}
NOT_HERE = ("A diagnostics report is made only at this computer: in the app's own window, or in "
            "a browser on it while the app is open to this computer alone.")


@pytest.fixture(autouse=True)
def this_computer(monkeypatch, web_inputs):
    monkeypatch.setattr(redaction.Known, "here", classmethod(lambda cls: HERE))
    monkeypatch.setenv("CC_WEB_USER", "operator-of-the-test")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)


@pytest.fixture
def settings(monkeypatch, tmp_path_factory):
    """The settings the app reads, with no token until a test gives one. They are written to
    the settings file of the test's own before each report is made, as bytes when a test gives
    bytes."""
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path_factory.mktemp("settings")))
    return app_settings._defaults_copy()


class Rig:
    """The real app with sources of the test's own, open to this computer alone."""

    def __init__(self, settings, **how):
        self.settings = settings
        self.devices = DeviceManager()
        self.targets = TargetPool()
        self.captures = CaptureStore()
        self.app, _sio = create_app(self.devices, FlashEngine(), EventBus(), self.targets,
                                    **{"host_shell_loopback": True,
                                       "capture_store": self.captures, **how})
        self.creds = self.app.extensions["cc_web_credentials"]
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.creds.generation
            sess["csrf"] = "tok"
            sess["user"] = "operator-of-the-test"

    def save(self):
        if self.settings is not None:
            paths.file("settings").write_bytes(
                self.settings if isinstance(self.settings, bytes)
                else json.dumps(self.settings).encode("utf-8"))

    def make(self, headers=TOKEN, environ_base=None, **asked):
        self.save()
        return self.client.post("/api/diagnostics", json=asked, headers=headers,
                                environ_base=environ_base or {})


@pytest.fixture
def ring(monkeypatch):
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", None)
    return handler


def logged(ring, message):
    ring.emit(logging.LogRecord("cc.test", logging.INFO, __file__, 1, message, None, None))


@pytest.fixture
def rig(settings, monkeypatch):
    handed = {}
    real = diagnostics_api.register

    def register(app, **how):
        def counted():
            handed["asked"] += 1
            return how["gather"]()

        handed.update(how, asked=0)
        real(app, **{**how, "gather": counted})

    monkeypatch.setattr(diagnostics_api, "register", register)

    def make(**how):
        made = Rig(settings, **how)

        def gather():
            made.save()
            return handed["gather"]()
        made.gather = gather
        made.asked = lambda: handed["asked"]
        return made
    return make


def test_the_app_hands_the_routes_what_it_knows_is_private(rig, monkeypatch):
    made = rig()
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:02", target_type=TargetType.BLE, ssid="Earbuds"))
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi"))
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin", connected=True))
    made.devices.add_device(Device(port="/dev/cu.usbserial-A50285BI", name="Spare board"))
    made.devices.add_device(Device(port="COM9", name="Old board"))
    made.settings["uploads"]["wigle_token"] = f"  {WIGLE}  "
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    monkeypatch.setenv("GH_TOKEN", GH)
    made.creds.generated_password = "made-password-of-the-test"

    facts, known, not_listed, passed_over = made.gather()

    assert (not_listed, passed_over) == ((), ())
    assert sorted(known.secrets) == sorted([WIGLE, GITHUB, GH, "made-password-of-the-test",
                                            "test-pass-123"])
    assert sorted(known.network_names) == ["CafeWifi", "Earbuds", "HomeNet"]
    assert sorted(known.device_names) == ["Marauder of Robin", "Old board", "Spare board"]
    assert known.user_names == ("operator-of-the-test", "robin")
    assert sorted(known.ports) == ["/dev/cu.usbserial-A50285BI", "COM7", "COM9"]
    assert (known.computer_names, known.homes) == (("deskbox",), ("C:\\Users\\robin",))
    assert facts == {"ui": "web", "devices": 3, "connected": 1, "ports": 3}


def held_in_the_vault(monkeypatch, handle):
    monkeypatch.setattr(upload_keys.vault, "exists", lambda: True)
    monkeypatch.setattr(upload_keys.access_gate, "get_current_vault", lambda: handle)
    monkeypatch.setattr(upload_keys, "_opened", None)


class OpenVault:
    def __init__(self, entry):
        self.entry = entry

    def is_current(self):
        return True

    def get(self, name, default=None):
        if isinstance(self.entry, Exception):
            raise self.entry
        return self.entry if name == upload_keys.ENTRY else default


def test_a_report_hides_an_upload_key_that_lies_in_the_vault(rig, ring, monkeypatch):
    made = rig()
    held_in_the_vault(monkeypatch, OpenVault({"wigle": WIGLE, "wardrift": GH}))
    logged(ring, f"control line, then {WIGLE} and {GH}")
    text = made.make(note=f"I typed {WIGLE}").json["text"]
    assert "control line" in text and WIGLE not in text and GH not in text
    assert "could not list all" not in text


@pytest.mark.parametrize("handle", [None, OpenVault(ValueError("damaged " + WIGLE)),
                                    OpenVault(OSError("busy")), OpenVault({"wigle": 9})])
def test_a_report_is_still_made_when_the_vault_cannot_be_read_and_says_so(
        rig, ring, monkeypatch, handle):
    made = rig()
    made.settings["uploads"]["wdgwars_token"] = GITHUB
    held_in_the_vault(monkeypatch, handle)
    logged(ring, f"control line, then {GITHUB}")
    answer = made.make(note="")
    assert answer.status_code == 200
    text = answer.json["text"]
    assert ("The app could not list all of its secrets, so some may not have been looked for."
            in text)
    assert "control line" in text and GITHUB not in text and WIGLE not in text


def test_a_secret_that_is_empty_or_not_set_is_not_handed_over(rig, monkeypatch):
    made = rig()
    made.settings["uploads"]["wigle_token"] = "   "
    monkeypatch.setenv("GH_TOKEN", "")
    monkeypatch.setenv("GITHUB_TOKEN", " \t ")
    monkeypatch.setenv("CC_WEB_PASS", "  ")

    facts, known = made.gather()[:2]

    assert known.secrets == ()
    assert facts == {"ui": "web", "devices": 0, "connected": 0, "ports": 0}


#: Words in the name of a field of the settings or of the environment that holds a secret.
SECRET_WORDS = ("token", "password", "pass", "key", "secret")
#: Each field of a capture's record, and whether it holds a secret. A field added later fails
#: the test of the record until it is put in one of the two.
CAPTURE_SECRETS = {"password", "password_hex", "pmkid", "hc22000_line"}
CAPTURE_NOT_SECRETS = {
    "bssid", "capture_type", "ssid", "channel", "sta_mac", "key_version", "rssi", "gps_lat",
    "gps_lon", "device_source", "firmware", "captured_at", "last_seen", "times_seen",
    "pcap_path", "hc22000_path", "hashes_extracted", "crack_status", "cracked_ssid",
    "crack_detail", "wordlist", "raw"}
#: The names of the environment that say they hold a secret and do not: the path of a file.
ENV_NOT_SECRETS = {"CC_WEB_KEY"}


def says_secret(name):
    return any(word in name.lower() for word in SECRET_WORDS)


def secret_fields(section, at=()):
    """Where each field of *section* whose name says it holds a secret is, at any depth."""
    for name, value in section.items():
        if isinstance(value, dict):
            yield from secret_fields(value, (*at, name))
        elif says_secret(name):
            yield (*at, name)


def test_every_field_of_the_settings_that_holds_a_secret_is_handed_over(rig):
    made = rig()
    made.settings["mesh"] = {"api_key": "", "Relay_Password": "", "client_secret": "",
                             "channel": "LongFast"}
    places = list(secret_fields(made.settings))
    for *section, name in places:
        held = made.settings
        for part in section:
            held = held[part]
        held[name] = f"  {'-'.join((*section, name))}-of-the-test  "

    known = made.gather().known

    assert {("uploads", "wigle_token"), ("uploads", "wdgwars_token"), ("ruview", "token"),
            ("mesh", "api_key"), ("mesh", "Relay_Password"), ("mesh", "client_secret")} <= set(
        places)
    missed = [place for place in places if f"{'-'.join(place)}-of-the-test" not in known.secrets]
    assert missed == []
    assert "LongFast" not in known.secrets


def test_every_field_of_a_capture_is_known_for_whether_it_holds_a_secret(rig):
    assert {field.name for field in dataclasses.fields(CaptureRecord)} == (
        CAPTURE_SECRETS | CAPTURE_NOT_SECRETS)
    made = rig()
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi",
                                    crack_status="cracked",
                                    **{name: f"{name}-of-the-test" for name in CAPTURE_SECRETS}))
    known = made.gather().known
    assert sorted(f"{name}-of-the-test" for name in CAPTURE_SECRETS) == sorted(
        secret for secret in known.secrets if secret.endswith("-of-the-test"))


PMKID = "4d4fe6dc1cbd7b5b4f2cd0a3c8b3c1a2"
HASH_LINE = ("WPA*02*9a3c2f0e5d1b4a7c8e6f2d1c0b9a8f7e*aabbccddee03*112233445566*436166655769666"
             "9*5f0c8d2e*0103007502010a*02")


def test_a_capture_s_pmkid_and_hash_line_are_taken_out_of_a_note_and_a_record(rig, ring):
    made = rig()
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", capture_type="pmkid",
                                    pmkid=f" {PMKID} ", hc22000_line=HASH_LINE))
    logged(ring, f"pmkid {PMKID} and line {HASH_LINE}")

    got = made.make(note=f"the capture gave {PMKID}, then {HASH_LINE}").get_json()

    assert PMKID not in got["text"] and "9a3c2f0e" not in got["text"]
    assert got["removed"] == {"secret": 4}


def saved_rows(tmp_path, rows):
    """A capture store that read *rows* from its file."""
    path = tmp_path / "captures.json"
    path.write_text(json.dumps(rows), "utf-8")
    return CaptureStore(persist_path=str(path))


#: A saved row of each kind the store holds apart, with all a crack needs as text: one that
#: cannot be read, one whose count is no number, one that holds a second recovered key.
HELD_APART = [
    {"bssid": 7, "ssid": "CafeWifi", "password": "key-of-a-row-not-read",
     "password_hex": "6b65792d6865782d6f662d612d726f77", "pmkid": "pmkid-of-a-row-not-read",
     "hc22000_line": "line-of-a-row-not-read"},
    {"bssid": "aa:bb:cc:dd:ee:04", "times_seen": "3", "password": "key-of-a-row-counted-in-words",
     "pmkid": "pmkid-of-a-row-counted-in-words"},
    {"bssid": "aa:bb:cc:dd:ee:05", "crack_status": "cracked",
     "password": "a-second-key-of-one-capture", "hc22000_line": "line-of-a-second-key"},
]


def test_what_a_saved_row_the_capture_store_cannot_read_holds_is_handed_over(rig, tmp_path):
    store = saved_rows(tmp_path, [
        HELD_APART[0], {"bssid": "aa:bb:cc:dd:ee:06", "captured_at": 7, "password": 12345678,
                        "pmkid": None, "hc22000_line": ["not", "text"]},
        "a-row-that-is-text", 42, None])
    assert (store.count, store.state()["unread"]) == (0, 5)
    _facts, known, not_listed, passed_over = rig(capture_store=store).gather()
    assert sorted(known.secrets) == [
        "6b65792d6865782d6f662d612d726f77", "key-of-a-row-not-read", "line-of-a-row-not-read",
        "pmkid-of-a-row-not-read", "test-pass-123"]
    assert (not_listed, passed_over) == ((), ("secret",) * 3)
    given_out = store.rows_held_apart()
    given_out[0]["password"] = "changed"
    assert store.rows_held_apart()[0]["password"] == "key-of-a-row-not-read"


def test_a_listed_capture_whose_values_are_not_text_is_counted_and_the_report_is_made(
        rig, ring, tmp_path):
    store = saved_rows(tmp_path, [
        {"bssid": "aa:bb:cc:dd:ee:01", "capture_type": "pmkid", "ssid": 7, "pmkid": None,
         "hc22000_line": 5, "password": 12345678, "password_hex": ""},
        {"bssid": "aa:bb:cc:dd:ee:02", "ssid": "CafeWifi", "password": "key-of-the-test"}])
    assert (store.count, store.state()["unread"]) == (2, 0)
    made = rig(capture_store=store)

    answer = made.make(note="CafeWifi key-of-the-test", logs="none")

    assert answer.status_code == 200
    head = head_of(answer.get_json()["text"])
    assert head[3] == "Taken out before you saw it: 1 secret, 1 network name."
    assert head[4] == ("Not looked for, as shorter than three letters (four for a secret), not "
                       "text, past the first 5,000 values, "
                       "or a part of an address that is looked for only whole: 3 secrets, "
                       "1 network name.")


def test_the_rows_held_apart_are_copied_while_the_store_s_lock_is_held(tmp_path, monkeypatch):
    # A save or a load beside the copy changes the list only under the lock.
    store = saved_rows(tmp_path, [HELD_APART[0]])
    held, real = [], capture_store.copy.deepcopy

    def copied(rows):
        held.append(store._lock.locked())
        return real(rows)
    monkeypatch.setattr(capture_store, "copy", SimpleNamespace(deepcopy=copied))
    assert store.rows_held_apart() == [HELD_APART[0]]
    assert held == [True] and not store._lock.locked()


def test_the_key_pmkid_and_line_of_each_kind_of_row_held_apart_leave_a_note(settings, ring):
    gathered = diagnostics_api.gathered(
        targets=list, captures=list, held_apart=lambda: HELD_APART, devices=list,
        credentials=SimpleNamespace(username="", source="env", generated_password=None),
        settings_file=paths.file("settings"), environ={}, ui="web")
    held = [value for row in HELD_APART for name, value in row.items()
            if name in CAPTURE_SECRETS]
    made = diagnostics.build_report(" ".join(held), facts=gathered.facts, logs="none",
                                    known=gathered.known)
    assert [value for value in held if value in made.text] == []
    assert made.removed == {"secret": len(held)}


#: Each field of a device that a report is handed, and each it is not, with why. A field added
#: later fails the test of the device until it is placed in one of the two.
DEVICE_HANDED = {
    "name": "the name the person or the board gave it",
    "serial_number": "the USB serial number names one board",
    "tags": "words the person gave it",
    "port": "handed as a port, which a report numbers",
    "fw_banner": "the text of a firmware reply",
    "telemetry": "text the device said of itself or a target",
    "last_alert": "text in the board's latest alert",
    "last_snapshot": "text in the board's latest airspace snapshot",
    "link": "text in the relay's latest link state",
}
DEVICE_NOT_HANDED = {
    "app_work": "the app's send record, not part of a diagnostic report",
    "description": "the name the app gives a device with no other, handed as its name",
    "firmware": "the name of a firmware the app knows",
    "firmware_forced": "yes or no",
    "relayed_firmware": "the name of a firmware the app knows, or nothing",
    "protocol": "one of the app's protocols",
    "connected": "yes or no",
    "board_type": "one of the app's kinds of board",
    "detected_chip": "a chip's family",
    "baud_rate": "a number",
    "vid": "the maker's USB number, the same on every board of the kind",
    "pid": "the product's USB number, the same on every board of the kind",
    "health": "one of four words",
    "runtime_capabilities": "the radios a firmware says it has",
    "arm_state": "one of five words",
    "arm_state_at": "a time",
    "arm_said": "a number",
    "arm_state_since": "a time",
    "attack_sent_at": "a time",
    "arm_window_s": "a number of seconds",
    "seen_running": "the names of attacks the app knows",
    "armed_when_ended": "yes or no",
    "running_when_ended": "the names of attacks the app knows",
    "may_be_another": "yes or no",
    "not_taken": "one of three words",
    "alert_count": "a number",
    "link_ts": "a time",
}


def test_every_field_of_a_device_is_known_for_whether_a_report_is_handed_it(rig):
    assert {field.name for field in dataclasses.fields(Device)} == (
        set(DEVICE_HANDED) | set(DEVICE_NOT_HANDED))
    assert not set(DEVICE_HANDED) & set(DEVICE_NOT_HANDED)
    made = rig()
    made.devices.add_device(Device(
        port="COM7", name="name-of-the-test", serial_number="serial-of-the-test",
        tags=["tag-of-the-test", "other-tag-of-the-test"], description="description-of-the-test",
        firmware="marauder", fw_banner="banner-of-the-test"))
    known = made.gather().known
    assert sorted(known.device_names) == ["banner-of-the-test", "name-of-the-test",
                                          "other-tag-of-the-test", "serial-of-the-test",
                                          "tag-of-the-test"]
    assert known.ports == ("COM7",)


@pytest.mark.parametrize("field, held, name", [
    ("fw_banner", "banner-name-of-the-test", "banner-name-of-the-test"),
    ("telemetry", {"target_said": "target-name-of-the-test", "nested": [False, 17]},
     "target-name-of-the-test"),
    ("last_alert", {"vendor": "vendor-name-of-the-test"}, "vendor-name-of-the-test"),
    ("last_snapshot", {"nearby": {"name": ["snapshot-name-of-the-test"]}},
     "snapshot-name-of-the-test"),
    ("link", {"peer": "peer-name-of-the-test"}, "peer-name-of-the-test"),
])
def test_device_held_text_leaves_leave_a_note_and_record(rig, ring, field, held, name):
    made = rig()
    device = Device(port="COM7")
    setattr(device, field, held)
    made.devices.add_device(device)
    logged(ring, f"saw {name}")

    text = made.make(note=f"saw {name}").get_json()["text"]

    assert name not in text
    assert "saw <device-name>" in text
    assert " INFO cc.test: saw <device-name>\n" in text
    assert "17" not in made.gather().known.device_names
    assert "False" not in made.gather().known.device_names


def test_preview_and_download_remove_every_device_held_name_in_the_same_bytes(rig, ring):
    made = rig()
    names = ("banner-air-name", "telemetry-air-name", "alert-air-name",
             "snapshot-air-name", "link-air-name")
    made.devices.add_device(Device(
        port="COM7", fw_banner=names[0], telemetry={"target_said": names[1]},
        last_alert={"vendor": names[2]}, last_snapshot={"nearby": [names[3]]},
        link={"peer": names[4]}))
    logged(ring, " ".join(names))

    answer = made.make(note=" ".join(names))
    body = answer.get_json()
    downloaded = made.client.get(f"/api/diagnostics/{body['id']}")

    assert answer.status_code == downloaded.status_code == 200
    assert all(name not in body["text"] for name in names)
    assert body["text"].count("<device-name>") == 2 * len(names)
    assert downloaded.data == body["text"].encode("utf-8")
    assert hashlib.sha256(downloaded.data).hexdigest() == body["sha256"]


def test_a_board_s_serial_number_and_its_tags_are_handed_over_as_its_names(rig):
    made = rig()
    made.devices.add_device(Device(port="COM7", name="COM7", serial_number=" A50285BI ",
                                   tags=["  kitchen shelf ", "   ", "ab"]))
    made.devices.add_device(Device(port="COM9", name="Old board", serial_number=""))
    known = made.gather().known
    assert sorted(known.device_names) == ["A50285BI", "Old board", "ab", "kitchen shelf"]


def test_a_board_s_serial_number_and_its_tags_are_taken_out_of_a_note_and_a_record(rig, ring):
    made = rig()
    made.devices.add_device(Device(port="COM7", name="COM7", serial_number="A50285BI",
                                   tags=["kitchen shelf"]))
    logged(ring, "the board A50285BI on the kitchen shelf answered")

    text = made.make(note="a50285bi stopped, on the Kitchen Shelf").get_json()["text"]

    assert "\n<device-name> stopped, on the <device-name>\n" in text
    assert text.endswith(" INFO cc.test: the board <device-name> on the <device-name> answered\n")
    assert head_of(text)[3] == "Taken out before you saw it: 4 device names or serial numbers."


def no_network(*_args, **_kwargs):
    raise AssertionError("the network was asked")


@pytest.mark.parametrize("url, handed, user, names, passed", [
    ("http://192.168.1.40:8080/stream/a7f3k9-token", ["/stream/a7f3k9-token"], [],
     ["a7f3k9-token"], 1),
    (" https://ruview.local:8443/?token=a7f3k9&view=", ["/?token=a7f3k9&view=", "a7f3k9"], [],
     ["ruview.local"], 0),
    ("http://192.168.1.40:8080?key=a7f3k9q2", ["?key=a7f3k9q2", "a7f3k9q2"], [], [], 0),
    ("http://192.168.1.40:8080/?a7f3k9tok", ["/?a7f3k9tok"], [], ["a7f3k9tok"], 0),
    ("http://192.168.1.40:8080/?a=1&token=abc123def456==",
     ["/?a=1&token=abc123def456==", "abc123def456=="], [], [], 0),
    ("http://192.168.1.40:8080#a7f3k9-token", ["#a7f3k9-token"], [], ["a7f3k9-token"], 0),
    ("http://ruview.local:8080/sensing?format=json&live=true", ["/sensing?format=json&live=true"],
     [], ["ruview.local"], 3),
    ("http://192.168.1.40:8080/abcdefghijklmnop", ["/abcdefghijklmnop"], [], ["abcdefghijklmnop"],
     0),
    ("http://192.168.1.40:8080/abcdefghijklmno", ["/abcdefghijklmno"], [], [], 1),
    ("http://192.168.1.40:8080/a7f3k9q", ["/a7f3k9q"], [], [], 1),
    ("http://192.168.1.40:8080/12345678", ["/12345678"], [], [], 1),
    ("http://viewer:a7f3k9@192.168.1.40:8080", ["a7f3k9"], ["viewer"], [], 0),
    ("http://viewer@Smith-NAS.lan:8080", [], ["viewer"], ["smith-nas.lan"], 0),
    ("http://[fd00::40]:8080/a7f3k9", ["/a7f3k9"], [], [], 1),
    ("http://p/a7f3k9-token", ["/a7f3k9-token"], [], ["p", "a7f3k9-token"], 0),
    ("http://:8080/a7f3k9-token", ["/a7f3k9-token"], [], ["a7f3k9-token"], 0),
    # A value whose key names a secret is one by itself, whatever its shape.
    ("http://192.168.1.40:8080/x?token=4815162342", ["/x?token=4815162342", "4815162342"], [],
     [], 0),
    ("http://192.168.1.40:8080/?apiKey=QwErTyUiOpAs&Access_Token=abc",
     ["/?apiKey=QwErTyUiOpAs&Access_Token=abc", "QwErTyUiOpAs", "abc"], [], [], 0),
    ("http://192.168.1.40:8080/?id=4815162342&4815162342&id=4815162342",
     ["/?id=4815162342&4815162342&id=4815162342"], [], [], 1),
    # A part with no = is no value, also when its words name a secret.
    ("http://192.168.1.40:8080/?access_token", ["/?access_token"], [], [], 1),
    ("http://192.168.1.40:8080/a7f3k9q2", ["/a7f3k9q2"], [], ["a7f3k9q2"], 0),
])
def test_a_ruview_address_that_holds_more_than_a_host_and_a_port_is_handed_over(
        rig, monkeypatch, url, handed, user, names, passed):
    # A value whose key names a secret is a secret by itself. Any other part that can be a token,
    # eight characters or more with a letter and a digit, or sixteen or more, is a name, looked
    # for as a whole word. Each other part of four characters or more is counted once.
    monkeypatch.setattr("socket.getaddrinfo", no_network)
    made = rig()
    made.settings["ruview"]["url"] = url
    _facts, known, not_listed, passed_over = made.gather()
    assert sorted(known.secrets) == sorted([url.strip(), *handed, "test-pass-123"])
    assert known.user_names == ("operator-of-the-test", *user, "robin")
    assert known.computer_names == (*names, "deskbox")
    # A host, a user, a password or a query the address does not have is nothing passed over.
    assert (not_listed, passed_over) == ((), ("secret",) * passed)


def test_a_plain_word_of_a_ruview_address_is_not_taken_out_of_other_words(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/sensing/latest?format=json&live=1"
    logged(ring, "json.decoder failed on /api/v1/sensing/latest, delivered live")

    got = made.make(note="jsonify failed").get_json()

    assert "\njsonify failed\n" in got["text"]
    assert got["text"].endswith(" json.decoder failed on /api/v1/sensing/latest, delivered live\n")
    assert got["removed"] == {}


def test_a_token_alone_in_a_ruview_address_s_query_is_taken_out_where_it_is_quoted_alone(
        rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/?a7f3k9tok"
    logged(ring, "bad value a7f3k9tok")
    got = made.make(note="it broke").get_json()
    assert "a7f3k9tok" not in got["text"] and got["removed"] == {"computer": 1}


def test_a_value_whose_key_names_a_secret_is_taken_out_whatever_its_shape(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/x?token=4815162342"
    got = made.make(note="value 4815162342 refused", logs="none").get_json()
    assert "\nvalue <secret> refused\n" in got["text"]
    assert got["removed"] == {"secret": 1}


def test_a_part_that_can_be_a_token_is_taken_out_only_where_it_stands_as_a_whole_word(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/esp32-node1/live"
    got = made.make(note="esp32-node12 online, esp32-node1 offline", logs="none").get_json()
    assert "\nesp32-node12 online, <computer> offline\n" in got["text"]


def test_a_part_of_a_ruview_address_looked_for_only_whole_is_counted_in_the_head(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/4815162342/live?v=1"
    head = head_of(made.make(note="4815162342 went live", logs="none").get_json()["text"])
    assert head[3:5] == [
        "Nothing that the app looked for was found.",
        "Not looked for, as shorter than three letters (four for a secret), not text, past the "
        "first 5,000 values, or a part of an address that is looked for only whole: 2 secrets."]


def test_the_user_of_a_ruview_address_is_taken_out_as_a_user_s_name_and_only_as_a_word(
        rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://viewer:a7f3k9q2@192.168.1.40:8080"
    text = made.make(note="the reviewer said viewer could not sign in with a7f3k9q2",
                     logs="none").get_json()["text"]
    assert "\nthe reviewer said <user> could not sign in with <secret>\n" in text


@pytest.mark.parametrize("url, host", [
    ("http://127.0.0.1:8080", []), ("http://192.168.1.40:8080/", []), ("http://[fd00::40]", []),
    ("https://ruview.local", ["ruview.local"]), ("http://NAS:8080/", ["nas"]), ("", []),
    (None, []), (8080, [])])
def test_a_plain_ruview_address_hands_over_only_a_host_that_is_a_name(
        rig, monkeypatch, url, host):
    monkeypatch.setattr("socket.getaddrinfo", no_network)
    made = rig()
    made.settings["ruview"]["url"] = url
    _facts, known, not_listed, _passed_over = made.gather()
    assert (known.secrets, not_listed) == (("test-pass-123",), ())
    assert known.computer_names == (*host, "deskbox")


def test_the_user_password_and_host_of_a_ruview_address_are_taken_out_of_a_record(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://viewer:a7f3k9@smith-family-nas.lan:8080"
    logged(ring, "login failed for viewer with a7f3k9 at Smith-Family-NAS.lan")

    text = made.make(note="it is at smith-family-nas.lan:8080").get_json()["text"]

    assert "a7f3k9" not in text and "viewer" not in text
    assert "smith-family-nas" not in text.lower()
    assert "\nit is at <computer>:8080\n" in text


def test_a_ruview_section_that_is_no_object_holds_no_address(rig):
    made = rig()
    made.settings["ruview"] = "http://192.168.1.40:8080/a7f3k9"
    _facts, known, not_listed, _passed_over = made.gather()
    assert (known.secrets, not_listed) == (("test-pass-123",), ())


def test_a_ruview_address_that_cannot_be_read_goes_whole(rig):
    made = rig()
    made.settings["ruview"]["url"] = "http://[fd00::40:8080/a7f3k9"
    known = made.gather().known
    assert "http://[fd00::40:8080/a7f3k9" in known.secrets


def test_a_token_in_a_ruview_address_is_taken_out_of_a_note_and_a_record(rig, ring):
    made = rig()
    made.settings["ruview"]["url"] = "http://192.168.1.40:8080/live/a7f3k9q2"
    logged(ring, "asked /live/a7f3k9q2 and got nothing")

    got = made.make(note="it is at http://192.168.1.40:8080/live/a7f3k9q2").get_json()

    assert "a7f3k9q2" not in got["text"] and "192.168.1.40" not in got["text"]
    assert got["removed"] == {"secret": 2}


def environment_names_the_app_reads():
    read = re.compile(r"""(?:environ\.get\(|environ\[|getenv\()\s*["']([A-Z0-9_]+)["']""")
    source = Path(__file__).resolve().parents[1] / "src"
    return {name for path in source.rglob("*.py")
            for name in read.findall(path.read_text("utf-8"))}


def test_every_secret_of_the_environment_the_app_reads_is_handed_over_without_its_spaces(
        rig, monkeypatch):
    named = {name for name in environment_names_the_app_reads() if says_secret(name)}
    assert named - ENV_NOT_SECRETS == set(diagnostics_api.ENV_SECRETS)
    for name in diagnostics_api.ENV_SECRETS:
        monkeypatch.setenv(name, f" {name.lower()}-of-the-test \t")
    known = rig().gather().known
    assert sorted(known.secrets) == sorted(
        f"{name.lower()}-of-the-test" for name in diagnostics_api.ENV_SECRETS)


def test_a_secret_the_app_holds_is_taken_out_of_a_report(rig, ring, monkeypatch):
    made = rig()
    made.settings["uploads"]["wdgwars_token"] = "0f" * 32
    made.settings["ruview"]["token"] = "ruview-token-of-the-test"
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi",
                                    crack_status="cracked", password="hunter2-of-the-test"))
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:04", capture_type="pmkid",
                                    crack_status="cracked", password_hex="68696464656e2d6b6579"))
    monkeypatch.setenv("GITHUB_TOKEN", f" {GITHUB} ")
    held = ["0f" * 32, "ruview-token-of-the-test", "hunter2-of-the-test",
            "68696464656e2d6b6579", "test-pass-123", GITHUB]
    logged(ring, f"a record that holds {held[0]} and {held[1]}")

    got = made.make(note=" ".join(held[2:])).get_json()

    assert [secret for secret in held if secret in got["text"]] == []
    assert got["removed"]["secret"] == len(held)


def mac_of(number):
    return "aa:" + ":".join(f"{number >> shift & 255:02x}" for shift in (24, 16, 8, 0)) + ":01"


def test_a_full_capture_store_never_pushes_the_person_s_own_values_out_of_a_report(
        rig, ring, monkeypatch):
    made = rig()
    for number in range(capture_store.MOST):
        made.captures.add(CaptureRecord(bssid=mac_of(number), capture_type="pmkid",
                                        pmkid=f"{number:08x}" * 4))
    assert made.captures.state()["full"]
    made.settings["uploads"]["wigle_token"] = WIGLE
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    made.creds.generated_password = "made-password-of-the-test"
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin"))
    # Four secrets of the person's, the web user's name, this computer's user and name, and a
    # device: the redactor reads every secret before any name. A network's name is filled by
    # whoever is near, and is offered after what captures hold.
    own = [WIGLE, GITHUB, "made-password-of-the-test", "test-pass-123", "operator-of-the-test",
           "robin", "deskbox", "Marauder of Robin"]
    past = capture_store.MOST - (redaction.MOST_VALUES - len(own))
    assert past > 0
    newest, oldest = f"{capture_store.MOST - 1:08x}" * 4, f"{0:08x}" * 4
    logged(ring, "a record of " + " and ".join(own))

    text = made.make(note=f"{' '.join(own)} {newest} {oldest}").get_json()["text"]

    assert [value for value in own if value in text] == []
    assert newest not in text and oldest in text
    assert ("Not looked for, as shorter than three letters (four for a secret), not text, past "
            f"the first {redaction.MOST_VALUES:,} values, "
            f"or a part of an address that is looked for only whole: {past} secrets, "
            "1 network name.") in head_of(text)


def test_with_more_names_than_the_redactor_looks_for_what_captures_hold_is_looked_for_first(
        settings):
    names = [SimpleNamespace(ssid=f"network-{number:05d}")
             for number in range(redaction.MOST_VALUES + 1)]
    captured = [CaptureRecord(bssid=mac_of(number), pmkid=f"{number:08x}" * 4)
                for number in range(5)]
    _facts, known, _not_listed, passed_over = gathered_from(targets=names, captures=captured)
    assert sorted(known.secrets) == sorted(one.pmkid for one in captured)
    # This computer's user and name, and the five PMKIDs, come before the target pool.
    assert passed_over == ("network-name",) * (len(names) - (redaction.MOST_VALUES - 7))


def gathered_from(*, targets=(), captures=(), held_apart=(), devices=()):
    """What the app hands a report of these sources, with no secret of the settings or of the
    environment and no web user."""
    return diagnostics_api.gathered(
        targets=lambda: targets, captures=lambda: captures, held_apart=lambda: held_apart,
        devices=lambda: devices,
        credentials=SimpleNamespace(username="", source="env", generated_password=None),
        settings_file=paths.file("settings"), environ={}, ui="web")


def test_a_network_name_that_many_targets_and_captures_share_takes_one_place(settings):
    # A provider's hotspots all carry one name, and a capture of each is in the pool as well.
    targets = [SimpleNamespace(ssid="xfinitywifi") for _number in range(2500)]
    captured = [CaptureRecord(bssid=mac_of(number), ssid="xfinitywifi",
                              pmkid=f"{number:08x}" * 4) for number in range(2500)]
    _facts, known, _not_listed, passed_over = gathered_from(targets=targets, captures=captured)
    assert [one.pmkid for one in captured if one.pmkid not in known.secrets] == []
    assert passed_over == ()


def test_only_a_value_that_did_not_fit_is_counted_and_once_however_often_it_was_held(
        settings, monkeypatch):
    monkeypatch.setattr(redaction, "MOST_VALUES", 4)
    # This computer's user and name take two places, and two are left.
    newest_first = ["first-pmkid-of-the-test", "second-pmkid-of-the-test",
                    "first-pmkid-of-the-test", "third-pmkid-of-the-test",
                    "third-pmkid-of-the-test", "abc", "abc"]
    captured = [CaptureRecord(bssid=mac_of(number), pmkid=pmkid)
                for number, pmkid in enumerate(reversed(newest_first))]
    gathered = gathered_from(captures=captured)
    assert sorted(set(gathered.known.secrets)) == [
        "abc", "first-pmkid-of-the-test", "second-pmkid-of-the-test"]
    assert gathered.passed_over == ("secret",)

    made = diagnostics.build_report(" ".join(newest_first), facts={}, logs="none",
                                    known=gathered.known, passed_over=gathered.passed_over)

    assert head_of(made.text)[3:5] == [
        "Taken out before you saw it: 3 secrets.",
        "Not looked for, as shorter than three letters (four for a secret), not text, past the "
        "first 4 values, or a part of an address that is looked for only whole: 2 secrets."]


def test_network_names_in_thousands_never_push_the_person_s_own_boards_out_of_a_report(settings):
    names = [SimpleNamespace(ssid=f"network-{number:05d}")
             for number in range(redaction.MOST_VALUES + 1)]
    board = Device(port="COM7", name="Marauder of Robin", serial_number="A50285BI")
    gathered = gathered_from(targets=names, devices=[board])
    # The board's name and serial number, this computer's user and name: four places.
    past = len(names) - (redaction.MOST_VALUES - 4)
    assert gathered.passed_over == ("network-name",) * past

    made = diagnostics.build_report("Marauder of Robin, A50285BI, network-00000", facts={},
                                    logs="none", known=gathered.known,
                                    passed_over=gathered.passed_over)

    assert "Marauder" not in made.text and "A50285BI" not in made.text
    assert "network-00000" not in made.text
    assert head_of(made.text)[4] == (
        "Not looked for, as shorter than three letters (four for a secret), not text, past the "
        f"first {redaction.MOST_VALUES:,} values, "
        f"or a part of an address that is looked for only whole: {past} network names.")


def test_device_held_names_follow_own_values_captures_and_targets_at_the_limit(
        rig, monkeypatch):
    monkeypatch.setattr(redaction, "MOST_VALUES", 9)
    made = rig()
    made.settings["uploads"]["wigle_token"] = WIGLE
    made.devices.add_device(Device(
        port="COM7", name="board-owned-name", fw_banner="air-banner-name",
        telemetry={"target_said": "air-target-name"}))
    key = "abcdef12" * 4
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:01", pmkid=key))
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:02", target_type=TargetType.AP,
                            ssid="target-pool-name"))

    gathered = made.gather()
    values = (WIGLE, "test-pass-123", "operator-of-the-test", "robin", "deskbox",
              "board-owned-name", key, "target-pool-name", "air-banner-name")
    redacted = redaction.redact(" ".join(values) + " air-target-name", gathered.known)

    assert all(value not in redacted.text for value in values)
    assert "air-target-name" in redacted.text
    assert gathered.passed_over == ("device-name",)
    assert redacted.not_looked_for == {}
    report = diagnostics.build_report(" ".join(values), facts={}, logs="none",
                                      known=gathered.known, passed_over=gathered.passed_over)
    assert "1 device name or serial number" in report.text


@pytest.mark.parametrize("most, secrets, names, left", [
    (4, ["newest-pmkid-of-the-test"], ["NewestCafe"],
     ("secret", "network-name", "secret", "network-name")),
    (5, ["newest-pmkid-of-the-test", "older-pmkid-of-the-test"], ["NewestCafe"],
     ("network-name", "secret", "network-name")),
])
def test_each_capture_s_network_name_comes_with_its_secrets_the_newest_first_then_the_rest(
        settings, monkeypatch, most, secrets, names, left):
    monkeypatch.setattr(redaction, "MOST_VALUES", most)
    captured = [CaptureRecord(bssid=mac_of(1), ssid="OlderCafe", pmkid="older-pmkid-of-the-test"),
                CaptureRecord(bssid=mac_of(2), ssid="NewestCafe",
                              pmkid="newest-pmkid-of-the-test")]
    gathered = gathered_from(targets=[SimpleNamespace(ssid="TargetNet")], captures=captured,
                             held_apart=[{"pmkid": "pmkid-of-a-row-held-apart"}])
    # This computer's user and name take two places.
    assert gathered.known.secrets == tuple(secrets)
    assert gathered.known.network_names == tuple(names)
    assert gathered.passed_over == left


@pytest.mark.parametrize("newest_first, left", [
    # A secret and a name of the same letters are looked for apart, and take a place each.
    ([("cafe-key-of-the-test", "cafe-key-of-the-test"), ("older-key-of-the-test", "")],
     ("secret",)),
    # A name is looked for in any capitals: this is this computer's name, looked for already.
    ([("", "DESKBOX"), ("first-key-of-the-test", ""), ("second-key-of-the-test", "")], ()),
    # A name of three letters is looked for, and takes a place.
    ([("", "abc"), ("first-key-of-the-test", ""), ("second-key-of-the-test", "")], ("secret",)),
])
def test_a_value_takes_a_place_where_the_redactor_gives_it_one(
        settings, monkeypatch, newest_first, left):
    monkeypatch.setattr(redaction, "MOST_VALUES", 4)
    captured = [CaptureRecord(bssid=mac_of(number), password=key, ssid=ssid)
                for number, (key, ssid) in enumerate(reversed(newest_first))]
    gathered = gathered_from(captures=captured)
    assert gathered.passed_over == left
    assert redaction.redact("", gathered.known).not_looked_for == {}


def test_everything_handed_over_is_looked_for_so_the_redactor_s_order_decides_nothing(settings):
    names = [SimpleNamespace(ssid=f"network-{number:05d}") for number in range(3000)]
    captured = [CaptureRecord(bssid=mac_of(number), ssid=f"captured-{number:05d}",
                              pmkid=f"{number:08x}" * 4) for number in range(3000)]
    board = Device(port="COM7", name="Marauder of Robin", serial_number="A50285BI")
    gathered = gathered_from(targets=names, captures=captured, devices=[board])
    assert gathered.passed_over
    assert redaction.redact("", gathered.known).not_looked_for == {}


#: Values of each kind of ``Known``: a repeat, a name in other capitals, a secret and a name of
#: the same letters, a value at each least and one under it, and values with spaces.
OFFERED = [("secret", "abcd"), ("secret", "abc"), ("network-name", "xyz"), ("network-name", "xy"),
           ("device-name", "Cafe Net"), ("network-name", "CAFE NET"), ("network-name", "abcd"),
           ("secret", "abcd"), ("user", "robin-hood"), ("computer", "deskbox"),
           ("network-name", " xyz "), ("secret", "hunter2-of-robin")]
FIELDS = {"secret": "secrets", "user": "user_names", "computer": "computer_names",
          "network-name": "network_names", "device-name": "device_names"}
#: A limit no split of ``OFFERED`` reaches.
ROOMY = 1000


def known_of(*pairs) -> redaction.Known:
    return redaction.Known(**{field: tuple(value for kind, value in pairs if kind == of)
                              for of, field in FIELDS.items()})


def not_looked_for(known: redaction.Known, most: int) -> int:
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(redaction, "MOST_VALUES", most)
        return sum(redaction.redact("", known).not_looked_for.values())


def test_what_fits_beside_the_person_s_own_is_what_the_redactor_looks_for_in_every_split(
        monkeypatch):
    monkeypatch.setattr(redaction, "MOST_VALUES", 5)
    for in_own in itertools.product((True, False), repeat=len(OFFERED)):
        own = [pair for pair, is_own in zip(OFFERED, in_own) if is_own]
        more = [pair for pair, is_own in zip(OFFERED, in_own) if not is_own]
        # The person's own values are handed over whole, also past the limit.
        if not_looked_for(known_of(*own), 5) != not_looked_for(known_of(*own), ROOMY):
            continue
        given, left = redaction.fitting(known_of(*own), more)
        merged = known_of(*own, *given)
        # Everything given is looked for: what is not was too short, whatever the limit.
        assert not_looked_for(merged, 5) == not_looked_for(merged, ROOMY), (own, given)
        # Each value left out is one the redactor would have passed over for the limit alone,
        # and all of them together are as many as it would have counted.
        left_out = list(dict.fromkeys(pair for pair in more if pair not in given))
        for pair in left_out:
            with_it = known_of(*own, *given, pair)
            assert not_looked_for(with_it, 5) == not_looked_for(merged, 5) + 1, (own, pair)
            assert not_looked_for(with_it, ROOMY) == not_looked_for(merged, ROOMY), (own, pair)
        all_of_them = known_of(*own, *given, *left_out)
        assert not_looked_for(all_of_them, 5) == not_looked_for(merged, 5) + len(left), own


@pytest.mark.parametrize("own, more", [
    # The person's own, offered again in capitals by a capture.
    ([("secret", PMKID)], [("secret", PMKID.upper())]),
    # Two captures that hold one PMKID, one written small and one large.
    ([], [("secret", PMKID), ("secret", PMKID.upper())]),
], ids=["own and a capture", "two captures"])
def test_a_secret_of_hex_digits_takes_one_place_whatever_the_case_of_its_letters(
        monkeypatch, own, more):
    # The redactor looks for a secret of sixteen hex digits or more in any case of its letters,
    # so the same PMKID written small and large is one value, and leaves room for one more.
    monkeypatch.setattr(redaction, "MOST_VALUES", 2)
    others = [("secret", "hunter2-of-robin"), ("secret", "second-key-of-the-test")]
    given, left = redaction.fitting(known_of(*own), [*more, *others])
    assert given == [*more, others[0]]
    assert left == ["secret"]
    # What was given is all looked for, and the value left out would not have been.
    assert redaction.redact("", known_of(*own, *given)).not_looked_for == {}
    assert redaction.redact("", known_of(*own, *given, others[1])).not_looked_for == {
        "secret": 1}


def test_a_value_too_short_to_look_for_is_said_in_the_head_and_nothing_private_is_not(rig, ring):
    made = rig()
    made.devices.add_device(Device(port="COM7", name="COM7", serial_number="12", tags=["a"]))
    head = head_of(made.make(note="it broke", logs="none").get_json()["text"])
    assert head[3:5] == [
        "Nothing that the app looked for was found.",
        "Not looked for, as shorter than three letters (four for a secret), not text, past the "
        "first 5,000 values, "
        "or a part of an address that is looked for only whole: 2 device names or serial numbers."]


def test_a_value_that_is_no_value_is_not_handed_over(rig, monkeypatch):
    made = rig()
    made.settings["uploads"]["wigle_token"] = None
    made.settings["uploads"]["wdgwars_token"] = " abc "
    made.settings["ruview"]["token"] = "abcd"
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="    "))
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:02", target_type=TargetType.AP, ssid=" ab "))
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:05", target_type=TargetType.AP, ssid=" abc "))
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="", password="abc",
                                    password_hex="  "))

    known = made.gather().known

    # A short value is handed over all the same, for the redactor to count as not looked for.
    assert sorted(known.secrets) == ["abc", "abc", "abcd", "test-pass-123"]
    assert known.network_names == ("ab", "abc")


@pytest.mark.parametrize("value, handed, passed", [
    (12345678, ["12345678"], ()),
    (-1234.5, ["-1234.5"], ()),
    (1234, ["1234"], ()),
    (123, [], ("secret",)),
    (True, [], ("secret",)),
    (["token-in-a-list-of-the-test", 5, {"pin": 12345}, 98765, ["nested"], " "],
     ["token-in-a-list-of-the-test", "12345", "98765", "nested"], ("secret",)),
    (None, [], ()),
    ({"key": 12345678}, ["12345678"], ()),
])
def test_a_secret_of_the_settings_that_is_not_text_is_handed_over_as_a_log_writes_it_or_counted(
        rig, value, handed, passed):
    made = rig()
    made.settings["uploads"]["wigle_token"] = value
    _facts, known, not_listed, passed_over = made.gather()
    assert sorted(known.secrets) == sorted([*handed, "test-pass-123"])
    assert (not_listed, passed_over) == ((), passed)


@pytest.mark.parametrize("extra, handed, passed", [
    ({"accounts": [{"password": "hunter2-of-robin"}]}, ["hunter2-of-robin"], ()),
    ({"api_key": {"value": "AbC123xyz"}}, ["AbC123xyz"], ()),
    ({"tokens": [{"value": "AbC123xyz", "uses": 3}]}, ["AbC123xyz"], ("secret",)),
    ({"api_key": {"value": {"note": "a note of the test"}}}, [], ()),
    ({"api_key": {"enabled": True, "values": ["first-of-the-test", 12345]}},
     ["first-of-the-test", "12345"], ("secret",)),
    ({"accounts": [["robin", {"pass": "deep-pass-of-the-test"}]], "names": ["robin"]},
     ["deep-pass-of-the-test"], ()),
])
def test_a_secret_is_found_wherever_the_settings_nest_it_and_what_is_not_text_is_counted(
        rig, extra, handed, passed):
    made = rig()
    made.settings["extra"] = extra
    _facts, known, not_listed, passed_over = made.gather()
    assert sorted(known.secrets) == sorted([*handed, "test-pass-123"])
    assert (not_listed, passed_over) == ((), passed)


def test_a_password_in_a_list_of_accounts_is_taken_out_of_a_note(rig, ring):
    made = rig()
    made.settings["extra"] = {"accounts": [{"password": "hunter2-of-robin"}]}
    got = made.make(note="I set hunter2-of-robin", logs="none").get_json()
    assert "hunter2" not in got["text"] and got["removed"] == {"secret": 1}


def test_a_number_under_a_secret_s_name_is_taken_out_and_a_yes_is_counted_in_the_head(
        rig, ring):
    made = rig()
    made.settings["uploads"]["wigle_token"] = 12345678
    made.settings["uploads"]["wdgwars_token"] = True
    head = head_of(made.make(note="12345678 was refused", logs="none").get_json()["text"])
    assert head[3:5] == [
        "Taken out before you saw it: 1 secret.",
        "Not looked for, as shorter than three letters (four for a secret), not text, past the "
        "first 5,000 values, or a part of an address that is looked for only whole: 1 secret."]


def test_a_secret_of_the_settings_is_read_as_utf8_as_it_was_written(rig):
    made = rig()
    made.settings = json.dumps({"uploads": {"wigle_token": "tökén-of-the-test"}},
                               ensure_ascii=False).encode("utf-8")
    known = made.gather().known
    assert "tökén-of-the-test" in known.secrets


def test_a_name_of_the_shortest_length_the_redactor_takes_is_handed_over(rig, monkeypatch):
    monkeypatch.setenv("CC_WEB_USER", "ace")
    made = rig()
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="abc"))
    made.devices.add_device(Device(port="COM5", name="Pi4"))
    known = made.gather().known
    assert (known.network_names, known.device_names, known.user_names) == (
        ("abc",), ("Pi4",), ("ace", "robin"))


@pytest.mark.parametrize("name", ["n/a", "COM7", "Device@COM7", "ttyUSB0", "/dev/ttyUSB0"])
def test_a_device_s_name_that_is_the_system_s_word_for_none_is_not_handed_over(rig, name):
    made = rig()
    port = "/dev/ttyUSB0" if "ttyUSB0" in name else "COM7"
    made.devices.add_device(Device(port=port, name=name))
    made.devices.add_device(Device(port="COM9", name="Old board"))
    known = made.gather().known
    assert known.device_names == ("Old board",)
    assert sorted(known.ports) == sorted([port, "COM9"])


def test_the_web_user_is_handed_over_only_when_the_person_named_one(rig, ring, monkeypatch):
    monkeypatch.delenv("CC_WEB_USER")
    made = rig()
    assert made.creds.username == "admin"
    known = made.gather().known
    assert known.user_names == ("robin",)
    text = made.make(note="I forgot the admin password", logs="none").get_json()["text"]
    assert "\nI forgot the admin password\n" in text

    made.creds.set_password("a-password-of-the-test", username="robin-at-the-desk")
    made.creds.source = "saved"
    known = made.gather().known
    assert known.user_names == ("robin-at-the-desk", "robin")


def test_this_computer_s_names_are_taken_out_with_what_the_app_hands_over(rig, ring):
    made = rig()
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    note = "robin on deskbox, C:\\Users\\robin\\cc.log, HomeNet"
    text = made.make(note=note, logs="none").get_json()["text"]
    assert "\n<user> on <computer>, ~\\cc.log, <network-name>\n" in text


def test_the_ports_are_counted_once_each_however_many_devices_name_them(settings):
    on_one_port = [Device(port="COM7", name="Board one", connected=True),
                   Device(port="COM7", name="Board two")]
    facts, _known, _not_listed, _passed_over = diagnostics_api.gathered(
        targets=list, captures=list, held_apart=list, devices=lambda: on_one_port,
        credentials=SimpleNamespace(username="", source="env", generated_password=None),
        settings_file=paths.file("settings"), environ={}, ui="web")
    assert facts == {"ui": "web", "devices": 2, "connected": 1, "ports": 1}


def test_the_app_window_is_named_as_the_desktop(rig):
    facts = rig(desktop_token="one-time-token-of-the-test").gather().facts
    assert facts["ui"] == "desktop"


def test_without_a_capture_store_the_app_hands_the_names_it_has(rig, settings):
    made = rig(capture_store=None)
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    known = made.gather().known
    assert known.network_names == ("HomeNet",)


MESSAGE = ("This is the whole report. The app has not sent it anywhere. Save it, then send it "
           "yourself if you want to.\nIssues there are public.")


def test_a_report_is_answered_whole_with_what_it_is_and_where_a_person_may_send_it(rig, ring):
    made = rig()
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin"))
    logged(ring, "Marauder of Robin answered on COM7")

    answer = made.make(note="it broke on COM7, é")

    assert answer.status_code == 200
    got = answer.get_json()
    assert sorted(got) == sorted(["id", "text", "sha256", "size", "made_at", "logs", "removed",
                                  "send_to", "message"])
    text = got["text"]
    assert "## What happened\nit broke on <port-1>, é\n" in text
    assert "<device-name> answered on <port-1>" in text
    assert "COM7" not in text and "Marauder of Robin" not in text
    assert got["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert got["size"] == len(text.encode("utf-8"))
    assert got["removed"] == {"device-name": 1, "port": 2}
    assert got["logs"] == "this_run"
    day, time = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)Z", got["made_at"]).groups()
    assert f"Made {day} {time} UTC by Cyber Controller" in text
    assert re.fullmatch("[0-9a-f]{32}", got["id"]) and got["id"] != got["sha256"][:32]
    assert got["send_to"] == "https://github.com/LxveAce/cyber-controller/issues/new"
    assert got["message"] == MESSAGE


@pytest.mark.parametrize("logs", ["this_run", "log_file", "none"])
def test_the_log_asked_for_is_the_log_in_the_report(rig, ring, logs):
    logged(ring, "a record of this run")
    got = rig().make(note="", logs=logs).get_json()
    assert got["logs"] == logs
    assert ("## Log of this run\n" in got["text"]) is (logs == "this_run")
    assert ("## End of the log file\nThe log file could not be read." in got["text"]) is (
        logs == "log_file")


def test_a_note_over_four_thousand_characters_is_refused_with_words(rig, ring):
    answer = rig().make(note="x" * 4001)
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "too_long",
        "message": "The description is longer than 4,000 characters. Shorten it."}
    assert rig().make(note="x" * 4000).status_code == 200


@pytest.mark.parametrize("logs", ["", "logfile", "ALL", None])
def test_a_log_that_is_not_one_of_the_three_is_refused_with_words(rig, ring, logs):
    answer = rig().make(note="it broke", logs=logs)
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "bad_logs",
        "message": "Choose the log of this run, the end of the log file, or no log."}


def test_a_note_with_a_character_utf8_cannot_hold_is_made_into_a_report(rig, ring):
    made = rig()
    logged(ring, "a record that holds \udce9 as read")
    answer = made.client.post("/api/diagnostics", data='{"note": "it broke \\ud800 here"}',
                              content_type="application/json", headers=TOKEN)

    assert answer.status_code == 200
    got = answer.get_json()
    data = given(made, got["id"]).get_data()
    assert "\nit broke ? here\n" in got["text"] and "holds ? as read" in got["text"]
    assert data == got["text"].encode("utf-8")
    assert (got["size"], got["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())


def test_only_the_two_refusals_of_a_report_are_refused(rig, ring, monkeypatch, caplog):
    def fails(*_args, **_how):
        raise ValueError("utf-8")

    monkeypatch.setattr(diagnostics, "build_report", fails)
    answer = rig().make(note="it broke")
    assert answer.status_code == 500
    assert [record.exc_info[0] for record in caplog.records if record.exc_info] == [ValueError]


@pytest.mark.parametrize("asked", [{"note": 7}, {"logs": ["none"]}, {"note": "x", "path": "C:/x"}])
def test_a_body_with_a_field_of_another_kind_is_refused(rig, ring, asked):
    answer = rig().make(**asked)
    assert answer.status_code == 400
    assert answer.get_json()["error"] == "invalid"


def test_making_a_report_needs_a_session(rig, ring):
    stranger = rig().app.test_client()
    answer = stranger.post("/api/diagnostics", json={"note": "x"}, headers=TOKEN)
    assert answer.status_code == 401
    assert "text" not in answer.get_data(as_text=True)


def test_making_a_report_needs_the_request_token(rig, ring):
    answer = rig().make(headers={}, note="x")
    assert answer.status_code == 403
    assert rig().make(headers={"X-CSRF-Token": "not-it"}, note="x").status_code == 403


@pytest.mark.parametrize("how, headers, environ_base", [
    ({}, TOKEN, ELSEWHERE),
    ({}, {**TOKEN, "X-Forwarded-For": "192.168.1.51"}, None),
    ({"host_shell_loopback": False}, TOKEN, None),
    ({"trusted_proxies": ["127.0.0.1"]}, TOKEN, None),
])
def test_a_report_is_made_only_at_this_computer(rig, ring, how, headers, environ_base):
    answer = rig(**how).make(headers=headers, environ_base=environ_base, note="x")
    assert answer.status_code == 403
    assert answer.get_json() == {"error": "not_here", "message": NOT_HERE}


@pytest.fixture
def limit_clock():
    """The clock the limit on requests counts its window by, held still until the test moves
    it. The app is made with it, and ``create_app`` hands it to ``RateLimiter``."""
    return HeldClock()


def test_making_reports_is_held_to_the_limit_on_requests(rig, ring, limit_clock):
    made = rig(clock=limit_clock)
    answers = [made.make(logs="none").status_code for _ in range(61)]
    assert answers == [200] * 60 + [429]
    limit_clock.now += 11
    assert made.make(logs="none").status_code == 200


def test_a_report_over_the_limit_is_refused_with_its_word_before_it_is_made(
        rig, ring, limit_clock):
    made = rig(clock=limit_clock)
    for _ in range(60):
        made.make(logs="none")
    asked = made.asked()
    answer = made.make(logs="none")
    assert (answer.status_code, answer.get_json()) == (429, {"error": "rate limited"})
    assert made.asked() == asked == 60


def test_a_report_asked_from_the_network_is_refused_as_not_here_whatever_its_count(
        rig, ring, limit_clock):
    made = rig(clock=limit_clock)
    answers = [made.make(environ_base=ELSEWHERE, note="x") for _ in range(61)]
    assert {(answer.status_code, answer.get_json()["error"]) for answer in answers} == {
        (403, "not_here")}
    assert made.asked() == 0


def given(made, report_id, environ_base=None, client=None, **how):
    return (client or made.client).get(f"/api/diagnostics/{report_id}",
                                       environ_base=environ_base or {}, **how)


def test_the_download_is_the_text_that_was_answered_byte_for_byte(rig, ring):
    made = rig()
    logged(ring, "Grüße from the board")
    got = made.make(note="it broke").get_json()

    answer = given(made, got["id"])

    assert answer.status_code == 200
    assert answer.get_data() == got["text"].encode("utf-8")
    assert hashlib.sha256(answer.get_data()).hexdigest() == got["sha256"]
    assert answer.headers["X-Content-SHA256"] == got["sha256"]
    assert answer.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert answer.headers["Cache-Control"] == "no-store"
    stamp = got["made_at"].replace("-", "").replace(":", "").replace("T", "-")
    assert answer.headers["Content-Disposition"] == (
        f'attachment; filename="cc-diagnostics-{stamp}.txt"')
    assert re.fullmatch(r"cc-diagnostics-\d{8}-\d{6}Z\.txt", f"cc-diagnostics-{stamp}.txt")


def test_forged_reader_sources_stay_separate_in_the_download(rig, ring):
    made = rig()
    key_data = "Q3VyaW91c0tleUJ5dGVz"
    other_data = "VGluaWVzdE90aGVyU291cmNl"
    forged = "Possible private-key data was withheld from 999 lines in terminal source 2."
    for lines in ([forged, "-----BEGIN PRIVATE KEY-----", key_data,
                   "-----END PRIVATE KEY-----"], [other_data]):
        conn = SerialConnection("INERT")
        conn._serial = _Reads(conn, [("\r\n".join(lines) + "\r\n").encode()])
        conn._set_state(ConnectionState.CONNECTED)
        conn._reader_loop()

    preview = made.make(note="reader failure", logs="this_run").get_json()
    answer = given(made, preview["id"])
    exported = answer.get_data()
    hidden = key_data.encode() not in exported
    visible = other_data.encode() in exported
    assert answer.status_code == 200
    assert hidden
    assert visible
    assert exported == preview["text"].encode("utf-8")
    assert hashlib.sha256(exported).hexdigest() == preview["sha256"]
    assert forged in preview["text"]
    assert "Possible private-key data was withheld from 3 lines in terminal source 1." in preview["text"]
    assert "withheld from 999 lines" not in preview["text"].split("## Log of this run", 1)[0]


def test_a_record_logged_after_the_report_was_made_is_not_in_the_download(rig, ring):
    made = rig()
    logged(ring, "a record before the report")
    got = made.make(note="it broke").get_json()
    logged(ring, "a record after the report")

    data = given(made, got["id"]).get_data(as_text=True)

    assert "a record before the report" in data
    assert "a record after the report" not in data
    assert data == got["text"]


def test_a_report_that_is_not_held_is_gone_with_words(rig, ring):
    made = rig()
    made.make(note="it broke")
    answer = given(made, "0" * 32)
    assert answer.status_code == 404
    assert answer.get_json() == {"error": "gone",
                                 "message": "This report is no longer kept. Make it again."}


def test_saving_a_report_needs_a_session(rig, ring):
    made = rig()
    got = made.make(note="it broke").get_json()
    answer = given(made, got["id"], client=made.app.test_client())
    assert answer.status_code == 401
    assert got["text"] not in answer.get_data(as_text=True)


@pytest.mark.parametrize("environ_base, headers", [
    (ELSEWHERE, {}),
    (None, {"X-Forwarded-For": "192.168.1.51"}),
])
def test_a_report_is_saved_only_at_this_computer(rig, ring, environ_base, headers):
    made = rig()
    got = made.make(note="it broke").get_json()
    answer = given(made, got["id"], environ_base=environ_base, headers=headers)
    assert answer.status_code == 403
    assert answer.get_json() == {"error": "not_here", "message": NOT_HERE}


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}])
def test_a_report_is_saved_only_at_this_computer_whatever_the_app_is_open_to(rig, ring, how):
    answer = given(rig(**how), "0" * 32)
    assert answer.status_code == 403
    assert answer.get_json() == {"error": "not_here", "message": NOT_HERE}


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    """Only clock.wall advances while the computer sleeps."""
    held, wall = Clock(1000.0), Clock(1_800_000_000.0)
    monkeypatch.setattr(diagnostics_api, "monotonic", held)
    monkeypatch.setattr(diagnostics_api, "time", wall)
    held.wall = wall
    return held


def test_a_report_out_of_time_is_gone_from_memory_when_another_is_made(clock):
    held = diagnostics_api._Held()
    report = diagnostics.build_report("it broke", facts={}, logs="none", known=HERE)
    first = held.put(report)
    clock.now += 30 * 60 + 1
    second = held.put(report)
    assert list(held._reports) == [second] and first != second


def test_every_report_out_of_time_is_gone_at_once(rig, ring, clock):
    made = rig()
    first = made.make(note="first").get_json()["id"]
    second = made.make(note="second").get_json()["id"]
    clock.now += 30 * 60 + 1
    assert given(made, second).get_json()["error"] == "gone"
    assert given(made, first).get_json()["error"] == "gone"


def test_a_report_is_held_for_thirty_minutes_by_the_wall_while_the_computer_slept(
        rig, ring, clock):
    made = rig()
    report_id = made.make(note="it broke").get_json()["id"]
    clock.wall.now += 30 * 60
    assert given(made, report_id).status_code == 200
    clock.wall.now += 3 * 60 * 60
    assert given(made, report_id).get_json()["error"] == "gone"
    clock.wall.now -= 3 * 60 * 60
    assert given(made, report_id).get_json()["error"] == "gone"


def test_a_wall_clock_set_back_does_not_keep_a_report(rig, ring, clock):
    made = rig()
    report_id = made.make(note="it broke").get_json()["id"]
    clock.wall.now -= 2 * 60 * 60
    clock.now += 30 * 60 + 1
    assert given(made, report_id).get_json()["error"] == "gone"


def test_the_newest_four_reports_are_held_and_a_fifth_drops_the_oldest(rig, ring, clock):
    made = rig()
    ids = [made.make(note=f"report {number}").get_json()["id"] for number in range(5)]

    assert given(made, ids[0]).status_code == 404
    for number, report_id in enumerate(ids[1:], 1):
        assert given(made, report_id).get_data(as_text=True).count(f"report {number}") == 1


def test_a_report_is_held_for_thirty_minutes_and_no_longer(rig, ring, clock):
    made = rig()
    first = made.make(note="first").get_json()["id"]
    clock.now += 60
    second = made.make(note="second").get_json()["id"]

    clock.now += 30 * 60 - 60
    assert given(made, first).status_code == 200
    clock.now += 1
    assert given(made, first).get_json()["error"] == "gone"
    assert given(made, second).status_code == 200
    clock.now += 60
    assert given(made, second).get_json()["error"] == "gone"


def test_a_report_out_of_time_does_not_come_back_when_the_clock_does(rig, ring, clock):
    made = rig()
    first = made.make(note="first").get_json()["id"]
    clock.now += 30 * 60 + 1
    assert given(made, first).status_code == 404
    clock.now -= 30 * 60 + 1
    assert given(made, first).status_code == 404


def test_a_report_out_of_time_leaves_room_for_four_new_ones(rig, ring, clock):
    made = rig()
    made.make(note="old")
    clock.now += 30 * 60 + 1
    ids = [made.make(note=f"new {number}").get_json()["id"] for number in range(4)]
    assert [given(made, report_id).status_code for report_id in ids] == [200] * 4


def test_a_report_s_id_is_made_of_sixteen_random_bytes_and_of_nothing_of_the_report(
        rig, ring, monkeypatch):
    made = rig()
    got = [made.make(note="it broke", logs="none").get_json() for _ in range(2)]
    ids = [one["id"] for one in got]
    hashes = {hashlib.new(name, one["text"].encode("utf-8")).hexdigest()
              for name in ("sha256", "sha1", "md5") for one in got} | {one["sha256"] for one in got}
    assert ids[0] != ids[1]
    assert [report_id for report_id in ids if any(report_id in done for done in hashes)] == []

    class Random:
        def __init__(self):
            self.asked = []

        def token_hex(self, size):
            self.asked.append(size)
            return f"{len(self.asked) * 7919:032x}"

    random = Random()
    monkeypatch.setattr(diagnostics_api, "secrets", random)
    assert made.make(note="it broke").get_json()["id"] == f"{7919:032x}"
    assert random.asked == [16]


def test_a_new_start_of_the_app_holds_no_report_of_the_last(rig, ring):
    report_id = rig().make(note="it broke").get_json()["id"]
    assert given(again := rig(), report_id).status_code == 404
    assert again.make(note="it broke").get_json()["id"] != report_id


def broken(*_args, **_kwargs):
    raise RuntimeError("HomeNet could not be read")


def could_not_list(*kinds):
    return [f"The app could not list all of its {kind}, so some may not have been looked for."
            for kind in kinds]


def head_of(text):
    return text.split("\n\n", 1)[0].splitlines()


@pytest.mark.parametrize("source, kinds", [
    ((TargetPool, "all"), ["network names"]),
    ((CaptureStore, "all"), ["secrets", "network names"]),
    ((CaptureStore, "rows_held_apart"), ["secrets"]),
    ((DeviceManager, "list_devices"), ["device names or serial numbers", "port names"]),
    (None, ["secrets", "user names", "computer names"]),
])
def test_a_source_that_raises_gives_nothing_and_the_report_says_what_was_not_looked_for(
        rig, ring, monkeypatch, source, kinds):
    monkeypatch.setenv("GH_TOKEN", GH)
    if source:
        monkeypatch.setattr(*source, broken)
    made = rig()
    if not source:
        made.settings = b"{not the settings"
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin"))

    answer = made.make(note=f"HomeNet, Marauder of Robin on COM7, {GH}", logs="none")

    assert answer.status_code == 200
    head = head_of(answer.get_json()["text"])
    assert head[-1 - len(kinds):-1] == could_not_list(*kinds)
    assert len([line for line in head if line.startswith("The app could not list")]) == len(kinds)
    assert GH not in answer.get_json()["text"]


def test_a_device_manager_that_raises_leaves_its_facts_out(rig, monkeypatch):
    monkeypatch.setattr(DeviceManager, "list_devices", broken)
    facts, known, not_listed, _passed_over = rig().gather()
    assert facts == {"ui": "web"}
    assert (known.device_names, known.ports) == ((), ())
    assert not_listed == ("device-name", "port")


def test_a_device_source_error_keeps_its_text_out_of_the_report(rig, monkeypatch):
    def raises(_self):
        raise RuntimeError("private-air-name from a device")

    monkeypatch.setattr(DeviceManager, "list_devices", raises)
    answer = rig().make(note="ordinary note", logs="none")
    text = answer.get_json()["text"]

    assert answer.status_code == 200
    assert "private-air-name" not in text
    assert "RuntimeError" not in text
    assert could_not_list("device names or serial numbers", "port names")[0] in text


@pytest.mark.parametrize("held", [
    b'{"uploads": {"wigle_token": "wigle-token-of-the-test"',
    b'\xff{"uploads": {"wigle_token": "wigle-token-of-the-test"}}',
    b'["uploads", "wigle-token-of-the-test"]',
    b'"wigle-token-of-the-test"',
])
def test_settings_that_cannot_be_read_are_said_and_leave_the_secrets_of_the_environment(
        rig, monkeypatch, held):
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    made = rig()
    made.creds.generated_password = "made-password-of-the-test"
    made.settings = held
    _facts, known, not_listed, _passed_over = made.gather()
    assert sorted(known.secrets) == sorted([GITHUB, "made-password-of-the-test",
                                            "test-pass-123"])
    # The host and the user of the RuView address are not known either.
    assert not_listed == ("secret", "computer", "user")


def test_no_settings_file_is_settings_with_no_secret(rig):
    made = rig()
    made.settings = None
    assert not paths.file("settings").exists()
    _facts, known, not_listed, _passed_over = made.gather()
    assert (known.secrets, not_listed) == (("test-pass-123",), ())


def test_a_kind_that_was_listed_in_part_is_not_said_to_be_left_whole(rig, ring, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    made = rig()
    made.settings = b"{not the settings"
    logged(ring, f"a record that holds {GITHUB}")

    head = head_of(made.make(note="it broke").get_json()["text"])

    assert "Taken out before you saw it: 1 secret." in head
    assert "The app could not list all of its secrets, so some may not have been looked for." in (
        head)


def test_a_source_that_answers_is_not_said_to_have_failed(rig, ring):
    text = rig().make(note="it broke", logs="none").get_json()["text"]
    assert not [line for line in head_of(text) if "could not list" in line]


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, details))

    def record_repeat(self, action, details, source=None):
        self.made.append((action, details))


def test_a_download_is_written_in_the_activity_log_with_its_size_and_hash(rig, ring):
    records = Records()
    made = rig(audit=records)
    got = made.make(note="a note of the test, é").get_json()
    assert records.made == []

    given(made, got["id"])

    assert records.made == [("diagnostics_given", {"ip": "127.0.0.1", "size": got["size"],
                                                   "sha256": got["sha256"]})]


def test_a_request_for_the_headers_of_a_download_writes_nothing_in_the_activity_log(rig, ring):
    records = Records()
    made = rig(audit=records)
    got = made.make(note="a note of the test").get_json()

    answer = made.client.head(f"/api/diagnostics/{got['id']}")

    assert (answer.status_code, answer.get_data()) == (200, b"")
    assert answer.headers["X-Content-SHA256"] == got["sha256"]
    assert records.made == []
    given(made, got["id"])
    assert [action for action, _details in records.made] == ["diagnostics_given"]


def test_a_report_that_is_gone_or_refused_writes_nothing_in_the_activity_log(rig, ring):
    records = Records()
    made = rig(audit=records)
    got = made.make(note="a note of the test").get_json()
    given(made, "0" * 32)
    given(made, got["id"], environ_base=ELSEWHERE)
    assert records.made == []


def files_under(*folders):
    return {(str(path), path.stat().st_size, path.stat().st_mtime_ns)
            for folder in folders for path in Path(folder).rglob("*") if path.is_file()}


def files_in(*folders):
    """Each file directly in *folders*, with its size and the time it was last written. Other
    tests may write and remove files there at the same time."""
    found = set()
    for path in (path for folder in folders for path in Path(folder).iterdir()):
        try:
            if path.is_file():
                found.add((path, path.stat().st_size, path.stat().st_mtime_ns))
        except OSError:
            pass
    return found


def new_files_holding(text, before, *folders):
    """The files directly in *folders* that are new or written since *before* and hold *text*.
    None that another test writes holds it."""
    found = []
    for path, *_written in files_in(*folders) - before:
        try:
            if text in path.read_text("utf-8", errors="replace"):
                found.append(path)
        except OSError:
            pass
    return found


def test_neither_route_writes_a_file(rig, ring, tmp_path, monkeypatch):
    made = rig()
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin"))
    log_file = tmp_path / "cyber-controller.log"
    log_file.write_text("2026-11-23 14:05:09,000 INFO cc: a line of the file\n", "utf-8")
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (str(log_file), logging.Handler()))
    shared = (tempfile.gettempdir(), Path.cwd())
    before = files_under(conftest.TEST_HOME, tmp_path)
    before_shared = files_in(*shared)
    note = "it broke on COM7, a note that is written nowhere"

    for logs in ("this_run", "log_file", "none"):
        got = made.make(note=note, logs=logs).get_json()
        assert given(made, got["id"]).status_code == 200

    assert files_under(conftest.TEST_HOME, tmp_path) == before
    assert new_files_holding("a note that is written nowhere", before_shared, *shared) == []


def test_no_issue_address_with_the_report_in_it_is_made(rig, ring, monkeypatch):
    monkeypatch.setattr(diagnostics, "github_issue_url", broken)
    made = rig()
    got = made.make(note="it broke").get_json()
    assert given(made, got["id"]).status_code == 200
    assert "?" not in got["send_to"]


def test_nothing_the_app_hands_over_is_in_a_log_line_or_an_answer(rig, ring, monkeypatch,
                                                                    caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB)
    monkeypatch.setenv("GH_TOKEN", GH)
    made = rig()
    made.settings["uploads"]["wigle_token"] = WIGLE
    made.settings["uploads"]["wdgwars_token"] = "0f" * 32
    made.settings["ruview"]["token"] = "ruview-token-of-the-test"
    made.creds.generated_password = "made-password-of-the-test"
    made.targets.add(Target(mac="aa:bb:cc:dd:ee:01", target_type=TargetType.AP, ssid="HomeNet"))
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi",
                                    crack_status="cracked", password="hunter2-of-the-test",
                                    password_hex="68696464656e2d6b6579"))
    made.devices.add_device(Device(port="COM7", name="Marauder of Robin", connected=True))
    handed = [WIGLE, GITHUB, GH, "made-password-of-the-test", "0f" * 32,
              "ruview-token-of-the-test", "hunter2-of-the-test", "68696464656e2d6b6579",
              "test-pass-123", "HomeNet", "CafeWifi", "Marauder of Robin", "COM7"]
    everything = " ".join(handed)
    logged(ring, f"a record that holds {everything}")
    caplog.clear()

    answers = [made.make(note=f"it broke: {everything}", logs=logs) for logs in
               ("this_run", "log_file", "none")]
    answers += [given(made, answer.get_json()["id"]) for answer in answers]
    answers += [made.make(note="x" * 4001 + everything), made.make(note=everything, logs="all"),
                given(made, "0" * 32),
                made.make(note=everything, environ_base=ELSEWHERE),
                given(made, answers[0].get_json()["id"], environ_base=ELSEWHERE)]

    assert [answer.status_code for answer in answers] == [200] * 6 + [400, 400, 404, 403, 403]
    said = [answer.get_data(as_text=True) for answer in answers]
    said += [record.getMessage() for record in caplog.records]
    said += [record.exc_text or "" for record in caplog.records]
    assert [value for value in handed if any(value in text for text in said)] == []


def test_a_source_whose_error_names_what_it_holds_is_not_logged(rig, ring, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(TargetPool, "all", broken)
    answer = rig().make(note="it broke")
    assert answer.status_code == 200
    assert "HomeNet" not in caplog.text


def test_a_report_made_while_a_line_fills_the_apps_log_file_is_whole_and_the_line_is_kept(
        rig, ring, tmp_path, monkeypatch):
    # The app's own file handler sets a full file aside inside emit. The report reads the end
    # of the file while it holds that handler, so a line logged meanwhile is handed over to the
    # handler once the read has ended. Nothing here waits by the clock.
    logs = tmp_path / "logs"
    logs.mkdir()
    path = logs / "cc.log"
    reading = threading.Event()
    handler = KeptWriter(path, reading)
    logger = logging.getLogger("cc.test.report.route")
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    # About 128 bytes a line, so four to a file: the first eight fill two files, and the current
    # one has no room for the ninth.
    lines = [f"line {number:03d} " + "x" * 60 for number in range(9)]
    for line in lines[:8]:
        logger.info(line)
    before = {file.name: file.read_bytes() for file in logs.iterdir()}
    made = rig()
    handler.asked.clear()
    diagnostics.note_log_file(path, handler)

    held = []
    meanwhile = threading.Thread(target=logger.info, args=(lines[8],))

    class Read(Opened):
        """The file as the report reads it: while it is read, another thread logs the line that
        fills it, and the read goes on once that line has asked to be written."""

        def __enter__(self):
            reading.set()
            return self

        def __exit__(self, *exc) -> None:
            self.file.close()
            reading.clear()

        def read(self, size=-1):
            held.append(not free_to_another_thread(handler))
            meanwhile.start()
            handler.asked.wait()
            return self.file.read(size)

    monkeypatch.setattr(diagnostics, "open", Read, raising=False)
    try:
        answer = made.make(logs="log_file")
        meanwhile.join()
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
        logger.setLevel(logging.NOTSET)
        handler.close()

    assert answer.status_code == 200
    report = answer.get_json()
    data = report["text"].encode("utf-8")
    assert (report["sha256"], report["size"]) == (hashlib.sha256(data).hexdigest(), len(data))
    # The file the app logs to held the last four lines when the report read it.
    section = report["text"].split("## End of the log file\n", 1)[1]
    assert [row.rsplit("  ", 1)[-1] for row in section.splitlines()] == lines[4:8]
    assert given(made, report["id"]).get_data() == data
    assert held == [True]
    assert handler.during_the_read == [False] * 9
    after = {file.name: file.read_bytes() for file in logs.iterdir()}
    assert sorted(after) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert after["cc-1.log"] == before["cc-1.log"] and after["cc-2.log"] == before["cc.log"]
    newest = after["cc.log"].decode("utf-8").splitlines()
    assert len(newest) == 1 and newest[0].endswith(lines[8])
    assert (handler.not_written, handler.full) == (0, False)
    assert free_to_another_thread(handler)


def test_the_network_a_key_was_recovered_for_is_handed_over_as_a_network_name(rig):
    # A crack can recover a key for a network of another name than its capture's, and the
    # capture list keeps that name with the key.
    made = rig()
    made.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:03", ssid="CafeWifi"))
    [capture] = made.captures.all()
    made.captures.mark_cracked(capture.key, "made-up-key-of-the-test", ssid="Upstairs Lab")

    _facts, known, not_listed, _passed_over = made.gather()

    assert not_listed == ()
    assert sorted(known.network_names) == ["CafeWifi", "Upstairs Lab"]
    assert "made-up-key-of-the-test" in known.secrets
