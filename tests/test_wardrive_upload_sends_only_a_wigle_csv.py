"""Only local requests may upload files. A fake network call records the body without
sending it."""
from __future__ import annotations

import codecs
import http.client

import pytest

from src.config import settings as app_settings
from src.core import wardrive, wardrive_upload
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web import app as webapp
from tests.test_wardrive_upload import Replies

TOKEN = "dGVzdDp0b2tlbg=="
NOT_HERE = {
    "error": "not_here",
    "message": "A file is sent to WiGLE only at this computer: in the app's own window, "
               "or in a browser on it while the app is open to this computer alone.",
}
HERE = {"REMOTE_ADDR": "127.0.0.1"}
WIGLE_ROW = "aa:bb:cc:dd:ee:ff,lab,[WPA2],2026-01-01 00:00:00,6,2437,-50,1.0,1.0,0,5,,,WIFI\n"

#: The three ways a request is not made at this computer: (trusted proxies, peer, headers).
FROM_ELSEWHERE = [
    pytest.param(None, HERE, {"X-Forwarded-For": "198.51.100.9"}, id="forwarded-header"),
    pytest.param(["127.0.0.1"], HERE, {}, id="trusted-proxy"),
    pytest.param(None, {"REMOTE_ADDR": "192.0.2.7"}, {}, id="peer-on-the-network"),
]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, data_root, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    settings = app_settings.load_settings()
    settings["uploads"]["wigle_token"] = TOKEN
    app_settings.save_settings(settings)


@pytest.fixture
def sent(monkeypatch):
    remote = Replies(monkeypatch)
    remote.replies = [(200, '{"success":true,"results":[{"transid":"stand-in"}]}')] * 2
    return remote.bodies


def send(path, **options):
    return wardrive_upload.send_file("wigle", path, TOKEN, kind="wigle", **options)


@pytest.fixture
def apps():
    made = []

    def make(proxies=None):
        bus = EventBus()
        app, _socketio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                           host_shell_loopback=True, trusted_proxies=proxies)
        made.append(app)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        return client

    yield make
    for app in made:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def upload(client, path, peer=HERE, headers=None):
    return client.post("/api/wardrive/upload", json={"path": str(path)},
                       headers={"X-CSRF-Token": "tok", **(headers or {})}, environ_base=peer)


@pytest.fixture
def private(tmp_path):
    made = tmp_path / "private-notes.txt"
    made.write_text("synthetic-private-file-contents\n", encoding="utf-8")
    return made


@pytest.fixture
def survey(tmp_path):
    made = tmp_path / "survey.csv"
    made.write_text(wardrive.wigle_preheader() + "\n" + wardrive.WIGLE_HEADER + "\n" + WIGLE_ROW,
                    encoding="utf-8")
    return made


def test_a_file_that_is_not_a_wigle_csv_is_not_sent(sent, private):
    assert send(private)["state"] == "nothing"
    assert sent == []


@pytest.mark.parametrize("proxies, peer, headers", FROM_ELSEWHERE)
def test_a_file_that_is_not_a_wigle_csv_is_not_sent_for_a_request_from_elsewhere(
        apps, sent, private, proxies, peer, headers):
    answer = upload(apps(proxies), private, peer, headers)
    assert sent == [], "the bytes of a file that is not a WiGLE CSV left the computer"
    assert (answer.status_code, answer.get_json()) == (403, NOT_HERE)


@pytest.mark.parametrize("proxies, peer, headers", FROM_ELSEWHERE)
def test_a_wigle_csv_is_not_sent_for_a_request_from_elsewhere(
        apps, sent, survey, proxies, peer, headers):
    answer = upload(apps(proxies), survey, peer, headers)
    assert (answer.status_code, answer.get_json()) == (403, NOT_HERE)
    assert sent == []


def test_a_file_of_any_format_is_sent_from_this_computer_and_said_so(apps, sent, private,
                                                                     survey):
    client = apps()
    answer = upload(client, private)
    assert answer.status_code == 200
    assert answer.get_json() == {
        "ok": True, "transid": "stand-in", "message": "WiGLE took the file",
        "format": "not a WiGLE CSV, sent as it is",
    }
    assert len(sent) == 1 and private.read_bytes() in sent[0]
    answer = upload(client, survey)
    assert answer.status_code == 200
    assert answer.get_json()["format"] == "WiGLE CSV"
    assert len(sent) == 2 and survey.read_bytes() in sent[1]


def test_any_format_is_sent_only_when_the_caller_says_so(sent, private):
    answer = send(private, any_format=True)
    assert answer["format"] == "not a WiGLE CSV, sent as it is"
    assert len(sent) == 1 and private.read_bytes() in sent[0]


class _Reads:
    """A stand-in for the file object: it records each size asked for, and refuses a read
    with no size."""

    def __init__(self, path, asked):
        self._file = open(path, "rb")
        self._asked = asked

    def read(self, size=None):
        if size is None or size < 0:
            raise AssertionError("the whole file was read with no bound")
        self._asked.append(size)
        return self._file.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self._file.close()


