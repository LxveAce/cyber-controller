"""Exercise desktop fallback through the command line with real loopback binds."""
import errno
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from werkzeug import serving

from src import app
from src.core import install, splash
from src.security import access_gate
from src.ui.web import app as webapp


@pytest.fixture
def start(monkeypatch):
    monkeypatch.setattr(install, "reconcile", lambda: None)
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)
    monkeypatch.setattr(app, "_bootstrap", lambda: (Mock(),) + (None,) * 6)
    monkeypatch.setattr(access_gate, "enforce", lambda mode: True)
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(splash, "close_splash", lambda: None)
    monkeypatch.setattr(app, "_launch_notice", lambda *a: None)
    monkeypatch.setattr(app, "has_display", lambda: False)
    monkeypatch.setattr(app, "can_show_windows", lambda: False)
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(app, "_open_browser_when_ready", lambda *a: pytest.fail("no display"))
    seen = []
    bind = serving.make_server

    def listen(host, port, *args, **kwargs):
        assert host == "127.0.0.1"
        server = bind(host, port, *args, **kwargs)

        def serve():
            server.service_actions()
            seen.append(server.socket.getsockname())

        server.serve_forever = serve
        return server

    def launch(*a, host, port, ready, desktop_token, **kw):
        assert desktop_token is None
        return webapp._serve_owned(lambda p: SimpleNamespace(config={"cc_runtime_cleanup": Mock()}),
                                   host, port, "http", {}, ready)

    monkeypatch.setattr(serving, "make_server", listen)
    monkeypatch.setattr(webapp, "launch_web", launch)

    def run(*flags):
        assert app._start(app._parse_args(list(flags)), None) == 0
        return seen.pop()

    return run


@pytest.mark.parametrize("mode", ["desktop", "webview"])
@pytest.mark.parametrize("options", [(), ("--port", "0")])
def test_busy_web_default_does_not_stop_a_desktop_start(start, mode, options):
    with socket.socket() as guard:
        try:
            guard.bind(("127.0.0.1", 5000))
            guard.listen()
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
        host, port = start("--ui", mode, "--host", "0.0.0.0", *options)
        assert host == "127.0.0.1" and port not in (0, 5000)


def test_native_window_binds_the_requested_loopback_port(monkeypatch):
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        port = guard.getsockname()[1]
    built = SimpleNamespace(extensions={})
    runtime = Mock()
    runtime.in_callback.return_value = False
    monkeypatch.setattr(webapp, "_build_web_runtime", lambda *a, **kw: (built, None, runtime))
    server = webapp.create_desktop_server(None, None, None, None, port=port)
    try:
        assert server.port == port
        monkeypatch.setattr(serving, "make_server", Mock(side_effect=SystemExit(1)))
        with pytest.raises(OSError, match="--port 0"):
            webapp.create_desktop_server(None, None, None, None, port=port)
    finally:
        server.close()
    runtime.close.assert_called_once()


def test_desktop_uses_the_requested_port(start):
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        port = guard.getsockname()[1]
    assert start("--ui", "desktop", "--port", str(port)) == ("127.0.0.1", port)


@pytest.mark.parametrize("mode", ["desktop", "web"])
def test_no_display_reports_the_bound_address_and_exit_once(start, capsys, mode):
    host, port = start("--ui", mode, "--port", "0")
    text = capsys.readouterr().err
    assert "Opening" not in text and "opens in your browser" not in text
    assert "No display" in text and "no browser" in text
    assert f"http://{host}:{port}" in text and text.count("Ctrl+C") == 1


def test_headless_linux_skips_even_installed_window_backends(start, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: pytest.fail("window lookup"))
    assert start("--ui", "desktop")[1] > 0


def test_manual_visit_waits_for_the_message_and_stops_further_notices(monkeypatch):
    ready = app.LaunchReady()
    site = Flask(__name__)
    site.after_request(webapp.note_page)
    site.config["cc_runtime_cleanup"] = Mock()
    opened, sent, closed = threading.Event(), threading.Event(), threading.Event()
    received, checked = threading.Event(), threading.Event()
    notices = []
    make_server = serving.make_server

    @site.get("/")
    def page():
        return "ready" if closed.is_set() else "still open"

    def tell(text):
        notices.append(text)
        opened.set()
        assert sent.wait(5)
        closed.set()

    def visit():
        connection = None
        try:
            assert opened.wait(5)
            connection = HTTPConnection("127.0.0.1", listener.server_port, timeout=5)
            connection.request("GET", "/")
            sent.set()
            assert connection.getresponse().read() == b"ready"
            received.set()
            assert checked.wait(5)
        finally:
            if connection is not None:
                connection.close()
            if listener is not None:
                listener.shutdown()

    def listen(*args, **kwargs):
        nonlocal listener
        listener = make_server(*args, **kwargs)
        return listener

    def drain():
        late = received.is_set()
        if late and not checked.is_set():
            ready.failed("Late failure.")
        original_drain()
        if late:
            checked.set()

    listener = None
    original_drain = ready.drain
    monkeypatch.setattr(ready, "drain", drain)
    monkeypatch.setattr(serving, "make_server", listen)
    monkeypatch.setattr(app, "_tell_user", tell)
    ready.failed("The browser opener failed.")
    with ThreadPoolExecutor(max_workers=1) as pool:
        client = pool.submit(visit)
        assert webapp._serve_owned(lambda port: site, "127.0.0.1", 0, "http", {}, ready) == 0
        client.result()
    assert len(notices) == 1
    assert notices[0].startswith(f"Close this message, then open {ready.url} manually.")


def test_missing_renderer_module_still_serves(start, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "src.ui.web.desktop_engine", None)
    assert start("--ui", "desktop")[1] > 0
