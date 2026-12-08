"""What is kept for this computer asks whether the request was made at it, and not only the
address the app listens on.

A request is taken as made here when it comes from this computer's loopback address, names this
computer as its host, and carries no forwarded header. A proxy or a tunnel on this computer hands
on a request from the network from the loopback address too: it is told by its forwarded header,
by a trusted proxy being set, or by the address the browser wrote in Host.

Every shell, program and drive below is a stand-in. No shell is opened, no Nmap is run, and no
password or setting is written outside the test's own folder.
"""
from __future__ import annotations

import base64
import dataclasses
import logging

import pytest

pytest.importorskip("flask")

from flask import Flask, request  # noqa: E402
from werkzeug.test import EnvironBuilder  # noqa: E402

from src.config import settings as app_settings  # noqa: E402
from src.core import firmware_files, host_shell  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine, FlashOutcome  # noqa: E402
from src.core.os_work import OSWorkService  # noqa: E402
from src.core.recon.nmap_runner import NmapInfo  # noqa: E402
from src.core.recon.scan_store import ScanStore  # noqa: E402
from src.core.recon.service import ReconService  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.security import access_gate, web_auth, win_acl  # noqa: E402
from src.security import physical_key as pk  # noqa: E402
from src.security.audit_trail import AuditTrail  # noqa: E402
from src.ui.web import activity_api, diagnostics_api, gate_api  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402

PASS = "test-pass-123"
TOKEN = {"X-CSRF-Token": "tok"}
GENERATED = "a-generated-password-of-the-test"
NMAP_PATH = "C:\\Tools\\nmap.exe"
PORT = "PORT-OF-A-TEST"


@dataclasses.dataclass(frozen=True)
class Form:
    """How a request reaches the app: what the app was started with besides a loopback bind,
    the address it comes from, the Host the browser wrote, and the headers added on the way."""
    name: str
    app: dict
    host: str = "localhost"
    headers: dict = dataclasses.field(default_factory=dict)
    peer: str = "127.0.0.1"


#: A proxy on this computer that says whom it speaks for.
FORWARDED = Form("forwarded", {}, headers={"X-Forwarded-For": "198.51.100.9"})
#: A proxy the app was told to trust: behind it every request comes from this computer.
BEHIND_A_PROXY = Form("behind a trusted proxy", {"trusted_proxies": ["127.0.0.1"]})
#: A relay on this computer that adds nothing: the browser still wrote the address it reached.
RELAYED = Form("relayed", {}, host="192.168.1.20:5000")
MADE_HERE = Form("made here", {})
#: Another device, with the app open to the network.
FROM_THE_NETWORK = Form("from the network", {"host_shell_loopback": False},
                        host="192.168.1.20:5000", peer="192.168.1.50")
NOT_MADE_HERE = [pytest.param(form, id=form.name) for form in (FORWARDED, BEHIND_A_PROXY, RELAYED)]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASS)
    monkeypatch.delenv("CC_WEB_HOST_SHELL", raising=False)
    monkeypatch.delenv("CC_WEB_ALLOW_LAN", raising=False)
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")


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
        self.client = self.sign_in()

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
        with client.session_transaction(base_url=f"http://{self.form.host}") as sess:
            sess.update(authenticated=True, user="admin", csrf="tok",
                        cred_gen=self.creds.generation)
        return client

    def ask(self, path, method="GET", client=None, headers=None, **how):
        return (client or self.client).open(
            path, method=method, base_url=f"http://{self.form.host}",
            environ_base={"REMOTE_ADDR": self.form.peer},
            headers={**TOKEN, **self.form.headers, **(headers or {})}, **how)

    def socket(self):
        sio = self.socketio.test_client(self.app, flask_test_client=self.client,
                                        auth={"csrf": "tok"},
                                        headers={"Host": self.form.host, **self.form.headers})
        assert sio.is_connected()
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


@pytest.mark.parametrize("bind, here", [("127.0.0.1", True), ("0.0.0.0", False)],
                         ids=["loopback bind", "a bind to every address"])
def test_a_request_with_no_host_is_read_by_the_address_the_app_listens_on(bind, here):
    """HTTP/1.0 sends no Host. Werkzeug then gives the address the server listens on, as its
    server writes it into SERVER_NAME and SERVER_PORT."""
    assert made_here_with(HTTP_HOST=None, SERVER_NAME=bind, SERVER_PORT="5000") == (
        f"{bind}:5000", here)


def test_a_request_whose_host_names_another_address_is_not_made_here(rig, reached, monkeypatch):
    """A port relay on this computer hands the connection on from 127.0.0.1 and adds no
    forwarded header. The browser still wrote the address it reached in Host."""
    monkeypatch.setattr(pk, "key_drives", noted(reached, "key drives", []))
    signed_in = "Basic " + base64.b64encode(f"admin:{PASS}".encode()).decode()
    answer = rig(MADE_HERE).client.get("/api/gate/drives", base_url="http://192.168.1.20:5000",
                                       headers={"Authorization": signed_in})
    assert refused_as_not_here(answer), answer.get_data(as_text=True)
    assert reached == []


def test_the_request_log_writes_a_relayed_request_as_from_the_network(rig, monkeypatch, caplog):
    monkeypatch.setattr(pk, "key_drives", lambda: [])
    caplog.set_level(logging.DEBUG, logger="src.ui.web.request_log")
    r = rig(RELAYED)

    r.ask("/api/gate/drives")

    assert [record.getMessage() for record in caplog.records
            if record.name == "src.ui.web.request_log"] == [
        "GET /api/gate/drives 403 from the network"]


