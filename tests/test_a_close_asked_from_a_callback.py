"""A close waits for the calls that are running, so it cannot be asked for from inside one of them.
Such a close is refused before anything has changed: the pages answer, the boards are read, and
the same close asked for from outside still works.

Every case runs against the desktop's real server on loopback, with a board made in the test.
"""
from __future__ import annotations

import http.client
import socket
import threading
from types import SimpleNamespace

import pytest
from flask import Response, copy_current_request_context, request, stream_with_context
from werkzeug.serving import BaseWSGIServer

from src.core.cross_comm import SEEN_AGAIN, AutoRouter, RoutingRule
from src.core.cross_comm_hub import CrossCommHub
from src.core.flash_engine import FlashEngine
from src.core.lifecycle import CallbackScope
from src.core.observe.feed import AtClose
from src.models.device import Device
from src.protocols.events import BoardSaid, record
from src.ui.web import app as webapp
from src.ui.web import server_lifecycle
from src.ui.web.server_lifecycle import (
    DesktopCleanupError,
    OwnedWebServer,
    cleanup_owner_from,
    close_preserving_primary,
)
from src.ui.web.update_runtime import WebRuntimeCleanup
from tests.ports import identified
from tests.support.web_app import added
from tests.test_hub_lifecycle import InertConnection, environment

#: Longer than anything here takes unless it is broken. Nothing waits this long when it works.
PATIENCE = 10.0
AP_LINE = "AP: Current BSSID: DE:AD:BE:EF:00:%02X Ch: 6 RSSI: -42"
WORD = "a test's own word"
TARGET = "02:00:00:00:00:01"

#: What each owner says when it refuses.
REFUSAL = {
    "ingestor": "the ingestor cannot close from inside a callback its close would wait for",
    "hub": "the hub cannot close from inside a callback its close would wait for",
    "runtime": "the web runtime cannot close from inside a callback or a request its close "
               "would wait for",
    "server": "the desktop server cannot close from inside a callback or a request its close "
              "would wait for",
}

#: What each owner's close shuts, by the names ``Rig.shut`` gives.
SHUT_BY = {"ingestor": {"ingestor", "feed"}}
SHUT_BY["hub"] = SHUT_BY["ingestor"] | {"hub", "router", "correlator"}
SHUT_BY["runtime"] = SHUT_BY["hub"] | {"app", "fence of callbacks", "fence of app", "fence of hub"}
SHUT_BY["server"] = SHUT_BY["runtime"] | {"server"}


@record
class Ready(BoardSaid):
    """Something a board says of itself."""


class MeshConnection(InertConnection):
    """A Meshtastic node's port. What the app writes to it goes nowhere."""

    port = "COM_MESH_TEST"

    def write_bytes(self, _payload):
        pass


class SaysReady:
    """A parser for a board that says it is ready, whatever the line."""

    protocol_name = "made-in-test"

    def parse_line(self, _line):
        return Ready()


class Ask:
    """Asks *owner* to close, the first time it is called, and keeps what came of it."""

    def __init__(self, owner):
        self.owner = owner
        self.done = threading.Event()
        self.answer = None
        self._asked = False

    def __call__(self, *_args):
        if self._asked:
            return
        self._asked = True
        try:
            self.owner.close()
            self.answer = "closed"
        except BaseException as error:  # noqa: BLE001 - the test looks at whatever was raised
            self.answer = error
        finally:
            self.done.set()


class Elsewhere:
    """Runs *call* on a thread that is inside nothing."""

    def __init__(self, call):
        self.error = None
        self._call = call
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self._call()
        except BaseException as error:  # noqa: BLE001 - raised again by the test
            self.error = error

    def finish(self):
        self._thread.join(PATIENCE)
        assert not self._thread.is_alive(), "it never came back"
        if self.error is not None:
            raise self.error


