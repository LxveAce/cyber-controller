"""Registration errors belong to the decorator or the factory, before serving."""

import ast
import re
import sys
from collections import Counter
from functools import wraps
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from flask import Blueprint, Flask
from flask.templating import _default_template_ctx_processor
from flask_socketio import Namespace
from jinja2 import DictLoader
from werkzeug.routing import Rule

from src import app as launcher
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.lifecycle import CallbackScope
from src.ui.web import app as webapp
from src.ui.web import desktop
from src.ui.web.door import (
    HOOKS,
    IN_PLACE,
    Ends,
    Farewell,
    Handshake,
    Made,
    Public,
    SetupOver,
    SignedIn,
    Undeclared,
    WebApp,
)
from src.ui.web.field_wiring import admitted_on_arrival
from src.ui.web.sockets import Sockets
from tests.support.web_app import added
from tests.test_desktop_runtime_lifecycle import environment
from tests.test_web_launch_readiness import FakeServer, _make
from tests.webview_double import fake_webview


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def tides():
    return "high"


def ebb(words):
    """What an event of these tests does while the access gate is locked."""


@pytest.fixture
def pair():
    app = WebApp(__name__)
    sockets = Sockets(app, signed_in=lambda: False, running=CallbackScope(),
                      shut=lambda: None, async_mode="threading")
    assert sockets.on("follow", SignedIn(), shut=ebb)(tides) is tides
    return app, sockets


@pytest.mark.parametrize("kind, reason", [(Public, "why"), (Ends, "what")])
def test_a_reason_cannot_be_blank(kind, reason):
    with pytest.raises(Undeclared, match=reason):
        kind(" \t")


@pytest.mark.parametrize("name, access, options, reason", [
    ("extra", None, {}, "access declaration"),
    ("extra", SignedIn, {}, "access declaration"),
    ("extra", Public("test"), {}, "access declaration"),
    ("extra", SignedIn(), {"namespace": "/side"}, "default namespace"),
    ("follow", SignedIn(), {}, "already registered"),
    ("*", SignedIn(), {}, "wildcard"),
    ("connect", SignedIn(), {}, "connect with Handshake"),
    ("extra", Handshake(), {}, "connect with Handshake"),
    ("disconnect", Ends("watch"), {}, "disconnect with Farewell"),
    ("extra", Farewell(), {}, "disconnect with Farewell"),
    ("extra", Ends("watch"), {"lapsed": False}, "lapsed or admits"),
    ("extra", Ends("watch"), {"admits": tides}, "lapsed or admits"),
    ("extra", Ends("watch"), {"shut": ebb}, "lapsed or admits or shut"),
    ("extra", SignedIn(), {}, "either shut=.* or a reason in EVENTS_GO_ON"),
    ("send_command", SignedIn(), {"shut": ebb}, "either shut=.* or a reason in EVENTS_GO_ON"),
])
def test_refused_at_decoration(pair, name, access, options, reason):
    _, sockets = pair
    decorate = sockets.on(name, access, **options)
    with pytest.raises(Undeclared, match=reason) as caught:
        decorate(tides)
    assert f"Event {name}: tides (" in str(caught.value)
    assert "test_every_route_is_declared.py:" in str(caught.value)


@pytest.mark.parametrize("style", ["event", "on_event", "on"])
def test_library_shortcuts_require_a_declaration(pair, style):
    _, sockets = pair
    with pytest.raises(Undeclared, match="tides .*access declaration"):
        if style == "event":
            sockets.event(tides)
        elif style == "on_event":
            sockets.on_event("tides", tides)
        else:
            sockets.on("tides")(tides)


@pytest.mark.parametrize("plant, reason", [
    ("new", "Event new"), ("follow", "Event follow"), ("missing", "Event follow"),
    ("namespace", "namespace handlers"), ("second", "default namespace"),
])
def test_registered_events_checked_at_end(pair, plant, reason):
    app, sockets = pair
    if plant == "namespace":
        sockets.on_namespace(Namespace("/side"))
    elif plant == "second":
        sockets.server.on("extra", tides, namespace="/side")
    elif plant == "missing":
        sockets.server.handlers["/"].pop("follow")
    else:
        sockets.server.on(plant, tides)
    with pytest.raises(Undeclared, match=reason):
        app.end_setup(sockets)


def test_late_event_before_first_request(pair):
    app, sockets = pair
    app.end_setup(sockets)
    assert not app._got_first_request
    with pytest.raises(SetupOver, match="event extra.*create_app in src/ui/web/app.py"):
        sockets.on("extra", SignedIn(), shut=ebb)(tides)


