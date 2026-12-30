"""Exercise the access record with Flask and Socket.IO clients and offline owners."""

import builtins
import io
import itertools
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from inspect import getclosurevars
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock, patch
from uuid import UUID

import pytest

pytest.importorskip("flask")

import serial
from flask import request
from flask.globals import request_ctx
from serial.tools import list_ports

from src.config import settings
from src.core import backup, firmware_files, host_shell, map_trails, qflipper_tool
from src.core.alerts import notices
from src.core.backends import sd_backend
from src.core.device_manager import DeviceManager
from src.core.sdr import discovery, programs
from src.core.stop_order import StopOrder
from src.models.device import Device
from src.security import access_gate, audit_trail, gate_admin, physical_key, web_lockout, win_acl
from src.ui.web import app as web
from src.ui.web import arm_api, gate_api
from tests.support.web_rows import recorded
from tests.test_made_at_this_computer_is_asked_of_the_request import (
    BEHIND_A_PROXY,
    CUSTOM,
    FORWARDED,
    HEADERLESS,
    MADE_HERE,
    RELAYED,
    Form,
    client_of,
    cookie_name,
)
from tests.test_web_access import RECORD, _paths
from tests.test_web_access import _isolated as _isolated
from tests.workspace import test_dispatch
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, OfflineField, bootstrap
from tests.workspace.test_place_host import MAP, MVT, PNG, scope, signed_request
from tests.workspace.test_place_host import streets as streets
from tests.workspace.test_wire_frames import PAGE, classic
from tests.workspace.test_wire_frames import request as capture_request

ROWS = recorded(RECORD)
ROUTES = tuple(r for r in ROWS if r.methods != "event")
EVENTS = tuple(r for r in ROWS if r.methods == "event")
BY_NAME = {r.endpoint: r for r in ROUTES}
BOOK = RECORD.with_name("web_refusals.json")
UPDATE = "If intended, change that line in web_refusals.json in the same commit."
TOKEN = "test-page"
HEADER = {"X-CSRF-Token": TOKEN}
PEER = Form("network", {}, peer="192.0.2.7")
LAN = Form("open to network", {"host_shell_loopback": False})
PLACES = (FORWARDED, BEHIND_A_PROXY, RELAYED, HEADERLESS, PEER, LAN)
FIELD = {"api_arm_step", "api_broadcast", "api_broadcast_intent", "api_command", "api_macros_run",
         "api_target_action", "drive_resume", "drive_start", "hostradio_ble",
         "hostradio_deepscan", "hostradio_sweep", "lora_listen", "lora_send",
         "recon_start", "sdr_calibrate", "sdr_check", "sdr_listen_record",
         "sdr_listen_start", "sdr_start", "sdr_sweep", "workspace.invoke"}


def _block(name):
    def blocked(*args, **kwargs):
        pytest.fail(f"Unexpected owner call: {name}")
    return blocked


