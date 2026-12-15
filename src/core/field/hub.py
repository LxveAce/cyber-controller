"""Synchronous delivery of field events on the publishing thread."""

from collections.abc import Callable
from threading import Lock

from .aircraft import Aircraft
from .alert import Alert
from .mesh import MeshPacket, MeshPeer
from .observation import FrameEvent, Observation

_CHANNELS = {
    "observation": Observation,
    "frame": FrameEvent,
    "aircraft": Aircraft,
    "mesh_node": MeshPeer,
    "mesh_packet": MeshPacket,
    "detector": Alert,
    "alert": Alert,
    "status": dict,
}


class FieldHub:
    def __init__(self):
        self._lock = Lock()
        self._listeners = {name: {} for name in _CHANNELS}
        self.callback_errors = 0

    def subscribe(self, channel: str, callback: Callable) -> Callable[[], None]:
        """Callbacks must not block. Unsubscribing affects the next publication."""
        if channel not in _CHANNELS or not callable(callback):
            raise ValueError("invalid subscription")
        token = object()
        with self._lock:
            self._listeners[channel][token] = callback

        def unsubscribe():
            with self._lock:
                self._listeners[channel].pop(token, None)

        return unsubscribe

    def publish(self, channel: str, item) -> None:
        if channel not in _CHANNELS or not isinstance(item, _CHANNELS[channel]):
            raise ValueError("invalid field event")
        with self._lock:
            callbacks = tuple(self._listeners[channel].values())
        for callback in callbacks:
            try:
                callback(item)
            except Exception:
                with self._lock:
                    self.callback_errors += 1