@pytest.mark.parametrize("way", ["route", "add_url_rule", "endpoint", "blueprint", "above", "wrapper",
                                  "token alone", "token first", "static replacement"])
def test_missing_access_at_end(pair, way):
    app, sockets = pair
    if way == "route":
        app.route("/tides")(tides)
    elif way == "add_url_rule":
        app.add_url_rule("/tides", view_func=tides)
    elif way == "endpoint":
        app.add_url_rule("/tides", "tides")
        app.endpoint("tides")(tides)
    elif way == "blueprint":
        bp = Blueprint("sea", __name__)
        bp.get("/tides")(tides)
        app.register_blueprint(bp)
    elif way == "above":
        app.route("/tides")(tides)
        app.guarded(wraps(tides)(lambda: tides()), Made(SignedIn()))
    elif way == "static replacement":
        app.view_functions["static"] = tides
    else:
        if way != "token alone":
            app.guarded(tides, Made(SignedIn()))
        outer = wraps(tides)(lambda: tides())
        if way != "wrapper":
            app.asks_token(outer, "header")
        app.get("/tides")(outer)
    route = "/static/<path:filename>" if way == "static replacement" else "/tides"
    with pytest.raises(Undeclared, match="does not say who.*@requires_auth.*@requires_csrf.*@app.public") as err:
        app.end_setup(sockets)
    assert f"GET {route}: tides (" in str(err.value)
    assert f"test_every_route_is_declared.py:{tides.__code__.co_firstlineno}" in str(err.value)


@pytest.mark.parametrize("way, message", [
    ("missing", "GET /tides has no view for tides"),
    ("orphan", "tides: .*has no rule"),
    ("any", "ANY /tides: .*explicit methods"),
    ("post", "POST /refresh: .*needs @requires_csrf"),
    ("public", "POST /tides: .*cannot be public"),
])
def test_rules_checked_in_both_directions(pair, way, message):
    app, sockets = pair
    if way == "missing":
        app.add_url_rule("/tides", "tides")
    elif way == "orphan":
        app.endpoint("tides")(app.public("test")(tides))
    elif way == "public":
        token = app.asks_token(tides, "header")
        app.post("/tides")(app.guarded(token, Made(Public("test"), app.token_of(token))))
    else:
        app.get("/tides")(app.guarded(tides, Made(SignedIn())))
        app.url_map.add(Rule("/tides" if way == "any" else "/refresh", endpoint="tides",
                             methods=None if way == "any" else ["POST"]))
    with pytest.raises(Undeclared, match=message):
        app.end_setup(sockets)


def test_explicit_wrappers_require_real_guards(pair):
    app, _ = pair
    with pytest.raises(Undeclared, match="tides .*@requires_csrf"):
        app.token_inside(tides)
    with pytest.raises(Undeclared, match="tides .*@requires_auth"):
        app.around(lambda f: f)(app.asks_token(tides, "header"))


@pytest.mark.parametrize("kind", [
    "before_request_funcs", "after_request_funcs", "teardown_request_funcs",
    "url_default_functions", "url_value_preprocessors", "template_context_processors",
    "error_handler_spec", "teardown_appcontext_funcs", "url_build_error_handlers",
])
def test_unknown_hook_in_any_scope(pair, kind):
    app, sockets = pair
    table = getattr(app, kind)
    if isinstance(table, list):
        table.append(tides)
    elif kind == "error_handler_spec":
        table["sea"][400][ValueError] = tides
    else:
        table["sea"].append(tides)
    with pytest.raises(Undeclared, match=f"tides .*HOOKS.*{kind}.*most=1"):
        app.end_setup(sockets)


@pytest.mark.parametrize("extra", [False, True])
def test_flask_constructor_defaults(monkeypatch, request, extra):
    if extra:
        initialize = Flask.__init__

        def with_default(self, *args, **kwargs):
            initialize(self, *args, **kwargs)
            self.extra_default = "set by Flask"

        monkeypatch.setattr(Flask, "extra_default", None, raising=False)
        monkeypatch.setattr(Flask, "__init__", with_default)

    app, sockets = request.getfixturevalue("pair")
    app.end_setup(sockets)


@pytest.mark.parametrize("replace", [False, True])
def test_jinja_loader_is_not_a_constructor_default(pair, replace):
    app, sockets = pair
    app.jinja_loader
    if replace:
        app.jinja_loader = DictLoader({})
    with pytest.raises(Undeclared, match="jinja_loader: .*IN_PLACE"):
        app.end_setup(sockets)


