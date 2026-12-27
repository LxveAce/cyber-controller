"""Bound idle time while receiving a request, including one sent in chunks."""

from contextlib import contextmanager
from socket import socket

_SECONDS_FOR_A_PIECE = 30


def limit_body_wait(environ):
    connection = environ.get("werkzeug.socket")
    if isinstance(connection, socket):
        environ["wsgi.input"] = _Body(environ["wsgi.input"], connection)


class _Body:
    def __init__(self, stream, connection):
        self.stream = stream
        self.connection = connection

    @contextmanager
    def _reading(self):
        old = self.connection.gettimeout()
        if old is not None and old <= _SECONDS_FOR_A_PIECE:
            yield
            return
        self.connection.settimeout(_SECONDS_FOR_A_PIECE)
        try:
            yield
        finally:
            self.connection.settimeout(old)

    def read(self, *args):
        with self._reading():
            return self.stream.read(*args)

    def readline(self, *args):
        with self._reading():
            return self.stream.readline(*args)

    def readlines(self, *args):
        with self._reading():
            return self.stream.readlines(*args)

    def __iter__(self):
        while line := self.readline():
            yield line
