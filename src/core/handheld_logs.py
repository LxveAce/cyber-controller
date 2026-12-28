"""Per-document setup links. A stop may retire a link while its request is in flight."""

import secrets
import socket
import threading
import time
from dataclasses import dataclass

from src.integrations.quartermaster.setup_link import HandheldLink, LinkError, Locked

IDLE = 600
WAIT = 15
ENDED = "Link closed or expired. Set the address again."
UNKNOWN = "Unlock unconfirmed. The attempt may have counted. Check the handheld before reconnecting."


@dataclass(frozen=True)
class Owner:
    login: bytes
    user: str
    document: str
    revision: int


@dataclass
class _Link:
    client: HandheldLink
    generation: str
    deadline: float
    listing: str = ""
    names: tuple[str, ...] = ()
    busy: bool = False
    stream: socket.socket | None = None

    @property
    def target(self):
        return f"{self.client.address}:{self.client.port}"


@dataclass(frozen=True)
class Listing:
    target: str
    revision: str
    names: tuple[str, ...]
    more: int


class Unavailable(LinkError):
    """No device request was started."""


class Rejected(LinkError):
    """The person may re-enter the PIN for this same address."""


class Links:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.links = {}
        self.timer = None
        self.closed = False

    def _drop(self, owner):
        link = self.links.pop(owner)
        link.client.close()
        if link.stream is not None:
            try:
                link.stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                # The response may already have closed the socket.
                link.stream.close()
        if not self.links and self.timer:
            self.timer.cancel()
            self.timer = None

    def _arm(self):
        if self.timer:
            self.timer.cancel()
        delay = min(link.deadline for link in self.links.values()) - self.clock()
        self.timer = threading.Timer(max(0, delay), self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _expire(self):
        with self.lock:
            if self.timer is not threading.current_thread():
                return
            self.timer = None
            for owner in list(self.links):
                if self.links[owner].deadline <= self.clock():
                    self._drop(owner)
            if self.links:
                self._arm()

    def revoke(self, login=None, document=None, *, keep=None, close=False):
        with self.lock:
            self.closed |= close
            for owner in list(self.links):
                if (login is None or owner.login == login) and (document is None or owner.document == document):
                    if owner.revision != keep:
                        self._drop(owner)

    def cancel_all(self):
        self.revoke()

    def close(self):
        self.revoke(close=True)

    def running(self):
        with self.lock:
            return bool(self.links)

    def prepare(self, owner, address, port, stopped):
        client = HandheldLink(address, port)
        with self.lock:
            if self.closed or stopped():
                raise LinkError(ENDED)
            if owner in self.links:
                if self.links[owner].deadline > self.clock():
                    raise LinkError("Disconnect before setting another address.")
                self._drop(owner)
            link = _Link(client, secrets.token_hex(16), self.clock() + IDLE)
            self.links[owner] = link
            self._arm()
            return link.generation, link.target

    def _current(self, owner, generation):
        link = self.links.get(owner)
        if not link or link.generation != generation:
            raise LinkError(ENDED)
        if self.clock() >= link.deadline:
            self._drop(owner)
            raise LinkError(ENDED)
        return link

    def target(self, owner, generation):
        with self.lock:
            link = self._current(owner, generation)
            if link.busy or link.listing:
                raise LinkError("Already unlocking or unlocked.")
            return link.target

    def list_logs(self, owner, generation, stopped, *, pin=None, listing=""):
        with self.lock:
            try:
                link = self._current(owner, generation)
            except LinkError as error:
                raise Unavailable(ENDED) from error
            if stopped() or link.busy or listing != link.listing or (pin is None) != bool(listing):
                raise Unavailable("Wait for the current request or check the latest list.")
            previous = link.deadline
            link.busy = True
            link.deadline = self.clock() + WAIT
            self._arm()

        def guard(stream):
            with self.lock:
                self._current(owner, generation)
                if stopped():
                    raise LinkError(ENDED)
                link.stream = stream
                return max(0.001, link.deadline - self.clock())

        client = link.client
        client.guard = guard
        accepted = pin is None
        try:
            if pin is not None:
                if not client.unlock(pin):
                    raise Rejected("PIN not accepted. This may count as an attempt. Check the handheld.")
                accepted = True
            guard(None)
            names, more = client.log_page()
            with self.lock:
                self._current(owner, generation)
                if stopped():
                    raise LinkError(ENDED)
                link.listing = secrets.token_hex(16)
                link.names = tuple(names)
                link.deadline = self.clock() + IDLE
                self._arm()
                return Listing(link.target, link.listing, link.names, more)
        except Rejected:
            with self.lock:
                self._current(owner, generation)
                link.deadline = previous
                self._arm()
            raise
        except (ValueError, OSError) as error:
            with self.lock:
                if self.links.get(owner) is link:
                    self._drop(owner)
            if isinstance(error, Locked):
                raise
            if not accepted:
                raise LinkError(UNKNOWN) from error
            raise LinkError("Log list unavailable. Check setup and reconnect.") from error
        finally:
            with self.lock:
                client.guard = None
                link.stream = None
                link.busy = False
                if self.links.get(owner) is not link:
                    client.close()


def build(field):
    return Links()
