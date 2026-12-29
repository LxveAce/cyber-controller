"""Compare the access record with Flask and Socket.IO without dispatching a view."""

import re
import subprocess
import warnings
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from functools import partial, wraps
from inspect import unwrap
from pathlib import Path
from uuid import UUID

import pytest

pytest.importorskip("flask")

from flask import request
from flask_socketio import Namespace

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.storage import paths
from src.security import audit_trail, physical_key, vault, web_lockout
from src.ui.web.app import create_app
from src.ui.web.door import Ends, SignedIn, Undeclared
from tests.support.gate_home import GateHome
from tests.support.web_app import added
from tests.support.web_rows import Seen, recorded, seen

RECORD = Path(__file__).with_name("web_access.tsv")
UPDATE = "If intended, change that line in web_access.tsv in the same commit."


def _paths():
    return (Path.home(), paths.root(), paths.file("settings"),
            paths.root(), paths.file("web-auth"), paths.file("web-secret"),
            physical_key._config_path(), web_lockout._path(), vault._dir(), audit_trail.default_path())


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch, data_root):
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    home = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-only-password")
    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "0")
    assert physical_key._config_path() == home.gate_file
    for path in _paths():
        assert path.resolve().is_relative_to(tmp_path.resolve()), path

    def no_process(*args, **kwargs):
        pytest.fail("Reading the web access record started a process")

    monkeypatch.setattr(subprocess.Popen, "__init__", no_process)


def test_app_writes_stay_under_the_test_home(tmp_path):
    for path in (*_paths(), audit_trail.app_trail().path):
        assert path.resolve().is_relative_to(tmp_path.resolve()), path


@pytest.fixture
def server(_isolated, monkeypatch, request):
    with _server(monkeypatch, getattr(request, "param", True)) as made:
        yield made


@contextmanager
def _server(monkeypatch, shell):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", str(int(shell)))
    bus = EventBus()
    app, sockets = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                              audit=audit_trail.app_trail(), host_shell_loopback=shell)
    app.config["WORKSPACE_ENABLED"] = True
    try:
        app.extensions["cc_begin_close"]()
        yield app, sockets, shell
    finally:
        app.extensions["cc_finish_close"]()


def _goes_on(app, route):
    # Exercise the shutdown hook even on a new route. Never dispatch its view.
    path = re.sub(r"<uuid:[^>]+>", str(UUID(int=1)), route.rule)
    path = re.sub(r"<[^>]+>", "1", path)
    with app.test_request_context(path, method=route.methods):
        assert (request.url_rule is not None and request.url_rule.rule == route.rule
                and request.endpoint == route.endpoint), (
            f"{route.methods} {route.rule}: {path} did not match {route.endpoint}. "
            "Check the sample path in tests/test_web_access.py.")
        answer = app.preprocess_request()
        if answer is None:
            return True
        response = app.make_response(answer)
        assert response.status_code == 503, (
            f"{route.methods} {route.rule} while closing returned {response.status}, expected 503. "
            "Check the request hooks and the closing policy in web_access.tsv.")
        return False


def _check(server, rows):
    app, sockets, shell = server
    expected = {(r.methods, r.rule): r for r in rows}
    additions = []
    for found in seen(app, sockets):
        key = found.methods, found.rule
        row = expected.pop(key, None)
        name = " ".join(key)
        if found.methods == "event":
            assert row, f"{name} is registered but has no row. {UPDATE}"
            assert shell or not row.there, (
                f"{name} is registered while the host shell is off, recorded {row.there!r}. {UPDATE}")
            who = row.who.partition(":")[0].partition(";")[0].removesuffix(", and again for each push")
            assert who == found.who, f"{name} now {found.who}, recorded {row.who}. {UPDATE}"
            assert row.locked_gate == found.locked_gate, (
                f"{name} while the gate is locked now {found.locked_gate!r}, recorded "
                f"{row.locked_gate!r}. {UPDATE}")
            continue
        closing = _goes_on(app, found)
        if row is None:
            assert found.who == "signed in", f"{name} is public without a row. {UPDATE}"
            assert found.methods in {"GET", "HEAD", "OPTIONS"} or found.token, (
                f"{name} has no token or row. {UPDATE}")
            assert not closing, f"{name} goes on while closing without a row. {UPDATE}"
            additions.append(name)
            warnings.warn(f"New protected route: {found}", stacklevel=2)
            continue
        wanted = Seen(row.methods, row.rule, row.endpoint, row.who.partition(":")[0], row.token,
                      row.locked_gate)
        assert found == wanted, f"{name} now {found}, recorded {wanted}. {UPDATE}"
        if row.endpoint == "api_flash":
            # Automatic drive selection needs a local request even with no drive in the body.
            assert "UF2" in row.place, f"{name} omits the UF2 build condition in {row.place!r}. {UPDATE}"
        now = "goes on" if closing else ""
        assert now == row.while_closing, (
            f"{name} while closing now {now!r}, recorded {row.while_closing!r}. {UPDATE}")
    missing = [r for r in expected.values() if r.methods != "event" or shell or not r.there]
    assert not missing, f"Missing from app: {missing}. {UPDATE}"

    # An erased condition or a dropped local route can silently subtract a refusal case.
    for column, total in (("place", 131), ("gate", 17), ("limiter", 39),
                          ("admission", 8), ("while_closing", 15), ("there", 4)):
        count = sum(bool(getattr(row, column)) for row in rows)
        assert count == total, (
            f"{column} has {count} rows, expected {total}. Unrecorded: {additions}. "
            "Check web_access.tsv and update the count in tests/test_web_access.py if intended.")
    places = Counter(r.place.partition(":")[0] for r in rows if r.place)
    assert places == {"this computer alone": 89, "made here": 7, "asked in the view": 25,
                      "words the answer": 10}, (
        f"Check place in web_access.tsv against the counts in tests/test_web_access.py: {places}")


