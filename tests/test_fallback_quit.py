"""Quit belongs to the signed-in browser of a local desktop fallback."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from test_web_close_path import isolated_auth  # noqa: F401
from werkzeug import serving

from src import app as launcher
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web import app as web
from src.ui.web.server_lifecycle import FallbackClose
from tests.workspace.test_dispatch import COMMANDS, bootstrap, sign_in

PATH = "/api/desktop-close/"
CONFIRM = {"confirm": "end-this-work"}
VERBS = ("request", "status", "when-safe", "dismiss", "end-now")


@pytest.fixture
def fallback(monkeypatch, request):
    devices = DeviceManager()
    monkeypatch.setattr(devices, "scan_ports", lambda: [])
    bus = EventBus()
    app, _ = web.create_app(devices, FlashEngine(), bus, TargetPool(bus), desktop_token="one-use",
                            host_shell_loopback=True, trusted_proxies=getattr(request, "param", ()))
    try:
        app.config.update(WORKSPACE_ENABLED=True, cc_runtime_cleanup=Mock())
        monkeypatch.setattr(web, "_build_web_runtime", lambda *a, **kw: (app, None, None))
        yield app
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def serve(**kw):
    return web.launch_web(None, None, None, None, desktop_token="one-use", port=0,
                          desktop_fallback=True, **kw)


def test_only_fallback_passes_the_intent_and_failed_open_keeps_terminal_advice(monkeypatch):
    launch_web = web.launch_web
    launch = Mock(return_value=0)
    monkeypatch.setattr(web, "launch_web", launch)
    monkeypatch.setattr(launcher, "has_display", lambda: False)
    for fallback in (False, True):
        assert launcher._launch_web(None, None, None, None, desktop_fallback=fallback) == 0
        assert launch.call_args.kwargs.get("desktop_fallback", False) is fallback
    assert "File" in launcher.EXIT_ADVICE and "Quit" in launcher.EXIT_ADVICE
    advice = launcher.LaunchReady(desktop_fallback=True).advice
    assert "Ctrl+C" in advice and "Quit" not in advice
    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "1")
    monkeypatch.setenv("CC_WEB_ALLOW_DEV_SERVER", "1")
    monkeypatch.setattr(serving, "make_server", Mock(side_effect=AssertionError))
    assert launch_web(None, None, None, None, host="0.0.0.0", desktop_fallback=True) == 2


def test_grant_is_live_local_and_separate_from_native_access(fallback, monkeypatch):
    app = fallback
    hold = app.extensions["cc_close_hold"]
    client, headers = sign_in(app)

    def menu(visitor, expected, **options):
        html = visitor.get("/reform?workspace=legacy", **options).text
        assert ("data-desktop-file" in html) == bool(expected)
        _, boot, _ = bootstrap(visitor, "/work/settings/preferences", **options)
        assert boot["host"] == "browser"
        assert bool(boot["capabilities"].get("canQuitFallback")) == bool(expected)
        result = visitor.get(COMMANDS, **options).json
        items = {c["id"] for c in result["commands"] if c["id"].startswith("window.")}
        assert items == expected
        assert not items.intersection(result["disabled"])
        return result["revision"]

    def denied(visitor, csrf, **options):
        menu(visitor, set(), **options)
        extra = options.pop("headers", {})
        for verb in VERBS:
            assert visitor.post(PATH + verb, headers={**csrf, **extra}, json=CONFIRM,
                                **options).status_code == 404
        assert not hold.status().requested and not hold.status().may_close

    def interrupt():
        assert not hold.has_window
        revision = menu(client, {"window.quit", "window.end"})
        other = client.get(COMMANDS, headers={"X-Forwarded-Host": "localhost"}).json
        assert other["revision"] != revision
        assert not any(c["id"].startswith("window.") for c in other["commands"])
        assert client.get(COMMANDS).json["revision"] == revision
        for verb in VERBS:
            assert client.post(PATH + verb, json=CONFIRM).status_code == 403
            assert app.test_client().post(PATH + verb, json={}).status_code == 401
        denied(client, headers, headers={"Forwarded": "for=127.0.0.1"})
        denied(client, headers, environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
        name = app.config["SESSION_COOKIE_NAME"]
        client.set_cookie(name, client.get_cookie(name).value, domain="remote.invalid")
        denied(client, headers, base_url="http://remote.invalid")
        manual = app.test_client()
        assert manual.get("/reform?workspace=legacy",
                          auth=("close-test", "synthetic-test-credential")).status_code == 200
        with manual.session_transaction() as session:
            csrf = {"X-CSRF-Token": session["csrf"]}
        denied(manual, csrf)
        with monkeypatch.context() as m:
            m.setattr(web.gate_api, "state", lambda: {"locked": True})
            assert menu(client, {"window.quit"}) != revision
            assert client.post(PATH + "end-now", headers=headers, json=CONFIRM).status_code == 403
            assert not hold.status().may_close
        menu(client, {"window.quit", "window.end"})
        app.extensions["cc_web_credentials"].rotate_generation()
        assert client.post(PATH + "request", headers=headers, json={}).status_code == 401
        assert client.get(COMMANDS).status_code == 401
        raise KeyboardInterrupt()

    listener = SimpleNamespace(server_port=45678, service_actions=lambda: None,
                               serve_forever=interrupt, server_close=Mock())
    monkeypatch.setattr(serving, "make_server", lambda *a, **kw: listener)
    with pytest.raises(KeyboardInterrupt):
        serve()
    listener.server_close.assert_called_once()
    assert not app.extensions["cc_fallback_close"].active


@pytest.mark.parametrize("fallback", [("127.0.0.1",)], indirect=True)
def test_a_configured_proxy_withholds_quit_even_without_forwarding_headers(fallback):
    fallback.extensions["cc_fallback_close"] = FallbackClose()
    client, headers = sign_in(fallback)
    assert "data-desktop-file" not in client.get("/reform?workspace=legacy").text
    bootstrap(client)
    assert not any(c["id"].startswith("window.") for c in client.get(COMMANDS).json["commands"])
    for verb in VERBS:
        assert client.post(PATH + verb, headers=headers, json=CONFIRM).status_code == 404
    assert not fallback.extensions["cc_close_hold"].status().may_close


def test_two_tabs_finish_their_replies_before_shutdown_and_a_failed_wait_can_retry(fallback):
    app = fallback
    owner = app.extensions["cc_fallback_close"] = FallbackClose()
    hold = app.extensions["cc_close_hold"]
    hold.on_fallback_safe(owner.safe.set)
    error = threading.Event()
    hold.on_error(error.set)
    hold._wait = Mock(side_effect=[TimeoutError("Still writing."), None])
    first, headers = sign_in(app)
    second = app.test_client()
    name = app.config["SESSION_COOKIE_NAME"]
    second.set_cookie(name, first.get_cookie(name).value)
    with first.post(PATH + "when-safe", headers=headers, json={}) as reply:
        assert reply.status_code == 200
        assert error.wait(5)
        assert not owner.take_shutdown()
        with second.post(PATH + "status", headers=headers, json={}) as status:
            assert status.json["error"] == "Still writing."
        with second.post(PATH + "when-safe", headers=headers, json={}) as retry:
            assert retry.status_code == 200
            assert owner.safe.wait(5)
            assert not owner.take_shutdown()
        assert not owner.take_shutdown()
    assert owner.take_shutdown()
    assert not owner.take_shutdown()
    assert first.post(PATH + "request", headers=headers, json={}).status_code == 404


@pytest.mark.parametrize("choice", ["request", "when-safe", "end-now"])
def test_shutdown_follows_the_last_answer_once(fallback, monkeypatch, choice):
    app = fallback
    hold = app.extensions["cc_close_hold"]
    bound = threading.Event()
    finished = threading.Event()
    events = []
    make = serving.make_server
    owner = threading.get_ident()
    ready = SimpleNamespace()

    def listen(*args, **kw):
        server = make(*args, **kw)
        ready.abort = server.shutdown

        def shutdown():
            events.append(("shutdown", threading.get_ident() == owner))
            ready.abort()

        server.shutdown = shutdown
        return server

    def serving_at(url):
        ready.port = urlsplit(url).port
        bound.set()

    ready.serving = serving_at
    monkeypatch.setattr(serving, "make_server", listen)

    on_close = app.response_class.call_on_close

    def record(response, callback):
        if web.request.path == PATH + choice:
            on_close(response, lambda: events.append(("response", choice)))
        return on_close(response, callback)

    monkeypatch.setattr(app.response_class, "call_on_close", record)

    def visit():
        assert bound.wait(15)
        headers = {}

        def ask(verb, data=None):
            conn = HTTPConnection("127.0.0.1", ready.port, timeout=10)
            try:
                conn.request("POST" if data is not None else "GET", verb,
                             json.dumps(data) if data is not None else None, headers)
                reply = conn.getresponse()
                result = reply.read()
                if "Set-Cookie" in reply.headers:
                    headers["Cookie"] = reply.headers["Set-Cookie"].split(";", 1)[0]
                return reply.status, result
            finally:
                conn.close()

        release = None
        try:
            assert ask("/desktop-auth?token=one-use")[0] == 302
            cookie = headers["Cookie"].split("=", 1)[1]
            session = app.session_interface.get_signing_serializer(app).loads(cookie)
            headers.update({"X-CSRF-Token": session["csrf"], "Content-Type": "application/json"})
            assert "data-desktop-file" in ask("/reform?workspace=legacy")[1].decode()
            assert not hold.has_window and not events
            if choice != "request":
                release = app.extensions["cc_runtime_work"].reserve(
                    "flash", must_finish=True, kind="flash", target="board")
                for _ in range(2):
                    assert json.loads(ask(PATH + "request", {})[1])["requested"]
                assert not json.loads(ask(PATH + "dismiss", {})[1])["requested"]
                assert ask(PATH + "end-now", {})[0] == 400
                assert not hold.status().may_close
            code, body = ask(PATH + choice, CONFIRM if choice == "end-now" else {})
            assert code == 200
            assert json.loads(body)["waiting" if choice == "when-safe" else "may_close"]
            if release:
                release()
                release = None
            assert finished.wait(15), "the loop kept serving after Quit"
        finally:
            if release:
                release()
            if not finished.is_set():
                ready.abort()

    with ThreadPoolExecutor(max_workers=1) as pool:
        visitor = pool.submit(visit)
        try:
            assert serve(ready=ready) == 0
        finally:
            finished.set()
        visitor.result()
    assert events[-2:] == [("response", choice), ("shutdown", False)]
    assert sum(name == "shutdown" for name, _ in events) == 1
    app.config["cc_runtime_cleanup"].close.assert_called_once()
