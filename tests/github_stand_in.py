"""GitHub, stood in for.

An opener for the place of ``flash_core._OPENER``. It answers an address with the bytes a test
gives it, in pieces, as the network does. Nothing is fetched.

An answer declares the length of its body, as GitHub's hosts do for a release's file
(``release-assets.githubusercontent.com`` answers with a ``Content-Length`` and with no
``Transfer-Encoding``), and it gives no more than it declared, as ``http.client`` does.
"""
from __future__ import annotations

import email.message
import urllib.error

from src.core import flash_core

ITS_OWN = "the length the body has"


class Answer:
    """One answer. *declares* is the length it says its body has: the real one unless a test
    says another, and None for an answer that declares none. Asked for a number of bytes it
    gives *piece* bytes at most. Asked for all there is, it gives all there is."""

    def __init__(self, body: bytes, declares=ITS_OWN, piece: int = 4096):
        declares = len(body) if declares == ITS_OWN else declares
        self.body = body if declares is None else body[:declares]
        self.piece, self.given, self.asked_for, self.closed = piece, 0, [], False
        self.headers = email.message.Message()
        if declares is not None:
            self.headers["Content-Length"] = str(declares)

    def read(self, most: int = -1) -> bytes:
        self.asked_for.append(most)
        step = len(self.body) if most is None or most < 0 else min(most, self.piece)
        piece = self.body[self.given:self.given + step]
        self.given += len(piece)
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *_failure):
        self.closed = True


class GitHub:
    """The opener. *files* says what each address answers with: bytes, an ``Answer``, or an
    exception that the opening raises. An address it has nothing for is a 404."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        #: Every request that was made, in order, and the address of each.
        self.requests: list = []
        self.asked: list = []
        self.answers: list = []

    def open(self, request, timeout=None):
        address = request.full_url
        self.requests.append(request)
        self.asked.append(address)
        if address not in self.files:
            raise urllib.error.HTTPError(address, 404, "Not Found", email.message.Message(), None)
        served = self.files[address]
        if isinstance(served, Exception):
            raise served
        answer = served if isinstance(served, Answer) else Answer(served)
        self.answers.append(answer)
        return answer


def serve(monkeypatch, files=None) -> GitHub:
    """Put a ``GitHub`` that answers with *files* in the place of the flash core's opener."""
    github = GitHub(files)
    monkeypatch.setattr(flash_core, "_OPENER", github)
    return github