@pytest.mark.parametrize("name", [
    "dispatch_request", "full_dispatch_request", "session_interface", "handle_user_exception",
])
def test_request_replacement_is_refused(pair, name):
    app, sockets = pair
    setattr(app, name, tides)
    with pytest.raises(Undeclared, match=f"{name}: .*IN_PLACE"):
        app.end_setup(sockets)


@pytest.mark.parametrize("way, message", [
    ("logger", "log_exception: .*IN_PLACE"),
    ("outside", "outer wsgi_app"), ("inside", "inner wsgi_app"),
    ("other app", "inner wsgi_app"), ("twice", "inner wsgi_app"),
])
def test_what_handles_the_request(pair, way, message):
    app, sockets = pair
    if way == "logger":
        app.log_exception = tides
    elif way == "outside":
        app.wsgi_app = tides
    elif way == "inside":
        app.wsgi_app.wsgi_app = app.dispatch_request
    elif way == "other app":
        app.wsgi_app.wsgi_app = Flask("other").wsgi_app
    else:
        sockets.init_app(app, async_mode="threading")
    with pytest.raises(Undeclared, match=message):
        app.end_setup(sockets)


@pytest.mark.parametrize("kind", ["route", "register_blueprint", "before_request"])
def test_setup_ends_before_first_request(pair, kind):
    app, sockets = pair
    app.end_setup(sockets)
    assert not app._got_first_request
    with pytest.raises(SetupOver, match=kind + ".*create_app in src/ui/web/app.py"):
        if kind == "route":
            app.route("/tides")(app.guarded(tides, Made(SignedIn())))
        elif kind == "register_blueprint":
            app.register_blueprint(Blueprint("sea", __name__))
        else:
            app.before_request(tides)


def test_delayed_endpoint_and_later_swap(pair):
    app, sockets = pair
    app.add_url_rule("/tides", "tides")
    app.endpoint("tides")(app.public("the tide is public")(tides))
    app.end_setup(sockets)
    app.view_functions["tides"] = lambda: "low"
    assert next(row for row in app.access() if row.endpoint == "tides").access is None
    assert app.test_client().get("/tides").data == b"low"


@pytest.fixture
def ordinary(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    bus, dm = EventBus(), DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [])
    app, sockets = webapp.create_app(dm, FlashEngine(), bus, TargetPool(bus), host_shell_loopback=True)
    try:
        yield app, sockets
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_the_hooks_and_replacements_are_exact(ordinary):
    app, sockets = ordinary
    app.logger
    defaults = vars(Flask(__name__)).keys() & set(dir(Flask))
    assert set(IN_PLACE) == {"name", "jinja_env", "logger", "wsgi_app", "log_exception"}
    assert vars(app).keys() & set(dir(type(app))) == defaults | IN_PLACE.keys()
    assert sockets.declared == {
        "connect": Handshake(), "disconnect": Farewell(),
        "subscribe_serial": SignedIn(), "send_command": SignedIn(),
        "unsubscribe_serial": Ends("following a board's lines"),
        "host_shell_open": SignedIn(), "host_shell_input": SignedIn(),
        "host_shell_resize": SignedIn(), "host_shell_close": Ends("this socket's own terminal"),
        "watch_workspace_status": SignedIn(),
    }
    counts = Counter()
    for kind in {row.kind for row in HOOKS}:
        table = getattr(app, kind)
        scopes = table.values() if isinstance(table, dict) else [table]
        for functions in scopes:
            if kind == "error_handler_spec":
                functions = [f for codes in functions.values() for f in codes.values()]
            for fn in functions:
                if fn is not _default_template_ctx_processor:
                    counts[kind, fn.__module__, fn.__qualname__] += 1
    assert counts == {row[:3]: row.most for row in HOOKS}
    assert len(counts) == len(HOOKS)
    app.url_value_preprocessors["other"].append(app.url_value_preprocessors[None][0])
    with pytest.raises(Undeclared, match="url_value_preprocessors.*admit.*most=2"):
        app.end_setup(sockets)


