"""Only local requests and sockets may receive recovered keys. Remote users see the result
and where to find it. Check for leaks in progress output, hex values and other stored keys.
All keys are fictional and no external tool runs.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.core import crack_pipeline  # noqa: E402
from src.core import native_crack as nc  # noqa: E402
from src.core.capture_store import CaptureStore  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.models.capture import CaptureRecord  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402

CSRF = "tok"
KEY = "correct horse battery"
OLDER_KEY = "made-up-older-key"
#: A key that is not text, as the list keeps it and as the native engine writes it in its detail.
KEY_HEX = "c328706173737730"
ONLY_HERE = ("A recovered key is shown only at this computer: in the app's own window, or in a "
             "browser on it.")
USE_THE_ADDRESS = " On this computer, use 127.0.0.1 or localhost with the same port."

#: How a signed-in device that is not at this computer reaches the app: the address it comes
#: from, the Host it wrote, the headers added on the way, and what it is told.
ELSEWHERE = {
    "from the network": ("192.168.1.50", "192.168.1.20:5000", {}, ONLY_HERE),
    "relayed on this computer": ("127.0.0.1", "192.168.1.20:5000", {},
                                 ONLY_HERE + USE_THE_ADDRESS),
    "with a forwarded header": ("127.0.0.1", "localhost", {"X-Forwarded-For": "198.51.100.9"},
                                ONLY_HERE),
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Device:
    """A signed-in browser: where its requests come from, and its socket."""

    def __init__(self, app, socketio, address="127.0.0.1", host="localhost", headers=None):
        self.app, self.socketio = app, socketio
        self.headers = {"Host": host, **(headers or {})}
        self.client = app.test_client()
        self.client.environ_base.update(REMOTE_ADDR=address, HTTP_HOST=host)
        with self.client.session_transaction(headers={"Host": host}) as sess:
            sess.update(authenticated=True, user="admin", csrf=CSRF,
                        cred_gen=app.extensions["cc_web_credentials"].generation)

    def captures(self):
        answer = self.client.get("/api/captures", headers=self.headers)
        assert answer.status_code == 200
        return answer

    def socket(self):
        made = self.socketio.test_client(self.app, flask_test_client=self.client,
                                         auth={"csrf": CSRF}, headers=self.headers)
        assert made.is_connected()
        return made


def said(socket) -> list:
    return [(event["name"], event["args"][0]) for event in socket.get_received()]


def pmkid_line(key: str, essid: str = "LabNet") -> str:
    ap, sta = bytes.fromhex("020000000001"), bytes.fromhex("020000000002")
    pmkid = nc.compute_pmkid(nc.pmk(key, essid), ap, sta)
    return f"WPA*01*{pmkid.hex()}*{ap.hex()}*{sta.hex()}*{essid.encode().hex()}***"


def a_capture(**fields) -> CaptureRecord:
    return CaptureRecord(bssid="02:00:00:00:00:01", ssid="LabNet", capture_type="pmkid",
                         device_source="COM4", hc22000_line=pmkid_line(KEY), **fields)


@pytest.fixture
def made(monkeypatch):
    """The app over a list of captures, with a crack run in its request so nothing waits."""
    def make(store, **how):
        app, socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                   capture_store=store, **how)
        monkeypatch.setattr(socketio, "start_background_task",
                            lambda target, *args, **kwargs: target(*args, **kwargs))
        return app, socketio
    return make


def cracked_twice() -> CaptureStore:
    """A capture with a key, and an older key kept beside it."""
    store = CaptureStore()
    store.add(a_capture())
    key = store.all()[0].key
    store.mark_cracked(key, OLDER_KEY, ssid="OlderNet")
    store.mark_cracked(key, KEY)
    return store


def test_a_request_made_at_this_computer_reads_the_key_and_the_keys_beside_it(made):
    body = Device(*made(cracked_twice())).captures().get_json()

    (row,) = body["captures"]
    assert (row["crack_status"], row["password"], row["password_hex"]) == ("cracked", KEY, "")
    assert row["other_keys"] == [{"ssid": "OlderNet", "password": OLDER_KEY, "password_hex": ""}]
    assert "keys_shown" not in body and "keys_note" not in body, "nothing is withheld here"


def test_a_key_that_is_not_text_is_read_in_hex_at_this_computer(made):
    store = CaptureStore()
    store.add(a_capture(crack_status="cracked", password_hex=KEY_HEX))

    (row,) = Device(*made(store)).captures().get_json()["captures"]

    assert (row["password"], row["password_hex"]) == ("", KEY_HEX)


@pytest.mark.parametrize("name", ELSEWHERE)
def test_a_request_not_made_at_this_computer_reads_no_key_and_is_told_why(made, name):
    address, host, headers, told = ELSEWHERE[name]
    store = cracked_twice()
    store.add(CaptureRecord(bssid="02:00:00:00:00:09", ssid="BytesNet", capture_type="pmkid",
                            crack_status="cracked", password_hex=KEY_HEX))

    answer = Device(*made(store), address, host, headers).captures()

    body, text = answer.get_json(), answer.get_data(as_text=True)
    for secret in (KEY, OLDER_KEY, KEY_HEX):
        assert secret not in text
    assert [(row["ssid"], row["crack_status"], row["password"], row["password_hex"],
             row["other_keys"]) for row in body["captures"]] == [
        ("LabNet", "cracked", "", "", []), ("BytesNet", "cracked", "", "", [])]
    assert (body["keys_shown"], body["keys_note"]) == (False, told)


def test_behind_a_trusted_proxy_no_request_reads_a_key(made):
    answer = Device(*made(cracked_twice(), trusted_proxies=["127.0.0.1"])).captures()

    body = answer.get_json()
    assert KEY not in answer.get_data(as_text=True)
    assert (body["keys_shown"], body["keys_note"]) == (False, ONLY_HERE)


def test_a_capture_that_is_not_cracked_reads_the_same_from_anywhere(made):
    store = CaptureStore()
    store.add(a_capture())
    app, socketio = made(store)
    address, host, headers, _told = ELSEWHERE["from the network"]

    here = Device(app, socketio).captures().get_json()["captures"]
    away = Device(app, socketio, address, host, headers).captures().get_json()["captures"]

    assert here == away and here[0]["crack_status"] == "uncracked"


def engine(found, *lines):
    """A stand-in for the native engine: it prints *lines* and ends with *found*."""
    def run(_hash_file, _wordlist, on_line, **_how):
        for line in lines:
            on_line(line)
        return found
    return run


def crack(device, store, wordlist):
    key = store.all()[0].key
    answer = device.client.post(
        "/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wordlist)},
        headers={**device.headers, "X-CSRF-Token": CSRF})
    assert answer.status_code == 202, answer.get_data(as_text=True)
    return key


def a_wordlist(tmp_path):
    path = tmp_path / "words.txt"
    path.write_text("not-the-key\n", encoding="utf-8")
    return path


RUNS = {
    "a key that is text": (
        crack_pipeline.CrackResult(cracked=True, ssid="LabNet", password=KEY,
                                   detail="key recovered (native)"),
        f"[native] KEY FOUND for LabNet: {KEY}", f"RECOVERED -> LabNet: {KEY}", KEY),
    "a key that is not text": (
        crack_pipeline.CrackResult(
            cracked=True, ssid="LabNet", password="", password_hex=KEY_HEX,
            detail=f"key recovered (native) (non-UTF-8 key; exact bytes = {KEY_HEX})"),
        f"[native] KEY FOUND for LabNet: (non-UTF-8 key; exact bytes = {KEY_HEX})",
        f"RECOVERED -> LabNet: not text, bytes in hex: {KEY_HEX}", KEY_HEX),
}


@pytest.mark.parametrize("run", RUNS)
def test_a_crack_tells_its_key_to_the_sockets_made_at_this_computer_alone(
        made, monkeypatch, tmp_path, run):
    found, printed, recovered, secret = RUNS[run]
    store = CaptureStore()
    store.add(a_capture())
    app, socketio = made(store)
    monkeypatch.setattr(crack_pipeline, "run_native", engine(found, printed))
    here = Device(app, socketio)
    at_this_computer = here.socket()
    elsewhere = {name: Device(app, socketio, address, host, headers).socket()
                 for name, (address, host, headers, _told) in ELSEWHERE.items()}

    key = crack(here, store, a_wordlist(tmp_path))

    began = ("crack_log", {"line": "[consent affirmed] LabNet · words.txt · engine=native"})
    ended = ("crack_done", {"cracked": True, "key": key, "ssid": "LabNet"})
    assert said(at_this_computer) == [
        began, ("crack_log", {"line": printed}), ("crack_log", {"line": recovered}), ended]
    for name, socket in elsewhere.items():
        told = said(socket)
        assert told == [began, ended], name
        assert secret not in json.dumps(told), name
    assert secret in json.dumps(here.captures().get_json()), "the list has the key here"


def test_a_crack_that_finds_no_key_is_told_to_every_socket_as_it_ended(
        made, monkeypatch, tmp_path):
    store = CaptureStore()
    store.add(a_capture())
    app, socketio = made(store)
    ending = "key not in wordlist (1 candidates tried)"
    monkeypatch.setattr(crack_pipeline, "run_native", engine(
        crack_pipeline.CrackResult(detail=ending), "[native] 1 crackable PMKID/handshake(s)"))
    here = Device(app, socketio)
    address, host, headers, _told = ELSEWHERE["from the network"]
    sockets = [here.socket(), Device(app, socketio, address, host, headers).socket()]

    key = crack(here, store, a_wordlist(tmp_path))

    for socket in sockets:
        assert said(socket)[-2:] == [
            ("crack_log", {"line": f"[done] {ending}"}),
            ("crack_done", {"cracked": False, "key": key, "detail": ending})]


def test_a_real_crack_from_the_network_ends_with_no_key_on_its_socket(made, tmp_path):
    """The engine itself runs here, started by the device on the network that is then told."""
    store = CaptureStore()
    store.add(a_capture())
    app, socketio = made(store)
    address, host, headers, told = ELSEWHERE["from the network"]
    away = Device(app, socketio, address, host, headers)
    socket = away.socket()
    words = tmp_path / "words.txt"
    words.write_text(f"not-the-key\n{KEY}\n", encoding="utf-8")

    key = crack(away, store, words)

    heard = said(socket)
    assert heard[-1] == ("crack_done", {"cracked": True, "key": key, "ssid": "LabNet"})
    assert KEY not in json.dumps(heard)
    assert store.get(key).password == KEY
    body = away.captures().get_json()
    assert body["captures"][0]["crack_status"] == "cracked" and body["keys_note"] == told
    assert KEY not in json.dumps(body)