class Rig:
    """The desktop's server with one board on it."""

    def __init__(self):
        self.threads = set(threading.enumerate())
        self.dm, self.bus, self.pool, self.board = environment()
        self.asked_by_request = lambda: None

        def register(app, sockets):
            public = app.public("Exercise the lifetime of a request without a login.")
            app.add_url_rule("/a-test-asks", "a_test_asks", public(self._request))
            app.add_url_rule("/a-test-looks", "a_test_looks", public(lambda: "here"))
            app.add_url_rule("/a-test-does", "a_test_does", public(lambda: self.action()))

        with added(register):
            self.server = webapp.create_desktop_server(self.dm, FlashEngine(), self.bus, self.pool,
                                                       desktop_token="synthetic-bootstrap")
        app = self.server.app
        self.runtime = app.config["cc_runtime_cleanup"]
        self.hub = app.config["cc_hub"]
        self.ingestor = self.hub.ingestor
        self.server.start()
        assert self.server.wait_ready()
        self.dm._fire_conn_opened(self.board.port, self.board)

    def _request(self):
        self.asked_by_request()
        return "asked"

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=PATIENCE)
        try:
            connection.request("GET", path)
            return connection.getresponse().status
        finally:
            connection.close()

    def answers(self):
        """Whether the server takes a request, and the app does."""
        try:
            return self.get("/a-test-looks") == 200
        except OSError:
            return False

    def reads(self, last):
        """Whether the board's next line, of an access point not seen before, adds it."""
        for callback in tuple(self.board.lines):
            callback(AP_LINE % last)
        return f"DE:AD:BE:EF:00:{last:02X}" in [target.mac.upper() for target in self.pool.all()]

    def shut(self):
        """What has stopped taking work or has begun to close."""
        scopes = {"app": self.runtime.callbacks, "hub": self.hub._callbacks,
                  "ingestor": self.ingestor._callbacks,
                  "router": self.hub.router._subscriptions,
                  "correlator": self.hub.correlator._subscriptions}
        names = {name for name, scope in scopes.items() if scope.closed}
        names |= {f"fence of {name}" for name in self.runtime._fenced}
        if self.ingestor.feed_closing is not None:
            names.add("feed")
        if self.server._stop_requested.is_set():
            names.add("server")
        return names

    def assert_nothing_runs(self, ask):
        """The server and everything under it is gone, and only the test's own remains."""
        assert self.runtime.closed and not self.server.alive
        with socket.socket() as probe:
            # A listener on loopback takes a connection at once. Windows goes on trying a port
            # nobody listens on for two seconds.
            probe.settimeout(0.2)
            assert probe.connect_ex(("127.0.0.1", self.server.port)) != 0
        assert self.dm._on_conn_opened == self.dm._on_changed == self.dm._on_connected == []
        assert self.board.lines == []
        assert [callback for callbacks in self.bus._subscribers.values() for callback in callbacks
                if callback is not ask] == []
        assert self.ingestor.feed_closing.wait(PATIENCE)
        for thread in set(threading.enumerate()) - self.threads:
            thread.join(PATIENCE)
            assert not thread.is_alive(), f"{thread.name} still runs"


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "close-test")
    monkeypatch.setenv("CC_WEB_PASS", "synthetic-test-credential")
    made = Rig()
    yield made
    made.server.close()


def an_event_observer(rig, ask):
    rig.ingestor.add_event_observer(ask)
    rig.reads(1)


def a_word_of_the_router(rig, ask):
    rig.hub.router._send = lambda _port, _command: None
    rig.hub.router.add_rule(RoutingRule(name="a test's rule", device_port=rig.board.port,
                                        command_template="stopscan", cooldown=0))
    rig.bus.subscribe("route.fired", ask)
    rig.bus.publish("target.added", {"mac": TARGET, "rssi": -30})


def a_word_of_the_correlator(rig, ask):
    rig.bus.subscribe("capture.confirmed", ask)
    rig.bus.publish("action.executed", {"chain_events": ["handshake"], "target_mac": TARGET,
                                        "port": rig.board.port, "action": "a test's action"})
    rig.bus.publish("capture.added", {"bssid": TARGET, "device_source": rig.board.port})


def a_word_of_the_hub(rig, ask):
    """A Meshtastic node's status, which the hub publishes while it takes the node's port."""
    rig.bus.subscribe("mesh.config_status", ask)
    node = MeshConnection()
    rig.dm.add_device(Device(port=node.port, firmware="meshtastic"))
    rig.dm._connections[node.port] = node
    identified(rig.dm, node.port)
    rig.dm._fire_conn_opened(node.port, node)


def a_handler_on_the_readers_thread(rig, ask):
    board = InertConnection()
    board.port = "COM_READY_TEST"
    rig.ingestor.feed.on(ask, Ready, name="a handler that closes")
    rig.ingestor.attach(board, SaysReady())
    for callback in tuple(board.lines):
        callback("ready")


def a_handler_on_a_mailboxs_thread(rig, ask):
    rig.ingestor.feed.on(ask, name="a mailbox that closes", queue=4, at_close=AtClose.DROP)
    rig.reads(1)


def a_callback_of_the_app(rig, ask):
    rig.runtime.callbacks.register(lambda callback: rig.bus.subscribe(WORD, callback),
                                   lambda callback: rig.bus.unsubscribe(WORD, callback), ask)
    rig.bus.publish(WORD)


