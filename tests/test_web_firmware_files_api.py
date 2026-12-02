"""The routes for the firmware files a person brings (``src/ui/web/firmware_files_api.py``).

The real app is made, with the store of the suite's throwaway home, which is looked at before
it is emptied. Every file is made by the test. Nothing is fetched, no tool is started, no port
is opened and no board is asked.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import conftest
import pytest

pytest.importorskip("flask")

from werkzeug.serving import make_server  # noqa: E402

from src.core import firmware_files  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.security import web_auth  # noqa: E402
from src.ui.web import firmware_files_api  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.esp_image_vectors import MIB, esp_image_bytes, merged_image_bytes  # noqa: E402
from tests.held_clock import HeldClock  # noqa: E402

FILES = "/api/firmware-files"
TOKEN = {"X-CSRF-Token": "tok"}
BYTES = {"Content-Type": "application/octet-stream"}
KIB = 1024


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(firmware_files.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    def __init__(self, signed_in=True, **how):
        self.records = Records()
        # host_shell_loopback is how the launcher says the app is open to this computer only.
        how.setdefault("host_shell_loopback", True)
        self.app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                    audit=self.records, **how)
        self.client = self.app.test_client()
        if signed_in:
            with self.client.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
                sess["csrf"] = "tok"
                sess["user"] = "admin"

    def send(self, content: bytes, name="fw.bin", headers=None, **how):
        return self.client.post(f"{FILES}?name={name}", data=content,
                                headers={**TOKEN, **BYTES} if headers is None else headers, **how)

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def rig():
    made = []

    def make(**how):
        made.append(Rig(**how))
        return made[-1]

    yield make
    for one in made:
        one.close()


class NotToBeRead(io.RawIOBase):
    """A body that fails the test however it is read. Every way of reading a stream of this
    kind comes to ``readinto``: ``read``, ``readline``, a loop over its lines. It is also the
    way the framework reads a body."""

    def readable(self):
        return True

    def readinto(self, _into):
        pytest.fail("the body was read")


def in_the_store() -> list:
    return sorted(os.listdir(firmware_files.folder()))


def test_a_refused_folder_list_says_what_to_do_and_keeps_the_files(rig, monkeypatch):
    r = rig()
    assert r.send(b"saved", name="mine.bin").status_code == 200
    listed = os.listdir
    store = firmware_files.folder()

    def refused(path):
        if path == store:
            raise PermissionError(13, "Access is denied", path)
        return listed(path)

    with monkeypatch.context() as refusing:
        refusing.setattr(firmware_files.os, "listdir", refused)
        answer = r.client.get(FILES)

    assert answer.status_code == 500
    assert answer.get_json() == {"error": (
        "The firmware files could not be listed. The system said: Access is denied. "
        "No file was removed. Check that this computer can read the firmware-files folder, "
        "then try again.")}
    assert Path(firmware_files.path_of("mine.bin")).read_bytes() == b"saved"


# -- a file is handed over ------------------------------------------------------------------------

def test_a_file_is_taken_and_the_answer_says_what_it_is(rig):
    whole, _csv, _args = merged_image_bytes(chip="esp32s3", flash_size_bytes=4 * MIB)
    r = rig()

    answer = r.send(whole, name="LxveOS S3.bin")

    assert answer.status_code == 200
    assert answer.get_json() == {"name": "LxveOS_S3.bin", "size": len(whole),
                                 "kind": "whole image", "chip": "esp32s3", "project": "",
                                 "version": "", "found": ""}
    assert Path(firmware_files.path_of("LxveOS_S3.bin")).read_bytes() == whole
    assert r.records.made == [("firmware_file_add", {"user": "admin", "name": "LxveOS_S3.bin",
                                                     "size": len(whole)})]


def test_a_file_larger_than_every_other_request_may_be_is_taken(rig):
    """Every other request is held to 256 KiB. A firmware image is megabytes."""
    content = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2) + b"\x00" * (300 * KIB)
    r = rig()

    answer = r.send(content)

    assert answer.status_code == 200 and answer.get_json()["kind"] == "app"
    assert os.path.getsize(firmware_files.path_of("fw.bin")) == len(content) > 256 * KIB
    assert r.client.post("/api/board", data=b"x" * (300 * KIB), headers={
        **TOKEN, "Content-Type": "application/json"}).status_code == 413, (
        "and the limit of the other requests is where it was")


@pytest.mark.parametrize("name, kept", [("..%2F..%2Fup.bin", "up.bin"), ("", "firmware.bin"),
                                        ("COM3.bin", "_COM3.bin"), ("a%5Cb.bin", "b.bin")])
def test_the_name_in_the_address_is_made_into_a_name_of_the_store(rig, name, kept):
    assert rig().send(b"x", name=name).get_json()["name"] == kept
    assert in_the_store() == [kept]


def test_a_file_that_is_not_known_for_what_it_is_is_taken_all_the_same(rig):
    answer = rig().send(b"\x00" * 64).get_json()

    assert (answer["kind"], answer["found"]) == (
        "unknown", "no image of the ESP32 family at its start, and no partition table")


# -- what is refused ------------------------------------------------------------------------------

@pytest.mark.parametrize("media", ["application/json", "multipart/form-data", "text/plain", ""])
def test_what_is_not_sent_as_bytes_is_not_read(rig, media):
    answer = rig().send(b"x", headers={**TOKEN, "Content-Type": media},
                        environ_overrides={"wsgi.input": NotToBeRead()})

    assert answer.status_code == 415 and in_the_store() == []
    assert answer.get_json() == {"error": "A file is sent as application/octet-stream."}


@pytest.mark.parametrize("media", ["Application/Octet-Stream; x=1",
                                   "application/octet-stream ; x=1"])
def test_the_kind_of_content_may_come_with_more_after_it(rig, media):
    answer = rig().send(b"x", headers={**TOKEN, "Content-Type": media})

    assert answer.status_code == 200


def test_a_request_that_names_no_kind_of_content_is_not_read(rig):
    r = rig()

    answer = r.send(b"x", headers=TOKEN, environ_overrides={"wsgi.input": NotToBeRead()})

    assert answer.request.content_type is None, "the request had no such header at all"
    assert answer.status_code == 415 and in_the_store() == []
    assert answer.get_json() == {"error": "A file is sent as application/octet-stream."}


@pytest.mark.parametrize("declared", ["", "abc", "-5", "+5", "1.5", "１２", " 12"])
def test_a_request_that_does_not_say_how_long_the_file_is_is_not_read(rig, declared):
    answer = rig().send(b"x" * 12, environ_overrides={
        "CONTENT_LENGTH": declared, "wsgi.input": NotToBeRead()})

    assert answer.status_code == 411 and in_the_store() == []
    assert answer.get_json() == {"error": "The request does not say how long the file is."}


@pytest.mark.parametrize("declared", [str(firmware_files.MOST_BYTES + 1), "9" * 5000])
def test_a_file_over_the_limit_is_refused_before_one_byte_is_read(rig, declared):
    answer = rig().send(b"x", environ_overrides={
        "CONTENT_LENGTH": declared, "wsgi.input": NotToBeRead()})

    assert answer.status_code == 413 and in_the_store() == []
    assert answer.get_json() == {
        "error": "The file is larger than 64 MB, the largest that is taken."}


def test_a_file_of_exactly_the_largest_size_is_taken(rig, monkeypatch):
    monkeypatch.setattr(firmware_files, "MOST_BYTES", 1000)
    r = rig()

    assert r.send(b"x" * 1000).status_code == 200
    assert r.send(b"x" * 1001).status_code == 413 and in_the_store() == ["fw.bin"]


def test_a_file_of_no_bytes_is_not_taken(rig):
    answer = rig().send(b"", environ_overrides={"CONTENT_LENGTH": "0"})

    assert answer.status_code == 400 and answer.get_json() == {"error": "The file is empty."}
    assert in_the_store() == []


def test_a_file_that_stops_before_the_length_it_declared_leaves_nothing(rig):
    r = rig()

    answer = r.send(b"x" * 1000, environ_overrides={"CONTENT_LENGTH": "5000"})

    assert answer.status_code == 400 and in_the_store() == [] and r.records.made == []
    assert answer.get_json() == {
        "error": "The file stopped arriving after 1000 of 5000 bytes."}


def test_no_more_is_read_than_the_request_declared(rig):
    answer = rig().send(b"x" * 1000, environ_overrides={"CONTENT_LENGTH": "10"})

    assert answer.status_code == 200 and answer.get_json()["size"] == 10
    assert os.path.getsize(firmware_files.path_of("fw.bin")) == 10


def test_a_file_the_disk_refuses_is_answered_with_the_systems_reason_and_no_path(rig, monkeypatch):
    def no_room(arriving, _kept):
        raise OSError(28, "No space left on device", arriving)

    r = rig()

    with monkeypatch.context() as full:
        full.setattr(firmware_files.os, "replace", no_room)
        answer = r.send(b"x" * 1000)

    assert answer.status_code == 500 and in_the_store() == [] and r.records.made == []
    assert answer.get_json() == {"error": (
        "The file could not be written to the disk, so nothing of it was kept. The system said: "
        "No space left on device.")}


def test_a_file_that_is_deleted_before_it_is_answered_for_is_answered_as_gone(rig):
    """Another request deletes the file between its arrival and the look at what it is."""
    r = rig()
    note = r.records.record

    def deleted_meanwhile(action, details):
        note(action, details)
        firmware_files.delete(details["name"])

    r.records.record = deleted_meanwhile

    answer = r.send(b"x")

    assert answer.status_code == 404 and in_the_store() == []
    assert answer.get_json() == {"error": "There is no firmware file called fw.bin."}


def test_the_token_is_looked_for_in_the_header_and_the_body_is_not_read_to_find_one(rig):
    r = rig()

    answer = r.client.post(f"{FILES}?name=fw.bin", data=b'{"_csrf": "tok"}', headers=BYTES,
                           environ_overrides={"wsgi.input": NotToBeRead()})
    as_json = r.client.post(f"{FILES}?name=fw.bin", json={"_csrf": "tok"})

    assert answer.status_code == 403 and in_the_store() == []
    assert as_json.status_code == 403, (
        "a token in the body lets a request through elsewhere in the app, and not here")


def test_a_stranger_can_neither_hand_a_file_over_nor_list_nor_delete(rig):
    signed_in, stranger = rig(), rig(signed_in=False)
    signed_in.send(b"x")

    assert stranger.send(b"y").status_code in (401, 302)
    assert stranger.client.get(FILES).status_code in (401, 302)
    assert stranger.client.delete(f"{FILES}/fw.bin", headers=TOKEN).status_code in (401, 302)
    assert in_the_store() == ["fw.bin"]


def test_the_limit_on_requests_holds_for_a_file(rig):
    clock = HeldClock()
    r = rig(clock=clock)

    answers = [r.send(b"x").status_code for _ in range(61)]

    assert answers[:60] == [200] * 60 and answers[60] == 429
    assert len(in_the_store()) == 60
    clock.now += 9
    assert r.send(b"x").status_code == 429, "nine seconds on, the window of ten has not gone by"
    clock.now += 1
    assert r.send(b"x").status_code == 200 and len(in_the_store()) == 61, (
        "a request that is ten seconds old is out of the window")


def test_an_app_made_with_no_clock_counts_its_limit_by_the_monotonic_clock(rig, monkeypatch):
    clock = HeldClock()
    monkeypatch.setattr(web_auth.time, "monotonic", clock)
    r = rig()

    answers = [r.send(b"x").status_code for _ in range(61)]

    assert answers[:60] == [200] * 60 and answers[60] == 429
    clock.now += 10
    assert r.send(b"x").status_code == 200, (
        "a limit that was reached ends when the window has gone by on the clock that runs")


# -- only at this computer ------------------------------------------------------------------------

NOT_HERE = {"error": "not_here", "message": (
    "A firmware file is handed over only at this computer: in the app's own window, or in a "
    "browser on it while the app is open to this computer alone.")}


@pytest.mark.parametrize("how", [
    {"environ_base": {"REMOTE_ADDR": "192.168.1.50"}},
    {"headers": {**TOKEN, **BYTES, "X-Forwarded-For": "127.0.0.1"}},
    {"headers": {**TOKEN, **BYTES, "X-Real-IP": "127.0.0.1"}},
], ids=["from another computer", "passed on by a proxy", "passed on under another name"])
def test_a_file_is_not_handed_over_from_anywhere_but_this_computer(rig, how):
    r = rig()

    answer = r.send(b"x", environ_overrides={"wsgi.input": NotToBeRead()}, **how)

    assert (answer.status_code, answer.get_json()) == (403, NOT_HERE)
    assert in_the_store() == [] and r.records.made == []


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}],
                         ids=["open to the network", "behind a proxy"])
def test_an_app_that_is_not_open_to_this_computer_alone_takes_no_file(rig, how):
    """Its list and its delete stay open to a signed-in session, as a flash from the list is."""
    firmware_files.take("mine.bin", 1, io.BytesIO(b"x").read)
    r = rig(**how)

    answer = r.send(b"x")

    assert (answer.status_code, answer.get_json()) == (403, NOT_HERE)
    assert in_the_store() == ["mine.bin"] and r.records.made == []
    assert [row["name"] for row in r.client.get(FILES).get_json()["files"]] == ["mine.bin"]
    assert r.client.delete(f"{FILES}/mine.bin", headers=TOKEN).status_code == 200
    assert in_the_store() == []


def test_the_token_is_asked_for_before_the_computer(rig):
    """A request with no token is answered as every such request is, wherever it came from."""
    r = rig()

    answer = r.send(b"x", headers=BYTES, environ_base={"REMOTE_ADDR": "192.168.1.50"})

    assert answer.status_code == 403 and answer.get_json() is None


# -- a file that stops arriving -------------------------------------------------------------------

class Connection:
    """The socket of a request, as far as the route uses it: the limit it is given."""

    limit = None

    def settimeout(self, seconds):
        self.limit = seconds


class StopsArriving(io.RawIOBase):
    """A body whose sender brings one piece and then nothing, and does not close. A read from
    a socket with a limit ends with the limit's error. One with no limit never comes back,
    which here fails the test."""

    def __init__(self, connection, piece: bytes):
        self.connection, self.piece = connection, piece

    def readable(self):
        return True

    def readinto(self, into):
        if not self.piece:
            if self.connection.limit is None:
                pytest.fail("the read has no limit, so it would wait without end")
            raise TimeoutError("timed out")
        count = len(self.piece)
        into[:count], self.piece = self.piece, b""
        return count


def test_a_file_that_stops_arriving_is_not_waited_for_without_end(rig):
    r, connection = rig(), Connection()

    answer = r.send(b"", environ_overrides={
        "CONTENT_LENGTH": "5000", "werkzeug.socket": connection,
        "wsgi.input": StopsArriving(connection, b"x" * 1000)})

    assert answer.status_code == 408 and in_the_store() == [] and r.records.made == []
    assert answer.get_json() == {"error": (
        "The file stopped arriving. Nothing more of it came for 30 seconds, so nothing of it "
        "was kept.")}
    assert connection.limit == 30


@contextlib.contextmanager
def served(app):
    """The app on the server it runs on, at a port of this computer that the system chose."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    serving.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        serving.join(5)


