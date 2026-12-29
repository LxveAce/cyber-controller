"""The pages whose Socket.IO handshakes the app has accepted."""

import functools
import time
from collections.abc import Callable

from flask_socketio import SocketIO
from socketio import Manager

from src.core.lifecycle import CallbackScope
from src.ui.web.door import (
    EVENTS_GO_ON,
    Ends,
    Farewell,
    Handshake,
    SetupOver,
    SignedIn,
    Undeclared,
    describe,
)

TAKEN = "taken"
# Newer Socket.IO calls a page connected only after its connect handler returns.
STAGED = hasattr(Manager, "is_pre_connected")
HANDSHAKE_WAIT = 5.0


class Sockets(SocketIO):
    """A broadcast is for accepted pages, even while other handshakes run."""

    def __init__(self, app, *, signed_in: Callable[[], bool], running: CallbackScope,
                 shut: Callable, **options):
        """*shut* gives why the older pages start nothing now, or None (``gate_api.shut``)."""
        self._signed_in = signed_in
        self._shut = shut
        self._running = running
        self._finished = False
        self.declared: dict[str, SignedIn | Ends | Handshake | Farewell] = {}
        self._registered = {}
        super().__init__(app, **options)

    def on(self, message, access=None, namespace=None, *, lapsed=None, admits=None, shut=None):
        """*shut* tells the page, in the words it is given, why a signed-in event did nothing. An
        event with none stands in ``EVENTS_GO_ON``."""
        def register(handler):
            if self._finished:
                raise SetupOver(f"event {message}")

            def refuse(reason):
                raise Undeclared(f"Event {message}: {describe(handler)} {reason}")

            if not isinstance(access, (SignedIn, Ends, Handshake, Farewell)):
                refuse("needs an access declaration. Use @socketio.on(name, SignedIn()).")
            if namespace not in (None, "/"):
                refuse("must use the default namespace.")
            if message == "*":
                refuse("cannot be a wildcard. Name the event.")
            if message in self.declared or message in self.server.handlers.get("/", {}):
                refuse("is already registered. Use a different name.")
            if (message == "connect") != isinstance(access, Handshake):
                refuse("must pair connect with Handshake().")
            if (message == "disconnect") != isinstance(access, Farewell):
                refuse("must pair disconnect with Farewell().")
            if not isinstance(access, SignedIn) and any(
                    given is not None for given in (lapsed, admits, shut)):
                refuse("can use lapsed or admits or shut only with SignedIn().")
            if isinstance(access, SignedIn) and (shut is None) != bool(
                    EVENTS_GO_ON.get(message, "").strip()):
                refuse("needs either shut=, which tells the page why nothing was started while the "
                       "access gate is locked, or a reason in EVENTS_GO_ON in door.py.")

            @functools.wraps(handler)
            def checked(*args):
                # A stop during the session check must still cancel this start.
                given = {"stopped": admits()} if admits is not None else {}
                if not self._signed_in():
                    return lapsed
                if shut is not None and (closed := self._shut()) is not None:
                    return shut(closed.says())
                return handler(*args, **given)

            inner = checked if isinstance(access, SignedIn) else handler
            super(Sockets, self).on(message, namespace=namespace)(inner)
            handlers = self.server.handlers["/"]
            if message != "disconnect":
                self.server.handlers["/"][message] = self._dispatch(message, handlers[message])
            self._registered[message] = handlers[message]
            self.declared[message] = access
            return handler

        return register

    def _dispatch(self, event, handler):
        connecting = event == "connect"
        guarded = self._running.guard(handler, closed_result=False if connecting else None)

        @functools.wraps(handler)
        def dispatch(sid, *args):
            if connecting:
                # Only the server supplies the original WSGI environment.
                environ = self.server.get_environ(sid)
                if environ is None:
                    return False
                if not args or args[0] is not environ:
                    return self.server.not_handled
            elif not self.taken(sid):
                # Even None would acknowledge the event, including during shutdown.
                return self.server.not_handled
            return guarded(sid, *args)

        return dispatch

    def end_setup(self) -> None:
        if self.server.namespace_handlers or set(self.server.handlers) != {"/"}:
            raise Undeclared("Use only @socketio.on in the default namespace, without namespace handlers.")
        handlers = self.server.handlers["/"]
        for name in handlers.keys() | self._registered.keys() | self.declared.keys():
            if name not in self.declared or name not in handlers or handlers[name] is not self._registered.get(name):
                function = handlers.get(name, self._registered.get(name))
                raise Undeclared(f"Event {name}: {describe(function)} differs from its registration. "
                                 "Use @socketio.on(name, SignedIn()).")
        self._finished = True

    def emit(self, event, *args, **kwargs):
        if not kwargs.get("to") and not kwargs.get("room"):
            kwargs.pop("room", None)
            kwargs["to"] = TAKEN
        return super().emit(event, *args, **kwargs)

    def take(self, sid: str) -> None:
        self.server.enter_room(sid, TAKEN)

    def taken(self, sid: str) -> bool:
        return any(member == sid for member, _ in self.server.manager.get_participants("/", TAKEN))

    def connecting(self, sid: str) -> bool:
        return STAGED and self.server.manager.is_pre_connected(sid, "/")

    def gone(self, sid: str) -> bool:
        # Socket.IO marks a disconnect pending before calling the app. Ask whether the page is
        # still connecting first: it goes from there to connected, never back.
        if self.connecting(sid):
            left = sid in self.server.manager.pending_disconnect.get("/", ())
        else:
            left = not self.server.manager.is_connected(sid, "/")
        # The environment goes with the transport. Some versions miss a page that leaves while its
        # connect handler runs, and then this is the only sign of it.
        return left or self.server.get_environ(sid) is None

    def shut_out(self, sid: str) -> None:
        """Take a page that is still connecting out of every room but its own. If it connects after
        all, it hears no broadcast and none of its events is handled."""
        for room in self.server.rooms(sid):
            if room != sid:
                self.server.leave_room(sid, room)

    def settle(self, sids: list[str]) -> None:
        """Wait a while, once for all, until none of these pages is still connecting. Socket.IO
        ignores a disconnect until then. Never call this from a connect handler or with a lock
        that one takes."""
        until = time.monotonic() + HANDSHAKE_WAIT
        while any(map(self.connecting, sids)) and time.monotonic() < until:
            time.sleep(0.01)
