"""Only local requests may upload files. A fake network call records the body without
sending it."""
from __future__ import annotations

import codecs
import http.client
import io
import urllib.error
import urllib.request

import pytest

from src.config import settings as app_settings
from src.core import wardrive, wardrive_upload
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web import app as webapp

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
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings = app_settings.load_settings()
    settings["uploads"]["wigle_token"] = TOKEN
    app_settings.save_settings(settings)


class _Reply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


@pytest.fixture
def sent(monkeypatch):
    """The bodies handed to the stand-in for the network call."""
    bodies = []

    def urlopen(request, **_kwargs):
        bodies.append(request.data)
        return _Reply(b'{"success": true, "results": [{"transid": "stand-in"}]}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return bodies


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


def not_a_wigle_csv(name: str) -> str:
    return (f"{name} is not a WiGLE CSV: its first line does not start with WigleWifi. "
            "Only a WiGLE CSV is sent from here, so nothing was sent.")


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
    with pytest.raises(wardrive_upload.NotAWardriveFile) as refused:
        wardrive_upload.upload_csv(str(private), TOKEN)
    assert str(refused.value) == not_a_wigle_csv("private-notes.txt")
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
    assert answer.get_json() == {"ok": True, "transid": "stand-in", "message": "uploaded",
                                 "format": "not a WiGLE CSV, sent as it is"}
    assert len(sent) == 1 and private.read_bytes() in sent[0]
    answer = upload(client, survey)
    assert answer.status_code == 200
    assert answer.get_json()["format"] == "WiGLE CSV"
    assert len(sent) == 2 and survey.read_bytes() in sent[1]


def test_any_format_is_sent_only_when_the_caller_says_so(sent, private):
    answer = wardrive_upload.upload_csv(str(private), TOKEN, any_format=True)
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
    with pytest.raises(wardrive_upload.NotAWardriveFile) as refused:
        wardrive_upload.upload_csv(str(big), TOKEN, any_format=any_format)
    assert str(refused.value) == ("big.csv is larger than 0 MB, more than one upload sends from "
                                  "here, so nothing was sent.")
    assert sent == []
    assert bounded and max(bounded) <= 65


def test_a_file_of_exactly_one_upload_is_sent_whole(sent, bounded, tmp_path):
    full = tmp_path / "full.csv"
    full.write_bytes(b"WigleWifi-" + b"x" * 54)
    wardrive_upload.upload_csv(str(full), TOKEN)
    assert len(sent) == 1 and full.read_bytes() in sent[0]


def test_the_bound_holds_for_a_request_made_here(apps, sent, bounded, tmp_path):
    big = tmp_path / "big.netxml"
    big.write_bytes(b"<detection-run>" + b"x" * 50)
    answer = upload(apps(), big)
    assert answer.status_code == 400
    assert answer.get_json()["error"].endswith("so nothing was sent.")
    assert sent == []


def test_the_bound_is_said_in_mb(sent, monkeypatch, tmp_path):
    monkeypatch.setattr(wardrive_upload, "MAX_UPLOAD_BYTES", 1024 * 1024)
    big = tmp_path / "big.csv"
    big.write_bytes(b"WigleWifi-" + b"x" * (1024 * 1024 - 9))
    with pytest.raises(wardrive_upload.NotAWardriveFile) as refused:
        wardrive_upload.upload_csv(str(big), TOKEN)
    assert str(refused.value).startswith("big.csv is larger than 1 MB, ")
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
    answer = wardrive_upload.upload_csv(str(made), TOKEN)
    assert answer["format"] == "WiGLE CSV"
    assert len(sent) == 1 and made.read_bytes() in sent[0]
    assert f'filename="{name}"'.encode() in sent[0]


@pytest.mark.parametrize("first_line", ["WigleWifi1.6,appRelease=1", "Wigle survey notes",
                                        "wiglewifi-1.6,appRelease=1"])
def test_a_first_line_that_only_looks_like_wigles_is_not_sent(sent, tmp_path, first_line):
    made = tmp_path / "notes.csv"
    made.write_text(first_line + "\n" + wardrive.WIGLE_HEADER + "\n", encoding="utf-8")
    with pytest.raises(wardrive_upload.NotAWigleCsv):
        wardrive_upload.upload_csv(str(made), TOKEN)
    assert sent == []


def test_a_byte_order_mark_alone_does_not_make_a_wigle_csv(sent, tmp_path):
    made = tmp_path / "marked.txt"
    made.write_bytes(codecs.BOM_UTF8 + b"\nnot,a,survey\nWigleWifi-1.6\n")
    with pytest.raises(wardrive_upload.NotAWardriveFile):
        wardrive_upload.upload_csv(str(made), TOKEN)
    assert sent == []


def may_have_arrived(exc: BaseException) -> str:
    return (f"WiGLE gave no answer the app could read after the whole file went out ({exc}). "
            "The file may have arrived. Look at your uploads on WiGLE before you send it again.")


class _ReplyCutShort(_Reply):
    def read(self, *_args):
        raise http.client.IncompleteRead(b"")


AFTER_IT_WENT_OUT = [
    pytest.param(TimeoutError("timed out"), None, id="timeout"),
    pytest.param(ConnectionResetError(10054, "reset"), None, id="reset"),
    pytest.param(http.client.RemoteDisconnected("closed"), None, id="remote-disconnected"),
    pytest.param(None, http.client.IncompleteRead(b""), id="incomplete-read"),
]


@pytest.fixture
def went_out(monkeypatch):
    """A stand-in for the network call that takes the whole body and then fails as asked."""
    taken = []

    def failing(raised):
        def urlopen(request, **_kwargs):
            taken.append(request.data)
            if raised is not None:
                raise raised
            return _ReplyCutShort(b"")
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        return taken

    return failing


@pytest.mark.parametrize("raised, read_raises", AFTER_IT_WENT_OUT)
def test_an_upload_with_no_answer_after_it_went_out_may_have_arrived(went_out, survey, raised,
                                                                     read_raises):
    taken = went_out(raised)
    with pytest.raises(wardrive_upload.UploadError) as failed:
        wardrive_upload.upload_csv(str(survey), TOKEN)
    assert taken and survey.read_bytes() in taken[0]
    assert str(failed.value) == may_have_arrived(raised or read_raises)


@pytest.mark.parametrize("raised, read_raises", AFTER_IT_WENT_OUT)
def test_the_page_is_told_the_upload_may_have_arrived(apps, went_out, survey, raised,
                                                      read_raises):
    went_out(raised)
    answer = upload(apps(), survey)
    assert answer.status_code == 502
    error = answer.get_json()["error"]
    assert "couldn't reach" not in error
    assert error == may_have_arrived(raised or read_raises)


@pytest.mark.parametrize("reason", ["offline", ConnectionRefusedError(10061, "refused")])
def test_an_upload_that_could_not_be_sent_is_still_said_to_be_unreachable(went_out, survey,
                                                                           reason):
    went_out(urllib.error.URLError(reason))
    with pytest.raises(wardrive_upload.UploadError) as failed:
        wardrive_upload.upload_csv(str(survey), TOKEN)
    assert str(failed.value).startswith("couldn't reach WiGLE (offline?): ")
    assert "may have arrived" not in str(failed.value)