def hand_over(r, port: int, pieces, declared: int, gap: float = 0.0):
    """Send *pieces* as a file of *declared* bytes over a connection of this computer, with
    *gap* seconds between them, and then send no more. Gives the status and the body of the
    answer. A server that has not answered within five seconds fails the test."""
    session = r.client.get_cookie("session").value
    head = (f"POST {FILES}?name=fw.bin HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Content-Type: application/octet-stream\r\nContent-Length: {declared}\r\n"
            f"X-CSRF-Token: tok\r\nCookie: session={session}\r\n\r\n").encode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sender:
        sender.sendall(head)
        for piece in pieces:
            sender.sendall(piece)
            time.sleep(gap)
        said = b""
        try:
            while heard := sender.recv(65536):
                said += heard
        except TimeoutError:
            pytest.fail("the server waited for more of the file and did not answer")
    head, _blank, body = said.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


def test_on_the_real_server_a_sender_that_goes_silent_is_answered_and_leaves_nothing(
        rig, monkeypatch):
    """The stand-in above says what a socket with a limit does. This is the server the app
    runs on, a connection of this computer and a sender that stops halfway and stays."""
    monkeypatch.setattr(firmware_files_api, "_SECONDS_FOR_A_PIECE", 0.5)
    r = rig()

    with served(r.app) as port:
        status, body = hand_over(r, port, [b"x" * 1000], declared=5000)

    assert status == 408 and in_the_store() == [] and r.records.made == []
    assert body == {"error": ("The file stopped arriving. Nothing more of it came for 0.5 "
                              "seconds, so nothing of it was kept.")}


