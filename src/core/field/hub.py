"""Synchronous delivery of field events on the publishing thread."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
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


_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SubscriberError:
    channel: str
    subscriber: str
    count: int
    error_type: str


class FieldHub:
    def __init__(self):
        self._lock = Lock()
        self._listeners = {name: {} for name in _CHANNELS}
        self._errors: dict[object, SubscriberError] = {}

    @property
    def callback_errors(self) -> int:
        return sum(error.count for error in self.errors())

    def errors(self) -> list[SubscriberError]:
        """Each current subscriber that raised, with how often and its latest error's type.

        The message and traceback go to the log only: an exception's text can hold a path or a
        value that must not reach a page or an export.
        """
        with self._lock:
            return list(self._errors.values())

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
                self._errors.pop(token, None)

        return unsubscribe

    def publish(self, channel: str, item) -> None:
        if channel not in _CHANNELS or not isinstance(item, _CHANNELS[channel]):
            raise ValueError("invalid field event")
        with self._lock:
            callbacks = tuple(self._listeners[channel].items())
        for token, callback in callbacks:
            try:
                callback(item)
            except Exception as exc:
                self._failed(channel, token, callback, exc)

    def _failed(self, channel, token, callback, exc) -> None:
        name = getattr(callback, "__qualname__", None) or repr(callback)
        with self._lock:
            prior = self._errors.get(token)
            # A publication still running after its listener left must not bring the entry back.
            if token in self._listeners[channel]:
                count = prior.count + 1 if prior else 1
                self._errors[token] = SubscriberError(channel, name, count, type(exc).__name__)
        # Every later failure of the same subscriber is counted, not logged, so a subscriber
        # that raises on every sighting cannot flood the log.
        if prior is None:
            _log.error("Field subscriber %s failed on %s", name, channel, exc_info=exc)
