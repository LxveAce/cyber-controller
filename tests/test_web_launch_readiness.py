"""The launcher builds the app for the port the listener actually bound. Readiness comes from
the first server loop iteration. Doubles keep these tests off the network and desktop."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import werkzeug.serving

from src import app as launcher
from src.ui.web import app as webapp
from src.ui.web.server_lifecycle import DesktopCleanupError


class FakeServer:
    def __init__(self, port=54321, iterations=1, serve_error=None, close_error=None, events=None):
        self.server_port = port
        self._iterations, self._serve_error, self._close_error = iterations, serve_error, close_error
        self._events = events if events is not None else []
        self.app = None
        self.serve_calls = self.closed = 0
        self.service_actions = lambda: None   # _serve_owned wraps this instance attribute

    def serve_forever(self):
        self.serve_calls += 1
        for _ in range(self._iterations):
            self.service_actions()
        if self._serve_error is not None:
            raise self._serve_error

    def server_close(self):
        self.closed += 1
        self._events.append("listener closed")
        if self._close_error is not None:
            raise self._close_error


class Ready:
    def __init__(self):
        self.urls = []

    def serving(self, url):
        self.urls.append(url)


class Runtime:
    """Stands in for the app's runtime cleanup owner."""

    def __init__(self, events=None):
        self.closed = 0
        self._events = events if events is not None else []

    def close(self):
        self.closed += 1
        self._events.append("runtime closed")


class Build:
    """The app factory the launcher passes down. Records the port it was asked to build for."""

    def __init__(self, runtime=None, error=None):
        self.runtime = runtime or Runtime()
        self.ports, self._error = [], error
        self.app = SimpleNamespace(config={"cc_runtime_cleanup": self.runtime})

    def __call__(self, port):
        self.ports.append(port)
        if self._error is not None:
            raise self._error
        return self.app


@pytest.fixture
def env(monkeypatch):
    for name in ("CC_WEB_CERT", "CC_WEB_KEY", "CC_WEB_ALLOW_DEV_SERVER", "CC_WEB_ALLOW_LAN"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _make(monkeypatch, server, seen):
    def fake_make_server(host, port, app, **kw):
        seen.append((host, port, app, kw))
        if isinstance(server, BaseException):
            raise server
        return server
    monkeypatch.setattr(werkzeug.serving, "make_server", fake_make_server)


def test_ready_signals_derived_url_once_from_first_service_actions(env):
    server, seen, ready, build = FakeServer(port=54321, iterations=3), [], Ready(), Build()
    _make(env, server, seen)
    rc = webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=ready)
    assert rc == 0
    assert seen[0][0:2] == ("127.0.0.1", 5000) and seen[0][3]["threaded"] is True
    assert seen[0][3]["ssl_context"] is None
    assert ready.urls == ["http://127.0.0.1:54321"], "signalled once, with the real bound port"
    assert server.app is build.app, "the listener serves the app that was built for it"
    assert server.closed == 1 and build.runtime.closed == 1


@pytest.mark.parametrize("route, suppress", [
    ("/", True), ("/desktop-auth", True), ("/status", False), ("/missing", False),
])
def test_a_queued_warning_is_rechecked_when_the_first_response_arrives(env, route, suppress):
    from flask import Flask, redirect

    site = Flask(__name__)
    site.after_request(webapp.note_page)
    site.config["cc_runtime_cleanup"] = Runtime()
    site.add_url_rule("/", "home", lambda: "workspace")
    site.add_url_rule("/desktop-auth", "desktop_auth", lambda: redirect("/"))
    site.add_url_rule("/status", "status", lambda: {"ready": True})
    ready = launcher.LaunchReady()
    notices = []
    env.setattr(launcher, "_tell_user", notices.append)
    server = FakeServer(iterations=1)
    _make(env, server, [])

    def first_response():
        ready.failed("No browser opener was found.")
        site.test_client().get(route)

    server.service_actions = first_response
    assert webapp._serve_owned(lambda port: site, "127.0.0.1", 0, "http", {}, ready) == 0
    assert len(notices) == (0 if suppress else 1)


def test_app_is_built_for_the_port_that_was_bound(env):
    server, build = FakeServer(port=54321), Build()
    _make(env, server, [])
    webapp._serve_web_runtime(build, "127.0.0.1", 0, True, ready=Ready())
    assert build.ports == [54321], "port 0 asks the OS for a port, and the app is told which"


def test_no_ready_still_serves_through_the_owned_listener(env):
    server, seen, build = FakeServer(), [], Build()
    _make(env, server, seen)
    rc = webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=None)
    assert rc == 0 and len(seen) == 1 and server.serve_calls == 1
    assert server.closed == 1 and build.runtime.closed == 1


def test_listener_closes_before_the_runtime(env):
    events = []
    server, build = FakeServer(events=events), Build(runtime=Runtime(events))
    _make(env, server, [])
    webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=Ready())
    assert events == ["listener closed", "runtime closed"]


def test_bind_failure_never_signals_and_builds_nothing(env):
    seen, ready, build = [], Ready(), Build()
    _make(env, OSError("address in use"), seen)
    with pytest.raises(OSError):
        webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=ready)
    assert ready.urls == [], "a bind failure raises before any serving loop, so readiness never fires"
    assert build.ports == [], "no app is built for a listener that does not exist"


def test_werkzeug_bind_exit_becomes_an_error_that_names_the_address(env):
    """Werkzeug reports a failed bind on stderr and exits the process. The launcher needs an
    error it can log and show, so the exit is turned into one."""
    build = Build()
    _make(env, SystemExit(1), [])
    with pytest.raises(OSError) as raised:
        webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=Ready())
    assert "127.0.0.1" in str(raised.value) and "5000" in str(raised.value)
    assert build.ports == []