def test_on_the_real_server_a_slow_sender_that_keeps_bringing_bytes_is_not_ended(
        rig, monkeypatch):
    """The limit is on the wait for the next bytes, and not on the whole file. The sender
    pauses an eighth of the limit between two pieces, so that a machine that is busy with
    other work does not end it."""
    monkeypatch.setattr(firmware_files_api, "_SECONDS_FOR_A_PIECE", 2.0)
    r = rig()

    with served(r.app) as port:
        began = time.monotonic()
        status, body = hand_over(r, port, [b"x" * 100] * 9, declared=900, gap=0.25)
        took = time.monotonic() - began

    assert took > 2.0, "the file took longer to arrive than the wait for one piece of it"
    assert status == 200 and body["size"] == 900
    assert Path(firmware_files.path_of("fw.bin")).read_bytes() == b"x" * 900


# -- the list, and deleting -----------------------------------------------------------------------

def test_the_files_are_listed_and_one_can_be_deleted(rig):
    r = rig()
    r.send(b"\x00" * 10, name="a.bin")
    r.send(esp_image_bytes(kind="app", chip_id=5, flash_size_code=2), name="b.bin")

    listed = r.client.get(FILES).get_json()["files"]
    assert sorted((row["name"], row["kind"], row["chip"]) for row in listed) == [
        ("a.bin", "unknown", ""), ("b.bin", "app", "esp32c3")]
    assert "path" not in listed[0]

    gone = r.client.delete(f"{FILES}/a.bin", headers=TOKEN)

    assert gone.status_code == 200 and gone.get_json() == {"deleted": "a.bin"}
    assert [row["name"] for row in r.client.get(FILES).get_json()["files"]] == ["b.bin"]
    assert r.records.made[-1] == ("firmware_file_delete", {"user": "admin", "name": "a.bin"})


