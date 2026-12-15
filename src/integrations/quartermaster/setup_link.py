"""Read completed logs from a handheld's temporary setup page."""

import http.client
import ipaddress
import re
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from urllib.parse import urlencode


LOG_NAME = re.compile(r"quartermaster_[0-9]{8}-[0-9]{6}(?:-[0-9]+)?\.(?:wigle|summary)\.csv\Z")
MAX_LOG = 64 * 1024 * 1024
LOCAL_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class LinkError(ValueError):
    pass


class _Logs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = []
        self.locked = False

    def handle_starttag(self, tag, attrs):
        if tag == "form" and dict(attrs).get("action") == "/unlock":
            self.locked = True
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        if href.startswith("/log/"):
            name = href[5:]
            if LOG_NAME.fullmatch(name) and name not in self.names:
                self.names.append(name)


class HandheldLink:
    def __init__(self, address: str, port: int):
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
        self._cookie = None

    def _request(self, method, path, body=None):
        connection = http.client.HTTPConnection(self.address, self.port, timeout=5)
        headers = {"Accept": "text/html, text/csv"}
        if self._cookie:
            headers["Cookie"] = "qm=" + self._cookie
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            content_type = response.getheader("Content-Type", "").lower()
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdigit() or int(length) > MAX_LOG):
                raise LinkError("The response is too large.")
            data = response.read(MAX_LOG + 1)
            if len(data) > MAX_LOG:
                raise LinkError("The response is too large.")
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
            raise LinkError("The handheld is locked. Reopen its setup screen.")
        if status != 303 or not cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(cookie)
        except Exception as error:
            raise LinkError("The handheld sent an invalid session.") from error
        if "qm" not in jar:
            return False
        value = jar["qm"].value
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise LinkError("The handheld sent an invalid session.")
        self._cookie = value
        return True

    def list_logs(self) -> list[dict]:
        if not self._cookie:
            raise LinkError("Unlock the handheld first.")
        status, content_type, _, data = self._request("GET", "/")
        if status != 200 or "text/html" not in content_type:
            raise LinkError("The setup page is unavailable.")
        page = _Logs()
        page.feed(data.decode("utf-8", "replace"))
        if page.locked:
            self.close()
            raise LinkError("The handheld session ended. Enter its PIN again.")
        return [{"name": name} for name in page.names[:60]]

    def fetch(self, name: str) -> bytes:
        if not self._cookie:
            raise LinkError("Unlock the handheld first.")
        if not isinstance(name, str) or not LOG_NAME.fullmatch(name):
            raise LinkError("Choose a listed log filename.")
        status, content_type, _, data = self._request("GET", "/log/" + name)
        if status != 200 or "text/csv" not in content_type or not data:
            raise LinkError("The log is unavailable. Finish the drive and retry.")
        return data

    def close(self):
        self._cookie = None
