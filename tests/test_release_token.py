"""A GitHub token in the environment goes to GitHub's API, and to nothing an answer points on to.

The opener is urllib's own, with the flash core's handler for redirects in it, so the redirect
is followed by the code that follows it in the app. Under it a connection is stood in for. It
notes what would have been sent to which host and answers with the bytes a test gives it.
Nothing leaves this computer.
"""
from __future__ import annotations

import http.client
import io
import urllib.request

import pytest

from src.core import flash_core

API = "https://api.github.com/repos/someone/firmware/releases/latest"
MOVED_TO = "https://objects.githubusercontent.com/the-list-of-the-release"
FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
SERVED_FROM = "https://release-assets.githubusercontent.com/the-file-of-the-release"


def answer(status: str, body: bytes = b"", **headers: str) -> bytes:
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}",
             *(f"{name}: {value}" for name, value in headers.items())]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


class Wire:
    """The hosts of a test: what each answers with, and what each was sent."""

    def __init__(self, monkeypatch, answers: dict):
        self.sent: list = []
        wire = self

        class Socket:
            def __init__(self, raw: bytes):
                self.raw = raw

            def makefile(self, *_how, **_more):
                return io.BytesIO(self.raw)

        class Connection:
            sock = None

            def __init__(self, host, timeout=None, **_how):
                self.host = host

            def set_debuglevel(self, level):
                pass

            def request(self, method, selector, body=None, headers=None, *, encode_chunked=False):
                wire.sent.append((self.host, dict(headers)))

            def getresponse(self):
                response = http.client.HTTPResponse(Socket(answers[self.host]))
                response.begin()
                return response

            def close(self):
                pass

        class Https(urllib.request.HTTPSHandler):
            def https_open(self, request):
                return self.do_open(Connection, request)

        monkeypatch.setattr(flash_core, "_OPENER", urllib.request.build_opener(
            flash_core._AllowlistRedirectHandler(), Https(), urllib.request.ProxyHandler({})))

    def tokens(self) -> list:
        """Each host that was asked, in order, with the token it was sent or None."""
        return [(host, headers.get("Authorization")) for host, headers in self.sent]


@pytest.fixture(autouse=True)
def no_token_from_the_shell(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)


@pytest.mark.parametrize("variable", ["GITHUB_TOKEN", "GH_TOKEN"])
def test_the_token_is_not_passed_on_where_githubs_api_redirects(monkeypatch, variable):
    monkeypatch.setenv(variable, "a-token-of-a-test")
    wire = Wire(monkeypatch, {
        "api.github.com": answer("302 Found", Location=MOVED_TO),
        "objects.githubusercontent.com": answer("200 OK", b'{"tag_name": "v1"}')})

    listed = flash_core._http_get(API)

    assert listed == b'{"tag_name": "v1"}'
    assert wire.tokens() == [("api.github.com", "Bearer a-token-of-a-test"),
                             ("objects.githubusercontent.com", None)]


def test_the_token_goes_to_githubs_api(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "a-token-of-a-test")
    wire = Wire(monkeypatch, {"api.github.com": answer("200 OK", b"{}")})

    flash_core._http_get(API)

    assert wire.tokens() == [("api.github.com", "Bearer a-token-of-a-test")]


def test_with_no_token_none_is_sent(monkeypatch):
    wire = Wire(monkeypatch, {"api.github.com": answer("200 OK", b"{}")})

    flash_core._http_get(API)

    assert wire.tokens() == [("api.github.com", None)]


def test_a_file_is_asked_for_with_no_token(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "a-token-of-a-test")
    wire = Wire(monkeypatch, {
        "github.com": answer("302 Found", Location=SERVED_FROM),
        "release-assets.githubusercontent.com": answer("200 OK", b"THE FILE")})

    path = flash_core.download_to(FILE, str(tmp_path), "fw.bin", lambda line: None)

    assert open(path, "rb").read() == b"THE FILE"
    assert wire.tokens() == [("github.com", None),
                             ("release-assets.githubusercontent.com", None)]


def test_a_request_says_what_asks(monkeypatch):
    wire = Wire(monkeypatch, {"api.github.com": answer("200 OK", b"{}")})

    flash_core._http_get(API)

    ((_host, headers),) = wire.sent
    assert headers["User-Agent"] == flash_core._UA["User-Agent"]


def test_the_token_of_github_goes_before_the_token_of_the_cli(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "the-first")
    monkeypatch.setenv("GH_TOKEN", "the-second")
    wire = Wire(monkeypatch, {"api.github.com": answer("200 OK", b"{}")})

    flash_core._http_get(API)

    assert wire.tokens() == [("api.github.com", "Bearer the-first")]


def test_the_token_goes_to_no_address_that_only_names_the_api(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "a-token-of-a-test")
    wire = Wire(monkeypatch, {"github.com": answer("200 OK", b"{}")})

    flash_core._http_get("https://github.com/someone/firmware?from=api.github.com/repos")

    assert wire.tokens() == [("github.com", None)]


def test_a_request_waits_30_seconds_at_most(monkeypatch):
    from tests.github_stand_in import Answer

    waited: list = []

    class Opener:
        def open(self, request, timeout=None):
            waited.append(timeout)
            return Answer(b"{}")

    monkeypatch.setattr(flash_core, "_OPENER", Opener())

    flash_core._http_get(API)

    assert waited == [30]