def a_request(rig, ask):
    rig.asked_by_request = ask
    rig.get("/a-test-asks")


def a_request_that_made_another(rig, ask):
    def asked():
        assert rig.server.app.test_client().get("/a-test-looks").status_code == 200
        ask()

    a_request(rig, asked)


def a_request_that_borrowed_a_view(rig, ask):
    """The workspace calls a view of the app inside a request it makes up for it."""
    def asked():
        with rig.server.app.request_context(dict(request.environ)):
            pass
        ask()

    a_request(rig, asked)


def a_subscriber_of_nobodys(rig, ask):
    rig.bus.subscribe(WORD, ask)
    rig.bus.publish(WORD)


#: Each way into a callback, with the owners whose close waits for it.
WAITED_FOR = {
    an_event_observer: ("ingestor", "hub", "runtime", "server"),
    a_handler_on_the_readers_thread: ("ingestor", "hub", "runtime", "server"),
    a_handler_on_a_mailboxs_thread: ("ingestor", "hub", "runtime", "server"),
    a_word_of_the_router: ("hub", "runtime", "server"),
    a_word_of_the_correlator: ("hub", "runtime", "server"),
    a_word_of_the_hub: ("hub", "runtime", "server"),
    a_callback_of_the_app: ("runtime", "server"),
    a_request: ("runtime", "server"),
    a_request_that_made_another: ("runtime", "server"),
    a_request_that_borrowed_a_view: ("runtime", "server"),
    a_subscriber_of_nobodys: (),
}


def cells(waited_for):
    return [pytest.param(way, door, id=f"{way.__name__}-{door}")
            for way, doors in WAITED_FOR.items() for door in REFUSAL
            if (door in doors) is waited_for]


@pytest.mark.parametrize("way, door", cells(waited_for=True))
def test_a_close_asked_for_from_inside_a_call_it_would_wait_for_changes_nothing(rig, way, door):
    owner = getattr(rig, door)
    ask = Ask(owner)

    way(rig, ask)

    assert ask.done.wait(PATIENCE), "nothing asked"
    assert rig.shut() == set(), "a refused close had begun"
    assert rig.answers(), "a refused close stopped the pages"
    assert rig.reads(2), "a refused close stopped the reading of a board"
    assert type(ask.answer) is RuntimeError and str(ask.answer) == REFUSAL[door]

    Elsewhere(owner.close).finish()
    assert rig.shut() == SHUT_BY[door]
    Elsewhere(rig.server.close).finish()
    rig.assert_nothing_runs(ask)


@pytest.mark.parametrize("way, door", cells(waited_for=False))
def test_a_close_asked_for_from_inside_a_call_it_does_not_wait_for_is_done(rig, way, door):
    ask = Ask(getattr(rig, door))

    way(rig, ask)

    assert ask.done.wait(PATIENCE), "nothing asked"
    assert ask.answer == "closed"
    assert rig.shut() == SHUT_BY[door]
    Elsewhere(rig.server.close).finish()
    rig.assert_nothing_runs(ask)


@pytest.mark.parametrize("door, answer", [
    pytest.param("ingestor", REFUSAL["ingestor"], id="ingestor"),
    pytest.param("hub", REFUSAL["hub"], id="hub"),
    pytest.param("runtime", "closed", id="runtime"),
    pytest.param("server", "closed", id="server")])
def test_a_finished_close_asked_for_again_from_a_call_that_outlived_it(rig, door, answer):
    """A mailbox that drops lets the close finish with its handler still inside a call. The
    owners that know they have closed return. The two that close again are asked first."""
    inside, go_on = threading.Event(), threading.Event()
    ask = Ask(getattr(rig, door))

    def handler(_event, _heard):
        inside.set()
        assert go_on.wait(PATIENCE)
        ask()

    rig.ingestor.feed.on(handler, name="a slow mailbox", queue=4, at_close=AtClose.DROP)
    rig.reads(1)
    assert inside.wait(PATIENCE)
    Elsewhere(rig.server.close).finish()
    assert rig.runtime.closed and rig.ingestor.feed_closing.in_flight == 1

    go_on.set()

    assert ask.done.wait(PATIENCE)
    assert str(ask.answer) == answer
    rig.assert_nothing_runs(ask)


