"""The pages whose Socket.IO handshakes the app has accepted."""

import time

from flask_socketio import SocketIO
from socketio import Manager

TAKEN = "taken"
# Newer Socket.IO calls a page connected only after its connect handler returns.
STAGED = hasattr(Manager, "is_pre_connected")
HANDSHAKE_WAIT = 5.0


class Sockets(SocketIO):
    """A broadcast is for accepted pages, even while other handshakes run."""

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
