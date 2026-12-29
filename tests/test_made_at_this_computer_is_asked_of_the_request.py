"""A relay on this computer can also connect over loopback. A local request needs a loopback peer
and its own local Host header, with no trusted proxy or forwarding header. Stand-ins keep
shells, programs and drives out of the test. Settings and passwords stay in the test folder.

In tests/rows/made_at_this_computer_is_asked_of_the_request/report_api.json use
    [{"table":"SWEPT","route":"report_open","method":"POST","path":"/api/reports/sample",
      "body":{}},
     {"table":"policy","method":"GET","path":"/api/uploads/example","access":"other"}]
Use a concrete request that reaches gate_api.asked_here, with null for no JSON body.
For a socket event use {"table":"socket","event":"report_open","body":{}}.
Only add a policy row for a method in the storage, upload or drive inventory. Use its
registered path and choose local, conditional or other.
For a new statement about gate access, append a row such as
    [{"table":"WHAT_THE_NETWORK_READS","source":"SECURITY.md",
      "sentence":"The activity log records each failed proof."}]
"""
from __future__ import annotations

import ast
import base64
import dataclasses
import json
import logging
import os
import re
import subprocess
from functools import cache
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from urllib.parse import urlsplit

import pytest

pytest.importorskip("flask")

from flask import Flask, request  # noqa: E402
from flask.testing import FlaskClient  # noqa: E402
from werkzeug.exceptions import HTTPException  # noqa: E402
from werkzeug.sansio.utils import get_host  # noqa: E402
from werkzeug.test import EnvironBuilder  # noqa: E402

from src.config import settings as app_settings  # noqa: E402
from src.core import backup, firmware_files, host_shell  # noqa: E402
from src.core.backends import sd_backend  # noqa: E402
from src.core.capture_store import CaptureStore  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome  # noqa: E402
from src.core.os_work import OSWorkService  # noqa: E402
from src.core.recon.nmap_runner import NmapInfo  # noqa: E402
from src.core.recon.scan_store import ScanStore  # noqa: E402
from src.core.recon.service import ReconService  # noqa: E402
from src.models.capture import CaptureRecord  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.security import access_gate, web_auth, win_acl  # noqa: E402
from src.security import physical_key as pk  # noqa: E402
from src.security.audit_trail import AuditTrail  # noqa: E402
from src.ui.web import activity_api, board_api, diagnostics_api, gate_api  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402
from tests.rows_loader import Rows  # noqa: E402
from tests.support.gate_home import GateHome  # noqa: E402
from tests.support.node import require_node  # noqa: E402
from tests.support.web_inputs import web_inputs as web_inputs  # noqa: E402

PASS = "test-pass-123"
CSRF = "tok"
GENERATED = "a-generated-password-of-the-test"
NMAP_PATH = "C:\\Tools\\nmap.exe"
PORT = "PORT-OF-A-TEST"
#: The address the app listens on, which Werkzeug's server writes into every request.
BIND, BIND_PORT = "127.0.0.1", 5000
#: The one-time token the app hands the window it opens.
WINDOW_TOKEN = "the-token-of-the-window"


@dataclasses.dataclass(frozen=True)
class Form:
    """None represents a request without a Host header."""
    name: str
    app: dict
    host: str | None = "localhost"
    headers: dict = dataclasses.field(default_factory=dict)
    peer: str = "127.0.0.1"
    #: Whether 127.0.0.1 would take the same request: it came from this computer, with no
    #: proxy set and no forwarded header, and only its Host kept it from being taken.
    address_works: bool = False


#: A proxy on this computer that says whom it speaks for.
FORWARDED = Form("forwarded", {}, headers={"X-Forwarded-For": "198.51.100.9"})
#: A proxy the app was told to trust: behind it every request comes from this computer.
BEHIND_A_PROXY = Form("behind a trusted proxy", {"trusted_proxies": ["127.0.0.1"]})
#: A relay on this computer that adds nothing: the browser still wrote the address it reached.
RELAYED = Form("relayed", {}, host="192.168.1.20:5000", address_works=True)
#: An HTTP/1.0 request handed on by a relay from the loopback address, with no Host at all.
#: Werkzeug then gives the address the server listens on as the request's host.
HEADERLESS = Form("no Host", {}, host=None, address_works=True)
MADE_HERE = Form("made here", {})
#: Another device, with the app open to the network.
FROM_THE_NETWORK = Form("from the network", {"host_shell_loopback": False},
                        host="192.168.1.20:5000", peer="192.168.1.50")
NOT_MADE_HERE = [pytest.param(form, id=form.name)
                 for form in (FORWARDED, BEHIND_A_PROXY, RELAYED, HEADERLESS)]
#: Every way a person at this computer reaches the app today, each at a port of its own.
AT_THIS_COMPUTER = [
    MADE_HERE,
    Form("127.0.0.1 at a port", {}, host="127.0.0.1:5000"),
    Form("[::1] at a port", {}, host="[::1]:49152", peer="::1"),
    Form("[::ffff:127.0.0.1] at a port", {}, host="[::ffff:127.0.0.1]:8080",
         peer="::ffff:127.0.0.1"),
    Form("the app's own window", {"desktop_token": WINDOW_TOKEN}, host="127.0.0.1:61234"),
]


def written(environ: dict, form: Form) -> None:
    """Reproduce the peer, Host and forwarding headers while keeping the server address fixed."""
    environ.update(REMOTE_ADDR=form.peer, SERVER_NAME=BIND, SERVER_PORT=str(BIND_PORT))
    if form.host is None:
        environ.pop("HTTP_HOST", None)
        environ["SERVER_PROTOCOL"] = "HTTP/1.0"
    else:
        environ["HTTP_HOST"] = form.host
    environ.update({"HTTP_" + name.upper().replace("-", "_"): value
                    for name, value in form.headers.items()})


def client_of(form: Form) -> type[FlaskClient]:
    """Apply the same request form to the socket handshake."""
    class Client(FlaskClient):
        def _request_from_builder_args(self, args, kwargs):
            asked = super()._request_from_builder_args(args, kwargs)
            written(asked.environ, form)
            return asked
    return Client


def cookie_name(form: Form) -> str:
    """The name the test client looks a cookie up by for a request in *form*."""
    return urlsplit("//" + get_host("http", form.host, (BIND, BIND_PORT))).hostname or "localhost"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path, web_inputs):
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASS)
    monkeypatch.delenv("CC_WEB_HOST_SHELL", raising=False)
    monkeypatch.delenv("CC_WEB_ALLOW_LAN", raising=False)


class Rig:
    """The real app with a person signed in, asked in one form. Whatever the routes protect
    notes in *reached* that it was reached."""

    def __init__(self, tmp_path, form: Form, reached: list, **how):
        self.form, self.reached, self.scans = form, reached, tmp_path / "scans"
        bus = EventBus()
        self.app, self.socketio = webapp.create_app(
            how.pop("devices", DeviceManager()), how.pop("engine", FlashEngine()), bus,
            TargetPool(bus), **{"host_shell_loopback": True, "recon": self._recon,
                                "trusted_proxies": None, **form.app, **how})
        self.app.test_client_class = client_of(form)
        self.csrf = CSRF
        self.client = self.sign_in()
        #: What was asked of the app: the endpoint of each request, the event of each socket emit.
        self.asked = []

    def _recon(self, start_thread):
        return ReconService(ScanStore(self.scans), find_nmap=self._find_nmap,
                            start_thread=start_thread)

    def _find_nmap(self, configured):
        # Asking whether a file is Nmap runs it. With no path the app looks on PATH.
        if configured is None:
            return None
        self.reached.append(f"asked whether {configured} is Nmap")
        return NmapInfo(configured, "7.95")

    @property
    def creds(self):
        return self.app.extensions["cc_web_credentials"]

    def sign_in(self):
        client = self.app.test_client()
        if self.form.app.get("desktop_token") == WINDOW_TOKEN:
            # The window signs in as the app opens it: by its one-time token, at 127.0.0.1.
            assert client.get(f"/desktop-auth?token={WINDOW_TOKEN}").status_code == 302
            with client.session_transaction(base_url=f"http://{self.form.host}") as sess:
                self.csrf = sess["csrf"]
            return client
        # The test client keeps a cookie under a name it cannot read back for an IPv6 Host, so
        # the session is made at localhost and given to the name the form's requests go to.
        with client.session_transaction() as sess:
            sess.update(authenticated=True, user="admin", csrf=CSRF,
                        cred_gen=self.creds.generation)
        client.set_cookie("session", client.get_cookie("session").value,
                          domain=cookie_name(self.form))
        return client

    def ask(self, path, method="GET", client=None, headers=None, **how):
        self.asked.append(self.app.url_map.bind("localhost").match(urlsplit(path).path, method)[0])
        return (client or self.client).open(
            path, method=method, headers={"X-CSRF-Token": self.csrf, **(headers or {})}, **how)

    def socket(self):
        sio = self.socketio.test_client(self.app, flask_test_client=self.client,
                                        auth={"csrf": self.csrf})
        assert sio.is_connected()
        emit = sio.emit

        def noted(event, *args, **kwargs):
            self.asked.append(event)
            return emit(event, *args, **kwargs)

        sio.emit = noted
        return sio

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def reached():
    return []