@pytest.mark.parametrize("door", ["runtime", "server"])
def test_a_callback_that_a_close_is_waiting_for_is_refused_and_does_not_hold_it_up(
        rig, door, monkeypatch):
    """The close under way holds its lock while it waits for the callback. A callback that
    waited for that lock would keep both until the close gave up."""
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 1.0)
    owner = getattr(rig, door)
    ask = Ask(owner)
    inside, waiting = threading.Event(), threading.Event()
    finish = rig.runtime.app_finish

    def slow(*_args):
        inside.set()
        assert waiting.wait(PATIENCE)
        ask()

    def finishing():
        waiting.set()
        finish()

    rig.runtime.callbacks.register(lambda callback: rig.bus.subscribe(WORD, callback),
                                   lambda callback: rig.bus.unsubscribe(WORD, callback), slow)
    monkeypatch.setattr(rig.runtime, "app_finish", finishing)
    publishing = Elsewhere(lambda: rig.bus.publish(WORD))
    assert inside.wait(PATIENCE)

    closing = Elsewhere(owner.close)

    closing.finish()
    publishing.finish()
    assert type(ask.answer) is RuntimeError and str(ask.answer) == REFUSAL[door]
    assert rig.shut() == SHUT_BY[door]


@pytest.mark.parametrize("door", ["hub", "runtime", "server"])
@pytest.mark.parametrize("service", ["correlator", "router"])
def test_a_close_asked_for_from_a_service_that_still_subscribes_changes_nothing(
        service, door, monkeypatch):
    """The bus is in use while the hub starts. An event can reach a service before the last of
    its subscriptions is made, and a close asked for from inside it is refused all the same."""
    dm, bus, pool, board = environment()
    hub = CrossCommHub(dm, bus, pool, defer=True)
    runtime = WebRuntimeCleanup(CallbackScope(), hub)
    server = OwnedWebServer(lambda _port: (lambda _environ, _start: (), runtime))
    ask = Ask({"hub": hub, "runtime": runtime, "server": server}[door])
    if service == "correlator":
        last = "capture.updated"
        event = lambda: a_word_of_the_correlator(SimpleNamespace(bus=bus, board=board), ask)
    else:
        # A router that still subscribes has no rule, so nothing the app has is called by it.
        monkeypatch.setattr(AutoRouter, "_on_target", ask)
        last = SEEN_AGAIN
        event = lambda: bus.publish(SEEN_AGAIN, {"mac": TARGET})
    subscribe = bus.subscribe

    def subscribing(topic, callback):
        subscribe(topic, callback)
        if topic == last:
            Elsewhere(event).finish()

    monkeypatch.setattr(bus, "subscribe", subscribing)
    try:
        starting = Elsewhere(hub.initialize)
        assert ask.done.wait(PATIENCE), "nothing asked"
        assert not hub._callbacks.closed and not runtime._fenced, "a refused close had begun"
        assert type(ask.answer) is RuntimeError and str(ask.answer) == REFUSAL[door]
        assert not server._stop_requested.is_set()

        starting.finish()
        dm._fire_conn_opened(board.port, board)
        for callback in tuple(board.lines):
            callback(AP_LINE % 1)
        assert pool.count == 1, "a refused close stopped the reading of a board"
    finally:
        server.close()
    assert runtime.closed and board.lines == []


def test_a_call_inside_another_call_of_its_scope_is_refused_too():
    """A scope is entered again by a line that is read while a line is handled, or by a rule
    that fires another. The inner call is as much inside it as the outer one."""
    scope = CallbackScope()
    refused = []

    def asks():
        try:
            scope.close(timeout=0)
        except (RuntimeError, TimeoutError) as error:
            refused.append(str(error))

    def calls_again():
        scope.guard(asks)()
        asks()

    scope.guard(calls_again)()

    assert refused == ["cannot close a scope from its own active callback"] * 2
    assert not scope.closed and not scope.in_callback()


def test_a_refused_close_is_not_kept_as_a_failure_of_the_server(rig):
    """What the server keeps there is the error that stopped it, and it has not stopped."""
    ask = Ask(rig.server)

    a_request(rig, ask)

    assert ask.done.wait(PATIENCE), "nothing asked"
    assert str(ask.answer) == REFUSAL["server"]
    assert rig.server.failure is None
    Elsewhere(rig.server.close).finish()
    assert rig.server.failure is None


class CountedLease:
    """A lease of the app's scope that counts how often it is given back."""

    def __init__(self, lease):
        self._lease = lease
        self.given_back = 0

    def __enter__(self):
        return self._lease.__enter__()

    def __exit__(self, *error):
        self.given_back += 1
        return self._lease.__exit__(*error)


@pytest.fixture
def leases(rig, monkeypatch):
    """Every lease a request asks for, in turn."""
    asked_for = []
    activity = rig.runtime.callbacks.activity

    def counted():
        asked_for.append(CountedLease(activity()))
        return asked_for[-1]

    monkeypatch.setattr(rig.runtime.callbacks, "activity", counted)
    return asked_for