@pytest.fixture(autouse=True)
def guarded(_isolated, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    for path in (*_paths(), audit_trail.app_trail().path):
        assert path.resolve().is_relative_to(root), path

    writable = set()

    def inside(path):
        if isinstance(path, int) or not Path(os.fsdecode(path)).resolve().is_relative_to(root):
            pytest.fail(f"Write outside test home: {path}")

    def only_inside(open_file):
        def checked(file, mode="r", *args, **kwargs):
            if isinstance(mode, int):
                writing = mode & (os.O_CREAT | os.O_RDWR | os.O_WRONLY | os.O_TRUNC | os.O_APPEND)
            else:
                writing = any(c in mode for c in "wax+")
            if writing:
                if file in writable:
                    writable.remove(file)
                else:
                    inside(file)
            result = open_file(file, mode, *args, **kwargs)
            if writing and isinstance(result, int):
                writable.add(result)
            return result
        return checked

    def change(operation):
        def checked(path, *args, **kwargs):
            inside(path)
            if operation in moves:
                inside(args[0])
            return operation(path, *args, **kwargs)
        return checked

    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for module in (builtins, io, os):
        monkeypatch.setattr(module, "open", only_inside(module.open))
    moves = (os.rename, os.replace)
    for name in ("rename", "replace", "remove", "unlink", "mkdir", "rmdir", "chmod"):
        monkeypatch.setattr(os, name, change(getattr(os, name)))
    for owner, names in (
        (subprocess.Popen, "__init__"), (os, "system"),
        (socket.socket, "connect connect_ex sendto bind"), (socket, "getaddrinfo"),
        (threading.Thread, "start"), (serial.Serial, "open"), (list_ports, "comports"),
        (DeviceManager, "scan_ports send_text open_connection"),
        (sd_backend, "detect_sd_cards discover_images"), (backup, "known path_of delete"),
        (firmware_files, "take"), (map_trails, "save"), (qflipper_tool, "find_qflipper"),
        (settings, "patch_settings reset_settings"), (access_gate, "open_vault_for_change adopt_vault"),
        (gate_admin, "set_policy change_password enroll_key remove_gate set_duress_wipe "
                     "make_recovery_code confirm_recovery_code drop_unconfirmed_recovery_code remove_recovery_code"),
    ):
        for name in names.split():
            monkeypatch.setattr(owner, name, _block(f"{owner.__name__}.{name}"))
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    monkeypatch.setattr(physical_key, "key_drives", lambda: [SimpleNamespace(top=tmp_path)])
    monkeypatch.setattr(win_acl, "unprotected", lambda: {})
    monkeypatch.setattr(programs, "status", lambda: [])
    monkeypatch.setattr(discovery, "list_receivers", lambda: [])
    monkeypatch.setattr(host_shell, "HostShellSession", MagicMock())

    def map_app(*args, **kwargs):
        trail = audit_trail.app_trail()
        history = []

        def record(action, *a, **kw):
            history.append(action)

        monkeypatch.setattr(trail, "record", record)
        monkeypatch.setattr(trail, "record_repeat", record)
        app, sockets = web.create_app(*args, **kwargs, audit=trail, macro_recorder=MagicMock(),
                                      recon=lambda start: MagicMock())
        app.extensions["test_history"] = history
        return app, sockets

    monkeypatch.setattr(test_dispatch, "create_app", map_app)


def test_machine_boundaries(tmp_path):
    with pytest.raises(pytest.fail.Exception, match="Popen"):
        subprocess.Popen(["no-such-test-program"])
    with pytest.raises(pytest.fail.Exception, match="connect"):
        socket.socket.connect(None, ("192.0.2.7", 1))
    with pytest.raises(pytest.fail.Exception, match="outside test home"):
        (tmp_path.parent / "outside" / "refused").write_bytes(b"")
    (tmp_path / "inside").write_bytes(b"")


def _label(row):
    return f"{row.methods} {row.rule}"


def _address(row):
    path = re.sub(r"<uuid:[^>]+>", str(UUID(int=1)), row.rule)
    return re.sub(r"<[^>]+>", "1", path)


def _client(app, form=MADE_HERE, *, older=False):
    client = client_of(form)(app, app.response_class)
    with client.session_transaction() as signed:
        signed.update(authenticated=True, user="admin", csrf=TOKEN,
                      cred_gen="older" if older else app.extensions["cc_web_credentials"].generation)
    client.set_cookie("session", client.get_cookie("session").value, domain=cookie_name(form))
    return client


def _admissions(row, headers, queue):
    owners = []
    if row.admission == "uploads":
        if queue:
            owners.append("uploads")
    elif row.admission:
        owners += row.admission.split(", ")
        # Only a confirmed review can start a scan, but any request may be the play of a macro.
        if row.endpoint == "workspace.invoke" and "X-Workspace-Decision" not in headers:
            owners.remove("scans")
    if row.endpoint in FIELD:
        owners.append("field")
    return owners


class Desk:
    def __init__(self, tmp_path, form, monkeypatch):
        self.audit = []
        self.calls = []
        self.limited = False
        self.devices = DeviceManager()
        self.devices._devices = {"USB-A": Device("USB-A", firmware="demo", connected=True)}
        self.engine = MagicMock()
        self.engine.is_port_busy.return_value = False
        self.uploads = Mock()
        self.uploads.state.return_value = dict(waiting_files=[], running=False, mode="offline")
        self.scans = MagicMock()
        self.scans.active_surveys.return_value = {}
        self.scans.exists.return_value = False
        self.scans.start.side_effect = _block("scan")
        self.macros = MagicMock(is_playing=False, is_recording=False)
        for owner, name in ((self.uploads, "uploads"), (self.scans, "scans"), (self.macros, "macros")):
            owner.admit.side_effect = lambda name=name: self._admit(name)

        trail = audit_trail.app_trail()
        for name in ("record", "record_repeat"):
            monkeypatch.setattr(trail, name, self._record)
        for name in ("clear", "delete_oldest"):
            monkeypatch.setattr(trail, name, _block(name))
        captures = SimpleNamespace(all=list, state=dict, rows_held_apart=list)
        options = {"host_shell_loopback": True, **form.app}
        self.ticks = itertools.count(0, 1000)
        app, self.sockets = web.create_app(
            self.devices, self.engine, MagicMock(), MagicMock(), audit=trail, field=OfflineField,
            nodes_controller=Mock(spec=[]), capture_store=captures, macro_recorder=self.macros,
            recon=lambda start: self.scans, clock=lambda: next(self.ticks), **options)
        self.app = app
        app.config.update(TESTING=True, WORKSPACE_ENABLED=True)
        sources = app.extensions["cc_workspace_status"]
        sources.clock = lambda: 1
        sources.instance = "test"
        sources.faults = sources.log = tuple
        self.field = app.extensions["cc_field"]
        ids = itertools.count(1)
        monkeypatch.setattr(notices, "uuid4", lambda: UUID(int=next(ids)))
        self.field.notices = notices.NoticeBook(clock=itertools.count().__next__)
        self.field.ask_to_stop = Mock(return_value=["test"])
        self.field._services["uploads"] = self.uploads
        self.field.admit = lambda: self._admit("field") or StopOrder().admit()
        self.field.patch_settings = _block("patch_settings")
        self.limit = getclosurevars(self.field.limited).nonlocals["cmd_limiter"]
        self.limit.allow = self._allow
        self.sockets.start_background_task = Mock()
        self.client = _client(app, form)
        self.root = tmp_path
        self.closing = False

    def _admit(self, name):
        # Admission belongs to URL matching, before the first hook leases the request.
        assert not hasattr(request_ctx, "_cc_runtime_lease"), (request.endpoint, name)
        self.calls.append(name)
        return 0

    def _allow(self, ip):
        self.calls.append("limit")
        return not self.limited

    def _record(self, action, *args, **kwargs):
        self.audit.append(action)

    def close(self):
        if not self.closing:
            self.app.extensions["cc_begin_close"]()
            self.closing = True

    def ask(self, row, *, client=None, headers=HEADER, body=None, path=None, limited=False,
            attempts=0, status=None, projection=None, auth=None):
        path = path or _address(row)
        if row.endpoint == "workspace.invoke":
            headers = headers | {"X-Workspace-Request": "test-request"}
        self.calls.clear()
        self.audit.clear()
        self.limited = limited
        for owner in (self.scans, self.uploads, self.macros):
            owner.reset_mock()
        if attempts:
            physical_key.record_successful_unlock()
        before = physical_key.lockout_status()["failed_attempts"] if row.gate else None
        with (client or self.client) as page, _protect(self, row, status, auth):
            reply = page.open(path, method=row.methods, headers=headers, json=body, auth=auth)
            assert (request.url_rule.rule, request.endpoint) == (row.rule, row.endpoint), path
        self.limited = False
        key = _label(row)
        if row.gate:
            after = physical_key.lockout_status()["failed_attempts"]
            assert after == before + attempts, (key, before, after, attempts)
        expected = _admissions(row, headers, "uploads" in self.field._services)
        assert [x for x in self.calls if x != "limit"] == expected, (key, self.calls, expected)
        assert self.calls[:len(expected)] == expected, (key, self.calls)
        if status in (401, 403) and (status == 401 or "web_csrf_fail" in self.audit):
            for owner in (self.scans, self.uploads, self.macros):
                assert all(c[0] == "admit" for c in owner.mock_calls), (key, owner.mock_calls)
        if status:
            assert reply.status_code == status, (key, path, reply.status, reply.data[:300], UPDATE)
        answer = dict(status=reply.status_code, type=reply.content_type,
                      body=projection(reply) if projection else reply.get_data(as_text=True),
                      challenge=reply.headers.get("WWW-Authenticate"), audit=list(self.audit))
        if attempts:
            answer["attempts"] = [before, after]
        return answer


@contextmanager
def _desk(tmp_path, monkeypatch, form=MADE_HERE):
    with monkeypatch.context() as local:
        desk = Desk(tmp_path, form, local)
        try:
            yield desk
        finally:
            desk.field._services.clear()
            desk.close()
            desk.app.extensions["cc_finish_close"]()


@contextmanager
def _protect(desk, row, status, auth):
    if row.who != "signed in" or not (desk.closing or status == 401 or (auth and status == 429) or
                                       not desk.app.config["WORKSPACE_ENABLED"]):
        yield
        return
    with _behind(desk, row, "requires_auth", _block(_label(row))):
        yield


@contextmanager
def _behind(desk, row, guard, replacement):
    view = desk.app.view_functions[row.endpoint]
    if guard == "requires_csrf" and row.endpoint == "api_map_trail_save":
        view = getclosurevars(view.__wrapped__).nonlocals["save_with_csrf"]
    while guard not in view.__code__.co_qualname:
        assert hasattr(view, "__wrapped__"), _label(row)
        view = view.__wrapped__
    cell = next(c for c in view.__closure__ if c.cell_contents is view.__wrapped__)
    with pytest.MonkeyPatch.context() as local:
        local.setattr(cell, "cell_contents", replacement)
        yield


def _early(desk, check):
    app = desk.app
    guest = app.test_client()
    for row in ROUTES:
        if row.who != "signed in":
            continue
        if row.endpoint.startswith("workspace."):
            with patch.dict(app.config, WORKSPACE_ENABLED=False):
                check(row, "hidden", desk.ask(row, client=guest, headers={}, status=404))
        for fault, client, headers in (
            ("no session", guest, {}), ("token alone", guest, HEADER),
            ("older session", _client(app, older=True), HEADER)
        ):
            check(row, fault, desk.ask(row, client=client, headers=headers, status=401))
        if not row.token:
            continue
        # A valid body token must reach the next refusal without running the real view.
        with _behind(desk, row, "requires_csrf", lambda *a, **kw: ("Test field refused", 422)):
            for fault, headers in (("no token", {}), ("wrong token", {"X-CSRF-Token": "wrong"})):
                check(row, fault, desk.ask(row, headers=headers, status=403))
            check(row, "body only", desk.ask(row, headers={}, body={"_csrf": TOKEN},
                                              status=403 if row.token == "header" else 422))
    for row in ROUTES:
        if row.admission == "uploads":
            with patch.dict(desk.field._services):
                desk.field._services.pop("uploads")
                check(row, "no queue", desk.ask(row, client=guest, status=401))
        if row.endpoint == "workspace.invoke":
            decision = {"X-Workspace-Decision": "test-decision"}
            check(row, "decision without session", desk.ask(row, client=guest, headers=decision, status=401))
            check(row, "decision without token", desk.ask(row, headers=decision, status=403))


def _sign_ins(desk, check):
    ordinary = BY_NAME["api_host_shell"]
    routes = (ordinary, BY_NAME["workspace.routes"], BY_NAME["api_command"])
    here = "127.0.0.1"
    guest = desk.app.test_client()
    wrong = ("admin", "incorrect")

    def record(action, details, *, source):
        desk.audit.append(dict(action=action, details=details, source=source))

    def refused(fault, status, auth=wrong, client=guest):
        for row in routes:
            check(row, fault, desk.ask(row, client=client, headers={}, auth=auth, status=status))

    with (patch.object(audit_trail.app_trail(), "record_repeat", record),
          patch.object(physical_key, "_LOCKOUT_AFTER", 5),
          patch.object(physical_key, "_now", return_value=100000) as now):
        refused("wrong password", 401)
        assert web_lockout.status(here)["failed_attempts"] == 3
        signed = desk.ask(ordinary, client=desk.app.test_client(), headers={},
                          auth=("admin", "test-only-password"), status=200)
        assert signed["audit"] == ["web_auth_ok"]
        assert web_lockout.status(here)["failed_attempts"] == 0

        # Fill one minute without spending any password attempts.
        with patch.object(desk, "ticks", itertools.repeat(next(desk.ticks))):
            for _ in range(8):
                desk.ask(ordinary, client=guest, headers={}, status=401)
            refused("sign-in limit", 429)
            assert web_lockout.status(here)["failed_attempts"] == 0

        refused("unknown name", 401, ("unknown", "incorrect"))
        assert web_lockout.status(here)["failed_attempts"] == 3
        for _ in range(2):
            assert not web_lockout.take_attempt(here)["locked"]
        now.return_value += 7
        refused("local lockout", 429)

        peer = client_of(PEER)(desk.app, desk.app.response_class)
        for _ in range(5):
            assert not web_lockout.take_attempt(PEER.peer)["locked"]
        now.return_value += 11
        refused("shared lockout", 429, client=peer)


def _place(desk, form, check):
    client = _client(desk.app, form)
    for row in ROUTES:
        if row.place == "this computer alone" or (row.place == "made here" and form != LAN):
            check(row, form.name, desk.ask(row, client=client, status=403))


def _pair(desk, row, check, fault, **kwargs):
    check(row, fault, desk.ask(row, **kwargs))


def _order(desk, check):
    far = _client(desk.app, PEER)
    guest = client_of(PEER)(desk.app, desk.app.response_class)
    for row in ROUTES:
        placed = row.place in ("this computer alone", "made here")
        if row.token:
            _pair(desk, row, check, "session + token", client=desk.app.test_client(),
                  headers={"X-CSRF-Token": "wrong"}, status=401)
        if placed:
            if row.token:
                trail = row.endpoint == "api_map_trail_save"
                _pair(desk, row, check, "place + token" if trail else "token + place",
                      client=far, headers={}, status=403)
            if not row.token or row.endpoint == "api_map_trail_save":
                _pair(desk, row, check, "session + place", client=guest, status=401)
        if row.limiter == "yes":
            _pair(desk, row, check, "limit", limited=True, status=429)
            assert desk.calls.count("limit") == 1, _label(row)
            if not row.gate:
                _pair(desk, row, check, "limit + field", limited=True, body={"port": []}, status=429)
            if placed:
                _pair(desk, row, check, "place + limit", client=far, limited=True, status=403)
            else:
                _pair(desk, row, check, "token + limit", headers={}, limited=True, status=403)
            assert "limit" not in desk.calls, _label(row)


LATE_FIELDS = {
    "gate_policy": {"policy": "missing-policy"},
    "gate_password": {"new": "x" * 10000},
    "gate_duress_set": {"threshold": "1", "again": "1"},
    "api_nodes_provision": {"label": "x" * 1000},
    "api_nodes_pair": {"rotate": "invalid"},
    "api_nodes_attach": {"gateway_port": ""},
}


def _gate(desk, check):
    far = _client(desk.app, PEER)
    fields = {"gate_key": {"drive": str(desk.root)}, "gate_password": {"new": "test-new"},
              "gate_duress_set": {"threshold": "0"}, "gate_policy": {"policy": "either"},
              "activity_log_file_delete": {"first": None}}
    for row in ROUTES:
        if not row.gate:
            continue
        node = row.endpoint.startswith("api_nodes_")
        body = {"current": "not-the-test-answer", **fields.get(row.endpoint, {})}
        if node:
            body["node_id"] = 1
        if row.endpoint == "api_nodes_attach":
            body["gateway_port"] = "USB-A"
        _pair(desk, row, check, "gate", body=body, status=403, attempts=1)
        _pair(desk, row, check, "place + gate", client=far, body=body, status=403)
        bad = dict(body, current=1) if node else dict(body, unexpected="bad")
        _pair(desk, row, check, "field + gate", body=bad, status=400)
        if node:
            _pair(desk, row, check, "limit + node", limited=True, body=dict(body, node_id=None), status=429)
            _pair(desk, row, check, "node + current", body=dict(bad, node_id=None), status=400)
            _pair(desk, row, check, "node + gate", body=dict(body, node_id=None), status=400)
        else:
            _pair(desk, row, check, "place + field", client=far, body=bad, status=403)
        if row.endpoint in LATE_FIELDS:
            _pair(desk, row, check, "gate + late field", body=body | LATE_FIELDS[row.endpoint],
                  status=409 if row.endpoint == "gate_password" else 400)


def _closing(desk, check):
    desk.close()
    desk.client = _client(desk.app)
    for row in ROUTES:
        if not row.while_closing:
            check(row, "closing", desk.ask(row, status=503))


# First ask with the condition present, then without it from the same peer.
CONDITIONS = {
    "alerts_recon": ({"action": "start", "sources": ["boards"]}, {}),
    "drive_save_prefs": ({"gps": {"gpsd_host": "192.0.2.7"}}, {}),
    "drive_start": ({"boards": {"ports": []}}, {}),
    "drive_resume": ("?boards=1", ""),
    "drive_state": ("?boards=1", ""),
    "api_flash": ({"port": "USB-A", "profile_id": "Meshtastic", "variant": "rak4631"}, {}),
    "api_flash_file": ({"port": "USB-A", "name": "example.bin", "place": "0x9000"}, {}),
    "api_qflipper_control": ({"op": "backup"}, {}),
    "recon_check": (CUSTOM, {}),
    "recon_start": (CUSTOM, {}),
    "recon_export": ("?format=xml", ""),
    "recon_set_nmap": ({"path": ""}, {"unknown": True}),
    "api_settings_post": ({"reset": True}, {"serial": {"default_baud": -1}}),
    "sdr_listen_state": ("?receivers=1", "?country=?"),
}


def _conditional(desk, check):
    far = _client(desk.app, PEER)
    file = desk.root / "example.bin"
    file.write_bytes(b"test")
    drive = Mock()
    drive.preferences.return_value = {"gps": {}}
    drive.state.return_value = {"active": False}
    drive.start.return_value.to_json.return_value = {"started": False}
    store = Mock()
    store.load.side_effect = FileNotFoundError
    with (patch.dict(desk.field._services, drive=drive, drive_store=store),
          patch.object(desk.field, "patch_settings", Mock()),
          patch.object(firmware_files, "path_of", return_value=file),
          patch.object(firmware_files, "what_is", return_value=SimpleNamespace(kind="file"))):
        for row in ROUTES:
            if row.endpoint not in CONDITIONS:
                continue
            for fault, data in zip(("conditional place", "other branch"), CONDITIONS[row.endpoint]):
                args = {"body": data} if isinstance(data, dict) else {"path": _address(row) + data}
                result = desk.ask(row, client=far, **args)
                if fault == "conditional place":
                    assert result["status"] == 403, (_label(row), result)
                    if row.limiter == "yes":
                        _pair(desk, row, check, "limit + place", client=far, limited=True, status=429, **args)
                    elif row.token:
                        _pair(desk, row, check, "token + place", client=far, headers={}, status=403, **args)
                else:
                    assert result["status"] in {200, 400, 404, 409, 422}, (_label(row), result)
                check(row, fault, result)
        drive.start.assert_called_once_with({}, stopped=ANY)
        desk.field.patch_settings.assert_called_once_with({})


def _viewer(response):
    if response.is_json:
        data = response.json
        if "operator" in data:
            return {k: data[k] for k in ("operator", "alerts", "log")}
        if "unprotected_files" in data:
            return data["unprotected_files"]
        return data
    config = re.search(r'id="workspace-config"[^>]*>(.*?)</script>', response.get_data(as_text=True), re.S)
    return {"role": json.loads(config[1])[0]["role"]}


def _words(desk, check):
    far = _client(desk.app, PEER)
    desk.app.extensions["cc_web_credentials"].generated_password = "synthetic"
    for row in ROUTES:
        if row.place != "words the answer":
            continue
        with patch.object(web, "socket", SimpleNamespace(socket=Mock(side_effect=OSError), AF_INET=2,
                                                        SOCK_DGRAM=2)):
            result = desk.ask(row, client=far, status=200, projection=_viewer)
            local = desk.ask(row, status=200, projection=_viewer)
        assert result["body"] != local["body"], _label(row)
        check(row, "viewer", result)


def _limits(desk, check):
    for name, body, invalid in (
        ("api_arm_step", {"step": "request"}, None),
        ("api_broadcast_intent", {"verb": "test"}, None),
        ("lora_send", {"network": "meshtastic", "text": "test"}, {}),
        ("lora_listen", {}, {"radio_id": "?"}),
    ):
        row = BY_NAME[name]
        _pair(desk, row, check, "conditional limit", limited=True, body=body, status=429)
        assert "limit" in desk.calls
        _pair(desk, row, check, "token + limit", headers={}, limited=True, body=body, status=403)
        assert "limit" not in desk.calls
        if invalid is not None:
            _pair(desk, row, check, "field + limit", limited=True, body=invalid, status=400)
            if not row.place:
                _pair(desk, row, check, "token + field", body=invalid, headers={}, status=403)
            assert "limit" not in desk.calls
    _pair(desk, BY_NAME["lora_listen"], check, "place + field", client=_client(desk.app, PEER),
          body={"radio_id": "?"}, status=403)
    with (patch.object(desk.devices, "get_connection", return_value=SimpleNamespace(is_connected=True)),
          patch.object(desk.devices, "send_text") as send,
          patch.object(arm_api.arm_gate, "supports_arm", return_value=True),
          patch.object(arm_api, "answered_within", return_value=False)):
        _pair(desk, BY_NAME["api_arm_step"], check, "disarm", limited=True,
              body={"step": "disarm", "port": "USB-A"}, status=200)
        send.assert_called_once()
        assert "limit" not in desk.calls
    for name, body in (("api_broadcast_intent", {"verb": "stop_all"}),
                       ("workspace.invoke", {"id": "stop-all"})):
        desk.field.ask_to_stop.reset_mock()
        # No broadcast hub is attached. The app still owes its own work the stop.
        _pair(desk, BY_NAME[name], check, "stop", limited=True, body=body, status=503)
        desk.field.ask_to_stop.assert_called_once()
        assert "limit" not in desk.calls


def _command(client, boot, name, data):
    return dict(id=name, documentId=boot["documentId"], revision=boot["revision"], request=data,
                registryRevision=client.get(COMMANDS, headers=scope(boot)).json["revision"])


def _documents(desk, check):
    page = desk.client
    boot = bootstrap(page, PAGE)[1]
    opened = _command(page, boot, "packets.open", capture_request(classic(170)))
    result = page.post(INVOKE, headers=HEADER, json=opened)
    assert result.status_code == 200, result.json
    private = PAGE + "?file=" + result.json["result"]["fileRef"]
    for address, slug in ((private, "packets"), (HOME, "inventory")):
        boot = bootstrap(page, address)[1]
        headers = HEADER | scope(boot)
        table = dict(tableRef=boot["documentId"], revision=boot["revision"], schemaVersion=1,
                     limit=20, sort=[], cursor=None, expression="")
        paths = {"workspace.workspace": address,
                 "workspace.work_describe": "/api/work/describe?page=" + slug}
        for name in ("workspace.boards", "workspace.commands", "workspace.work_describe",
                     "workspace.work_query", "workspace.workspace"):
            row = BY_NAME[name]
            options = dict(headers=headers, path=paths.get(name),
                           body=table if name == "workspace.work_query" else None)
            desk.ask(row, status=200, **options)
            if address == private:
                _pair(desk, row, check, "conditional place", client=_peer_copy(page),
                      status=404 if name == "workspace.workspace" else 403, **options)
                if row.token:
                    _pair(desk, row, check, "token + place", client=_peer_copy(page), status=403,
                          headers=scope(boot), body=table)
            else:
                desk.ask(row, client=_peer_copy(page), status=200, **options)

    row = BY_NAME["workspace.invoke"]
    boot = bootstrap(page, "/work/operate/console")[1]
    event = _command(page, boot, "console.commands", {"unexpected": True})
    headers = scope(boot) | HEADER
    _pair(desk, row, check, "other branch", body=event, headers=headers, status=409)
    _pair(desk, row, check, "conditional place", client=_peer_copy(page), body=event,
          headers=headers, status=403)
    _pair(desk, row, check, "token + place", client=_peer_copy(page), body=event,
          headers=scope(boot), status=403)
    _pair(desk, row, check, "place + limit", client=_peer_copy(page), body=event,
          headers=headers, limited=True, status=403)
    boot = bootstrap(page, HOME)[1]
    headers = scope(boot) | HEADER
    event = _command(page, boot, "context.filter", {"expression": "connected == true"})
    _pair(desk, row, check, "conditional limit", body=event, limited=True, status=429, headers=headers)
    _pair(desk, row, check, "token + limit", body=event, limited=True, status=403, headers=scope(boot))

    boot = bootstrap(page, "/work/devices/firmware?pane=files")[1]
    selection = scope(boot) | {"X-Stage-Command": "firmware-files.choose", "X-Stage-Field": "file"}
    for name in ("workspace.stage", "workspace.clear_stage"):
        row = BY_NAME[name]
        peer = _peer_copy(page)
        _pair(desk, row, check, "conditional place", client=peer, headers=selection | HEADER, status=403)
        _pair(desk, row, check, "token + place", client=peer, headers=selection, status=403)
        _pair(desk, row, check, "place + limit", client=peer, headers=selection | HEADER, limited=True, status=403)
        assert "limit" not in desk.calls
        _pair(desk, row, check, "conditional limit", headers=selection | HEADER, limited=True, status=429)
        assert "limit" in desk.calls
        _pair(desk, row, check, "token + limit", headers=selection, limited=True, status=403)
        assert "limit" not in desk.calls

    boot = bootstrap(page, MAP)[1]
    headers = scope(boot) | HEADER
    for row in ROUTES:
        if row.endpoint != "workspace.map_resource":
            continue
        kind = row.rule.split("/")[-1]
        data = {"raster": PNG, "vector": MVT, "projection": {"count": 3}}[kind]
        with signed_request(page) as places:
            places.clock = lambda: 10
            key = places.lease(places.access(boot["documentId"]), kind, data, permitted=lambda: True)
        lease = headers | {"X-Map-Lease": key}
        desk.ask(row, client=_peer_copy(page), headers=lease, path=row.rule + "?unused=1", status=404)
        desk.ask(row, headers=lease, status=200, projection=lambda reply: reply.data)
        _pair(desk, row, check, "conditional place", client=_peer_copy(page), headers=lease, status=403)


def _peer_copy(page):
    client = client_of(PEER)(page.application, page.application.response_class)
    client.set_cookie("session", page.get_cookie("session").value)
    return client


def _interactive(streets, check):
    page, headers, batch, _, tile = streets
    row = BY_NAME["workspace.interactive"]
    field = page.application.extensions["cc_field"]
    remote = _peer_copy(page)
    for fault, client, sent, limited, status in (
        ("conditional place", remote, headers, False, 403),
        ("conditional limit", page, headers, True, 429),
        ("limit + place", remote, headers, True, 429),
        ("headers + limit", page, {"X-CSRF-Token": headers["X-CSRF-Token"]}, True, 403),
        ("token + headers", page, {}, False, 403),
    ):
        with patch.object(field, "limited", return_value=limited) as asked:
            history = page.application.extensions["test_history"]
            history.clear()
            reply = client.post(row.rule, headers=sent, json=batch)
            assert reply.status_code == status, fault
            assert asked.called == (fault not in ("token + headers", "headers + limit"))
            check(row, fault, dict(status=status, body=reply.get_data(as_text=True),
                                   type=reply.content_type, challenge=reply.headers.get("WWW-Authenticate"),
                                   audit=list(history)))
    tile.assert_not_called()
    assert page.post(row.rule, headers=headers, json=batch).status_code == 200
    tile.assert_called_once()


def _connect(desk, form=MADE_HERE, older=False):
    client = _client(desk.app, form, older=older)
    with patch.object(desk.app, "test_client_class", type(client)):
        return desk.sockets.test_client(desk.app, flask_test_client=client, auth={"csrf": TOKEN})


def _emit(desk, page, row, fault, check):
    desk.calls.clear()
    desk.audit.clear()
    event = row.rule
    if event == "disconnect":
        page.disconnect()
        assert not page.is_connected()
        ack, messages = None, list(page.queue)
    else:
        args = () if event == "watch_workspace_status" else ({"port": "USB-A"},)
        ack = page.emit(event, *args, callback=True)
        messages = page.get_received()
    expected = []
    if event == "send_command" and fault != "closing":
        expected.append("field")
    if row.limiter and fault == "limit":
        expected.append("limit")
    assert desk.calls == expected, (event, fault, desk.calls, expected)
    if event == "watch_workspace_status" and fault in ("limit", "viewer"):
        assert messages[0]["args"][0]["operator"] == (fault == "limit")
    check(row, fault, dict(ack=ack, sent=messages, audit=list(desk.audit)))


def _socket_place(desk, form, check):
    page = _connect(desk, form)
    assert page.is_connected(), form
    try:
        for row in EVENTS:
            if row.place == "made here":
                _emit(desk, page, row, form.name, check)
            if form == PEER and row.place == "words the answer":
                _emit(desk, page, row, "viewer", check)
    finally:
        page.disconnect()


def _events(desk, check, faults):
    connect, = (row for row in EVENTS if row.rule == "connect")
    disconnect, = (row for row in EVENTS if row.rule == "disconnect")
    for fault in faults:
        desk.limited = fault == "limit"
        page = _connect(desk)
        assert page.is_connected()
        if fault in ("older session", "closing"):
            page.emit("host_shell_open")
            page.get_received()
            host_shell.HostShellSession.return_value.kill.reset_mock()
        if fault == "older session":
            desk.app.extensions["cc_web_credentials"].rotate_generation()
        if fault == "closing":
            desk.close()
        desk.audit.clear()
        other = _connect(desk, older=fault == "older session")
        accepted = other.is_connected()
        assert accepted == (fault == "limit")
        check(connect, fault, dict(ack=accepted, sent=other.get_received() if accepted else [],
                                   audit=list(desk.audit)))
        if accepted:
            other.disconnect()
        for row in EVENTS:
            if row.rule not in ("connect", "disconnect"):
                _emit(desk, page, row, fault, check)
        if fault == "older session":
            host_shell.HostShellSession.return_value.kill.assert_called_once()
        _emit(desk, page, disconnect, fault, check)
        if fault == "closing":
            host_shell.HostShellSession.return_value.kill.assert_called_once()
        desk.limited = False


def _sweep(tmp_path, monkeypatch, check):
    for form in (BEHIND_A_PROXY, LAN):
        with _desk(tmp_path, monkeypatch, form) as desk:
            _place(desk, form, check)
            if form == BEHIND_A_PROXY:
                _socket_place(desk, form, check)
    with _desk(tmp_path, monkeypatch) as desk:
        _early(desk, check)
        _sign_ins(desk, check)
        _order(desk, check)
        for form in (FORWARDED, RELAYED, HEADERLESS, PEER):
            _place(desk, form, check)
            _socket_place(desk, form, check)
        _conditional(desk, check)
        _limits(desk, check)
        _words(desk, check)
        _documents(desk, check)
        _events(desk, check, ("limit", "older session"))
        desk.client = _client(desk.app)
        physical_key.set_admin_password("only-this-fixture")
        _gate(desk, check)
        _events(desk, check, ("closing",))
        _closing(desk, check)


COUNTS = {
    "unknown name": 3, "wrong password": 3, "sign-in limit": 3,
    "local lockout": 3, "shared lockout": 3,
    "no session": 385, "token alone": 385, "older session": 395, "hidden": 22, "closing": 394,
    "no token": 202, "wrong token": 202, "body only": 202, "session + token": 202,
    "no queue": 5, "decision without session": 1, "decision without token": 1,
    "forwarded": 96, "behind a trusted proxy": 96, "relayed": 96, "no Host": 96,
    "network": 96, "open to network": 89, "conditional place": 25, "other branch": 14,
    "viewer": 10, "limit": 38, "conditional limit": 8, "stop": 2, "disarm": 1,
    "limit + field": 21, "token + field": 1,
    "gate": 17, "gate + late field": 6, "session + place": 17, "token + place": 90,
    "place + token": 1, "token + limit": 20, "place + limit": 18, "limit + place": 3,
    "place + field": 11, "place + gate": 17, "field + gate": 17, "limit + node": 7,
    "node + current": 7, "node + gate": 7, "field + limit": 2, "headers + limit": 1,
    "token + headers": 1,
}


def _compare(book, row, fault, answer):
    key = _label(row)
    own = book["own"].get(key, {})
    name = own.get(fault, book["usual"].get(fault))
    expected = book["answers"].get(name)
    assert answer == expected, (
        f"{key} ({fault}) now {answer!r}, recorded {name!r} = {expected!r}. {UPDATE}")


INTERACTIVE = {"conditional place", "conditional limit", "limit + place", "headers + limit", "token + headers"}


def test_map_grant(streets):
    # This fixture installs a two-command map catalogue for the lifetime of its app.
    book = json.loads(BOOK.read_text(encoding="utf-8"))
    seen = set()

    def check(row, fault, answer):
        seen.add(fault)
        _compare(book, row, fault, answer)

    _interactive(streets, check)
    assert seen == INTERACTIVE


def test_refusals(tmp_path, monkeypatch):
    book = json.loads(BOOK.read_text(encoding="utf-8"))
    cases = set()

    def check(row, fault, answer):
        key = (_label(row), fault)
        assert key not in cases, key
        cases.add(key)
        _compare(book, row, fault, answer)

    _sweep(tmp_path, monkeypatch, check)
    map_cases = {(_label(BY_NAME["workspace.interactive"]), fault) for fault in INTERACTIVE}
    assert Counter(fault for _, fault in cases) == Counter(COUNTS) - Counter(INTERACTIVE), UPDATE
    assert {key for key, _ in cases} == {_label(r) for r in ROWS}, UPDATE
    own = book["own"]
    assert {(key, f) for key in own for f in own[key]} <= cases | map_cases, UPDATE
    names = set(book["usual"].values()) | {name for faults in own.values() for name in faults.values()}
    assert names == book["answers"].keys(), UPDATE
    assert len(names) == len({json.dumps(a, sort_keys=True) for a in book["answers"].values()})
    for column, expected in (("place", "conditional place"), ("limiter", "conditional limit")):
        assert {key for key, fault in cases | map_cases if fault == expected} == {
            _label(row) for row in ROUTES if getattr(row, column).startswith("asked in the view")}
    assert FIELD <= BY_NAME.keys()
    assert Counter(r.admission for r in ROUTES if r.admission) == {
        "uploads": 5, "scans": 1, "macros": 1, "scans, macros": 1}
    assert Counter(r.token for r in ROUTES if r.token) == {
        "header or body": 180, "header": 21, "header or body, after the place": 1}


def test_wrong_changes(tmp_path, monkeypatch):
    book = json.loads(BOOK.read_text(encoding="utf-8"))
    physical_key.set_admin_password("only-this-fixture")
    with _desk(tmp_path, monkeypatch) as desk:
        far = _client(desk.app, PEER)
        policy = BY_NAME["gate_policy"]
        node = BY_NAME["api_nodes_attach"]
        trail = BY_NAME["api_map_trail_save"]
        wrong = {"policy": "either", "current": "not-the-test-answer"}

        def rejected(row, fault, **kwargs):
            answer = desk.ask(row, **kwargs)
            with pytest.raises(AssertionError, match=re.escape(_label(row))):
                _compare(book, row, fault, answer)

        with patch.object(gate_api, "asked_here", return_value=None):
            rejected(policy, "network", client=far, body=wrong, attempts=1)

        with patch.object(desk.limit, "allow", return_value=True):
            rejected(node, "limit", limited=True, body={})

        with (patch.object(gate_api, "proved", return_value=None),
              patch.object(access_gate, "open_vault_for_change", return_value=None),
              patch.object(gate_admin, "set_policy", side_effect=ValueError("Unknown policy")) as change):
            rejected(policy, "gate", body=wrong)
            change.assert_called_once()

        auth = desk.app.view_functions[trail.endpoint]
        cell = next(c for c in auth.__closure__ if c.cell_contents is auth.__wrapped__)
        with monkeypatch.context() as local:
            local.setattr(cell, "cell_contents", desk.field.requires_csrf(cell.cell_contents))
            rejected(trail, "place + token", client=far, headers={})

        def gate_first(*args, **kwargs):
            gate_api.proved(request.get_json())

        with patch.object(gate_api, "asked_here", gate_first):
            rejected(policy, "place + gate", client=far, body=wrong, attempts=1)

        answer = desk.ask(policy, client=far)
        name = book["own"][_label(policy)]["network"]
        recorded_answer = book["answers"][name]
        recorded_answer["body"] = recorded_answer["body"].replace("only", "also", 1)
        with pytest.raises(AssertionError, match=re.escape(_label(policy))):
            _compare(book, policy, "network", answer)
