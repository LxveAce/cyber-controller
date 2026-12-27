"""Registration errors belong to the decorator or the factory, before serving."""

import pytest
from flask_socketio import Namespace

from src.core.lifecycle import CallbackScope
from src.ui.web.door import (
    Ends,
    Farewell,
    Handshake,
    Public,
    SetupOver,
    SignedIn,
    Undeclared,
    WebApp,
)
from src.ui.web.sockets import Sockets


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def tides():
    return "high"


@pytest.fixture
def pair():
    app = WebApp(__name__)
    sockets = Sockets(app, signed_in=lambda: False, running=CallbackScope(), async_mode="threading")
    assert sockets.on("follow", SignedIn())(tides) is tides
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
        sockets.on("extra", SignedIn())(tides)
