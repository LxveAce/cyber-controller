from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from src.integrations.quartermaster.setup_link import HandheldLink, LinkError


NAME = "quartermaster_20261214-123456.wigle.csv"


@pytest.fixture
def handheld():
    class Handler(BaseHTTPRequestHandler):
        misses = 0
        html_log = False

        def log_message(self, *args):
            pass

        def answer(self, status, body=b"", content_type="text/html", cookie=False):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if cookie:
                self.send_header("Set-Cookie", "qm=local-session; HttpOnly; SameSite=Strict; Path=/")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path != "/unlock":
                self.answer(404)
            elif type(self).misses >= 5:
                self.answer(429)
            elif body == b"pin=123456":
                self.answer(303, cookie=True)
            else:
                type(self).misses += 1
                self.answer(403)

        def do_GET(self):
            if self.headers.get("Cookie") != "qm=local-session":
                self.answer(200, b"<form>PIN</form>")
            elif self.path == "/":
                self.answer(200, f'<a href="/log/{NAME}">Download</a>'.encode())
            elif self.path == "/log/" + NAME and not self.html_log:
                self.answer(200, b"WigleWifi-1.6\n", "text/csv")
            else:
                self.answer(200, b"<form>PIN</form>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], Handler
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_unlock_list_and_fetch(handheld):
    port, _ = handheld
    link = HandheldLink("127.0.0.1", port)
    assert link.unlock("123456")
    assert link.list_logs() == [{"name": NAME}]
    assert link.fetch(NAME) == b"WigleWifi-1.6\n"
    link.close()
    with pytest.raises(LinkError, match="Unlock"):
        link.fetch(NAME)


def test_lockout_and_html_fetch_are_refused(handheld):
    port, handler = handheld
    link = HandheldLink("127.0.0.1", port)
    for _ in range(5):
        assert not link.unlock("000000")
    with pytest.raises(LinkError, match="locked"):
        link.unlock("123456")
    handler.misses = 0
    assert link.unlock("123456")
    handler.html_log = True
    with pytest.raises(LinkError, match="unavailable"):
        link.fetch(NAME)


def test_address_and_name_bounds(handheld):
    port, _ = handheld
    for address in ("example.com", "8.8.8.8", "169.254.1.1", "::1"):
        with pytest.raises(LinkError):
            HandheldLink(address, port)
    link = HandheldLink("127.0.0.1", port)
    assert link.unlock("123456")
    for name in ("../secret", NAME + "/other", "quartermaster_20261214-123456.wav"):
        with pytest.raises(LinkError):
            link.fetch(name)
