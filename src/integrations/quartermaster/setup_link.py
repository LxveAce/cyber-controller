"""Read completed logs from a handheld's temporary setup page."""

import http.client
import ipaddress
import re
import socket
import time
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from urllib.parse import urlencode

LOG_NAME = re.compile(r"quartermaster_[0-9]{8}-[0-9]{6}(?:-[0-9]+)?\.(?:wigle|summary)\.csv\Z")
MAX_LOG = 64 * 1024 * 1024
LOCAL_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class LinkError(ValueError):
    pass


class UnavailableLog(LinkError):
    """A single file failed, but the session can still serve another file."""


class Locked(LinkError):
    pass


class _Logs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = {}
        self.locked = False
        self.form = False
        self.listed = False

    def handle_data(self, data):
        if re.search(r"\blogs?\b", data, re.IGNORECASE):
            self.listed = True

    def handle_starttag(self, tag, attrs):
        self.form |= tag == "form"
        if tag == "form" and dict(attrs).get("action") == "/unlock":
            self.locked = True
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        if href and href.startswith("/log/"):
            self.listed = True
            name = href[5:]
            if LOG_NAME.fullmatch(name):
                self.names[name] = None


class _SetupSocket(socket.socket):
    """Windows can leave a timed read waiting after another thread calls shutdown."""

    def __init__(self, guard):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.guard = guard

    def sendall(self, *args):
        # The HTTP client can send the headers and body separately.
        self.settimeout(min(5, self.guard(self)))
        return super().sendall(*args)

    def recv_into(self, *args):
        # HTTPResponse uses this for headers and bodies, including chunked replies.
        # Keep the five-second silence limit even when bytes arrive one at a time.
        until = time.monotonic() + 5
        while True:
            remaining = min(self.guard(self), until - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("Setup reply timed out.")
            self.settimeout(min(0.25, remaining))
            try:
                return super().recv_into(*args)
            except TimeoutError:
                if time.monotonic() >= until:
                    raise


class HandheldLink:
    def __init__(self, address: str, port: int, *, guard=None):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as error:
            raise LinkError("Enter a private IPv4 or loopback address.") from error
        if ip.version != 4 or not any(ip in network for network in LOCAL_NETWORKS):
            raise LinkError("Enter a private IPv4 or loopback address.")
        if type(port) is not int or not 1 <= port <= 65535:
            raise LinkError("Enter a valid port.")
        self.address = str(ip)
        self.port = port
        self.guard = guard
        self._cookie = None

    def _request(self, method, path, body=None):
        connection = http.client.HTTPConnection(self.address, self.port, timeout=5)
        headers = {"Accept": "text/html, text/csv"}
        if self._cookie:
            headers["Cookie"] = "qm=" + self._cookie
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            if self.guard:
                connection.auto_open = False
                stream = connection.sock = _SetupSocket(self.guard)
                stream.settimeout(min(5, self.guard(stream)))
                stream.connect((self.address, self.port))
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            content_type = response.getheader("Content-Type", "").lower()
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdigit() or int(length) > MAX_LOG):
                raise UnavailableLog("The response is too large.")
            data = response.read(MAX_LOG + 1)
            if self.guard:
                self.guard(None)
                if length is not None and len(data) != int(length):
                    raise UnavailableLog("Incomplete reply from the handheld.")
            if len(data) > MAX_LOG:
                raise UnavailableLog("The response is too large.")
            return response.status, content_type, response.getheader("Set-Cookie"), data
        except (OSError, http.client.HTTPException) as error:
            raise LinkError("The handheld did not answer. Keep its setup screen open.") from error
        finally:
            connection.close()

    def unlock(self, pin: str) -> bool:
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{6}", pin):
            raise LinkError("Enter the six-digit PIN.")
        status, _, cookie, _ = self._request("POST", "/unlock", urlencode({"pin": pin}))
        if status == 429:
            raise Locked("The handheld is locked. Reopen its setup screen.")
        if self.guard and status != 403 and (status != 303 or not cookie):
            raise LinkError("Unexpected unlock reply.")
        if status != 303 or not cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(cookie)
        except Exception as error:
            raise LinkError("The handheld sent an invalid session.") from error
        if "qm" not in jar:
            if self.guard:
                raise LinkError("Missing handheld session.")
            return False
        value = jar["qm"].value
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise LinkError("The handheld sent an invalid session.")
        self._cookie = value
        return True

    def log_page(self) -> tuple[list[str], int]:
        if not self._cookie:
            raise LinkError("Unlock the handheld first.")
        status, content_type, _, data = self._request("GET", "/")
        if status != 200 or "text/html" not in content_type:
            raise LinkError("The setup page is unavailable.")
        page = _Logs()
        try:
            page.feed(data.decode("utf-8", "replace"))
        except AssertionError as error:
            # HTMLParser rejects malformed marked sections with an assertion.
            raise LinkError("Invalid setup page.") from error
        if page.locked:
            self.close()
            raise LinkError("The handheld session ended. Enter its PIN again.")
        if self.guard and not page.names and (page.form or not page.listed):
            raise LinkError("The setup page did not return a log list.")
        return list(page.names)[:60], max(0, len(page.names) - 60)

    def list_logs(self) -> list[dict]:
        names, _ = self.log_page()
        return [{"name": name} for name in names]

    def fetch(self, name: str) -> bytes:
        if not self._cookie:
            raise LinkError("Unlock the handheld first.")
        if not isinstance(name, str) or not LOG_NAME.fullmatch(name):
            raise LinkError("Choose a listed log filename.")
        status, content_type, _, data = self._request("GET", "/log/" + name)
        if self.guard:
            body = data[:512].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
            if status in (401, 403, 429) or b"/unlock" in body and b"<form" in body:
                raise LinkError("Session ended. Reopen setup on the handheld.")
            if body.startswith(b"<") or content_type.partition(";")[0].strip() != "text/csv":
                raise UnavailableLog("Expected a completed CSV file.")
        if status != 200 or "text/csv" not in content_type or not data:
            raise UnavailableLog("The log is unavailable. Finish the drive and retry.")
        return data

    def close(self):
        self._cookie = None