@pytest.fixture
def rig(tmp_path, reached):
    made = []

    def make(form, **how):
        made.append(Rig(tmp_path, form, reached, **how))
        return made[-1]

    yield make
    for one in made:
        one.close()


def noted(reached, what, answer=None):
    def stand_in(*_args, **_kwargs):
        reached.append(what)
        return answer
    return stand_in


def refused_as_not_here(answer) -> bool:
    return answer.status_code == 403 and (answer.get_json() or {}).get("error") == "not_here"


def made_here_with(**environ) -> tuple[str, bool]:
    """A value of None removes the corresponding key from the request."""
    asked = EnvironBuilder(environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_environ()
    asked.update(environ)
    asked = {key: value for key, value in asked.items() if value is not None}
    with Flask(__name__).request_context(asked):
        return request.host, gate_api.made_here(False)


#: Every form of Host, with whether a request that writes it is made here, and why. What is not
#: plainly this computer's own loopback name is not, and no form raises. No name is looked up.
HOSTS = [
    ("localhost", True, "this computer's own name"),
    ("LOCALHOST:5000", True, "a name is the same in any case, and the port is no part of it"),
    ("127.0.0.1:5000", True, "the loopback address"),
    ("127.0.0.2", True, "every address of 127.0.0.0/8 is loopback"),
    ("[::1]:5000", True, "the IPv6 loopback address"),
    ("[::ffff:127.0.0.1]:5000", True, "the loopback address written in IPv6, which Python's "
                                      "ipaddress takes for loopback"),
    ("localhost.", False, "with the last dot it is not the plain name"),
    ("localhost.example.net", False, "another computer's name that begins with localhost"),
    ("127.0.0.1.example.net", False, "another computer's name that begins with 127."),
    ("127.1", False, "a short form of an address that ipaddress does not read"),
    ("0.0.0.0", False, "the address of every interface, which is no loopback"),
    ("0x7f.0.0.1", False, "an address in hex that ipaddress does not read"),
    ("2130706433", False, "an address as one number that ipaddress does not read"),
    ("", False, "no name at all"),
    ("   ", False, "spaces, which Werkzeug gives as no host"),
    ("[::1", False, "a bracket that is not closed, which Werkzeug gives as no host"),
    ("[1:2:3]:5000", False, "brackets around no address, which urlsplit refuses"),
    ("localhost:notaport", False, "a port that is no number, which Werkzeug gives as no host"),
    ("user@localhost", False, "a name with a user in it, which Werkzeug gives as no host"),
    ("localhost,192.168.1.20", False, "two hosts, which Werkzeug gives as no host"),
    ("localhost\r\nX-Forwarded-For: 198.51.100.9", False, "a line break in the Host"),
    ("localhost\x00", False, "a NUL in the Host"),
    ("a" * 290 + ".localhost", False, "a name of 300 characters, under localhost"),
    ("l\u043ecalhost", False, "localhost with a Cyrillic o, which Werkzeug gives as no host"),
    ("192.168.1.20:5000", False, "the address of this computer on the network"),
    ("example.com", False, "another computer's name"),
]


@pytest.mark.parametrize("host, here, why", [
    pytest.param(host, here, why, id=f"{host[:40]!r}") for host, here, why in HOSTS])
def test_made_here_reads_the_host(host, here, why):
    assert made_here_with(HTTP_HOST=host)[1] is here, why


#: Each Host a request may carry that is not there, with how it reaches the app. The server
#: listens on this computer's loopback address, so Werkzeug's fallback would name this computer.
NO_HOST = [
    pytest.param(None, id="no Host header, as HTTP/1.0 sends"),
    pytest.param("", id="a Host header that is empty"),
    pytest.param("   ", id="a Host header of blanks only"),
    pytest.param("localhost,localhost", id="two Host headers, as Werkzeug's server joins them"),
    pytest.param("localhost, localhost", id="two Host headers, as a test client joins them"),
]


@pytest.mark.parametrize("host", NO_HOST)
@pytest.mark.parametrize("bind", ["127.0.0.1", "0.0.0.0"])
def test_a_request_that_carries_no_host_of_its_own_is_not_made_here(bind, host):
    """The request itself has to name this computer. Werkzeug gives the address the server
    listens on when there is no Host header, and that is this computer's on a loopback bind."""
    assert made_here_with(HTTP_HOST=host, SERVER_NAME=bind, SERVER_PORT="5000")[1] is False


def test_a_request_whose_host_names_another_address_is_not_made_here(rig, reached, monkeypatch):
    """A port relay on this computer hands the connection on from 127.0.0.1 and adds no
    forwarded header. The browser still wrote the address it reached in Host."""
    monkeypatch.setattr(pk, "key_drives", noted(reached, "key drives", []))
    signed_in = "Basic " + base64.b64encode(f"admin:{PASS}".encode()).decode()
    answer = rig(RELAYED).app.test_client().get("/api/gate/drives",
                                                headers={"Authorization": signed_in})
    assert refused_as_not_here(answer), answer.get_data(as_text=True)
    assert reached == []


@pytest.mark.parametrize("form", [RELAYED, HEADERLESS], ids=lambda form: form.name)
def test_the_request_log_writes_a_request_not_made_here_as_from_the_network(
        rig, monkeypatch, caplog, form):
    monkeypatch.setattr(pk, "key_drives", lambda: [])
    caplog.set_level(logging.DEBUG, logger="src.ui.web")
    r = rig(form)

    r.socket()
    r.ask("/api/gate/drives")

    assert [record.getMessage() for record in caplog.records
            if record.name == "src.ui.web.request_log"] == [
        "GET /api/gate/drives 403 from the network"]
    assert "WebSocket client authenticated from the network" in [
        record.getMessage() for record in caplog.records if record.name == "src.ui.web.app"]


# Each route has a stand-in that records whether the request reached the protected operation.

@dataclasses.dataclass
class Asked:
    form: Form
    rig: object
    monkeypatch: pytest.MonkeyPatch
    reached: list
    tmp_path: object
    made: list = dataclasses.field(default_factory=list)

    def make(self, **how) -> Rig:
        self.made.append(self.rig(self.form, **how))
        return self.made[-1]

    def stand_in(self, owner, name, what, answer=None):
        self.monkeypatch.setattr(owner, name, noted(self.reached, what, answer))


def sweeps(route: str):
    def marked(row):
        row.route = route
        return row
    return marked


@sweeps("gate_drives")
def gate_drives(asked):
    asked.stand_in(pk, "key_drives", "key drives", [])
    return refused_as_not_here(asked.make().ask("/api/gate/drives"))


@sweeps("gate_password")
def gate_password(asked):
    asked.stand_in(access_gate, "prove", "gate asked", (False, "no"))
    return refused_as_not_here(asked.make().ask("/api/gate/password", "POST", json={"new": "x"}))


@sweeps("os_choices")
def os_choices(asked):
    asked.stand_in(OSWorkService, "choices", "drives offered", [])
    return asked.make().ask("/api/os/choices").status_code == 403


def stops(reached, what):
    """A stand-in that notes *what* was reached and ends the route there, with a status of its
    own: what would follow reads the app's own state."""
    def stand_in(*_args, **_kwargs):
        reached.append(what)
        raise gate_api._Refused(418, "stand_in", what)
    return stand_in


@sweeps("diagnostics_make")
def diagnostics_report(asked):
    asked.monkeypatch.setattr(diagnostics_api, "sent", stops(asked.reached, "report asked"))
    return refused_as_not_here(asked.make().ask("/api/diagnostics", "POST", json={}))


@sweeps("activity_log_clear")
def activity_log_clear(asked):
    asked.monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    asked.stand_in(activity_api, "proved", "log cleared")
    trail = AuditTrail(asked.tmp_path / "audit-trail.jsonl")
    return refused_as_not_here(
        asked.make(audit=trail).ask("/api/activity-log/clear", "POST", json={}))


@sweeps("api_firmware_file_take")
def firmware_file_upload(asked):
    asked.stand_in(firmware_files, "take", "file taken", "fw.bin")
    return refused_as_not_here(asked.make().ask(
        "/api/firmware-files?name=fw.bin", "POST", data=b"\xe9",
        headers={"Content-Type": "application/octet-stream"}))


class _Engine(FlashEngine):
    def __init__(self, reached):
        super().__init__()
        self.reached = reached

    def flash_file_outcome(self, *_args, **_kwargs):
        self.reached.append("file flashed")
        return FlashOutcome(True, wrote=True)


@sweeps("api_flash_file")
def flash_file_at_a_place(asked):
    devices = DeviceManager()
    devices.add_device(Device(port=PORT, name="a board of the test"))
    kept = firmware_files.take("placed.bin", 64, lambda _size: b"\xe9" + b"\x00" * 63)
    try:
        answer = asked.make(devices=devices, engine=_Engine(asked.reached)).ask(
            "/api/flash-file", "POST",
            json={"port": PORT, "name": kept, "place": "0x9000", "confirm": True})
    finally:
        firmware_files.delete(kept)
    return refused_as_not_here(answer)


class _ProbeEngine(FlashEngine):
    def __init__(self, reached):
        super().__init__()
        self.reached = reached

    def is_port_busy(self, _port):
        self.reached.append("port asked for a probe")
        return False


@sweeps("api_detect_cyd")
def cyd_probe(asked):
    # No confirmation is sent, so the probe itself never starts.
    devices = DeviceManager()
    devices.add_device(Device(port=PORT, name="a board of the test"))
    answer = asked.make(devices=devices, engine=_ProbeEngine(asked.reached)).ask(
        "/api/board/cyd", "POST", json={"port": PORT})
    return refused_as_not_here(answer)


#: What a person at this computer who reached the app by another name, or by none, is told.
USE_THE_ADDRESS = "On this computer, use 127.0.0.1 or localhost with the same port."


def refusal(what: str, form: Form, *, alone: bool) -> str:
    """Offer 127.0.0.1 only if changing the address alone would admit this request. Some routes
    also require a local-only bind.
    """
    tail = " while the app is open to this computer alone." if alone else "."
    words = f"{what} only at this computer: in the app's own window, or in a browser on it{tail}"
    told = form.address_works and not (alone and form.app.get("host_shell_loopback") is False)
    return words + (" " + USE_THE_ADDRESS if told else "")


def shell_words(form: Form) -> str:
    return "[" + refusal("The host shell opens", form, alone=False) + " No shell was started.]\r\n"


def shell_stand_in(monkeypatch, reached):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")

    class Shell:
        def __init__(self, _output, *, on_exit):
            reached.append("shell made")

        def start(self):
            reached.append("shell started")

        def write(self, text):
            reached.append(f"shell typed {text!r}")

        def kill(self):
            pass

    monkeypatch.setattr(host_shell, "HostShellSession", Shell)


def said(sio) -> list[tuple[str, dict]]:
    return [(event["name"], event["args"][0]) for event in sio.get_received()]


@sweeps("host_shell_open")
def host_shell_open(asked):
    shell_stand_in(asked.monkeypatch, asked.reached)
    sio = asked.make().socket()
    sio.emit("host_shell_open")
    return said(sio) == [("host_shell_output", {"text": shell_words(asked.form)}),
                         ("host_shell_status", {"open": False})]


@sweeps("api_remote_access")
def generated_password(asked):
    r = asked.make()
    r.creds.generated_password = GENERATED
    answer = r.ask("/api/remote-access")
    if GENERATED in answer.get_data(as_text=True):
        asked.reached.append("generated password shown")
    body = answer.get_json()
    return body["password"] is None and body["revealed"] is False


def nmap_words(form: Form) -> str:
    return refusal("The Nmap program is chosen", form, alone=True)


def choose_nmap(r):
    return r.ask("/api/recon/engines/nmap", "POST", json={"path": NMAP_PATH})


@sweeps("recon_set_nmap")
def nmap_program(asked):
    answer = choose_nmap(asked.make())
    return answer.status_code == 403 and answer.get_json() == {
        "error": "local_only", "message": nmap_words(asked.form)}


def password_words(form: Form) -> str:
    return refusal("The web login password is changed", form, alone=False) + " Nothing was changed."
SET = {"new_password": "a-new-pass-456", "username": "admin", "current_password": PASS}
FORGET = {"reset": True, "current_password": PASS}


def watch_the_password_store(monkeypatch, reached):
    for name in ("apply_web_password", "clear_and_rotate"):
        real = getattr(web_auth, name)

        def watched(*args, _real=real, _name=name, **kwargs):
            reached.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(web_auth, name, watched)


@sweeps("api_web_password")
def web_password(asked):
    watch_the_password_store(asked.monkeypatch, asked.reached)
    answer = asked.make().ask("/api/web-password", "POST", json=SET)
    return answer.status_code == 403 and answer.get_json() == {"error": password_words(asked.form)}


RECOVERED = "correct horse battery"


@sweeps("api_captures")
def recovered_key(asked):
    store = CaptureStore()
    store.add(CaptureRecord(bssid="02:00:00:00:00:01", ssid="LabNet", capture_type="pmkid",
                            crack_status="cracked", password=RECOVERED))
    answer = asked.make(capture_store=store).ask("/api/captures")
    if RECOVERED in answer.get_data(as_text=True):
        asked.reached.append("recovered key shown")
    body = answer.get_json()
    return body.get("keys_shown") is False and body["captures"][0]["password"] == ""


@sweeps("connect")
def socket_room(asked):
    from src.ui.web import crack_file_api, tool_lines

    rooms = []
    asked.monkeypatch.setattr(webapp, "join_room", rooms.append)
    made = asked.make()
    socket = made.socket()
    made.asked.append("connect")
    socket.disconnect()
    expected = crack_file_api.HERE if asked.form in AT_THIS_COMPUTER else tool_lines.ELSEWHERE
    assert rooms == [expected]
    if crack_file_api.HERE in rooms:
        asked.reached.append(crack_file_api.HERE)
    return not asked.reached


@sweeps("api_ble_history_storage_choice")
def ble_storage(asked):
    made = asked.make()
    asked.stand_in(app_settings, "patch_settings", "storage choice")
    answer = made.ask("/api/ble-history/storage", "POST", json={"mode": "memory"})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json["selected"] == "memory"
    return refused_as_not_here(answer)


@sweeps("api_ble_history_segment_delete")
def ble_segment(asked):
    history = SimpleNamespace(delete_segment=noted(asked.reached, "segment", True))
    answer = asked.make(ble_history=history).ask(
        "/api/ble-history/segments", "DELETE",
        json={"name": "ble-000000001-0123456789abcdef.jsonl"})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json == {"removed": True}
    return refused_as_not_here(answer)


@sweeps("api_settings_post")
def reset_settings(asked):
    made = asked.make()
    asked.stand_in(app_settings, "reset_settings", "reset", (app_settings.load_settings(), [], 0))
    answer = made.ask("/api/settings", "POST", json={"reset": True})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json["reset"]
    return refused_as_not_here(answer)


@sweeps("api_settings_post")
def change_upload_key(asked):
    made = asked.make()
    asked.stand_in(app_settings, "patch_settings", "upload key", app_settings.load_settings())
    answer = made.ask("/api/settings", "POST", json={"uploads": {"wigle_token": "sample"}})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json["ok"]
    return refused_as_not_here(answer)


@sweeps("api_wardrive_upload")
def wardrive_file(asked):
    from src.core import wardrive_upload
    from src.core.uploads import keys

    def upload(method, url, headers, body, timeout):
        asked.reached.append("upload")
        return 200, '{"success":true}'

    made = asked.make()
    path = asked.tmp_path / "drive.csv"
    isfile = os.path.isfile

    def check_file(name):
        if name != str(path):
            return isfile(name)
        asked.reached.append("file check")
        return True

    asked.monkeypatch.setattr(os.path, "isfile", check_file)
    path.write_bytes(b"local file")
    asked.monkeypatch.setattr(wardrive_upload, "https_request", upload)
    asked.monkeypatch.setattr(keys, "key", lambda service: "synthetic")
    answer = made.ask("/api/wardrive/upload", "POST", json={"path": str(path)})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200
        assert asked.reached == ["file check", "upload"]
    return refused_as_not_here(answer)


@sweeps("uploads_retry")
def retry_upload(asked):
    made = asked.make()
    queue = SimpleNamespace(retry=noted(asked.reached, "retry", {"ok": True}))
    asked.stand_in(made.app.extensions["cc_field"], "service", "queue lookup", queue)
    answer = made.ask("/api/uploads/retry", "POST", json={"file_key": "sample.csv"})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json == {"ok": True}
        assert asked.reached == ["queue lookup", "retry"]
    return refused_as_not_here(answer)


@sweeps("api_os_drives")
def os_drives(asked):
    asked.stand_in(sd_backend, "detect_sd_cards", "drive scan", [])
    answer = asked.make().ask("/api/os/drives")
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200 and answer.json == []
    return refused_as_not_here(answer)


def uf2_choice(asked, **selection):
    engine = FlashEngine()
    made = asked.make(engine=engine)
    asked.stand_in(engine, "load_profile", "profile", FirmwareProfile(backend="uf2"))
    asked.stand_in(engine, "is_port_busy", "busy check", False)

    def flash(port, profile, **kwargs):
        asked.reached.append(("drive", profile.raw.get("uf2_selected_drive")))
        return FlashOutcome(True)

    asked.monkeypatch.setattr(engine, "flash_outcome", flash)
    asked.monkeypatch.setattr(made.app.extensions["cc_runtime_work"], "dispatch",
                              lambda start, work, label, **kwargs: work())
    answer = made.ask("/api/flash", "POST", json={
        "profile_id": "Meshtastic", "variant": "rak4631", "unproven": True, **selection})
    if asked.form in AT_THIS_COMPUTER:
        assert answer.status_code == 200
        assert asked.reached == ["profile", "busy check", ("drive", selection.get("uf2_drive"))]
    return refused_as_not_here(answer)


@sweeps("api_flash")
def named_uf2_drive(asked):
    return uf2_choice(asked, uf2_drive="an-identified-drive")


@sweeps("api_flash")
def automatic_uf2_drive(asked):
    return uf2_choice(asked)


@sweeps("hostradio_state")
def radio_state(asked):
    made = asked.make()
    asked.monkeypatch.setattr(made.app.extensions["cc_field"], "service", lambda name: None)
    answer = made.ask("/api/hostradio/state?brief=1")
    if answer.get_json()["local"]:
        asked.reached.append("local controls")
    return not asked.reached


@sweeps("drive_save_prefs")
def gps_host(asked):
    made = asked.make()
    field = made.app.extensions["cc_field"]
    drive = SimpleNamespace(preferences=lambda: {"gps": {}})
    asked.monkeypatch.setattr(field, "service", {"drive": drive}.get)
    asked.stand_in(field, "patch_settings", "network GPS service")
    answer = made.ask("/api/drive/prefs", "POST", json={"gps": {"gpsd_host": "192.0.2.1"}})
    return answer.status_code == 403 and answer.get_json() == {
        "error": "Set a network GPS service at this computer."}


@sweeps("api_map_file_import")
def map_file(asked):
    from src.core import wardrive_import

    asked.stand_in(wardrive_import, "import_file", "map file", {"ok": True})
    answer = asked.make().ask("/api/maps/import-file", "POST", json={})
    return answer.status_code == 403 and answer.get_json()["code"] == "not_here"


def trail_row(route, method, path, operation, result):
    from src.core import map_trails
    from src.ui.web import map_trail_api

    @sweeps(route)
    def row(asked):
        asked.stand_in(map_trails, operation, operation, result)
        answer = asked.make().ask(path, method, json={"points": []})
        return answer.status_code == 403 and answer.get_json() == {
            "error": map_trail_api.HERE_ONLY}

    row.__name__ = route
    return row


@sweeps("api_crack_file")
def local_capture(asked):
    from src.ui.web import crack_file_api

    answer = asked.make().ask("/api/crack/file", "POST", json={})
    if answer.status_code == 403 and answer.get_json()["error"] == (
            "per-run authorized-use consent is required"):
        asked.reached.append("consent check")
    return answer.status_code == 403 and answer.get_json()["error"] == crack_file_api.ONLY_HERE


def update_row(route, suffix):
    @sweeps(route)
    def row(asked):
        # The next check needs an app window or a valid body. Neither is supplied.
        answer = asked.make().ask("/api/updates/install" + suffix, "POST", json={"bad": True})
        if (answer.status_code, answer.get_json()["error"]) in (
                (403, "not_in_window"), (400, "invalid")):
            asked.reached.append("window or body check")
        return refused_as_not_here(answer)

    row.__name__ = route
    return row


def field_row(route, method, path, body=None):
    """Stop at the first successful local check, before a device can be opened."""
    from src.core.sdr import discovery

    @sweeps(route)
    def row(asked):
        check = gate_api.asked_here
        stop = stops(asked.reached, route)

        def before_work(*args, **kwargs):
            check(*args, **kwargs)
            stop()

        made = asked.make()
        matched = made.app.url_map.bind("localhost").match(urlsplit(path).path, method)
        assert matched[0] == route, (route, method, path, matched[0])
        field = made.app.extensions["cc_field"]
        store = field.service("drive_store") if route == "qm_import_folder" else None
        asked.monkeypatch.setattr(field, "service", {"drive_store": store}.get)
        asked.monkeypatch.setattr(discovery, "list_receivers", lambda: pytest.fail("discovery"))
        asked.monkeypatch.setattr(gate_api, "asked_here", before_work)
        answer = made.ask(path, method, json=body)
        if asked.reached:
            assert answer.status_code == 418
        return refused_as_not_here(answer)

    row.__name__ = route
    return row


@sweeps("api_sd_write")
def sd_write_row(asked):
    check = board_api.asked_here
    stop = stops(asked.reached, "api_sd_write")

    def before_work(*args, **kwargs):
        check(*args, **kwargs)
        stop()

    made = asked.make()
    asked.monkeypatch.setattr(board_api, "asked_here", before_work)
    answer = made.ask("/api/sd/write", "POST", json={"confirm": True})
    if asked.reached:
        assert answer.status_code == 418
    return refused_as_not_here(answer)


FIELD = [
    field_row("uploads_test", "POST", "/api/uploads/test", {"service": "wigle"}),
    field_row("uploads_stats_refresh", "POST", "/api/uploads/stats/refresh", {"service": "wigle"}),
    field_row("uploads_stats_sign_in", "POST", "/api/uploads/stats/sign-in", {}),
    field_row("uploads_stats_sign_out", "POST", "/api/uploads/stats/sign-out", {}),
    field_row("uploads_preview", "GET", "/api/uploads/preview?file=sample.csv&service=wigle"),
    field_row("uploads_key_save", "POST", "/api/uploads/keys"),
    field_row("uploads_key_delete", "DELETE", "/api/uploads/keys/wigle"),
    field_row("uploads_enqueue", "POST", "/api/uploads/queue"),
    field_row("aircraft_viewer", "POST", "/api/aircraft/viewer"),
    field_row("aircraft_download", "GET", "/api/aircraft/captures/sample/csv"),
    field_row("aircraft_delete", "DELETE", "/api/aircraft/captures/sample"),
    field_row("drive_start", "POST", "/api/drive/sessions", {"boards": {"device": "test"}}),
    field_row("drive_file", "GET", "/api/drive/sessions/sample/files/export/sample.csv"),
    field_row("drive_file_delete", "DELETE", "/api/drive/sessions/sample/files/export/sample.csv"),
    field_row("api_map_file_convert", "POST", "/api/maps/convert-file"),
    field_row("api_map_tile_cache", "POST", "/api/maps/tile-cache"),
    field_row("api_map_camera_file", "POST", "/api/maps/camera-file"),
    field_row("lora_listen", "POST", "/api/lora/listen"),
    field_row("qm_import_folder", "POST", "/api/qm/import/folder"),
    field_row("scanners_link", "POST", "/api/scanners/link"),
    field_row("scanners_firmware_folder", "POST", "/api/scanners/firmware/folder"),
    *[field_row(f"hostradio_{name}", "POST", f"/api/hostradio/{name}")
      for name in ("refresh", "sweep", "ble", "deepscan", "programs")],
    *[field_row(f"sdr_{name}", "POST", f"/api/sdr/receivers/sample/{name}")
      for name in ("check", "calibrate", "correction")],
    field_row("sdr_set_program", "POST", "/api/sdr/programs"),
    field_row("sdr_start", "POST", "/api/sdr/jobs"),
    field_row("sdr_sweep", "POST", "/api/sdr/spectrum"),
    field_row("sdr_listen_state", "GET", "/api/sdr/listen/state?receivers=1"),
    field_row("sdr_listen_start", "POST", "/api/sdr/listen"),
    field_row("sdr_recording_get", "GET", "/api/sdr/recordings/sample"),
    field_row("sdr_recording_delete", "DELETE", "/api/sdr/recordings/sample"),
]


@sweeps("api_qflipper_control")
def flipper_folder(asked):
    from src.core import qflipper_tool

    asked.stand_in(qflipper_tool, "find_qflipper", "folder backup",
                   qflipper_tool.QFlipperTools(None, None, "PATH"))
    return refused_as_not_here(asked.make().ask("/api/qflipper/control", "POST",
                                               json={"op": "backup"}))


CUSTOM = {"engine": "nmap", "targets": "192.0.2.1", "command": "-iL list.txt"}


@sweeps("recon_check")
def custom_check(asked):
    from src.ui.web import recon_api

    asked.stand_in(recon_api._Plan, "answer", "preview", {})
    return refused_as_not_here(asked.make().ask("/api/recon/check", "POST", json=CUSTOM))


@sweeps("recon_start")
def custom_start(asked):
    asked.stand_in(ReconService, "nmap", "program lookup")
    return refused_as_not_here(asked.make().ask(
        "/api/recon/scans", "POST", json={**CUSTOM, "confirm": True}))


@sweeps("recon_export")
def original_xml(asked):
    asked.stand_in(ReconService, "exists", "scan lookup", False)
    return refused_as_not_here(asked.make().ask("/api/recon/scans/sample/export?format=xml"))


HELD = [gate_drives, gate_password, os_choices, diagnostics_report, activity_log_clear,
        firmware_file_upload, flash_file_at_a_place, cyd_probe]
ASKED_NOW = [
    custom_check, custom_start, original_xml,
    host_shell_open, generated_password, nmap_program, web_password, recovered_key,
    socket_room, radio_state, gps_host, map_file, local_capture, flipper_folder,
    field_row("api_flash", "POST", "/api/flash", {"profile_id": "ESP32 Marauder",
                                                 "pre_backup": True}),
    trail_row("api_map_trails", "GET", "/api/maps/trails", "known", []),
    trail_row("api_map_trail_open", "GET", "/api/maps/trails/test.geojson", "load", []),
    trail_row("api_map_trail_save", "POST", "/api/maps/trails", "save", "test.geojson"),
    update_row("update_install_start", ""),
    update_row("update_install_restart", "/restart"),
    update_row("update_install_notice", "/notice"),
    update_row("update_install_go_back", "/go-back"),
]

#: Every endpoint behind ``gate_api.asked_here`` and the OS writer's own check, by its name, with
#: what it is sent and the first thing of the app it reaches once the request is taken.
ENDPOINTS = [
    ("api_backup", "POST", "/api/backup", {"json": {"port": PORT}},
     (DeviceManager, "list_devices")),
    ("api_backups", "GET", "/api/backups", {}, (backup, "known")),
    ("api_uf2_drives", "GET", "/api/uf2/drives", {}, (FlashEngine, "uf2_drives")),
    ("api_sd_drives", "GET", "/api/sd/drives", {}, (sd_backend, "detect_sd_cards")),
    ("api_sd_images", "GET", "/api/sd/images?profile=pwnagotchi", {},
     (sd_backend, "discover_images")),
    ("api_backup_check", "POST", "/api/backups/check", {"json": {"name": "kept.bin"}},
     (backup, "path_of")),
    ("api_backup_delete", "DELETE", "/api/backups/kept.bin", {}, (backup, "path_of")),
    ("api_restore", "POST", "/api/restore",
     {"json": {"port": PORT, "name": "kept.bin", "confirm": True}},
     (DeviceManager, "list_devices")),
    ("gate_drives", "GET", "/api/gate/drives", {}, (pk, "key_drives")),
    *[(route, "POST", f"/api/gate/{name}", {"json": {}}, (gate_api, "sent"))
      for route, name in (("gate_password", "password"), ("gate_key", "key"),
                          ("gate_policy", "policy"), ("gate_duress_set", "duress"),
                          ("gate_recovery_code", "recovery-code"),
                          ("gate_recovery_code_confirm", "recovery-code/confirm"),
                          ("gate_recovery_code_drop", "recovery-code/drop"),
                          ("gate_recovery_code_remove", "recovery-code/remove"),
                          ("gate_remove", "remove"))],
    ("os_choices", "GET", "/api/os/choices", {}, (OSWorkService, "choices")),
    ("os_start", "POST", "/api/os/work", {"json": {"image_id": "i", "selection": "s"}},
     (OSWorkService, "start")),
    ("os_status", "GET", "/api/os/work/status?work_id=w", {}, (OSWorkService, "status")),
    ("os_confirm", "POST", "/api/os/work/confirm",
     {"json": {"work_id": "w", "confirmation": "c", "erase_question": "e"}},
     (OSWorkService, "confirm")),
    ("os_cancel", "POST", "/api/os/work/cancel", {"json": {"work_id": "w"}},
     (OSWorkService, "cancel")),
    ("diagnostics_make", "POST", "/api/diagnostics", {"json": {}}, (diagnostics_api, "sent")),
    ("diagnostics_terminal_history", "POST", "/api/diagnostics/terminal-history",
     {"json": {"scope": "all_ports"}}, (diagnostics_api, "sent")),
    ("diagnostics_give", "GET", "/api/diagnostics/a-report", {}, (diagnostics_api._Held, "get")),
    ("activity_log_clear", "POST", "/api/activity-log/clear", {"json": {}},
     (activity_api, "sent")),
    ("activity_log_file_delete", "DELETE", "/api/activity-log/files/a-file", {"json": {}},
     (activity_api, "sent")),
    ("api_firmware_file_take", "POST", "/api/firmware-files?name=fw.bin",
     {"data": b"\xe9", "headers": {"Content-Type": "application/octet-stream"}},
     (firmware_files, "take")),
]


def endpoint_row(route, method, path, sent, first):
    """A row for an endpoint of the table: what it reaches first is stood in for and ends it."""
    @sweeps(route)
    def row(asked):
        asked.monkeypatch.setattr(*first, stops(asked.reached, route))
        asked.monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
        made = asked.make(audit=AuditTrail(asked.tmp_path / "audit-trail.jsonl"))
        return refused_as_not_here(made.ask(path, method, **sent))
    row.__name__ = route
    return row


CHOICES = [ble_storage, ble_segment, reset_settings, change_upload_key, wardrive_file,
           retry_upload, os_drives, named_uf2_drive, automatic_uf2_drive]

#: Every row of the sweep: one for each route and socket event that asks whether the request
#: was made at this computer.
SWEPT = HELD + ASKED_NOW + FIELD + CHOICES + [sd_write_row] + [
    endpoint_row(*endpoint) for endpoint in ENDPOINTS
    if endpoint[0] not in {row.route for row in HELD}]


ROWS = Rows(__file__, SWEPT="route method path body", socket="event body",
            policy="method path access", WHAT_THE_NETWORK_READS="source sentence")


def _socket_row(event, body):
    @sweeps(event)
    def row(asked):
        client = asked.make().socket()
        check = gate_api.asked_here
        stop = stops(asked.reached, event)

        def before_work(*args, **kwargs):
            check(*args, **kwargs)
            stop()

        asked.monkeypatch.setattr(gate_api, "asked_here", before_work)
        try:
            reply = client.emit(event, *([] if body is None else [body]), callback=True)
            return isinstance(reply, dict) and reply.get("error") == "not_here"
        except gate_api._Refused as refusal:
            return refusal.status == 403 and refusal.body["error"] == "not_here"
        finally:
            client.disconnect()

    row.__name__ = event
    return row


def _extra_sweep(rows, handlers, original):
    existing = {row.route for row in original}
    routes = rows.additions("SWEPT", existing, "route")
    events = rows.additions("socket", existing, "event")
    for name in routes.keys() & events.keys():
        places = [where for table in ("SWEPT", "socket") for where, row in rows.tables[table]
                  if row.get("route", row.get("event")) == name]
        raise AssertionError(f"{name} in both {places}")
    extra = []
    for table, key in (("SWEPT", "route"), ("socket", "event")):
        for where, data in rows.tables[table]:
            name = data[key]
            assert name in handlers, f"{where}: obsolete {name}"
            assert handlers[name][1] == table, f"{where}: wrong handler type for {name}"
    for name, data in routes.items():
        assert data["path"].startswith("/api/") and data["method"].isupper(), data
        extra.append(field_row(name, data["method"], data["path"], data["body"]))
    for event, data in events.items():
        extra.append(_socket_row(event, data["body"]))
    return extra


def _sweep():
    for row in SWEPT + EXTRA:
        forms = [FORWARDED, BEHIND_A_PROXY, RELAYED, HEADERLESS] + AT_THIS_COMPUTER
        if row in CHOICES or row.route in {"api_uf2_drives", "api_sd_drives"}:
            forms += [FROM_THE_NETWORK, Form("remote peer", {}, peer="192.0.2.1"),
                      Form("network bind", {"host_shell_loopback": False})]
        for form in forms:
            yield pytest.param(row, form, id=f"{row.__name__.replace('_', ' ')}, {form.name}")


# Compare the route and socket handlers against the table so a new check cannot go untested.

#: What a route calls to ask: the question, the refusal raised on its answer, the words of a
#: refusal, and the names the gate's routes and the OS writer's routes give the refusal.
ASKING = {"made_here", "asked_here", "only_here", "here", "local_request"}
WEB = Path(__file__).parents[1] / "src" / "ui" / "web"


SOURCES = MappingProxyType({
    path.name: path.read_text(encoding="utf-8")
    for path in [WEB / "app.py", *sorted(WEB.glob("*_api.py"))]
})


@cache
def _asking_in(text: str):
    """A function asks when it calls one of :data:`ASKING`."""
    found = {}
    for function in ast.walk(ast.parse(text)):
        if not isinstance(function, ast.FunctionDef):
            continue
        called = {getattr(call.func, "id", getattr(call.func, "attr", None))
                  for call in ast.walk(function) if isinstance(call, ast.Call)}
        if not called & ASKING:
            continue
        for decorator in function.decorator_list:
            if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                if decorator.func.attr == "route":
                    found[function.name] = "SWEPT"
                elif decorator.func.attr == "on":
                    found[decorator.args[0].value] = "socket"
    return tuple(found.items())


def _handlers(sources):
    return {name: (module, table) for module, text in sources.items()
            for name, table in _asking_in(text)}


HANDLERS = _handlers(SOURCES)
EXTRA = _extra_sweep(ROWS, HANDLERS, SWEPT)
LISTED = {row.route for row in SWEPT + EXTRA}


@pytest.mark.parametrize("row, form", list(_sweep()))
def test_every_route_kept_for_this_computer_refuses_a_request_not_made_here(
        rig, reached, monkeypatch, tmp_path, row, form):
    """A local request must reach its own stand-in. Otherwise an unrelated failure could make the
    refusal test pass.
    """
    asked = Asked(form, rig, monkeypatch, reached, tmp_path)
    refused = row(asked)
    if form in AT_THIS_COMPUTER:
        assert not refused and reached
    else:
        assert reached == [] and refused
    assert {route for made in asked.made for route in made.asked} == {row.route}


def test_every_route_that_asks_whether_a_request_was_made_here_has_its_row(rig):
    def suggest(name):
        module, table = HANDLERS[name]
        question = ("Who may call this handler? Supply a request that reaches the local check "
                    "before any work.\n")
        if table == "socket":
            return question + ROWS.hint(module, table, event=name, body={})
        rule = next(rig(MADE_HERE).app.url_map.iter_rules(name))
        method = sorted(rule.methods - {"OPTIONS", "HEAD"})[0]
        path = re.sub(r"<[^>]+>", "sample", rule.rule)
        return question + ROWS.hint(module, table, route=name, method=method, path=path,
                                    body=None if method == "GET" else {})

    ROWS.check(HANDLERS, LISTED, suggest)


@pytest.mark.parametrize("form", [MADE_HERE, HEADERLESS], ids=lambda form: form.name)
def test_json_rows_reach_the_local_check_and_stop_before_work(
        tmp_path, form, rig, reached, monkeypatch):
    folder = tmp_path / "rows/sample"
    folder.mkdir(parents=True)
    rows = [{"table": "SWEPT", "route": "drive_file", "method": "GET",
             "path": "/api/drive/sessions/sample/files/export/sample.csv", "body": None},
            {"table": "socket", "event": "example", "body": {}}]
    (folder / "drive.json").write_text(json.dumps(rows), encoding="utf-8")
    loaded = Rows(tmp_path / "test_sample.py", SWEPT="route method path body", socket="event body")
    handlers = {**HANDLERS, "example": ("sample.py", "socket")}

    def make(request_form):
        from src.ui.web.door import SignedIn
        from tests.support.web_app import added

        def register(app, sockets):
            @sockets.on("example", SignedIn(), shut=pytest.fail)
            def example(data):
                gate_api.asked_here(True, False)
                pytest.fail("the stand-in did not stop the handler")

        with added(register):
            return rig(request_form)

    for row in _extra_sweep(loaded, handlers, []):
        with monkeypatch.context() as patch:
            asked = Asked(form, make, patch, [], tmp_path)
            assert row(asked) == (form is HEADERLESS)
            assert asked.reached == ([] if form is HEADERLESS else [row.route])
            assert asked.made[0].asked == [row.route]


def test_registered_storage_upload_and_drive_methods_match_the_local_policy(rig):
    local = {
        ("POST", "/api/ble-history/storage"), ("DELETE", "/api/ble-history/segments"),
        ("POST", "/api/wardrive/upload"), ("POST", "/api/uploads/retry"),
        ("POST", "/api/uploads/keys"), ("DELETE", "/api/uploads/keys/<service>"),
        ("POST", "/api/uploads/test"), ("GET", "/api/uploads/preview"),
        ("POST", "/api/uploads/queue"), ("POST", "/api/uploads/stats/refresh"),
        ("POST", "/api/uploads/stats/sign-in"), ("POST", "/api/uploads/stats/sign-out"),
        ("GET", "/api/uf2/drives"), ("GET", "/api/os/drives"), ("GET", "/api/sd/drives"),
    }
    conditional = {("POST", "/api/flash"), ("POST", "/api/settings")}
    other = {
        ("GET", "/api/ble-history"), ("POST", "/api/ble-history/clear"),
        ("GET", "/api/ble-history/storage"), ("GET", "/api/settings"),
        ("GET", "/api/uploads/state"), ("GET", "/api/uploads/ledger"),
        ("GET", "/api/uploads/stats"),
    }
    registered = {
        (method, rule.rule): rule.endpoint
        for rule in rig(MADE_HERE).app.url_map.iter_rules()
        if rule.rule.startswith(("/api/ble-history", "/api/uploads", "/api/uf2/",
                                 "/api/wardrive/upload"))
        or rule.rule in {"/api/flash", "/api/settings", "/api/os/drives", "/api/sd/drives"}
        for method in rule.methods - {"OPTIONS", "HEAD"}
    }
    policies = {"local": local, "conditional": conditional, "other": other}
    added = ROWS.additions("policy", local | conditional | other, "method", "path")
    for pair, row in added.items():
        assert row["access"] in policies, row
        policies[row["access"]].add(pair)

    def suggest(pair):
        endpoint = registered[pair]
        module = HANDLERS.get(endpoint, (endpoint,))[0]
        return ("Who may call this method? Choose local, conditional or other.\n"
                + ROWS.hint(module, "policy", method=pair[0], path=pair[1], access="<access>"))

    ROWS.check(registered, local | conditional | other, suggest)
    assert {pair for pair, route in registered.items() if route in LISTED} == local | conditional


def test_ordinary_settings_with_a_masked_upload_key_still_work_from_the_network(rig, monkeypatch):
    made = rig(FROM_THE_NETWORK)
    changes = []

    def save(change):
        changes.append(change)
        return app_settings.load_settings()

    monkeypatch.setattr(app_settings, "patch_settings", save)
    answer = made.ask("/api/settings", "POST", json={
        "uploads": {"wigle_token": "****"}, "interface": {"theme": "dark"}})
    assert answer.status_code == 200
    assert changes == [{"interface": {"theme": "dark"}}]


A_ROUTE_THAT_ASKS = """
def register(app, socketio, *, requires_auth):
    @app.route("/api/a-new-route")
    @requires_auth
    def a_new_route():
        {call}(False)

    @socketio.on("a_new_event")
    def on_a_new_event(_data=None):
        {call}(False)
"""


@pytest.mark.parametrize("call", ["made_here", "asked_here", "only_here", "here", "local_request"])
def test_a_route_added_that_asks_and_has_no_row_is_found(call):
    sources = {**SOURCES, "new_api.py": A_ROUTE_THAT_ASKS.format(call=call)}

    assert _handlers(sources).keys() - HANDLERS.keys() == {"a_new_route", "a_new_event"}


def test_a_row_whose_route_no_longer_asks_is_found():
    sources = dict(SOURCES)
    asking = "    def gate_key():\n        here()\n"
    assert asking in sources["gate_api.py"]
    sources["gate_api.py"] = sources["gate_api.py"].replace(asking, "    def gate_key():\n")

    assert HANDLERS.keys() - _handlers(sources).keys() == {"gate_key"}


@pytest.mark.parametrize("form", [HEADERLESS, MADE_HERE], ids=lambda form: form.name)
def test_every_endpoint_behind_the_one_question_asks_the_host_the_request_carries(
        rig, reached, monkeypatch, tmp_path, form):
    """The localhost control must reach the stand-in for each endpoint that rejects a missing Host.
    """
    def stand_in(*_args, **_kwargs):
        reached.append(request.path)
        if request.path.startswith("/api/os/"):
            return {}
        raise gate_api._Refused(418, "stand_in", "reached")

    for _route, _method, _path, _sent, (owner, name) in ENDPOINTS:
        monkeypatch.setattr(owner, name, stand_in)
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    r = rig(form, audit=AuditTrail(tmp_path / "audit-trail.jsonl"))

    answers = [r.ask(path, method, **sent).status_code for _, method, path, sent, _ in ENDPOINTS]

    if form is HEADERLESS:
        assert answers == [403] * len(ENDPOINTS) and reached == []
    else:
        assert reached == [urlsplit(path).path for _, _, path, _, _ in ENDPOINTS]


@pytest.mark.parametrize("form", NOT_MADE_HERE)
def test_a_shell_is_not_started_for_a_socket_not_made_here(rig, reached, monkeypatch, form):
    shell_stand_in(monkeypatch, reached)
    sio = rig(form).socket()

    sio.emit("host_shell_open")
    assert said(sio) == [("host_shell_output", {"text": shell_words(form)}),
                         ("host_shell_status", {"open": False})]
    sio.emit("host_shell_input", {"data": "whoami\n"})
    assert said(sio) == [("host_shell_output", {"text": "[host shell not open]\r\n"})]
    assert reached == []


def test_a_shell_is_made_and_started_for_a_socket_made_here(rig, reached, monkeypatch):
    shell_stand_in(monkeypatch, reached)
    sio = rig(MADE_HERE).socket()

    sio.emit("host_shell_open")
    assert said(sio) == [("host_shell_status", {"open": True})]
    sio.emit("host_shell_input", {"data": "whoami\n"})
    assert reached == ["shell made", "shell started", "shell typed 'whoami\\n'"]


#: What the workspace asks of the published shell, with whether a request made here that names
#: no socket and no shell of its own is answered.
SHELL_ASKED = [("seat", ("a-socket",), False), ("state", ("a-binding",), True),
               ("open", ("a-socket", "", "an-open"), False), ("line", ("a-binding", "whoami"), True)]


@pytest.mark.parametrize("name, given, answered", SHELL_ASKED)
@pytest.mark.parametrize("form", [*NOT_MADE_HERE, *AT_THIS_COMPUTER])
def test_each_function_of_the_published_shell_asks_the_request(
        rig, reached, monkeypatch, form, name, given, answered):
    shell_stand_in(monkeypatch, reached)
    app = rig(form).app
    asked = EnvironBuilder().get_environ()
    written(asked, form)
    published = app.extensions["cc_host_shell"]
    assert vars(published).keys() == {name for name, _, _ in SHELL_ASKED}
    with app.request_context(asked):
        try:
            getattr(published, name)(*given)
            status, words = 200, ""
        except HTTPException as refused:
            status, words = refused.code, refused.description
    if form in AT_THIS_COMPUTER:
        assert status == (200 if answered else 409)
    else:
        assert (status, words) == (403, refusal("The host shell opens", form, alone=False))
    assert reached == []


@pytest.mark.parametrize("form", NOT_MADE_HERE)
def test_the_generated_password_is_shown_only_to_a_request_made_here(rig, form):
    r = rig(form)
    r.creds.generated_password = GENERATED

    answer = r.ask("/api/remote-access")

    assert answer.status_code == 200 and GENERATED not in answer.get_data(as_text=True)
    body = answer.get_json()
    assert (body["password"], body["revealed"], body["generated"]) == (None, False, True)
    assert body["local_only"] is True, "the field says the bind and nothing else"


class _Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append(action)


@pytest.mark.parametrize("form", NOT_MADE_HERE)
def test_the_nmap_program_is_chosen_only_by_a_request_made_here(rig, reached, form):
    records = _Records()
    r = rig(form, audit=records)

    answer = choose_nmap(r)

    assert answer.status_code == 403
    assert answer.get_json() == {"error": "local_only", "message": nmap_words(form)}
    assert reached == [], "a program was run to see whether it is Nmap"
    assert "recon" not in app_settings.load_settings()
    assert "recon_nmap_path" not in records.made


@pytest.mark.parametrize("change", [SET, FORGET], ids=["set", "forget"])
@pytest.mark.parametrize("form", NOT_MADE_HERE + [
    pytest.param(FROM_THE_NETWORK, id=FROM_THE_NETWORK.name)])
def test_the_web_login_password_is_changed_only_by_a_request_made_here(
        rig, reached, monkeypatch, tmp_path, form, change):
    watch_the_password_store(monkeypatch, reached)
    r = rig(form)
    generation, other = r.creds.generation, r.sign_in()

    answer = r.ask("/api/web-password", "POST", json=change)

    assert answer.status_code == 403 and answer.get_json() == {"error": password_words(form)}
    assert reached == []
    assert r.creds.verify("admin", PASS) and r.creds.generation == generation
    assert not (tmp_path / "web_auth.json").exists()
    assert r.ask("/api/health", client=other).status_code == 200, "another session was signed out"

# TAKEN means the route accepts the request. NOT_OFFERED means the shell is unavailable on that
# bind, so nothing answers.

TAKEN, NOT_OFFERED = "taken", "not offered"
OPEN_TO_THE_NETWORK = {"host_shell_loopback": False}
WHY = [
    Form("the app is open to the network", OPEN_TO_THE_NETWORK),
    BEHIND_A_PROXY,
    FORWARDED,
    Form("the peer is not loopback", {}, peer="192.168.1.50"),
    Form("the Host is another name", {}, host="my-computer:5000", address_works=True),
    HEADERLESS,
    Form("the app is open to the network and the Host is another name", OPEN_TO_THE_NETWORK,
         host="my-computer:5000", address_works=True),
]


def read_at_the_gate(r, monkeypatch, reached):
    monkeypatch.setattr(pk, "key_drives", noted(reached, "key drives", []))
    answer = r.ask("/api/gate/drives")
    return answer.get_json()["message"] if answer.status_code == 403 else TAKEN


def read_at_the_os_writer(r, monkeypatch, reached):
    monkeypatch.setattr(OSWorkService, "choices", noted(reached, "drives offered", []))
    answer = r.ask("/api/os/choices")
    return answer.get_json()["message"] if answer.status_code == 403 else TAKEN


def read_at_the_nmap_choice(r, monkeypatch, reached):
    answer = choose_nmap(r)
    return answer.get_json()["message"] if answer.status_code == 403 else TAKEN


def read_at_the_generated_password(r, monkeypatch, reached):
    r.creds.generated_password = GENERATED
    body = r.ask("/api/remote-access").get_json()
    if body["revealed"]:
        assert body["message"] is None, "words of a refusal beside a password that is shown"
        return TAKEN
    return body["message"]


@pytest.mark.parametrize("form", [RELAYED, MADE_HERE], ids=lambda form: form.name)
def test_no_words_are_given_where_no_generated_password_is_held_back(rig, form):
    """A password set by the owner is never shown."""
    r = rig(form)
    r.creds.generated_password = None

    assert r.ask("/api/remote-access").get_json()["message"] is None


def read_at_the_web_password(r, monkeypatch, reached):
    answer = r.ask("/api/web-password", "POST", json=SET)
    return answer.get_json()["error"] if answer.status_code == 403 else TAKEN


def read_at_the_host_shell(r, monkeypatch, reached):
    sio = r.socket()
    sio.emit("host_shell_open")
    events = said(sio)
    if not events:
        return NOT_OFFERED
    if events == [("host_shell_status", {"open": True})]:
        return TAKEN
    assert events[1:] == [("host_shell_status", {"open": False})]
    return events[0][1]["text"]


#: Each place that refuses, how a person is answered there, and the words it refuses with.
SITES = {
    read_at_the_gate: lambda form: refusal("The access gate is changed", form, alone=True),
    read_at_the_os_writer: lambda form: refusal("The OS writer is used", form, alone=True),
    read_at_the_nmap_choice: nmap_words,
    read_at_the_generated_password:
        lambda form: refusal("The generated web password is shown", form, alone=True),
    read_at_the_web_password: password_words,
    read_at_the_host_shell: shell_words,
}


def expected(site, form):
    if form.app is OPEN_TO_THE_NETWORK and site is read_at_the_host_shell:
        return NOT_OFFERED
    if form.app is OPEN_TO_THE_NETWORK and site is read_at_the_web_password:
        # The route asks the request alone, and a browser here at localhost is made here.
        return TAKEN if form.host == "localhost" else password_words(form)
    return SITES[site](form)


def _named(site) -> str:
    return site.__name__.replace("_", " ")


@pytest.mark.parametrize("form", WHY, ids=lambda form: form.name)
@pytest.mark.parametrize("site", list(SITES), ids=_named)
def test_a_refusal_names_the_address_that_works_only_where_it_works(
        rig, reached, monkeypatch, site, form):
    shell_stand_in(monkeypatch, reached)
    r = rig(form)

    assert site(r, monkeypatch, reached) == expected(site, form)


@pytest.mark.parametrize("site, form", [
    pytest.param(site, form, id=f"{_named(site)}, {form.name}")
    for site in SITES for form in WHY if USE_THE_ADDRESS in expected(site, form)])
def test_the_address_a_refusal_names_takes_the_same_request(
        rig, reached, monkeypatch, site, form):
    """Where the words send a person to 127.0.0.1, the same request made there is taken."""
    shell_stand_in(monkeypatch, reached)
    r = rig(dataclasses.replace(form, host="127.0.0.1:5000"))

    assert site(r, monkeypatch, reached) == TAKEN


# Each view runs under Node with the actual route response so the wording stays in sync.

#: A browser at this computer that reached the app by a name from the hosts file.
ALIASED = Form("a name from the hosts file", {}, host="cc-desk.lan:5000", address_works=True)
HARNESS = Path(__file__).with_name("_refusal_words_harness.cjs")


def page_shows(view: str, answer):
    node = require_node()
    done = subprocess.run(
        [node, str(HARNESS), view, str(answer.status_code), json.dumps(answer.get_json())],
        capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def told(answer, what: str) -> str:
    words = answer.get_json()["message"]
    assert words == refusal(what, ALIASED, alone=True) and USE_THE_ADDRESS in words
    return words


def test_the_gate_card_shows_the_words_the_route_gives(rig, reached, monkeypatch):
    monkeypatch.setattr(pk, "key_drives", noted(reached, "key drives", []))
    answer = rig(ALIASED).ask("/api/gate/drives")

    assert told(answer, "The access gate is changed") in page_shows("gate", answer)


def test_the_activity_log_card_shows_the_words_the_route_gives(rig, monkeypatch, tmp_path):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    r = rig(ALIASED, audit=AuditTrail(tmp_path / "audit-trail.jsonl"))
    answer = r.ask("/api/activity-log/clear", "POST", json={})

    assert told(answer, "The activity log is cleared") in page_shows("activity", answer)


def test_the_settings_card_shows_the_words_the_route_gives(rig):
    r = rig(ALIASED)
    r.creds.generated_password, r.creds.source = GENERATED, "generated"
    answer = r.ask("/api/remote-access")

    words = told(answer, "The generated web password is shown")
    assert "password " + words in page_shows("settings", answer)["read"]


#: What a device on the network reads of the gate, where a reader looks for it. A relay on this
#: computer that writes a loopback Host cannot be told from a request made here, so it is said of
#: a request that reaches the app under the device's own address or under another name. It is said
#: of the gate's routes: such a device reads the activity log too, and that log holds the count.
WHAT_THE_NETWORK_READS = {
    "the gate's module": [
        "Of the routes that read, set, change or remove the gate, a signed-in device on the "
        "network whose request reaches the app under that device's own address, or under a name "
        "that is not ``localhost`` or a loopback address, reads the gate's state "
        "(``/api/gate-status`` and ``/api/gate/duress``) and nothing more: a request that would "
        "set, change or remove the gate is refused before any proof is asked and before any count "
        "of failures changes.",
        "The activity log, which a signed-in device can read, records each failed proof at the "
        "gate with its count of failures."],
    "SECURITY.md": [
        "Of the routes that read, set, change or remove the gate, a signed-in device on the "
        "network whose request reaches the app under that device's own address, or under a name "
        "that is not `localhost` or a loopback address, reads the gate's state and nothing more: a "
        "request that would set, change or remove the gate is refused before any proof is asked "
        "and before any count of failures changes.",
        "The activity log, which a signed-in device can read, records each failed proof at the "
        "gate with its count of failures."],
}


def test_what_a_device_on_the_network_reads_is_said_only_of_what_is_held():
    texts = {"the gate's module": gate_api.__doc__,
             "SECURITY.md": (Path(__file__).parents[1] / "SECURITY.md").read_text(encoding="utf-8")}
    original = {(name, line) for name, lines in WHAT_THE_NETWORK_READS.items() for line in lines}
    added = ROWS.additions("WHAT_THE_NETWORK_READS", original, "source", "sentence")
    expected = {name: lines.copy() for name, lines in WHAT_THE_NETWORK_READS.items()}
    for name, line in added:
        assert name in texts, name
        expected[name].append(line)
    for name, text in texts.items():
        said = [sentence.strip() for sentence in re.findall(
            r"[^.]*(?:reads the gate's state|records each failed proof)[^.]*\.",
            " ".join(text.split()))]
        ROWS.check(said, expected[name], lambda line:
                   "What can a signed-in device on the network actually read?\n"
                   + ROWS.hint("gate_api" if name != "SECURITY.md" else name,
                               "WHAT_THE_NETWORK_READS", source=name, sentence=line))
        assert said == expected[name], name


#: Each route that sets, changes or removes the gate, with a change it would make.
GATE_CHANGES = {
    "/api/gate/password": {"new": "p-new"},
    "/api/gate/key": {"drive": "the test's stick"},
    "/api/gate/policy": {"policy": "either"},
    "/api/gate/duress": {"threshold": "5", "again": "5"},
    "/api/gate/recovery-code": {},
    "/api/gate/recovery-code/confirm": {"code": "0000-0000-0000-0000-0000-0000-0000"},
    "/api/gate/recovery-code/drop": {},
    "/api/gate/recovery-code/remove": {},
    "/api/gate/remove": {},
}


@pytest.mark.parametrize("path", GATE_CHANGES)
@pytest.mark.parametrize("form", [FROM_THE_NETWORK, ALIASED], ids=lambda form: form.name)
def test_a_change_of_the_gate_asked_from_elsewhere_leaves_the_failure_count_as_it_was(
        rig, tmp_path, monkeypatch, form, path):
    home = GateHome.make(tmp_path, monkeypatch)
    home.with_password("p0")
    pk.record_failed_attempt(allow_wipe=False)
    recorded = home.recorded()
    sent = {**GATE_CHANGES[path], "current": "not the password"}
    if "drive" in sent:
        sent["drive"] = str(home.stick)

    answer = rig(form).ask(path, "POST", json=sent)

    assert refused_as_not_here(answer), answer.get_data(as_text=True)
    assert pk.lockout_status()["failed_attempts"] == 1
    assert home.recorded() == recorded


# The page distinguishes local refusals by code and must never display a refusal beside a
# password.

def test_a_refusal_of_the_gate_is_answered_exactly(rig, reached, monkeypatch):
    monkeypatch.setattr(pk, "key_drives", noted(reached, "key drives", []))
    answer = rig(ALIASED).ask("/api/gate/drives")

    assert (answer.status_code, answer.get_json()) == (403, {
        "error": "not_here", "message": refusal("The access gate is changed", ALIASED, alone=True)})


def test_a_generated_password_that_is_shown_is_answered_exactly(rig):
    r = rig(MADE_HERE)
    r.creds.generated_password, r.creds.source = GENERATED, "generated"
    body = r.ask("/api/remote-access").get_json()
    del body["lan_ip"]  # this computer's own address on its network, whatever it is

    assert body == {"username": "admin", "password": GENERATED, "generated": True,
                    "revealed": True, "message": None, "source": "generated", "port": "",
                    "local_only": True}