def raises(_app):
    raise ValueError("a view of the test's own")


def streams(_app):
    return Response(stream_with_context(iter(["a", "b"])))


def makes_another(app):
    return app.test_client().get("/a-test-looks").get_data()


def borrows_a_view(app):
    with app.request_context(dict(request.environ)):
        return "borrowed"


def copies_itself_to_a_thread(_app):
    Elsewhere(copy_current_request_context(lambda: None)).finish()
    return "copied"


@pytest.mark.parametrize("view, status, taken", [
    pytest.param(raises, 500, 1, id="raises"),
    pytest.param(streams, 200, 1, id="streams"),
    pytest.param(makes_another, 200, 2, id="makes_another"),
    pytest.param(borrows_a_view, 200, 1, id="borrows_a_view"),
    pytest.param(copies_itself_to_a_thread, 200, 1, id="copies_itself_to_a_thread")])
def test_a_request_keeps_its_lease_to_its_end_and_gives_it_back_once(rig, leases, view, status, taken):
    app, scope = rig.server.app, rig.runtime.callbacks
    held = []

    def asked():
        try:
            return view(app)
        finally:
            held.append(scope.in_callback())

    rig.action = asked

    answer = app.test_client().get("/a-test-does")
    answer.get_data()

    assert answer.status_code == status
    assert held == [True], "the request had given its lease back before its end"
    assert [lease.given_back for lease in leases] == [1] * taken
    assert not scope.in_callback()


def test_a_request_that_was_turned_away_has_no_lease_to_give_back(rig, leases):
    rig.runtime.callbacks.fence()

    assert rig.server.app.test_client().get("/a-test-looks").status_code == 503

    assert [lease.given_back for lease in leases] == [0]


class IdleHub:
    """A hub that is inside nothing."""

    def __init__(self):
        self.closed = False

    def fence(self):
        pass

    def close(self):
        self.closed = True

    def in_callback(self):
        return False


def test_a_server_whose_app_was_never_built_asks_the_runtime_that_was_left():
    """The build failed while a callback was running, and so did the close of what it had made.
    The server keeps that runtime, and asks it when the callback itself asks for the close."""
    inside, go_on = threading.Event(), threading.Event()
    runtime = WebRuntimeCleanup(CallbackScope(), IdleHub())
    runtime.app_finish = lambda: runtime.callbacks.close(timeout=0)
    servers = []

    def running():
        inside.set()
        assert go_on.wait(PATIENCE)
        servers[0].close()

    callback = Elsewhere(runtime.callbacks.guard(running))
    assert inside.wait(PATIENCE)

    def build(_port):
        failure = ValueError("the app would not build")
        close_preserving_primary(runtime, failure)
        raise failure

    with pytest.raises(DesktopCleanupError) as caught:
        OwnedWebServer(build)
    servers.append(cleanup_owner_from(caught.value))
    assert isinstance(servers[0], OwnedWebServer)

    go_on.set()

    with pytest.raises(RuntimeError) as refused:
        callback.finish()
    assert type(refused.value) is RuntimeError and str(refused.value) == REFUSAL["server"]
    servers[0].close()
    assert runtime.closed and runtime.hub.closed


@pytest.mark.parametrize("failures", [1, 2])
def test_a_failed_build_closes_the_listener_before_its_runtime_is_tried_again(failures, monkeypatch):
    """The build has tried to close the runtime it leaves. The server gives that one more try,
    after its own listener, and keeps what is still unfinished for whoever closes it next."""
    steps = []
    close_listener = BaseWSGIServer.server_close

    def closing_listener(server):
        steps.append("listener")
        close_listener(server)

    monkeypatch.setattr(BaseWSGIServer, "server_close", closing_listener)
    runtime = WebRuntimeCleanup(CallbackScope(), IdleHub())

    def fence():
        steps.append("fence")
        if steps.count("fence") <= failures:
            raise RuntimeError("the app would not stop")

    runtime.app_begin = fence

    def build(_port):
        failure = ValueError("the app would not build")
        close_preserving_primary(runtime, failure)
        raise failure

    with pytest.raises(DesktopCleanupError) as caught:
        OwnedWebServer(build)

    assert steps == ["fence", "listener", "fence"]
    assert runtime.closed is (failures == 1)
    cleanup_owner_from(caught.value).close()
    assert runtime.closed and steps.count("fence") == failures + 1
    assert steps.count("listener") == 1
