"""The wait is for the next bytes of a request, never for an entire transfer."""

import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPResponse

import pytest
from flask import request
from simple_websocket import Client
from werkzeug.serving import make_server

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.lifecycle import CallbackScope
from src.ui.web import body_wait, firmware_files_api
from src.ui.web.app import create_app
from tests.support.web_app import added
from tests.support.web_inputs import web_inputs as web_inputs

_LIMIT = 1
_DATA = b'{"_csrf":"token","value":123}'
_DOWNLOAD = b"abcdef01" * (2 ** 20)


@pytest.fixture
def served(tmp_path, monkeypatch, web_inputs):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    assert body_wait._SECONDS_FOR_A_PIECE == 30
    monkeypatch.setattr(body_wait, "_SECONDS_FOR_A_PIECE", _LIMIT)
    scope = CallbackScope()
    bus = EventBus()

    def register(app, sockets):
        ctx = app.extensions["cc_field"]

        @app.post("/echo")
        @ctx.requires_auth
        @ctx.requires_csrf
        def echo():
            connection = request.environ["werkzeug.socket"]
            before = connection.gettimeout()
            data = request.get_json()
            assert connection.gettimeout() == before
            if "delay" in request.args:
                time.sleep(3 * _LIMIT)
            if "download" in request.args:
                return _DOWNLOAD
            return data

    with added(register):
        app, sio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                              lifecycle=scope, host_shell_loopback=True)
    page = app.test_client()
    with page.session_transaction() as session:
        session.update(authenticated=True, user="admin", csrf="token",
                       cred_gen=app.extensions["cc_web_credentials"].generation)
    cookie = "session=" + page.get_cookie("session").value
    entered = threading.Event()

    app.before_request_funcs[None].append(entered.set)

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,))
    thread.start()
    try:
        yield server.server_port, cookie, entered, app, sio
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        if not scope.closed:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()


def send(served, path, *, header=True, chunked=False, firmware=False):
    port, cookie, entered, _, _ = served
    size = "Transfer-Encoding: chunked" if chunked else f"Content-Length: {len(_DATA)}"
    media = "application/octet-stream" if firmware else "application/json"
    head = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nCookie: {cookie}\r\n"
            f"Content-Type: {media}\r\n{size}\r\n")
    if header:
        head += "X-CSRF-Token: token\r\n"
    stream = socket.create_connection(("127.0.0.1", port), timeout=6)
    stream.sendall((head + "\r\n").encode("ascii"))
    assert entered.wait(3)
    return stream


def answer(stream):
    with HTTPResponse(stream) as response:
        response.begin()
        return response.status, response.read()


@pytest.mark.parametrize("header,chunked", [(False, False), (True, False), (True, True)])
def test_close_waits_only_for_the_next_piece(served, header, chunked):
    _, _, _, app, _ = served
    with ThreadPoolExecutor(1) as pool, send(
            served, "/api/disconnect", header=header, chunked=chunked) as stream:
        start = time.monotonic()
        prefix = f"{len(_DATA):x}\r\n".encode() if chunked else b""
        stream.sendall(prefix + _DATA.partition(b",")[0])
        app.extensions["cc_begin_close"]()
        closing = pool.submit(app.extensions["cc_finish_close"])
        with pytest.raises(TimeoutError):
            closing.result(timeout=0.1)
        status, content = answer(stream)
        closing.result(timeout=2)
        elapsed = time.monotonic() - start
        assert 0.7 * _LIMIT <= elapsed < 2 * _LIMIT
        assert status == 400 and b"Bad Request" in content


@pytest.mark.parametrize("chunked", [False, True])
def test_each_piece_gets_its_own_wait(served, chunked):
    with send(served, "/echo", chunked=chunked) as stream:
        for index in range(13):
            if index:
                time.sleep(_LIMIT / 4)
            piece = _DATA[index * 2:(index + 1) * 2] if index < 12 else _DATA[24:]
            if chunked:
                piece = f"{len(piece):x}\r\n".encode() + piece + b"\r\n"
            stream.sendall(piece)
        if chunked:
            stream.sendall(b"0\r\n\r\n")
        status, content = answer(stream)
        assert status == 200 and json.loads(content) == json.loads(_DATA)


@pytest.mark.parametrize("mode", ["delay", "download"])
def test_response_is_not_on_the_body_clock(served, mode):
    with send(served, "/echo?" + mode) as stream:
        stream.sendall(_DATA)
        if mode == "download":
            time.sleep(3 * _LIMIT)
        status, content = answer(stream)
        assert status == 200
        if mode == "download":
            assert content == _DOWNLOAD
        else:
            assert json.loads(content) == json.loads(_DATA)


def test_firmware_keeps_its_own_shorter_wait_and_message(served, monkeypatch):
    assert firmware_files_api._SECONDS_FOR_A_PIECE == 30
    monkeypatch.setattr(firmware_files_api, "_SECONDS_FOR_A_PIECE", 0.5)
    with send(served, "/api/firmware-files?name=fw.bin", firmware=True) as stream:
        start = time.monotonic()
        stream.sendall(_DATA[:10])
        status, content = answer(stream)
        assert time.monotonic() - start < _LIMIT
        assert status == 408
        assert json.loads(content) == {
            "error": "The file stopped arriving. Nothing more of it came for 0.5 seconds, "
                     "so nothing of it was kept."}


def test_idle_websocket_and_polling_clients_still_receive_events(served):
    port, cookie, entered, _, sio = served
    headers = {"Cookie": cookie}
    route = "/socket.io/?EIO=4&transport=polling"

    def poll(method="GET", body=None):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, route, body, headers)
            response = connection.getresponse()
            assert response.status == 200
            return response.read()
        finally:
            connection.close()

    auth = '40{"csrf":"token"}'
    sid = json.loads(poll()[1:])["sid"]
    route += "&sid=" + sid
    assert poll("POST", auth) == b"OK"
    assert poll().startswith(b"40")
    ws = Client.connect(f"ws://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket",
                        headers=headers)
    try:
        assert ws.receive(timeout=5).startswith("0")
        ws.send(auth)
        assert ws.receive(timeout=5).startswith("40")
        time.sleep(3 * _LIMIT)
        sio.emit("awake", "yes")
        assert ws.receive(timeout=5) == '42["awake","yes"]'
        assert poll() == b'42["awake","yes"]'
        assert not entered.is_set()
    finally:
        ws.close()
        poll("POST", "1")


@pytest.mark.parametrize("old", [None, 0.5, 60])
def test_a_raw_reader_keeps_a_shorter_timeout_and_gets_the_original_error(old):
    with socket.socket() as connection:
        connection.settimeout(old)
        error = TimeoutError("no more bytes")

        class MissingPiece:
            def read(self, size):
                assert connection.gettimeout() == (0.5 if old == 0.5 else 30)
                raise error

        environ = {"werkzeug.socket": connection, "wsgi.input": MissingPiece()}
        body_wait.limit_body_wait(environ)
        with pytest.raises(TimeoutError) as caught:
            environ["wsgi.input"].read(1)
        assert caught.value is error
        assert connection.gettimeout() == old
