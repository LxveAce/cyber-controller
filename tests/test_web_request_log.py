"""What the web app writes to the log about a request: the route's rule as written in the source,
never a value of its path, its query or the client's address. A map tile's numbers and the Flock
box are places."""
from __future__ import annotations

import logging

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import audit_trail
from src.ui.web import app as webapp
from tests.support.gate_home import GateHome
from tests.support.web_app import added

TILE_RULE = "/api/map-tiles/<provider>/<int:z>/<int:x>/<int:y>.png"
BOX = ("37.1234", "-122.5678", "37.2", "-122.4")
#: The logger of the app's own request lines.
REQUESTS = "src.ui.web.request_log"


@pytest.fixture(autouse=True)
def loggers_as_they_were():
    """The root and the werkzeug logger, levels and handlers, put back after the test. The
    werkzeug logger starts with no level, as in a new process."""
    kept = {name: (logging.getLogger(name).level, list(logging.getLogger(name).handlers))
            for name in (None, "werkzeug")}
    logging.getLogger("werkzeug").setLevel(logging.NOTSET)
    yield
    for name, (level, handlers) in kept.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers[:] = handlers


def make_app(tmp_path, monkeypatch, **how):
    GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    bus = EventBus()
    app, _sio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                  audit=audit_trail.app_trail(), host_shell_loopback=True, **how)
    return app


def signed_in(app, **environ):
    client = app.test_client()
    if environ:
        client.environ_base.update(environ)
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["user"] = "alice"
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return client


@pytest.fixture
def app(tmp_path, monkeypatch):
    made = make_app(tmp_path, monkeypatch)
    yield made
    made.extensions["cc_begin_close"]()


@pytest.fixture
def lines(caplog):
    """Every record written while the test runs, at DEBUG and above."""
    caplog.set_level(logging.DEBUG)
    return caplog


def request_lines(caplog):
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == REQUESTS]


def everything(caplog):
    return "\n".join(r.getMessage() for r in caplog.records)


def test_werkzeug_writes_only_its_warnings_once_the_app_is_made(app):
    assert logging.getLogger("werkzeug").level == logging.WARNING


def test_a_map_tile_is_written_by_its_rule_and_not_by_its_numbers(app, lines):
    response = signed_in(app).get("/api/map-tiles/osm/17/70406/42987.png")

    level = logging.INFO if response.status_code >= 400 else logging.DEBUG
    assert request_lines(lines) == [(level, f"GET {TILE_RULE} {response.status_code} here")]
    assert "70406" not in everything(lines) and "42987" not in everything(lines)


def test_a_request_that_ended_well_is_written_only_at_debug(app, lines):
    response = signed_in(app).get("/api/map-tiles/osm/17/70406/42987.png")

    assert response.status_code == 204, "an uncached tile"
    assert request_lines(lines) == [(logging.DEBUG, f"GET {TILE_RULE} 204 here")]


def test_a_refused_flock_box_is_written_at_info_with_no_number_of_the_box(app, lines,
                                                                          monkeypatch):
    from src.core import flock_osm

    def refuses(bbox):
        raise ValueError("that box is too large")

    monkeypatch.setattr(flock_osm, "fetch_alpr_geojson", refuses)
    response = signed_in(app).get("/api/flock?bbox=" + ",".join(BOX))

    assert response.status_code == 400
    assert request_lines(lines) == [(logging.INFO, "GET /api/flock 400 here")]
    assert not any(number.lstrip("-") in everything(lines) for number in BOX)


def test_a_request_from_the_network_says_so_and_not_its_address(app, lines):
    response = signed_in(app, REMOTE_ADDR="192.168.1.51").get("/api/flock?bbox=1")

    assert response.status_code == 400
    assert request_lines(lines) == [(logging.INFO, "GET /api/flock 400 from the network")]
    assert "192.168.1.51" not in everything(lines)


@pytest.mark.parametrize("address", ["::1", "::ffff:127.0.0.1", "127.0.0.2"])
def test_a_loopback_address_of_either_kind_is_this_computer(app, lines, address):
    signed_in(app, REMOTE_ADDR=address).get("/api/flock?bbox=1")

    assert request_lines(lines) == [(logging.INFO, "GET /api/flock 400 here")]


def test_an_address_that_is_no_address_is_not_taken_for_this_computer(app, lines):
    signed_in(app, REMOTE_ADDR="").get("/api/flock?bbox=1")

    assert request_lines(lines) == [(logging.INFO, "GET /api/flock 400 from the network")]