@pytest.mark.parametrize("name", ["no-such.bin", "a", "..%5Ca.bin", "COM3.bin", "a.bin.part"])
def test_a_file_the_store_does_not_have_cannot_be_deleted(rig, name):
    r = rig()
    r.send(b"x", name="a.bin")

    answer = r.client.delete(f"{FILES}/{name}", headers=TOKEN)

    assert answer.status_code == 404 and in_the_store() == ["a.bin"]
    assert answer.get_json() == {"error": f"There is no firmware file called {unquote(name)}."}
    assert [action for action, _details in r.records.made] == ["firmware_file_add"]


def test_deleting_needs_the_token(rig):
    r = rig()
    r.send(b"x", name="a.bin")

    assert r.client.delete(f"{FILES}/a.bin").status_code == 403 and in_the_store() == ["a.bin"]


def test_a_file_the_system_keeps_hold_of_is_not_deleted_and_the_answer_says_so(rig, monkeypatch):
    in_use = "The process cannot access the file because it is being used by another process"

    def refuse(path):
        refused = PermissionError(13, in_use, path)
        refused.winerror = 32
        raise refused

    r = rig()
    r.send(b"x", name="a.bin")

    with monkeypatch.context() as held:
        held.setattr(firmware_files.os, "remove", refuse)
        answer = r.client.delete(f"{FILES}/a.bin", headers=TOKEN)

    assert answer.status_code == 409 and in_the_store() == ["a.bin"]
    assert answer.get_json() == {"error": (
        "a.bin is in use, so it was not deleted. It can be deleted when that is done. The "
        f"system said: {in_use}.")}
    assert [action for action, _details in r.records.made] == ["firmware_file_add"]


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_on_windows_a_file_that_is_open_is_not_deleted_until_it_is_let_go_of(rig):
    """esptool holds the file it writes to a board open until it ends."""
    r = rig()
    r.send(b"x", name="a.bin")

    with open(firmware_files.path_of("a.bin"), "rb"):
        held = r.client.delete(f"{FILES}/a.bin", headers=TOKEN)
    let_go = r.client.delete(f"{FILES}/a.bin", headers=TOKEN)

    assert held.status_code == 409 and held.get_json()["error"].startswith(
        "a.bin is in use, so it was not deleted. It can be deleted when that is done. ")
    assert firmware_files.folder() not in held.get_json()["error"]
    assert let_go.status_code == 200 and in_the_store() == []