@pytest.mark.parametrize("server", [False, True], indirect=True)
def test_access_matches_the_record(server):
    _check(server, recorded(RECORD))


def _unexpected(*args, **kwargs):
    pytest.fail("The access sweep dispatched a handler")


def test_lost_guards(server, monkeypatch):
    app, _, _ = server
    views = app.view_functions
    rows = recorded(RECORD)
    ctx = app.extensions["cc_field"]
    with monkeypatch.context() as patch:
        patch.setitem(views, "api_host_shell", unwrap(views["api_host_shell"]))
        with pytest.raises(AssertionError, match="GET /api/host-shell now .*undeclared"):
            _check(server, rows)
    with monkeypatch.context() as patch:
        patch.setitem(views, "api_command", ctx.requires_auth(unwrap(views["api_command"])))
        with pytest.raises(AssertionError, match="POST /api/command now .*token=''"):
            _check(server, rows)
    # The original save itself is the function declared with token_inside.
    @wraps(unwrap(views["api_map_trail_save"]))
    def save():
        _unexpected()

    monkeypatch.setitem(views, "api_map_trail_save", ctx.requires_auth(save))
    with pytest.raises(AssertionError, match="POST /api/maps/trails now .*token=''"):
        _check(server, rows)
    monkeypatch.setitem(views, "api_map_trail_save", ctx.requires_auth(ctx.requires_csrf(save)))
    with pytest.raises(AssertionError, match="POST /api/maps/trails now .*token='header or body'"):
        _check(server, rows)


def test_sign_in_must_come_first(server, monkeypatch):
    app, _, _ = server
    ctx = app.extensions["cc_field"]
    views = app.view_functions
    rows = recorded(RECORD)

    @wraps(views["api_logs"])
    def outer():
        return _unexpected()

    with monkeypatch.context() as patch:
        patch.setitem(views, "api_logs", outer)
        with pytest.raises(AssertionError, match="GET /api/logs now .*undeclared"):
            _check(server, rows)
    monkeypatch.setitem(views, "api_command", ctx.requires_csrf(ctx.requires_auth(_unexpected)))
    with pytest.raises(AssertionError, match="POST /api/command now .*undeclared"):
        _check(server, rows)


@pytest.mark.parametrize("server", [False], indirect=True)
def test_network_registration(server, monkeypatch):
    app, sockets, _ = server
    assert not app.extensions["cc_field"].local_only
    rows = recorded(RECORD)
    with monkeypatch.context() as patch:
        patch.setitem(sockets.declared, "host_shell_close", Ends("terminal"))
        with pytest.raises(AssertionError, match="host_shell_close is registered while the host shell is off"):
            _check(server, rows)

    def register(app, sockets):
        app.add_url_rule("/api/lan-state", "lan_state", app.public("network test")(_unexpected))

    with added(register), _server(monkeypatch, False) as planted:
        with pytest.raises(AssertionError, match="GET /api/lan-state is public"):
            _check(planted, rows)


