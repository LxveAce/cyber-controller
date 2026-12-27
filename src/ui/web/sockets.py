"""The pages whose Socket.IO handshakes the app has accepted."""

from flask_socketio import SocketIO

TAKEN = "taken"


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

    def gone(self, sid: str) -> bool:
        # Socket.IO marks a disconnect pending before calling the app.
        return not self.server.manager.is_connected(sid, "/")