# -- the length a request declares ----------------------------------------------------------------

@pytest.mark.parametrize("raw, length", [
    ("0", 0), ("1", 1), ("000012", 12), ("100", 100), ("101", 101), ("150", 101),
    ("999", 101), ("99999", 101),
    ("9" * 5000, 101), ("0" * 5000 + "7", 7),
    ("", None), (None, None), (12, None), ("12 ", None), ("-1", None), ("1e3", None),
    ("١٢", None),
])
def test_the_length_a_request_declares_is_read_strictly(raw, length):
    assert firmware_files_api.declared_length(raw, 100) == length


# -- a sender that is refused and goes silent -----------------------------------------------------

@pytest.mark.parametrize("signed_in, headers, environ, status", [
    (False, None, {}, 401),
    (True, BYTES, {}, 403),
    (True, None, {"REMOTE_ADDR": "192.168.1.50"}, 403),
    (True, {**TOKEN, "Content-Type": "text/plain"}, {}, 415),
    (True, None, {"CONTENT_LENGTH": ""}, 411),
    (True, None, {"CONTENT_LENGTH": str(firmware_files.MOST_BYTES + 1)}, 413),
], ids=["not signed in", "no token", "from another computer", "not sent as bytes",
        "no length", "too large"])
def test_the_wait_for_the_next_bytes_is_limited_before_anything_is_answered(
        rig, signed_in, headers, environ, status):
    """Each of these answers leaves the body unread, and after it the server reads off what the
    sender still sends."""
    r, connection = rig(signed_in=signed_in), Connection()

    answer = r.send(b"x", headers=headers, environ_overrides={
        "werkzeug.socket": connection, "wsgi.input": NotToBeRead(), **environ})

    assert answer.status_code == status and connection.limit == 30