# Each route has a stand-in that records whether the request reached the protected operation.

@dataclasses.dataclass
class Asked:
    form: Form
    rig: object
    monkeypatch: pytest.MonkeyPatch
    reached: list
    tmp_path: object

    def make(self, **how) -> Rig:
        return self.rig(self.form, **how)

    def stand_in(self, owner, name, what, answer=None):
        self.monkeypatch.setattr(owner, name, noted(self.reached, what, answer))


def gate_drives(asked):
    asked.stand_in(pk, "key_drives", "key drives", [])
    return refused_as_not_here(asked.make().ask("/api/gate/drives"))


def gate_password(asked):
    asked.stand_in(access_gate, "prove", "gate asked", (False, "no"))
    return refused_as_not_here(asked.make().ask("/api/gate/password", "POST", json={"new": "x"}))


def os_choices(asked):
    asked.stand_in(OSWorkService, "choices", "drives offered", [])
    return asked.make().ask("/api/os/choices").status_code == 403


def diagnostics_report(asked):
    asked.stand_in(diagnostics_api, "sent", "report asked", {})
    return refused_as_not_here(asked.make().ask("/api/diagnostics", "POST", json={}))


def activity_log_clear(asked):
    asked.monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    asked.stand_in(activity_api, "proved", "log cleared")
    trail = AuditTrail(asked.tmp_path / "audit-trail.jsonl")
    return refused_as_not_here(
        asked.make(audit=trail).ask("/api/activity-log/clear", "POST", json={}))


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


#: What the host shell's pane is told when a socket was not made here.
REFUSED = ("[The host shell opens only at this computer: in the app's own window, or in a "
           "browser on it. This connection came another way, so no shell was started.]\r\n")


def shell_stand_in(monkeypatch, reached):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")

    class Shell:
        def __init__(self, _output):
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


def host_shell_open(asked):
    shell_stand_in(asked.monkeypatch, asked.reached)
    sio = asked.make().socket()
    sio.emit("host_shell_open")
    return said(sio) == [("host_shell_output", {"text": REFUSED}),
                         ("host_shell_status", {"open": False})]


def generated_password(asked):
    r = asked.make()
    r.creds.generated_password = GENERATED
    answer = r.ask("/api/remote-access")
    if GENERATED in answer.get_data(as_text=True):
        asked.reached.append("generated password shown")
    body = answer.get_json()
    return body["password"] is None and body["revealed"] is False


#: What a person who is refused the choice of the Nmap program reads.
NMAP_WORDS = ("The Nmap program is chosen only at this computer: in the app's own window, or in "
              "a browser on it while the app is open to this computer alone.")


def choose_nmap(r):
    return r.ask("/api/recon/engines/nmap", "POST", json={"path": NMAP_PATH})


def nmap_program(asked):
    answer = choose_nmap(asked.make())
    return answer.status_code == 403 and answer.get_json() == {
        "error": "local_only", "message": NMAP_WORDS}


#: What a person who is refused a change of the web login password reads.
PASSWORD_WORDS = ("The web login password is changed only at this computer: in the app's own "
                  "window, or in a browser on it. Nothing was changed.")
SET = {"new_password": "a-new-pass-456", "username": "admin"}
FORGET = {"reset": True}


def watch_the_password_store(monkeypatch, reached):
    for name in ("apply_web_password", "clear_and_rotate"):
        real = getattr(web_auth, name)

        def watched(*args, _real=real, _name=name, **kwargs):
            reached.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(web_auth, name, watched)


def web_password(asked):
    watch_the_password_store(asked.monkeypatch, asked.reached)
    answer = asked.make().ask("/api/web-password", "POST", json=SET)
    return answer.status_code == 403 and answer.get_json() == {"error": PASSWORD_WORDS}


HELD = [gate_drives, gate_password, os_choices, diagnostics_report, activity_log_clear,
        firmware_file_upload, flash_file_at_a_place]
ASKED_NOW = [host_shell_open, generated_password, nmap_program, web_password]


def _sweep():
    for row in HELD + ASKED_NOW:
        forms = [FORWARDED, BEHIND_A_PROXY, RELAYED] + ([MADE_HERE] if row in ASKED_NOW else [])
        for form in forms:
            yield pytest.param(row, form, id=f"{row.__name__.replace('_', ' ')}, {form.name}")


@pytest.mark.parametrize("row, form", list(_sweep()))
def test_every_route_kept_for_this_computer_refuses_a_request_not_made_here(
        rig, reached, monkeypatch, tmp_path, row, form):
    """A request not made here is refused or has the secret withheld, and reaches nothing the
    route protects. A request made here is taken, so that the refusal is the route's own."""
    refused = row(Asked(form, rig, monkeypatch, reached, tmp_path))
    if form is MADE_HERE:
        assert not refused and reached
    else:
        assert refused and reached == []


@pytest.mark.parametrize("form", NOT_MADE_HERE)
def test_a_shell_is_not_started_for_a_socket_not_made_here(rig, reached, monkeypatch, form):
    shell_stand_in(monkeypatch, reached)
    sio = rig(form).socket()

    sio.emit("host_shell_open")
    assert said(sio) == [("host_shell_output", {"text": REFUSED}),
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
    assert answer.get_json() == {"error": "local_only", "message": NMAP_WORDS}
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

    assert answer.status_code == 403 and answer.get_json() == {"error": PASSWORD_WORDS}
    assert reached == []
    assert r.creds.verify("admin", PASS) and r.creds.generation == generation
    assert not (tmp_path / "web_auth.json").exists()
    assert r.ask("/api/health", client=other).status_code == 200, "another session was signed out"