def test_behind_a_trusted_proxy_no_request_is_written_as_here(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    proxied = make_app(tmp_path, monkeypatch, trusted_proxies=["127.0.0.1"])
    try:
        signed_in(proxied).get("/api/flock?bbox=1")
    finally:
        proxied.extensions["cc_begin_close"]()

    assert request_lines(caplog) == [(logging.INFO, "GET /api/flock 400 from the network")]


def test_a_forwarded_request_at_this_computer_is_not_written_as_here(app, lines):
    signed_in(app).get("/api/flock?bbox=1", headers={"X-Forwarded-For": "192.168.1.51"})

    assert request_lines(lines) == [(logging.INFO, "GET /api/flock 400 from the network")]
    assert "192.168.1.51" not in everything(lines)


def test_a_request_that_matched_no_route_is_written_without_its_path(app, lines):
    response = signed_in(app).post("/no-such-page/Home-Net-5G?near=37.1234")

    assert response.status_code == 404
    assert request_lines(lines) == [(logging.INFO, "POST (no route) 404 here")]
    assert "Home-Net-5G" not in everything(lines) and "37.1234" not in everything(lines)


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_a_method_of_http_is_written_as_it_came(app, lines, method):
    signed_in(app).open("/no-such-page", method=method)

    assert request_lines(lines) == [(logging.INFO, f"{method} (no route) 404 here")]


@pytest.mark.parametrize("method", ["\x1b[2J", "\x1b[1A\x1b[2K", "GET\nINFO forged", "BREW"])
def test_any_other_method_is_written_as_other_and_not_as_the_client_sent_it(app, lines, method):
    signed_in(app).open("/no-such-page", method=method)

    assert request_lines(lines) == [(logging.INFO, "OTHER (no route) 404 here")]
    assert "\x1b" not in everything(lines) and "forged" not in everything(lines)


@pytest.fixture
def log_app(tmp_path, monkeypatch):
    def register(app, sockets):
        ctx = app.extensions["cc_field"]

        @app.route("/answers/<int:code>")
        @ctx.requires_auth
        def answers(code):
            return "", code

        @app.route("/boom/<value>", methods=["POST"])
        @ctx.requires_auth
        @ctx.requires_csrf
        def boom(value):
            raise RuntimeError("it went wrong")

        @app.route("/brew/<value>", methods=["\x1b[2J"])
        @ctx.requires_auth
        @ctx.requires_csrf
        def brew(value):
            raise RuntimeError("it went wrong")

    with added(register):
        app = make_app(tmp_path, monkeypatch)
    yield app
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("status, level", [(399, logging.DEBUG), (400, logging.INFO),
                                           (500, logging.INFO), (503, logging.INFO)])
def test_a_status_of_400_or_more_is_written_at_info_and_one_below_at_debug(log_app, lines, status,
                                                                            level):
    app = log_app
    assert signed_in(app).get(f"/answers/{status}").status_code == status
    assert request_lines(lines) == [(level, f"GET /answers/<int:code> {status} here")]


def test_an_unhandled_exception_names_the_rule_and_not_the_value(log_app, lines):
    app = log_app
    response = signed_in(app).post("/boom/Home-Net-5G", headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 500
    (error,) = [r for r in lines.records if r.levelno == logging.ERROR]
    assert error.getMessage() == "Exception on /boom/<value> [POST]"
    assert error.name == app.logger.name, "on the app's own logger, as Flask writes it"
    assert error.exc_info[0] is RuntimeError, "the traceback is written with it"
    assert "Home-Net-5G" not in everything(lines)
    assert request_lines(lines) == [(logging.INFO, "POST /boom/<value> 500 here")]


def test_an_unhandled_exception_of_another_method_names_it_other(log_app, lines):
    app = log_app
    assert signed_in(app).open("/brew/pot", method="\x1b[2J", headers={"X-CSRF-Token": "tok"}).status_code == 500
    (error,) = [r for r in lines.records if r.levelno == logging.ERROR]
    assert error.getMessage() == "Exception on /brew/<value> [OTHER]"
    assert "\x1b" not in everything(lines)


# The lines of a Socket.IO connection.

def socket(app, client, csrf="tok"):
    return app.extensions["socketio"].test_client(app, flask_test_client=client,
                                                  auth={"csrf": csrf})


def test_a_socket_that_is_not_signed_in_is_refused_without_its_address(app, lines):
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "192.168.1.51"

    assert not socket(app, client).is_connected()
    assert [(r.levelno, r.getMessage()) for r in lines.records if "WebSocket" in r.getMessage()] \
        == [(logging.WARNING, "Rejected unauthenticated WebSocket from the network")]
    assert "192.168.1.51" not in everything(lines)


def test_behind_a_trusted_proxy_no_socket_is_written_as_here(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    proxied = make_app(tmp_path, monkeypatch, trusted_proxies=["127.0.0.1"])
    try:
        sock = socket(proxied, signed_in(proxied))
        assert sock.is_connected()
        sock.disconnect()
    finally:
        proxied.extensions["cc_begin_close"]()

    assert "WebSocket client authenticated from the network" in everything(caplog)


def test_a_socket_with_a_wrong_token_is_refused_without_its_address(app, lines):
    client = signed_in(app, REMOTE_ADDR="192.168.1.51")

    assert not socket(app, client, csrf="not-it").is_connected()
    assert [(r.levelno, r.getMessage()) for r in lines.records if "WebSocket" in r.getMessage()] \
        == [(logging.WARNING, "Rejected WebSocket with bad CSRF from the network")]
    assert "192.168.1.51" not in everything(lines)


def test_a_socket_whose_sign_in_changed_while_it_connected_is_refused_without_its_address(
        app, lines, monkeypatch):
    creds = app.extensions["cc_web_credentials"]
    real, generations = webapp.csrf_valid, []

    def changed_after_the_first_look(expected, given):
        # The connect handler asks for the session's generation twice: once before anything,
        # once under the lock of the sockets. Here it has changed in between.
        if expected == creds.generation:
            generations.append(given)
            if len(generations) == 2:
                return False
        return real(expected, given)

    monkeypatch.setattr(webapp, "csrf_valid", changed_after_the_first_look)

    assert not socket(app, signed_in(app, REMOTE_ADDR="192.168.1.51")).is_connected()
    assert [(r.levelno, r.getMessage()) for r in lines.records if "WebSocket" in r.getMessage()] \
        == [(logging.WARNING,
             "Rejected WebSocket whose generation rotated mid-connect (from the network)")]
    assert "192.168.1.51" not in everything(lines)


def test_a_socket_that_connects_names_its_user_only_at_debug(app, lines):
    sock = socket(app, signed_in(app))

    assert sock.is_connected()
    said = [(r.levelno, r.getMessage()) for r in lines.records if "WebSocket" in r.getMessage()]
    assert said == [(logging.INFO, "WebSocket client authenticated here"),
                    (logging.DEBUG, "WebSocket client authenticated as alice")]
    sock.disconnect()