def test_on_the_real_server_a_refused_sender_that_goes_silent_is_let_go_of(rig, monkeypatch):
    """The sender says its file is larger than the store takes, sends part of it, and then
    nothing, and stays. The server answers, reads off what came, and lets the sender go when
    nothing more comes for as long as it waits for the next bytes of a file."""
    monkeypatch.setattr(firmware_files_api, "_SECONDS_FOR_A_PIECE", 0.5)
    r = rig()
    session = r.client.get_cookie("session").value
    head = (f"POST {FILES}?name=fw.bin HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Content-Type: application/octet-stream\r\nContent-Length: 90000000\r\n"
            f"X-CSRF-Token: tok\r\nCookie: session={session}\r\n\r\n").encode("ascii")

    with served(r.app) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sender:
            sender.sendall(head + b"x" * 64 * KIB)
            said = b""
            try:
                while heard := sender.recv(65536):
                    said += heard
            except TimeoutError:
                pytest.fail("the server went on reading after its answer and did not let go")

    assert said.split()[1] == b"413" and in_the_store() == []


# -- what the system refuses, in its own words ----------------------------------------------------

def test_a_store_whose_folder_the_system_refuses_is_answered_in_words_and_no_path(
        rig, monkeypatch):
    def refused(path, *_how, **_more):
        raise PermissionError(13, "Access is denied", path)

    r = rig()

    with monkeypatch.context() as refusing:
        refusing.setattr(firmware_files.os, "makedirs", refused)
        answer = r.send(b"x")

    assert answer.status_code == 500 and r.records.made == []
    assert answer.get_json() == {"error": (
        "The file could not be written to the disk, so nothing of it was kept. The system said: "
        "Access is denied.")}


def test_a_file_the_system_does_not_let_anyone_delete_is_not_said_to_be_in_use(rig, monkeypatch):
    def refuse(path):
        refused = PermissionError(13, "Access is denied", path)
        refused.winerror = 5
        raise refused

    r = rig()
    r.send(b"x", name="a.bin")

    with monkeypatch.context() as held:
        held.setattr(firmware_files.os, "remove", refuse)
        answer = r.client.delete(f"{FILES}/a.bin", headers=TOKEN)

    assert answer.status_code == 409 and in_the_store() == ["a.bin"]
    assert answer.get_json() == {
        "error": "a.bin was not deleted. The system said: Access is denied."}