def test_one_hook_serves_every_arrival(pair):
    app, sockets = pair
    seen = []

    @app.route("/tides/<int:day>")
    @app.public("the tide is public")
    def tide(day, *, moon, wind=None):
        seen.append((day, moon, wind))
        return "low"

    @app.route("/sea")
    @app.public("the sea is public")
    def sea(*, moon="none"):
        seen.append(moon)
        return "calm"

    admitted_on_arrival(app, "tide", "moon", lambda: "full")
    admitted_on_arrival(app, "tide", "wind", lambda: "north")
    assert len(app.url_value_preprocessors[None]) == 1
    app.end_setup(sockets)
    client = app.test_client()
    assert client.get("/tides/3").data == b"low" and client.get("/sea").data == b"calm"
    assert client.get("/nowhere").status_code == 404
    assert seen == [(3, "full", "north"), "none"]
    with pytest.raises(SetupOver, match="admitted_on_arrival.*create_app in src/ui/web/app.py"):
        admitted_on_arrival(app, "sea", "moon", lambda: "new")
    client.get("/sea")
    assert seen[-1] == "none"


def test_the_examples_run_with_their_declared_access():
    def register(app, sockets):
        guards = app.extensions["cc_field"]
        app.post("/api/tides/refresh")(guards.requires_auth(guards.requires_csrf(tides)))
        app.get("/tides.webmanifest")(app.public("read before sign-in")(lambda: "manifest"))
        sockets.on("tides_follow", SignedIn(), lapsed={"following": False}, shut=ebb)(tides)

    bus = EventBus()
    with added(register):
        app, sockets = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    try:
        client = app.test_client()
        assert client.post("/api/tides/refresh").status_code == 401
        assert client.get("/tides.webmanifest").data == b"manifest"
        creds = app.extensions["cc_web_credentials"]
        with client.session_transaction() as session:
            session.update(authenticated=True, user="admin", csrf="test-token", cred_gen=creds.generation)
        assert client.post("/api/tides/refresh").status_code == 403
        assert client.post("/api/tides/refresh", headers={"X-CSRF-Token": "test-token"}).data == b"high"
        page = sockets.test_client(app, flask_test_client=client, auth={"csrf": "test-token"})
        assert page.emit("tides_follow", callback=True) == "high"
        creds.rotate_generation()
        assert page.emit("tides_follow", callback=True) == {"following": False}
        page.disconnect()
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_first_page_in_the_window(monkeypatch):
    served = []
    original = webapp.create_desktop_server

    def build(*args, **kwargs):
        server = original(*args, **kwargs)
        served.append(server)
        return server

    def render():
        site = served[0].app
        assert "cc_page_served" not in site.extensions
        assert site.after_request_funcs[None].count(webapp.note_page) == 1
        url = urlsplit(view.windows[0][1])
        browser = site.test_client()
        response = browser.get(url.path + "?" + url.query, follow_redirects=True)
        assert response.status_code == 200 and response.mimetype == "text/html"

    view = fake_webview(start=render)
    monkeypatch.setitem(sys.modules, "webview", view)
    monkeypatch.setattr(webapp, "create_desktop_server", build)
    dm, engine, bus, pool, _ = environment()
    monkeypatch.setattr(dm, "scan_ports", lambda: [])
    assert desktop.launch_desktop(dm, engine, bus, pool) == 0
    assert len(view.windows) == len(view.starts) == len(served) == 1


def test_first_page_in_browser_fallback(monkeypatch):
    listener = FakeServer()
    _make(monkeypatch, listener, [])
    first = Mock()
    opened = []

    def open_when_ready(ready, host, port, sign_in):
        ready.page_served = first
        opened.append((ready, sign_in))

    def serve():
        listener.service_actions()
        (ready, path), = opened
        assert ready.event.is_set()
        first.set.assert_not_called()
        browser = listener.app.test_client()
        response = browser.get(path)
        assert response.status_code == 302
        first.set.assert_called_once_with()
        first.reset_mock()
        page = browser.get(response.location)
        assert page.status_code == 200 and page.mimetype == "text/html"
        first.set.assert_called_once_with()

    listener.serve_forever = serve
    find_spec = launcher.importlib.util.find_spec
    monkeypatch.setattr(launcher.importlib.util, "find_spec",
                        lambda name: None if name in {"webview", "PyQt5"} else find_spec(name))
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)
    monkeypatch.setattr(launcher, "has_display", lambda: True)
    monkeypatch.setattr(launcher, "_tell_user", Mock())
    monkeypatch.setattr(launcher, "_open_browser_when_ready", open_when_ready)
    dm, engine, bus, pool, _ = environment()
    monkeypatch.setattr(dm, "scan_ports", lambda: [])
    assert launcher._launch_desktop(dm, engine, bus, pool) == 0
    assert len(opened) == 1