@pytest.mark.parametrize(("plant", "failure"), [
    ("public", "GET /extra is public"),
    ("no token", "POST /extra: .*needs @requires_csrf"),
    ("event", "event extra is registered"),
    ("namespace", "namespace handlers"),
    ("no view", "GET /extra has no view for extra"),
    ("closing", "POST /api/desktop-close/extra goes on"),
    ("uuid", "POST /api/close-note/<uuid:note> goes on"),
    ("protected", None),
])
def test_new_handlers(plant, failure, monkeypatch):
    def register(app, sockets):
        ctx = app.extensions["cc_field"]
        if plant == "event":
            sockets.on("extra", SignedIn(), shut=_unexpected)(_unexpected)
        elif plant == "namespace":
            class Side(Namespace):
                on_extra = _unexpected

            sockets.on_namespace(Side("/side"))
        elif plant == "no view":
            app.add_url_rule("/extra", "extra")
        elif plant == "public":
            app.add_url_rule("/extra", "extra", app.public("test")(partial(_unexpected)))
        elif plant == "uuid":
            app.add_url_rule("/api/close-note/<uuid:note>", "extra",
                             ctx.requires_auth(ctx.requires_csrf(_unexpected)), methods=["POST"])
        else:
            path = "/api/desktop-close/extra" if plant == "closing" else "/extra"
            view = _unexpected if plant == "no token" else ctx.requires_csrf(partial(_unexpected))
            app.add_url_rule(path, "extra", ctx.requires_auth(view), methods=["POST"])

    if plant in {"namespace", "no view", "no token"}:
        with pytest.raises(Undeclared, match=failure), added(register), _server(monkeypatch, True):
            pytest.fail("setup accepted an invalid registration")
        return

    with added(register), _server(monkeypatch, True) as server:
        if plant == "uuid":
            app = server[0]
            hooks = app.before_request_funcs[None]
            original = hooks[0]

            def allow_note():
                return None if request.endpoint == "extra" else original()

            monkeypatch.setitem(app.before_request_funcs, None, [allow_note, *hooks[1:]])
        if failure:
            with pytest.raises(AssertionError, match=failure):
                _check(server, recorded(RECORD))
        else:
            with pytest.warns(UserWarning, match="New protected route: .*/extra"):
                _check(server, recorded(RECORD))


def test_bad_record(tmp_path):
    header, first, second, *_ = RECORD.read_text(encoding="utf-8").splitlines()
    path = tmp_path / RECORD.name
    for lines, message in (
        ([header, first, first], "duplicate GET /"),
        ([header, first.rsplit("\t", 1)[0]], "expected 12 cells, got 11"),
        ([header, second, first], "out of order GET /"),
        ([header.replace("rule", "path")], "expected columns"),
    ):
        path.write_text("\n".join(lines), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            recorded(path)


def test_emptied_cells_and_missing_rows(server):
    rows = recorded(RECORD)
    narrowed = [replace(r, place="asked in the view: a backup or a chosen drive")
                if r.endpoint == "api_flash" else r for r in rows]
    with pytest.raises(AssertionError, match="POST /api/flash omits the UF2 build"):
        _check(server, narrowed)

    for column, rule, message in (
        ("who", "/", "GET / now"),
        ("token", "/api/command", "POST /api/command now"),
        ("locked_gate", "/api/command", "POST /api/command now"),
        ("locked_gate", "send_command", "send_command while the gate is locked now 'goes on"),
        ("place", "/api/gate/drives", "place has 130"),
        ("gate", "/api/activity-log/clear", "gate has 16"),
        ("limiter", "/api/command", "limiter has 38"),
        ("admission", "/api/macros/run", "admission has 7"),
        ("while_closing", "/api/desktop-close/status", "while closing now 'goes on'"),
        ("there", "host_shell_open", "there has 3"),
    ):
        changed = [replace(r, **{column: ""}) if r.rule == rule else r for r in rows]
        with pytest.raises(AssertionError, match=message):
            _check(server, changed)

    for rule, message in (
        ("/manifest.webmanifest", "is public"),
        ("connect", "event connect is registered"),
        ("/api/desktop-close/status", "goes on while closing"),
    ):
        with pytest.raises(AssertionError, match=message):
            _check(server, [r for r in rows if r.rule != rule])
    with pytest.warns(UserWarning, match="/api/gate/drives"):
        with pytest.raises(AssertionError, match="place has 130.*test_web_access.py"):
            _check(server, [r for r in rows if r.rule != "/api/gate/drives"])
    with pytest.warns(UserWarning, match="/api/targets/clear"):
        _check(server, [r for r in rows if r.rule != "/api/targets/clear"])