def test_build_failure_closes_the_listener_and_propagates(env):
    server, build = FakeServer(), Build(error=RuntimeError("app build failed"))
    _make(env, server, [])
    with pytest.raises(RuntimeError, match="app build failed"):
        webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=Ready())
    assert server.closed == 1 and server.serve_calls == 0
    assert build.runtime.closed == 0, "the factory rolls its own partial work back"


def test_serve_failure_closes_listener_and_preserves_primary(env):
    server, ready, build = FakeServer(serve_error=RuntimeError("serving died")), Ready(), Build()
    _make(env, server, [])
    with pytest.raises(RuntimeError, match="serving died"):
        webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=ready)
    assert server.closed == 1, "the listener is closed on a serving failure"
    assert build.runtime.closed == 1, "and so is the runtime"
    assert ready.urls == ["http://127.0.0.1:54321"], "the first iteration still signalled before the failure"


def test_close_failure_keeps_the_serving_failure_as_its_cause(env):
    """When serving fails and the listener then fails to close, the caller gets one error that
    says cleanup is unfinished, names the listener it can retry, and still carries both
    failures: the serving error as the cause, the close error among the secondary ones."""
    primary, close_error = RuntimeError("primary"), RuntimeError("close boom")
    server, build = FakeServer(serve_error=primary, close_error=close_error), Build()
    _make(env, server, [])
    with pytest.raises(DesktopCleanupError) as raised:
        webapp._serve_web_runtime(build, "127.0.0.1", 5000, True, ready=Ready())
    assert server.closed == 1, "close was attempted once"
    assert raised.value.__cause__ is primary, "the serving failure is not lost"
    assert raised.value.cleanup_owner is not None, "the unclosed listener can be retried"
    (listener_failure,) = raised.value.secondary_errors
    assert listener_failure.__cause__ is close_error
    assert build.runtime.closed == 1, "the runtime is still closed after the listener failed"


def test_tls_maps_to_ssl_context_and_https_url(env):
    env.setenv("CC_WEB_CERT", "/tmp/cert.pem")
    env.setenv("CC_WEB_KEY", "/tmp/key.pem")
    server, seen, ready = FakeServer(port=8443), [], Ready()
    _make(env, server, seen)
    webapp._serve_web_runtime(Build(), "127.0.0.1", 5000, True, ready=ready)
    assert seen[0][3]["ssl_context"] == ("/tmp/cert.pem", "/tmp/key.pem")
    assert ready.urls == ["https://127.0.0.1:8443"], "scheme is https and the URL uses the real port"


def test_network_bind_is_refused_before_anything_is_bound_or_built(env):
    seen, build = [], Build()
    _make(env, FakeServer(), seen)
    assert webapp._serve_web_runtime(build, "0.0.0.0", 5000, False, ready=Ready()) == 3
    assert seen == [] and build.ports == []


def test_network_bind_serves_once_the_operator_accepts_the_dev_server(env):
    env.setenv("CC_WEB_ALLOW_DEV_SERVER", "1")
    server, ready = FakeServer(port=5000), Ready()
    _make(env, server, [])
    assert webapp._serve_web_runtime(Build(), "0.0.0.0", 5000, False, ready=ready) == 0
    assert ready.urls == ["http://127.0.0.1:5000"]


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", "http://127.0.0.1:7000"),
    ("0.0.0.0", "http://127.0.0.1:7000"),
    ("", "http://127.0.0.1:7000"),
    ("::", "http://[::1]:7000"),
    ("fe80::1", "http://[fe80::1]:7000"),
    ("example.local", "http://example.local:7000"),
])
def test_ready_url_display_host(host, expected):
    assert webapp._ready_url("http", host, 7000) == expected


@pytest.fixture
def launched(env, monkeypatch):
    """Run launch_web with a listener double on an OS-chosen port. Returns what the app factory
    was given."""
    import src.core.cross_comm_hub as hub_module

    given = {}
    monkeypatch.setattr(hub_module, "CrossCommHub", lambda *_, **__: SimpleNamespace(
        captures=object(), router=object(), sensing=object(),
        initialize=lambda **_k: None, fence=lambda: None, close=lambda: None,
        in_callback=lambda: False))

    def create_app(*_args, **kwargs):
        given.update(kwargs)
        app = SimpleNamespace(config={}, extensions={
            "cc_begin_close": lambda: None, "cc_finish_close": lambda: None})
        return app, SimpleNamespace()

    monkeypatch.setattr(webapp, "create_app", create_app)

    def run(port, bound):
        _make(monkeypatch, FakeServer(port=bound), [])
        flash_engine = SimpleNamespace(is_port_busy=lambda _port: False)
        rc = webapp.launch_web(object(), flash_engine, object(), object(), port=port,
                               ready=Ready())
        return rc, given

    return run


def test_port_zero_allows_the_origins_of_the_port_actually_bound(launched):
    rc, given = launched(0, 54321)
    assert rc == 0
    assert "http://127.0.0.1:54321" in given["allowed_origins"]
    assert "http://localhost:54321" in given["allowed_origins"]
    assert not [origin for origin in given["allowed_origins"] if origin.endswith(":0")]


def test_fixed_port_still_allows_its_own_origins(launched):
    _rc, given = launched(5000, 5000)
    assert "http://127.0.0.1:5000" in given["allowed_origins"]