def test_static_responses_match_the_shipped_files(ordinary):
    app, _ = ordinary
    client = app.test_client()
    reference = Flask(__name__, static_folder=app.static_folder).test_client()
    for method, path in [("GET", "/static/aircraft.css"), ("GET", "/static/absent.file"),
                         ("POST", "/static/aircraft.css")]:
        with client.open(path, method=method) as answer, reference.open(path, method=method) as base:
            assert (answer.status_code, answer.data) == (base.status_code, base.data)
            expected = dict(base.headers)
            expected.update({
                "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
                "Content-Security-Policy": (
                    "default-src 'self'; script-src 'self' 'nonce-...'; style-src 'self' 'unsafe-inline'; "
                    "connect-src 'self' ws: wss:; img-src 'self' data:; object-src 'none'; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
            })
            actual = dict(answer.headers)
            for headers in (actual, expected):
                for key in ("Date", "Set-Cookie"):
                    headers.pop(key, None)
            key = "Content-Security-Policy"
            actual[key] = re.sub("'nonce-[^']+'", "'nonce-...'", actual[key])
            if method == "POST":
                expected["Vary"] = "Cookie"
            assert actual == expected


TABLES = {
    "view_functions", "url_map", "before_request_funcs", "after_request_funcs",
    "teardown_request_funcs", "template_context_processors", "url_default_functions",
    "url_value_preprocessors", "error_handler_spec", "teardown_appcontext_funcs",
    "url_build_error_handlers", "wsgi_app", "session_interface", "dispatch_request",
}
SIGNALS = {
    "appcontext_pushed", "appcontext_popped", "appcontext_tearing_down", "before_render_template",
    "got_request_exception", "message_flashed", "request_finished", "request_started",
    "request_tearing_down", "template_rendered",
}


def registrations(source):
    """Direct assignments and calls, including subscripts. No dynamic lookup or alias tracing."""
    tree = ast.parse(source)
    allowed = {child for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Sockets"
               for method in node.body if isinstance(method, ast.FunctionDef) and method.name == "on"
               for child in ast.walk(method)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "attr", getattr(fn, "id", ""))
            if name in {"Flask", "around", "token_inside"}:
                yield name
            if not isinstance(fn, ast.Attribute):
                continue
            receiver = getattr(fn.value, "attr", getattr(fn.value, "id", ""))
            if name in {"on", "event", "register_namespace"} and receiver.split(".")[-1] == "server":
                yield "server." + name
            if name in {"connect", "connect_via"} and receiver.split(".")[-1] in SIGNALS:
                yield receiver + "." + name + "(" + ast.unparse(node.args[0]) + ")"
            if name not in {"add", "append", "extend", "insert", "pop", "clear", "remove", "update",
                            "setdefault", "__setitem__", "__delitem__", "add_rule", "discard"}:
                continue
            target = fn.value
        elif isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
            target = node
        else:
            continue
        while isinstance(target, (ast.Subscript, ast.Attribute, ast.Call)):
            if isinstance(target, ast.Call):
                target = target.func
                continue
            if isinstance(target, ast.Attribute):
                if target.attr in TABLES:
                    yield target.attr
                if target.attr == "handlers" and ast.unparse(target.value).split(".")[-1] == "server":
                    yield "Sockets.on" if node in allowed else "server.handlers"
            target = target.value


def test_direct_registrations_in_source():
    root = Path(webapp.__file__).parents[2]
    found = Counter((path.relative_to(root).as_posix(), use)
                    for path in root.rglob("*.py") for use in registrations(path.read_bytes()))
    assert found == {
        ("ui/packaged_smoke.py", "Flask"): 1,
        ("ui/web/map_trail_api.py", "token_inside"): 1,
        ("ui/web/firmware_files_api.py", "around"): 1,
        ("ui/web/workspace/kit/staging.py", "around"): 1,
        ("ui/web/activity_api.py", "appcontext_pushed.connect(observer.context_pushed)"): 1,
        ("ui/web/sockets.py", "Sockets.on"): 1,
    }


@pytest.mark.parametrize("example", [
    *(f"app.{field} = replacement" for field in sorted(TABLES)),
    "app.url_map.add(rule)", "app.view_functions['x'] = view",
    "app.before_request_funcs[None].append(fn)",
    "sockets.server.handlers['/']['x'] = fn", "server.handlers.clear()",
    "server.on('x', fn)", "server.event(fn)", "server.register_namespace(ns)",
    "request_started.connect(fn)", "appcontext_pushed.connect(fn)", "request_finished.connect(fn)",
    "app.around(wrapper)", "app.token_inside(helper)", "Flask('extra')",
])
def test_direct_registration_would_be_seen(example):
    assert len(list(registrations(example))) == 1