@pytest.fixture
def bounded(monkeypatch):
    asked = []
    monkeypatch.setattr(wardrive_upload, "MAX_UPLOAD_BYTES", 64)
    monkeypatch.setattr(wardrive_upload, "open", lambda path, _mode: _Reads(path, asked),
                        raising=False)
    return asked


@pytest.mark.parametrize("any_format", [False, True])
def test_a_file_larger_than_one_upload_is_not_sent(sent, bounded, tmp_path, any_format):
    big = tmp_path / "big.csv"
    big.write_bytes(b"WigleWifi-" + b"x" * 55)
    assert big.stat().st_size == 65
    result = send(big, any_format=any_format)
    assert result["state"] == "rejected" and "larger" in result["detail"]
    assert sent == []
    assert bounded and max(bounded) <= 65


def test_a_file_of_exactly_one_upload_is_sent_whole(sent, bounded, tmp_path):
    full = tmp_path / "full.csv"
    full.write_bytes(b"WigleWifi-\nheader\n" + b"x" * 46)
    assert full.stat().st_size == 64
    assert send(full)["state"] == "done"
    assert len(sent) == 1 and full.read_bytes() in sent[0]


def test_the_bound_holds_for_a_request_made_here(apps, sent, bounded, tmp_path):
    big = tmp_path / "big.netxml"
    big.write_bytes(b"<detection-run>" + b"x" * 50)
    answer = upload(apps(), big)
    assert answer.status_code == 400
    assert "larger" in answer.get_json()["error"]
    assert sent == []


def test_the_bound_is_said_in_mb(sent, monkeypatch, tmp_path):
    monkeypatch.setattr(wardrive_upload, "MAX_UPLOAD_BYTES", 1024 * 1024)
    big = tmp_path / "big.csv"
    big.write_bytes(b"WigleWifi-" + b"x" * (1024 * 1024 - 9))
    assert "larger than 1 MB" in send(big)["detail"]
    assert sent == []


def test_one_upload_is_64_mb():
    assert wardrive_upload.MAX_UPLOAD_BYTES == 64 * 1024 * 1024


@pytest.mark.parametrize("name, text", [
    ("cc-survey.csv", wardrive.wigle_preheader() + "\n" + wardrive.WIGLE_HEADER + "\n" + WIGLE_ROW),
    ("wardrive_0.log", "WigleWifi-1.4,appRelease=v1.0,model=Marauder,release=v1.0,device=ESP32,"
                       "display=,board=,brand=\n" + wardrive.WIGLE_HEADER + "\n" + WIGLE_ROW),
    ("marked.csv", codecs.BOM_UTF8.decode("utf-8") + "\n  \nWigleWifi-1.6,appRelease=1\n"
                   + wardrive.WIGLE_HEADER + "\n" + WIGLE_ROW),
])
def test_a_wigle_csv_is_sent_whole_under_its_own_name(sent, tmp_path, name, text):
    made = tmp_path / name
    made.write_text(text, encoding="utf-8")
    answer = send(made, any_format=True)
    assert answer["format"] == "WiGLE CSV"
    assert len(sent) == 1 and made.read_bytes() in sent[0]
    assert f'filename="{name}"'.encode() in sent[0]


@pytest.mark.parametrize("first_line", ["WigleWifi1.6,appRelease=1", "Wigle survey notes",
                                        "wiglewifi-1.6,appRelease=1"])
def test_a_first_line_that_only_looks_like_wigles_is_not_sent(sent, tmp_path, first_line):
    made = tmp_path / "notes.csv"
    made.write_text(first_line + "\n" + wardrive.WIGLE_HEADER + "\n", encoding="utf-8")
    assert send(made)["state"] == "nothing"
    assert sent == []


def test_a_byte_order_mark_alone_does_not_make_a_wigle_csv(sent, tmp_path):
    made = tmp_path / "marked.txt"
    made.write_bytes(codecs.BOM_UTF8 + b"\nnot,a,survey\nWigleWifi-1.6\n")
    assert send(made)["state"] == "nothing"
    assert sent == []


@pytest.mark.parametrize("failure", [
    TimeoutError("timed out"), ConnectionResetError(10054, "reset"),
    http.client.RemoteDisconnected("closed"), http.client.IncompleteRead(b""),
])
def test_the_page_is_told_an_upload_may_have_arrived(apps, monkeypatch, survey, failure):
    remote = Replies(monkeypatch)
    remote.failure = failure
    answer = upload(apps(), survey)
    assert len(remote.calls) == 1 and survey.read_bytes() in remote.calls[0][4]
    assert answer.status_code == 502
    assert answer.json == {
        "ok": False, "state": "unconfirmed",
        "error": "WiGLE gave no answer after the whole file went out. "
                 "Check your uploads there before sending again.",
    }


def test_a_failed_connection_still_says_unreachable(apps, monkeypatch, survey):
    remote = Replies(monkeypatch)
    remote.failure = "request"
    answer = upload(apps(), survey)
    assert answer.status_code == 502 and answer.json["state"] == "retry"
    assert "could not be reached" in answer.json["error"] and "private" not in answer.text
