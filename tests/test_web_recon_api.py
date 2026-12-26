"""The Recon routes, through the real app with stand-in engines. No Nmap, no sockets."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from flask import Flask  # noqa: E402

from src.config import settings as app_settings  # noqa: E402
from src.core import local_paths  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.recon import service as recon_service  # noqa: E402
from src.core.recon.model import Hostname, Scan, scan_from_json  # noqa: E402
from src.core.recon.nmap_command import SCRIPT_NAMES_NOTE  # noqa: E402
from src.core.recon.radio_model import SurveyLog  # noqa: E402
from src.core.recon.radio_net import SERVICES  # noqa: E402
from src.core.recon.scan_store import ScanStore  # noqa: E402
from src.core.recon.service import ReconService  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402
from src.ui.web import (
    recon_api,  # noqa: E402
    server_lifecycle,  # noqa: E402
)
from tests.recon_fakes import (  # noqa: E402
    BOARD,
    NMAP,
    ONE_HOST_XML,
    Engine,
    FakeBoards,
    StoreWrites,
    ap_row,
    echo,
    host,
    host_up,
    listed,
    net_started,
    port_open,
    station_row,
    waits_not_made,
)

HDR = {"X-CSRF-Token": "tok"}
BUILTIN = {"engine": "builtin", "targets": "127.0.0.1"}
#: The most a test waits for a scan's thread to get somewhere. It ends a test that would hang,
#: and no test is paced by it.
HAND_OVER_LIMIT = 60.0


class Audit:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def record(self, action, details):
        self.records.append((action, dict(details)))

    def actions(self):
        return [action for action, _details in self.records]


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def settings(monkeypatch):
    """The settings the routes read and write, kept in memory."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    state["_disclaimer_ack"] = True
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def patch(changes, reset=False):
        state.update(copy.deepcopy(changes))
        return copy.deepcopy(state)

    monkeypatch.setattr(app_settings, "patch_settings", patch)
    return state


class Rig:
    def __init__(self, tmp_path, local=True):
        self.engine = Engine()
        self.nmap = NMAP                      # what find_nmap answers. None: not installed
        self.audit = Audit()
        self.boards = FakeBoards()
        self.boards.boards = []               # no board is connected until a test plugs one in
        self.root = tmp_path / "scans"
        bus = EventBus()
        # host_shell_loopback is how the launcher says the app is open to this computer only.
        self.app, _socketio = webapp.create_app(
            DeviceManager(), FlashEngine(), bus, TargetPool(bus), audit=self.audit,
            recon=self._service, host_shell_loopback=local)
        self.client = self.app.test_client()
        self.sign_in(self.client)

    def _service(self, start_thread):
        self.service = ReconService(
            ScanStore(self.root), find_nmap=self._find, run_nmap=self.engine.nmap,
            run_builtin=self.engine.builtin, boards=self.boards, start_thread=start_thread)
        return self.service

    def _find(self, configured):
        if configured:
            return type(NMAP)(configured, "7.95") if configured.lower().endswith(
                ("nmap", "nmap.exe")) and "missing" not in configured else None
        return self.nmap

    def sign_in(self, client):
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def post(self, path, body=None, **kwargs):
        return self.client.post(path, json=body if body is not None else {}, headers=HDR, **kwargs)

    def get(self, path):
        return self.client.get(path)

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()

    def start(self, body, expect=202):
        response = self.post("/api/recon/scans", body)
        assert response.status_code == expect, response.get_json()
        return response.get_json()

    def first_call(self):
        """What the engine was handed. The scan's thread says when it has called the engine,
        which on a busy machine is later than the answer to the request that started it."""
        assert self.engine.entered.wait(HAND_OVER_LIMIT), "the engine was not called"
        return self.engine.calls[0]

    def finish(self, scan_id, state="done"):
        self.engine.release.set()
        deadline = time.monotonic() + HAND_OVER_LIMIT
        while time.monotonic() < deadline:
            if scan_id not in self.service._live:
                scan = self.get(f"/api/recon/scans/{scan_id}").get_json()["scan"]
                assert scan["state"] == state, scan
                self.engine.release.clear()
                return scan
            time.sleep(0.01)
        raise AssertionError("the scan did not end")


@pytest.fixture
def rig(tmp_path, settings):
    made = Rig(tmp_path)
    yield made
    made.engine.release.set()
    made.service.cancel_all()


ROUTES = [
    ("GET", "/api/recon/engines"), ("POST", "/api/recon/engines/nmap"),
    ("GET", "/api/recon/profiles"), ("POST", "/api/recon/check"),
    ("POST", "/api/recon/scans"), ("GET", "/api/recon/scans"),
    ("GET", "/api/recon/scans/20260101-000000-abcd"),
    ("GET", "/api/recon/scans/20260101-000000-abcd/output"),
    ("POST", "/api/recon/scans/20260101-000000-abcd/cancel"),
    ("POST", "/api/recon/scans/20260101-000000-abcd/save"),
    ("DELETE", "/api/recon/scans/20260101-000000-abcd"),
    ("POST", "/api/recon/import"),
    ("GET", "/api/recon/scans/20260101-000000-abcd/export"),
    ("GET", "/api/recon/compare"),
    ("GET", "/api/recon/inventory"),
]


@pytest.mark.parametrize("method, path", ROUTES)
def test_every_route_refuses_a_request_that_is_not_signed_in(rig, method, path):
    stranger = rig.app.test_client()
    response = stranger.open(path, method=method, headers=HDR, json={})
    assert response.status_code in (401, 302), response.status_code


@pytest.mark.parametrize("method, path", [r for r in ROUTES if r[0] != "GET"])
def test_every_changing_route_refuses_a_request_without_the_csrf_token(rig, method, path):
    response = rig.client.open(path, method=method, json={})
    assert response.status_code == 403
    assert rig.service.list() == []


def test_engines_says_what_this_computer_has(rig):
    assert rig.get("/api/recon/engines").get_json() == {
        "nmap": {"available": True, "path": NMAP.path, "version": "7.95"},
        "builtin": {"available": True},
        "netscan": {"available": True},
        "radio": {"available": False, "boards": [], "services": SERVICES},
        "unsaved_scans": 0}
    rig.nmap = None
    assert rig.get("/api/recon/engines").get_json()["nmap"] == {
        "available": False, "path": "", "version": ""}


def test_recon_requirements_keep_the_engine_selected_nmap_path(rig):
    engines = rig.get("/api/recon/engines").get_json()
    requirements = rig.get("/api/recon/requirements").get_json()
    assert requirements["nmap"]["path"] == engines["nmap"]["path"]
    assert requirements["nmap"]["version"] == engines["nmap"]["version"]
    assert requirements["builtin"]["no_external_tool"]


def test_profiles_are_listed(rig):
    profiles = rig.get("/api/recon/profiles").get_json()["profiles"]
    assert {"id", "label", "args", "description"} == set(profiles[0])
    assert ["-sV"] in [p["args"] for p in profiles]


def test_the_nmap_path_is_saved_only_after_it_answers_as_nmap(rig, settings):
    good = r"D:\tools\Nmap\nmap.exe"
    response = rig.post("/api/recon/engines/nmap", {"path": good})
    assert response.status_code == 200 and response.get_json()["nmap"]["path"] == good
    assert settings["recon"] == {"nmap_path": good}
    assert rig.audit.actions()[-1] == "recon_nmap_path"

    for bad, part in ((r"D:\tools\ncat.exe", "named nmap"),
                      (r"D:\missing\nmap.exe", "did not answer")):
        response = rig.post("/api/recon/engines/nmap", {"path": bad})
        assert response.status_code == 400 and part in response.get_json()["message"]
        assert response.get_json()["field"] == "path"
    assert settings["recon"] == {"nmap_path": good}, "a refused path was saved"

    assert rig.post("/api/recon/engines/nmap", {"path": ""}).status_code == 200
    assert settings["recon"] == {"nmap_path": ""}


def test_nmap_path_with_unseen_version_tree_is_refused(rig, settings, tmp_path, monkeypatch):
    from src.core import tool_process
    from src.core.recon import nmap_runner

    executable = tmp_path / "nmap.exe"
    executable.touch()
    rig.service._find_nmap = lambda configured: nmap_runner.find_nmap(
        configured, which=lambda name: None, environ={})
    monkeypatch.setattr(tool_process, "capture", lambda *args, **kwargs:
                        tool_process.CaptureResult(0, "Nmap version 7.95\n", "", False))

    response = rig.post("/api/recon/engines/nmap", {"path": str(executable)})
    assert response.status_code == 400
    assert "did not answer" in response.get_json()["message"]
    assert "recon" not in settings


def test_the_nmap_path_cannot_be_set_while_the_app_is_open_to_other_devices(tmp_path, settings):
    """Whoever sets this path chooses a program this computer will run."""
    lan = Rig(tmp_path, local=False)
    response = lan.post("/api/recon/engines/nmap", {"path": r"D:\tools\Nmap\nmap.exe"})
    assert response.status_code == 403 and response.get_json()["error"] == "local_only"
    assert "recon" not in settings and "recon_nmap_path" not in lan.audit.actions()
    assert lan.get("/api/recon/engines").status_code == 200, "reading stays allowed"


@pytest.mark.parametrize("path", [
    r"\\fileserver\share\nmap.exe", "//fileserver/share/nmap", "nmap.exe", r"..\nmap.exe",
    r"\\?\C:\Nmap\nmap.exe", "C:nmap.exe", r"tools\nmap.exe",
])
def test_the_nmap_path_must_be_a_full_path_on_this_computer(rig, settings, path):
    response = rig.post("/api/recon/engines/nmap", {"path": path})
    assert response.status_code == 400 and response.get_json()["field"] == "path"
    assert "recon" not in settings


def test_a_full_posix_path_is_accepted_as_local(rig, settings, monkeypatch):
    """On Windows a path from / names no drive; on Linux and macOS it is a full path."""
    monkeypatch.setattr(local_paths, "ON_WINDOWS", False)
    assert rig.post("/api/recon/engines/nmap", {"path": "/usr/bin/nmap"}).status_code == 200
    assert settings["recon"] == {"nmap_path": "/usr/bin/nmap"}


def test_check_shows_the_command_that_would_run(rig):
    body = rig.post("/api/recon/check", {
        "engine": "nmap", "targets": "10.0.0.5 10.0.0.6", "command": "-sV"}).get_json()
    assert body["argv"] == ["nmap", "-oX", "nmap.xml", "--stats-every", "2s", "-sV",
                            "10.0.0.5", "10.0.0.6"]
    assert body["level"] == "routine" and body["reasons"] == [] and body["notes"] == []
    assert "estimate" not in body
    assert rig.service.list() == [], "a check started a scan"


def test_check_labels_a_script_category_and_says_how_scripts_are_labelled(rig):
    body = rig.post("/api/recon/check", {
        "engine": "nmap", "targets": "10.0.0.5", "command": "--script vuln"}).get_json()
    assert body["level"] == "intrusive"
    assert body["reasons"] == ["The --script expression includes the vuln category."]
    assert SCRIPT_NAMES_NOTE in body["notes"]


def test_check_of_a_built_in_scan_gives_its_size(rig):
    body = rig.post("/api/recon/check", {
        "engine": "builtin", "targets": "10.0.0.0/30", "options": {"ports": "22,80"}}).get_json()
    assert body["level"] == "routine" and "argv" not in body
    assert body["estimate"] == 2 * (2 + 3)      # two hosts, two ports and three discovery ports

    large = rig.post("/api/recon/check", {
        "engine": "builtin", "targets": "10.0.0.0/16", "options": {"ports": "-"}}).get_json()
    assert large["estimate"] > 1_000_000
    assert any(f"{large['estimate']:,}" in note for note in large["notes"])


@pytest.mark.parametrize("targets, expected", [
    ("8.8.8.8", [recon_api.PUBLIC_NOTE]),
    ("10.0.0.5 192.168.1.0/24", []),
    ("scanme.example", [recon_api.UNKNOWN_NOTE]),
    ("10.0.0.5 scanme.example", [recon_api.UNKNOWN_NOTE]),
    ("8.8.8.8 scanme.example", [recon_api.PUBLIC_NOTE, recon_api.UNKNOWN_NOTE]),
    ("192.168.1.*", [recon_api.UNKNOWN_NOTE]),            # Nmap reads this, this app does not
])
def test_the_notes_say_what_is_known_about_where_the_targets_are(rig, targets, expected):
    body = rig.post("/api/recon/check", {"engine": "nmap", "targets": targets}).get_json()
    assert body["notes"] == expected


@pytest.mark.parametrize("body, field", [
    ([1, 2], "body"),
    ({"engine": "zmap", "targets": "10.0.0.5"}, "engine"),
    ({"engine": "nmap"}, "targets"),
    ({"engine": "nmap", "targets": "   "}, "targets"),
    ({"engine": "nmap", "targets": 5}, "targets"),
    ({"engine": "nmap", "targets": "10.0.0.5\n10.0.0.6"}, "targets"),
    ({"engine": "nmap", "targets": "x" * 4097}, "targets"),
    ({"engine": "nmap", "targets": "-iL hosts.txt"}, "targets"),
    ({"engine": "nmap", "targets": "10.0.0.5", "command": "-oX out.xml"}, "command"),
    ({"engine": "nmap", "targets": "10.0.0.5", "command": "--resume old"}, "command"),
    ({"engine": "nmap", "targets": "10.0.0.5", "command": '-sV "unclosed'}, "command"),
    ({"engine": "nmap", "targets": "10.0.0.5", "command": "x" * 4097}, "command"),
    ({"engine": "nmap", "targets": "10.0.0.5", "options": {}}, "options"),
    ({"engine": "nmap", "targets": "10.0.0.5", "extra": 1}, "extra"),
    ({"engine": "nmap", "targets": "10.0.0.5", "label": "not for a check"}, "label"),
    ({"engine": "builtin", "targets": "10.0.0.999"}, "targets"),
    ({"engine": "builtin", "targets": "10.0.0.5", "command": "-sV"}, "command"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": []}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"ports": "0"}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"ports": 80}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"discovery": "yes"}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"timeout_s": 0}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"concurrency": 5000}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"udp": True}}, "options"),
    ({"engine": "builtin", "targets": "10.0.0.5", "options": {"probe_every_port": 1}},
     "options"),
])
def test_a_request_that_is_not_valid_names_the_field(rig, body, field):
    response = rig.post("/api/recon/check", body)
    assert response.status_code == 400, response.get_json()
    answer = response.get_json()
    assert answer["field"] == field and answer["message"].endswith(".")
    assert "Traceback" not in answer["message"]


def test_the_reserved_output_option_is_refused_with_the_readers_sentence(rig):
    answer = rig.post("/api/recon/check", {
        "engine": "nmap", "targets": "10.0.0.5", "command": "-oX out.xml"}).get_json()
    assert answer["message"] == "Option -oX is reserved for CC's XML output; use Export."


def test_a_built_in_scan_starts_and_is_recorded(rig):
    scan = rig.start({**BUILTIN, "label": "Lab bench"})["scan"]
    assert scan["state"] == "running" and scan["engine"] == "builtin"
    assert scan["label"] == "Lab bench" and "hosts" not in scan
    assert rig.audit.records[-1] == ("recon_start", {
        "ip": "127.0.0.1", "user": "admin", "scan": scan["id"], "engine": "builtin",
        "targets": "127.0.0.1", "level": "routine"})
    options = rig.first_call()["options"]
    assert options.discovery is True and len(options.ports) > 10


@pytest.mark.parametrize("body", [
    BUILTIN, {"engine": "nmap", "targets": "10.0.0.5", "command": "-sV"}], ids=["builtin", "nmap"])
def test_stop_all_once_a_network_scan_is_let_in_keeps_it_from_starting(rig, monkeypatch, body):
    begin, asked = rig.service._begin, []

    def stop_all_just_before_registration(*args, **kwargs):
        asked.append(rig.service.cancel_network())
        return begin(*args, **kwargs)

    monkeypatch.setattr(rig.service, "_begin", stop_all_just_before_registration)
    answer = rig.start(body, expect=409)
    assert asked == [[]]
    assert answer["error"] == "busy" and "STOP ALL was pressed" in answer["message"]
    assert rig.service._live == {} and rig.engine.calls == []
    assert "recon_start" not in rig.audit.actions()


@pytest.mark.parametrize("body", [
    BUILTIN, {"engine": "nmap", "targets": "10.0.0.5", "command": "-sV"}], ids=["builtin", "nmap"])
def test_stop_all_while_the_request_is_read_keeps_a_network_scan_from_starting(
        rig, monkeypatch, body):
    # Reading the targets, and for Nmap asking it its version (up to seconds), come first.
    asked = []
    if body["engine"] == "nmap":
        find = rig.service._find_nmap

        def stop_all_while_nmap_answers(configured):
            asked.append(rig.service.cancel_network())
            return find(configured)

        monkeypatch.setattr(rig.service, "_find_nmap", stop_all_while_nmap_answers)
    else:
        from src.core.recon import targets
        parse = targets.parse_targets

        def stop_all_while_the_targets_are_read(text):
            asked.append(rig.service.cancel_network())
            return parse(text)

        monkeypatch.setattr(targets, "parse_targets", stop_all_while_the_targets_are_read)
    answer = rig.start(body, expect=409)
    assert asked[:1] == [[]]
    assert answer["error"] == "busy" and "STOP ALL was pressed" in answer["message"]
    assert rig.service._live == {} and rig.engine.calls == []
    assert "recon_start" not in rig.audit.actions()


def test_a_scan_says_it_was_saved(rig):
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    rig.first_call()

    scan = rig.finish(scan_id)

    assert (scan["saved"], scan["problem"]) == (True, "")
    assert rig.get("/api/recon/scans").get_json()["scans"][0]["saved"] is True


def a_scan_that_ended_and_the_disk_refused(rig, monkeypatch):
    """A built-in scan that ended done while every write of the store was refused. Returns
    its record as the app gave it, and the stand-in on the store: ``refuse`` set to () has the
    disk take writes again."""
    waits_not_made(monkeypatch)
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    rig.first_call()
    writes = StoreWrites(rig.service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, 1000))
    return rig.finish(scan_id), writes


def test_a_scan_that_could_not_be_saved_says_so_and_what_the_system_said(rig, monkeypatch):
    scan, _writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    scan_id = scan["id"]

    problem = ("This scan's results could not be saved. The system said: There is not enough "
               "space on the disk. They are kept until the app closes.")
    assert (scan["saved"], scan["problem"]) == (False, problem)
    shown = rig.get("/api/recon/scans").get_json()["scans"]
    assert [(one["id"], one["saved"], one["problem"]) for one in shown] == [
        (scan_id, False, problem)]
    exported = rig.get(f"/api/recon/scans/{scan_id}/export?format=json").get_json()
    assert (exported["saved"], exported["problem"]) == (False, problem)


def test_a_person_can_ask_for_a_scan_that_was_not_saved_to_be_saved_again(rig, monkeypatch):
    scan, writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    path, tries = f"/api/recon/scans/{scan['id']}/save", len(writes.handed)

    assert rig.get("/api/recon/engines").get_json()["unsaved_scans"] == 1
    assert rig.get(path).status_code == 405, "a read is no way to save"
    assert len(writes.handed) == tries
    refused = rig.post(path)

    assert refused.status_code == 200 and len(writes.handed) == tries + 1
    answer = refused.get_json()["scan"]
    assert (answer["state"], answer["saved"], answer["problem"]) == (
        "done", False, scan["problem"])
    assert "hosts" not in answer

    writes.refuse = ()
    saved = rig.post(path)

    assert saved.status_code == 200
    answer = saved.get_json()["scan"]
    assert (answer["state"], answer["saved"], answer["problem"]) == ("done", True, "")
    assert rig.get(f"/api/recon/scans/{scan['id']}").get_json()["scan"]["saved"] is True
    assert rig.post(path).status_code == 404, "it is no longer held in memory"
    assert rig.get("/api/recon/engines").get_json()["unsaved_scans"] == 0


def test_a_scan_that_is_saved_cannot_be_saved_again(rig):
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    rig.first_call()
    rig.finish(scan_id)

    response = rig.post(f"/api/recon/scans/{scan_id}/save")

    assert response.status_code == 404
    assert response.get_json() == {"error": "not_found", "id": scan_id}


def test_a_new_scan_is_refused_while_eight_could_not_be_saved(rig, monkeypatch):
    a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    for _ in range(7):
        rig.finish(rig.start(BUILTIN)["scan"]["id"])
    assert rig.get("/api/recon/engines").get_json()["unsaved_scans"] == 8
    folders = len(rig.get("/api/recon/scans").get_json()["scans"])

    refused = rig.start(BUILTIN, expect=409)

    assert refused["error"] == "busy"
    assert refused["message"] == (
        "Eight scans could not be saved and are kept in memory. Save them again, or delete "
        "them, before starting another.")
    assert len(rig.get("/api/recon/scans").get_json()["scans"]) == folders == 8


def test_the_close_of_the_app_saves_a_scan_that_could_not_be_saved_when_the_disk_takes_it(
        rig, monkeypatch):
    scan, writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    writes.refuse = ()

    rig.close()

    assert rig.service.get(scan["id"])[0].saved is True
    on_disk = ScanStore(rig.root).load(scan["id"])
    assert (on_disk.state, on_disk.saved, on_disk.problem) == ("done", True, "")


def test_a_close_of_the_app_whose_last_save_fails_is_logged_and_ends(rig, monkeypatch, caplog):
    scan, _writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    closed = []

    def close_that_fails():
        closed.append(True)
        raise OSError("the disk is gone")

    monkeypatch.setattr(rig.service, "close", close_that_fails)
    caplog.clear()

    with caplog.at_level("ERROR", logger=webapp.log.name):
        rig.close()

    assert closed == [True]
    assert [record.getMessage() for record in caplog.records] == [
        "the scans that could not be saved were not tried at close"]
    assert rig.service.get(scan["id"])[0].saved is False


def test_built_in_options_reach_the_engine(rig):
    rig.start({**BUILTIN, "options": {"ports": "22,8000-8002", "discovery": False,
                                      "services": False, "names": False, "timeout_s": 2,
                                      "concurrency": 10}})
    options = rig.first_call()["options"]
    assert options.ports == (22, 8000, 8001, 8002) and options.discovery is False
    assert (options.services, options.names, options.timeout_s, options.concurrency) == (
        False, False, 2.0, 10)


def test_probing_every_port_is_chosen_and_labelled_in_the_review(rig):
    body = {"engine": "builtin", "targets": "10.0.0.5", "options": {"probe_every_port": True}}
    checked = rig.post("/api/recon/check", body).get_json()
    assert recon_api.EVERY_PORT_NOTE in checked["notes"]
    assert "9100 to 9107" in recon_api.EVERY_PORT_NOTE
    assert "prints" in recon_api.EVERY_PORT_NOTE
    rig.start({**BUILTIN, "options": {"probe_every_port": True}})
    assert rig.first_call()["options"].probe_every_port is True

    plain = rig.post("/api/recon/check", {**body, "options": {}}).get_json()
    assert recon_api.EVERY_PORT_NOTE not in plain["notes"]


def test_an_nmap_scan_gets_the_command_with_the_targets_appended(rig):
    scan = rig.start(
        {"engine": "nmap", "targets": "10.0.0.5 10.0.0.6", "command": "nmap -sV -p 80"})
    assert scan["scan"]["command"] == "nmap -sV -p 80 10.0.0.5 10.0.0.6"
    assert rig.first_call()["command"].args == ("-sV", "-p", "80", "10.0.0.5", "10.0.0.6")


def test_a_disruptive_scan_asks_first_and_starts_nothing(rig):
    body = {"engine": "nmap", "targets": "10.0.0.5", "command": "--script dos"}
    response = rig.post("/api/recon/scans", body)
    assert response.status_code == 409
    answer = response.get_json()
    assert answer["error"] == "confirm_required" and answer["level"] == "disruptive"
    assert answer["reasons"] == [
        "The --script expression includes dos, which can take a service down."]
    assert rig.service.list() == [] and rig.engine.calls == []

    for not_yes in ("true", 1, "yes", None, False):
        assert rig.post("/api/recon/scans", {**body, "confirm": not_yes}).status_code == 409
    assert rig.service.list() == []

    scan = rig.start({**body, "confirm": True})["scan"]
    assert scan["state"] == "running"
    assert rig.audit.records[-1][1]["level"] == "disruptive"


def test_with_warnings_turned_off_a_labelled_scan_starts_without_asking(rig, settings):
    settings["safety"]["suppress_all_warnings"] = True
    rig.start({"engine": "nmap", "targets": "10.0.0.5", "command": "--script dos"})


def test_warnings_turned_off_do_not_count_before_the_notice_was_accepted(rig, settings):
    settings["safety"]["suppress_all_warnings"] = True
    settings["_disclaimer_ack"] = False
    response = rig.post("/api/recon/scans", {
        "engine": "nmap", "targets": "10.0.0.5", "command": "--script dos"})
    assert response.status_code == 409


def test_a_routine_scan_never_asks(rig):
    rig.start({"engine": "nmap", "targets": "10.0.0.5", "command": "-sV -O"})


def test_an_nmap_scan_without_nmap_says_so(rig):
    rig.nmap = None
    answer = rig.start({"engine": "nmap", "targets": "10.0.0.5"}, expect=503)
    assert answer["error"] == "nmap_missing" and rig.service.list() == []
    check = rig.post("/api/recon/check", {"engine": "nmap", "targets": "10.0.0.5"})
    assert check.status_code == 200, "a check does not need Nmap"


def test_a_target_this_app_cannot_read_does_not_stop_an_nmap_scan(rig):
    scan = rig.start({"engine": "nmap", "targets": "192.168.1.*"})["scan"]
    assert scan["targets"] == ["192.168.1.*"]


def test_a_third_scan_at_once_is_busy(rig):
    rig.start(BUILTIN)
    rig.start(BUILTIN)
    assert rig.start(BUILTIN, expect=409)["error"] == "busy"


def test_nothing_starts_once_the_app_has_begun_closing(tmp_path):
    """The route asks before it starts. Here the answer is that the app is closing."""
    engine, audit = Engine(), Audit()
    service = ReconService(ScanStore(tmp_path / "scans"), run_builtin=engine.builtin)
    app = Flask(__name__)

    @contextlib.contextmanager
    def closing():
        yield False

    recon_api.register(
        app, service=service, requires_auth=lambda f: f, requires_csrf=lambda f: f,
        requires_csrf_header=lambda f: f, audit=audit.record, load_settings=dict,
        patch_settings=lambda changes: changes, starting=closing, local_only=True,
        behind_proxy=False)
    app.secret_key = "test"

    response = app.test_client().post("/api/recon/scans", json=BUILTIN)

    assert response.status_code == 503 and response.get_json()["error"] == "closing"
    assert service.list() == [] and engine.calls == [] and audit.records == []


def test_a_running_scan_is_read_with_its_hosts_and_progress(rig):
    rig.engine.hosts, rig.engine.progress = [host("10.0.0.5", 22)], 25
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    assert rig.engine.entered.wait(HAND_OVER_LIMIT)

    body = rig.get(f"/api/recon/scans/{scan_id}").get_json()
    assert body["scan"]["state"] == "running" and len(body["scan"]["hosts"]) == 1
    assert body["progress"] == {"task": "", "percent": 25.0, "remaining_s": None}

    done = rig.finish(scan_id)
    assert done["hosts"][0]["ports"][0]["port"] == 22
    assert rig.get(f"/api/recon/scans/{scan_id}").get_json()["progress"] is None


def test_the_history_is_newest_first_without_hosts(rig):
    rig.service._now = lambda: datetime(2026, 12, 2, tzinfo=timezone.utc)
    first = rig.start(BUILTIN)["scan"]["id"]
    rig.finish(first)
    second = rig.start(BUILTIN)["scan"]["id"]
    scans = rig.get("/api/recon/scans").get_json()["scans"]
    assert [s["id"] for s in scans] == [second, first]
    assert all("hosts" not in s for s in scans)
    assert [s["state"] for s in scans] == ["running", "done"]


def test_the_history_is_newest_first_for_scans_started_in_one_second(rig, monkeypatch):
    rig.service._now = lambda: datetime(2026, 12, 2, tzinfo=timezone.utc)
    random_bytes = iter((b"\xff\xff", b"\x00\x00"))
    monkeypatch.setattr(recon_service, "secrets",
                        SimpleNamespace(token_bytes=lambda size: next(random_bytes)))

    first = rig.start(BUILTIN)["scan"]["id"]
    rig.finish(first)
    second = rig.start(BUILTIN)["scan"]["id"]
    rig.finish(second)

    scans = rig.get("/api/recon/scans").get_json()["scans"]
    assert [scan["id"] for scan in scans] == [second, first]
    reopened = ReconService(ScanStore(rig.root))
    assert [scan.id for scan in reopened.list()] == [second, first]
    assert [scan.id for scan, _seen in reopened.kept()[0]] == [second, first]


def test_output_is_read_once_and_done_only_after_the_scan_ends(rig):
    rig.engine.lines = ["Starting scan\n", "10.0.0.5 is up\n"]
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    assert rig.engine.entered.wait(HAND_OVER_LIMIT)

    first = rig.get(f"/api/recon/scans/{scan_id}/output").get_json()
    assert first["text"] == "Starting scan\n10.0.0.5 is up\n" and first["done"] is False
    again = rig.get(f"/api/recon/scans/{scan_id}/output?offset={first['next']}").get_json()
    assert again == {"text": "", "next": first["next"], "done": False}

    rig.finish(scan_id)
    last = rig.get(f"/api/recon/scans/{scan_id}/output?offset={first['next']}").get_json()
    assert last == {"text": "", "next": first["next"], "done": True}
    for bad in ("-1", "abc", "1.5", "9" * 13):
        assert rig.get(f"/api/recon/scans/{scan_id}/output?offset={bad}").status_code == 400


@pytest.mark.parametrize("scan_id", ["20260101-000000-abcd", "..", "not-an-id", "a" * 300])
def test_an_unknown_scan_is_not_found(rig, scan_id):
    for path in (f"/api/recon/scans/{scan_id}", f"/api/recon/scans/{scan_id}/output",
                 f"/api/recon/scans/{scan_id}/export"):
        assert rig.get(path).status_code == 404, path
    assert rig.post(f"/api/recon/scans/{scan_id}/cancel").status_code == 404
    assert rig.post(f"/api/recon/scans/{scan_id}/save").status_code == 404
    assert rig.client.delete(f"/api/recon/scans/{scan_id}", headers=HDR).status_code == 404


def test_cancel_stops_a_running_scan_and_keeps_what_it_found(rig):
    rig.engine.hosts = [host("10.0.0.5", 22)]
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    assert rig.engine.entered.wait(HAND_OVER_LIMIT)

    response = rig.post(f"/api/recon/scans/{scan_id}/cancel")
    assert response.status_code == 200 and response.get_json() == {"cancelled": True}
    deadline = time.monotonic() + HAND_OVER_LIMIT
    while scan_id in rig.service._live and time.monotonic() < deadline:
        time.sleep(0.01)
    scan = rig.get(f"/api/recon/scans/{scan_id}").get_json()["scan"]
    assert scan["state"] == "cancelled" and len(scan["hosts"]) == 1
    assert rig.audit.actions()[-1] == "recon_cancel"

    again = rig.post(f"/api/recon/scans/{scan_id}/cancel")
    assert again.status_code == 409 and again.get_json()["error"] == "not_running"


def test_a_running_scan_cannot_be_deleted_and_a_finished_one_can(rig):
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    response = rig.client.delete(f"/api/recon/scans/{scan_id}", headers=HDR)
    assert response.status_code == 409 and response.get_json()["error"] == "running"

    rig.finish(scan_id)
    response = rig.client.delete(f"/api/recon/scans/{scan_id}", headers=HDR)
    assert response.status_code == 204 and response.data == b""
    assert not (rig.root / scan_id).exists()
    assert rig.get(f"/api/recon/scans/{scan_id}").status_code == 404
    assert rig.audit.actions()[-1] == "recon_delete"


def upload(rig, data, name="lab scan.xml", **kwargs):
    return rig.client.post(f"/api/recon/import?name={name}", data=data, headers=HDR,
                           content_type="application/xml", **kwargs)


def test_an_nmap_xml_file_is_imported_as_a_scan(rig):
    response = upload(rig, ONE_HOST_XML)
    assert response.status_code == 201, response.get_json()
    scan = response.get_json()["scan"]
    assert scan["engine"] == "import" and scan["label"] == "lab scan.xml"

    listed = rig.get("/api/recon/scans").get_json()["scans"]
    assert [(s["id"], s["engine"]) for s in listed] == [(scan["id"], "import")]
    full = rig.get(f"/api/recon/scans/{scan['id']}").get_json()["scan"]
    assert full["hosts"][0]["addresses"][0]["addr"] == "10.0.0.5"
    assert rig.audit.records[-1][0] == "recon_import"


def test_an_imported_scan_shows_no_script_argument_value_but_its_file_keeps_it(rig):
    secret = "Zq9vX7wQ"
    data = ONE_HOST_XML.replace(
        b'args="nmap -sn 10.0.0.5"',
        b'args="nmap --script-args &quot;password=Zq9v X7wQ&quot; -p 80 10.0.0.5"')
    response = upload(rig, data)
    assert response.status_code == 201, response.get_json()
    scan_id = response.get_json()["scan"]["id"]

    for answer in (response, rig.get("/api/recon/scans"), rig.get(f"/api/recon/scans/{scan_id}"),
                   rig.get(f"/api/recon/scans/{scan_id}/export?format=json")):
        text = answer.get_data(as_text=True)
        assert "nmap --script-args [removed]" in text
        assert not any(secret[at:at + 4] in text for at in range(len(secret) - 3)), text
    kept = rig.get(f"/api/recon/scans/{scan_id}/export?format=xml")
    assert kept.data == data
    kept.close()


def test_the_label_of_an_import_is_cut_and_cleaned(rig):
    response = upload(rig, ONE_HOST_XML, name="x" * 200)
    assert response.get_json()["scan"]["label"] == "x" * 80
    assert upload(rig, ONE_HOST_XML, name="").get_json()["scan"]["label"] == "Imported scan"


@pytest.mark.parametrize("data", [b"this is not xml", b"<html><body>no</body></html>", b" "])
def test_a_file_that_is_not_nmap_xml_is_refused_and_nothing_is_kept(rig, data):
    response = upload(rig, data)
    assert response.status_code == 400 and response.get_json()["field"] == "body"
    assert response.get_json()["message"]
    assert rig.service.list() == []


def test_an_upload_that_does_not_state_its_size_is_refused(rig):
    response = rig.client.post("/api/recon/import?name=a.xml", headers=HDR,
                               environ_overrides={"CONTENT_LENGTH": "many"})
    assert response.status_code == 411 and response.get_json()["error"] == "length_required"
    assert rig.service.list() == []


def test_an_upload_cut_short_is_refused(rig):
    response = rig.client.post(
        "/api/recon/import?name=a.xml", headers=HDR,
        environ_overrides={"wsgi.input": io.BytesIO(ONE_HOST_XML[:40]),
                           "CONTENT_LENGTH": str(len(ONE_HOST_XML))})
    assert response.status_code == 400 and "whole file" in response.get_json()["message"]
    assert rig.service.list() == []


def test_a_file_over_the_limit_is_refused_before_it_is_read(rig, monkeypatch):
    monkeypatch.setattr(recon_api, "IMPORT_MAX_BYTES", 64)
    read = []

    class Watched(io.BytesIO):
        def read(self, *args):
            read.append(args)
            return super().read(*args)

    response = rig.client.post(
        "/api/recon/import?name=big.xml", headers={**HDR, "Content-Length": "65"},
        environ_overrides={"wsgi.input": Watched(b"x" * 65), "CONTENT_LENGTH": "65"})
    assert response.status_code == 413 and response.get_json()["error"] == "too_large"
    assert read == [] and rig.service.list() == []


def test_an_import_needs_the_csrf_header_and_not_a_token_in_the_body(rig):
    response = rig.client.post("/api/recon/import?name=a.xml", data=ONE_HOST_XML,
                               content_type="application/xml")
    assert response.status_code == 403 and rig.service.list() == []


def stored(rig, *hosts, hostname=None) -> str:
    """Put a finished scan with *hosts* straight into the store."""
    scan = Scan(id=f"20260101-00000{len(rig.service.list())}-abcd", engine="builtin",
                state="done", hosts=list(hosts), label="stored", targets=["10.0.0.0/24"])
    if hostname:
        scan.hosts[0].hostnames.append(Hostname(hostname, "PTR"))
    rig.service.store.create(scan)
    return scan.id


def test_export_as_json_reads_back_as_the_same_scan(rig):
    scan_id = stored(rig, host("10.0.0.5", 22, 80), host("10.0.0.6"))
    response = rig.get(f"/api/recon/scans/{scan_id}/export?format=json")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"] == f'attachment; filename="{scan_id}.json"'
    assert scan_from_json(json.loads(response.data)) == rig.service.get(scan_id)[0]


def test_export_as_csv_has_a_row_per_port_and_makes_formulas_harmless(rig):
    scan_id = stored(rig, host("10.0.0.5", 22, 80), host("10.0.0.6"), hostname="=cmd|calc")
    response = rig.get(f"/api/recon/scans/{scan_id}/export?format=csv")
    assert response.status_code == 200 and response.mimetype == "text/csv"
    lines = response.data.decode("utf-8").split("\r\n")
    assert lines[0] == "address,hostname,mac,vendor,protocol,port,state,service,product,version"
    assert lines[1] == "10.0.0.5,'=cmd|calc,,,tcp,22,open,,,"
    assert lines[2] == "10.0.0.5,'=cmd|calc,,,tcp,80,open,,,"
    assert lines[3] == "10.0.0.6,,,,,,,,,", "a host with no ports still has its row"
    assert lines[4] == ""


def test_export_as_xml_gives_the_file_nmap_wrote_and_says_when_there_is_none(rig):
    imported = upload(rig, ONE_HOST_XML).get_json()["scan"]["id"]
    response = rig.get(f"/api/recon/scans/{imported}/export?format=xml")
    assert response.status_code == 200 and response.data == ONE_HOST_XML
    assert f'filename="{imported}.xml"' in response.headers["Content-Disposition"] or \
        f"filename={imported}.xml" in response.headers["Content-Disposition"]
    response.close()

    built_in = stored(rig, host("10.0.0.5"))
    response = rig.get(f"/api/recon/scans/{built_in}/export?format=xml")
    assert response.status_code == 404 and response.get_json()["error"] == "no_xml"
    assert rig.get(f"/api/recon/scans/{built_in}/export?format=pdf").status_code == 400


def test_compare_lists_the_added_host_and_the_changed_port(rig):
    old = stored(rig, host("10.0.0.5", 22))
    new = stored(rig, host("10.0.0.5", 22, 443), host("10.0.0.9", 80))

    response = rig.get(f"/api/recon/compare?a={old}&b={new}")

    assert response.status_code == 200
    text = json.dumps(response.get_json())
    assert "10.0.0.9" in text and "443" in text

    missing = rig.get(f"/api/recon/compare?a={old}&b=20991231-000000-ffff")
    assert missing.status_code == 404 and missing.get_json()["id"] == "20991231-000000-ffff"
    assert rig.get(f"/api/recon/compare?b={new}").status_code == 404


def test_a_saved_scan_that_cannot_be_read_says_so_in_one_sentence(rig):
    good = stored(rig, host("10.0.0.5", 22))
    broken = stored(rig, host("10.0.0.6", 80))
    (rig.root / broken / "hosts.json").write_text("{ not json", encoding="utf-8")

    for path in (f"/api/recon/scans/{broken}", f"/api/recon/scans/{broken}/export?format=csv",
                 f"/api/recon/compare?a={good}&b={broken}"):
        response = rig.get(path)
        assert response.status_code == 500, path
        assert response.get_json() == {
            "error": "unreadable", "message": "This scan's saved files could not be read."}
    assert rig.get(f"/api/recon/scans/{good}").status_code == 200


def test_a_scan_whose_folder_cannot_be_written_is_refused_cleanly(rig, monkeypatch):
    def full_disk(scan):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rig.service.store, "create", full_disk)
    answer = rig.start(BUILTIN, expect=500)
    assert answer["error"] == "not_saved" and "No space" not in answer["message"]
    assert rig.engine.calls == []


WIFI = {"engine": "radio", "board": "SIM7", "mode": "wifi"}


def plugged(rig):
    rig.boards.boards = [BOARD]
    return rig


def wait_until(true, seconds=HAND_OVER_LIMIT):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


def listening(rig, body=WIFI):
    """A started survey whose board is being watched and was sent its start command."""
    scan = plugged(rig).start(body)["scan"]
    wait_until(lambda: rig.boards.watched() == 1 and rig.boards.sent)
    return scan


def stopped(rig, scan_id):
    assert rig.post(f"/api/recon/scans/{scan_id}/cancel").status_code == 200
    wait_until(lambda: scan_id not in rig.service._live)
    return rig.get(f"/api/recon/scans/{scan_id}").get_json()


def test_the_engines_name_the_boards_that_can_listen(rig):
    assert rig.get("/api/recon/engines").get_json()["radio"] == {
        "available": False, "boards": [], "services": SERVICES}

    plugged(rig)

    assert rig.get("/api/recon/engines").get_json()["radio"] == {"available": True, "boards": [
        {"port": "SIM7", "version": "v1.20.0"}], "services": SERVICES}
    assert list(SERVICES.items()) == [("ssh", 22), ("telnet", 23), ("smtp", 25), ("dns", 53),
                                      ("http", 80), ("https", 443), ("rdp", 3389)]


def test_a_survey_is_started_on_a_board_and_recorded(rig):
    scan = listening(rig)

    assert (scan["engine"], scan["state"], scan["label"], scan["command"]) == (
        "radio", "running", "Wi-Fi survey", "scanall")
    assert scan["scanner"] == "ESP32 Marauder v1.20.0 on SIM7" and scan["targets"] == []
    assert rig.boards.sent == [("SIM7", "scanall")]
    assert rig.audit.records[-1] == ("recon_start", {
        "ip": "127.0.0.1", "user": "admin", "scan": scan["id"], "engine": "radio",
        "board": "SIM7", "mode": "wifi"})


def test_a_survey_s_sightings_come_with_its_scan_while_it_runs_and_after(rig):
    scan = listening(rig)
    rig.boards.hear("SIM7", *ap_row())
    rig.boards.hear("SIM7", *station_row())
    wait_until(lambda: len(rig.get(f"/api/recon/scans/{scan['id']}").get_json()["sightings"]) == 2)

    running = rig.get(f"/api/recon/scans/{scan['id']}").get_json()
    assert running["scan"]["state"] == "running" and running["sightings_not_kept"] == 0
    assert [(seen["kind"], seen["address"], seen["name"], seen["ap"])
            for seen in running["sightings"]] == [
        ("ap", "02:00:00:aa:bb:01", "HomeNet", ""),
        ("station", "02:00:00:cc:dd:01", "", "02:00:00:aa:bb:01")]

    done = stopped(rig, scan["id"])
    assert done["scan"]["state"] == "done" and done["scan"]["hosts"] == []
    assert done["sightings"] == running["sightings"] and done["sightings_unreadable"] is False
    assert rig.boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]


def test_a_scan_that_is_no_survey_has_an_empty_list_of_sightings(rig):
    scan = rig.start(BUILTIN)["scan"]

    answer = rig.get(f"/api/recon/scans/{scan['id']}").get_json()

    assert (answer["sightings"], answer["sightings_not_kept"],
            answer["sightings_unreadable"]) == ([], 0, False)
    rig.finish(scan["id"])


def test_a_bluetooth_survey_is_said_to_send_scan_requests(rig):
    body = {"engine": "radio", "board": "SIM7", "mode": "bluetooth", "seconds": 60}

    checked = rig.post("/api/recon/check", body).get_json()

    assert checked == {"level": "routine", "reasons": [], "notes": [recon_api.BLUETOOTH_NOTE]}
    assert rig.post("/api/recon/check", WIFI).get_json()["notes"] == []


def test_a_survey_with_a_length_ends_by_itself(rig):
    scan = listening(rig, {**WIFI, "seconds": 5})

    rig.service._live[scan["id"]].cancel.set()      # the five seconds, without the wait
    wait_until(lambda: scan["id"] not in rig.service._live)

    assert rig.get(f"/api/recon/scans/{scan['id']}").get_json()["scan"]["state"] == "done"


def test_the_length_of_a_survey_reaches_the_survey_as_a_number_of_seconds(rig, monkeypatch):
    asked = []
    start = rig.service.start_radio_survey

    def noted(port, mode, seconds, *, stopped):
        asked.append((port, mode, seconds))
        return start(port, mode, seconds, stopped=stopped)

    monkeypatch.setattr(rig.service, "start_radio_survey", noted)
    plugged(rig)

    for length in ({"seconds": 5}, {"seconds": 7.5}, {}):
        stopped(rig, rig.start({**WIFI, **length})["scan"]["id"])

    assert asked == [("SIM7", "wifi", 5.0), ("SIM7", "wifi", 7.5), ("SIM7", "wifi", None)]
    assert [type(seconds) for _port, _mode, seconds in asked] == [float, float, type(None)]


def test_an_answer_says_how_many_rows_a_full_survey_could_not_keep(rig):
    scan = listening(rig)
    rig.service._live[scan["id"]].survey = SurveyLog(limit=1)
    for number, name in enumerate(("First", "Second", "Third"), 1):
        rig.boards.hear("SIM7", *ap_row(bssid=f"02:00:00:aa:bb:0{number}", name=name))
    wait_until(lambda: rig.get(
        f"/api/recon/scans/{scan['id']}").get_json()["sightings_not_kept"] == 2)

    done = stopped(rig, scan["id"])

    assert [seen["name"] for seen in done["sightings"]] == ["Third"]
    assert done["sightings_not_kept"] == 2
    assert "2 oldest sightings were dropped for newer ones" in done["scan"]["warnings"][0]


@pytest.mark.parametrize("change, field", [
    ({"board": ""}, "board"), ({"board": 7}, "board"), ({"board": "COM7\n"}, "board"),
    ({"board": "x" * 129}, "board"),
    ({"mode": "all"}, "mode"), ({"mode": None}, "mode"), ({"mode": ["wifi"]}, "mode"),
    ({"seconds": 4}, "seconds"), ({"seconds": 86401}, "seconds"), ({"seconds": "60"}, "seconds"),
    ({"seconds": True}, "seconds"), ({"seconds": -1}, "seconds"),
    ({"targets": "10.0.0.0/24"}, "targets"), ({"command": "-sV"}, "command"),
    ({"options": {}}, "options"), ({"label": "mine"}, "label"),
], ids=["no board", "a board that is a number", "a board with a line break", "a board name too "
        "long", "an unknown mode", "no mode", "a mode that is a list", "too short", "over a day",
        "a length that is text", "a length that is a truth value", "a length below nought",
        "targets", "an Nmap command", "options of the built-in engine", "a label"])
def test_a_survey_request_that_is_wrong_starts_nothing_and_names_the_field(rig, change, field):
    answer = plugged(rig).post("/api/recon/scans", {**WIFI, **change})

    assert answer.status_code == 400, answer.get_json()
    assert answer.get_json()["error"] == "invalid" and answer.get_json()["field"] == field
    assert rig.service.list() == [] and rig.boards.sent == []


def test_a_survey_takes_whole_seconds_and_fractions_at_the_ends_of_the_range(rig):
    plugged(rig)

    for seconds in (5, 5.5, 86400):
        answer = rig.post("/api/recon/check", {**WIFI, "seconds": seconds})
        assert answer.status_code == 200, (seconds, answer.get_json())


def test_a_port_with_no_board_on_it_is_refused_with_the_reason(rig):
    answer = plugged(rig).post("/api/recon/scans", {**WIFI, "board": "COM9"})

    assert answer.status_code == 409 and answer.get_json()["error"] == "board"
    assert "No board that runs Marauder is connected on COM9" in answer.get_json()["message"]
    assert rig.service.list() == [] and rig.audit.actions() == []


def test_a_board_that_is_listening_takes_no_second_survey(rig):
    listening(rig)

    answer = rig.post("/api/recon/scans", {**WIFI, "mode": "bluetooth"})

    assert answer.status_code == 409 and answer.get_json()["error"] == "board"
    assert "already has a Recon job" in answer.get_json()["message"]
    assert len(rig.service.list()) == 1


def test_a_survey_is_exported_with_its_sightings(rig):
    scan = listening(rig)
    rig.boards.hear("SIM7", *ap_row(name="=cmd|' /C calc'!A0"))
    rig.boards.hear("SIM7", *station_row())
    wait_until(lambda: len(rig.service.sightings(scan["id"])[0]) == 2)
    stopped(rig, scan["id"])

    as_json = rig.get(f"/api/recon/scans/{scan['id']}/export?format=json")
    as_csv = rig.get(f"/api/recon/scans/{scan['id']}/export?format=csv")

    exported = as_json.get_json()
    assert exported["engine"] == "radio" and len(exported["sightings"]) == 2
    assert "sightings_not_kept" not in exported
    rows = as_csv.get_data(as_text=True).split("\r\n")
    assert rows[0] == "kind,address,name,channel,rssi,rssi_best,ap,rows,first_seen,last_seen"
    assert rows[1].startswith("ap,02:00:00:aa:bb:01,'=cmd|' /C calc'!A0,6,-52,-52,,1,"), rows[1]
    assert rows[2].startswith("station,02:00:00:cc:dd:01,,,,,02:00:00:aa:bb:01,1,"), rows[2]
    assert rig.get(f"/api/recon/scans/{scan['id']}/export?format=xml").status_code == 404


def test_a_scan_of_hosts_is_exported_as_before(rig):
    rig.engine.hosts = [host("10.0.0.5", 22)]
    scan = rig.start(BUILTIN)["scan"]
    rig.finish(scan["id"])

    exported = rig.get(f"/api/recon/scans/{scan['id']}/export?format=json").get_json()
    table = rig.get(f"/api/recon/scans/{scan['id']}/export?format=csv").get_data(as_text=True)

    assert "sightings" not in exported and exported["hosts"][0]["ports"][0]["port"] == 22
    assert table.startswith("address,hostname,mac,vendor,protocol,port,state,service")


def test_sightings_that_cannot_be_read_do_not_take_the_scan_with_them(rig):
    scan = listening(rig)
    stopped(rig, scan["id"])
    (rig.root / scan["id"] / "sightings.json").write_text("{ not json", encoding="utf-8")

    answer = rig.get(f"/api/recon/scans/{scan['id']}")
    export = rig.get(f"/api/recon/scans/{scan['id']}/export?format=json")

    assert answer.status_code == 200 and answer.get_json()["scan"]["state"] == "done"
    assert (answer.get_json()["sightings"], answer.get_json()["sightings_unreadable"]) == ([], True)
    assert export.status_code == 500 and export.get_json()["error"] == "unreadable"


def test_the_inventory_is_empty_when_nothing_is_kept(rig):
    assert rig.get("/api/recon/inventory").get_json() == {
        "hosts": [], "sightings": [], "links": [], "unreadable": []}


def test_the_inventory_has_the_hosts_the_sightings_and_the_link_between_them(rig):
    from src.core.recon.model import Address

    linked = host("10.0.0.5", 22)
    linked.addresses.append(Address("02:00:00:CC:DD:01", "mac"))
    rig.engine.hosts = [linked, host("10.0.0.9")]
    scanned = rig.start(BUILTIN)["scan"]
    rig.finish(scanned["id"])
    survey = listening(rig)
    rig.boards.hear("SIM7", *ap_row())
    rig.boards.hear("SIM7", *station_row())
    wait_until(lambda: len(rig.service.sightings(survey["id"])[0]) == 2)

    while_listening = rig.get("/api/recon/inventory").get_json()
    stopped(rig, survey["id"])
    built = rig.get("/api/recon/inventory").get_json()

    assert while_listening["sightings"] == [], "a survey that is still running was counted"
    assert [(known["key"], known["scans"], known["macs"]) for known in built["hosts"]] == [
        ("10.0.0.5", [scanned["id"]], ["02:00:00:cc:dd:01"]), ("10.0.0.9", [scanned["id"]], [])]
    assert built["hosts"][0]["host"]["ports"][0]["port"] == 22
    assert [(known["sighting"]["kind"], known["scans"]) for known in built["sightings"]] == [
        ("ap", [survey["id"]]), ("station", [survey["id"]])]
    assert built["links"] == [{"host": "10.0.0.5", "kind": "station",
                               "address": "02:00:00:cc:dd:01", "by": "mac"}]
    assert built["unreadable"] == []


def test_a_scan_whose_files_cannot_be_read_is_named_and_the_rest_is_given(rig):
    rig.service._now = lambda: datetime(2026, 12, 2, tzinfo=timezone.utc)
    rig.engine.hosts = [host("10.0.0.5")]
    good = rig.start(BUILTIN)["scan"]
    rig.finish(good["id"])
    bad = rig.start(BUILTIN)["scan"]
    rig.finish(bad["id"])
    (rig.root / bad["id"] / "hosts.json").write_text("{ not json", encoding="utf-8")

    built = rig.get("/api/recon/inventory").get_json()

    assert built["unreadable"] == [bad["id"]]
    assert [known["key"] for known in built["hosts"]] == ["10.0.0.5"]
    assert built["hosts"][0]["scans"] == [good["id"]]


PING = {"engine": "radio", "board": "SIM7", "mode": "ping"}
SSH = {"engine": "radio", "board": "SIM7", "mode": "service", "service": "ssh"}
PORTS = {"engine": "radio", "board": "SIM7", "mode": "ports", "address": "192.168.1.20"}


def joined(rig):
    """A plugged-in board that is on a network and starts each scan it is sent."""
    plugged(rig)
    for command, scan in (("pingscan", "ping"), ("arpscan", "arp"), ("portscan -s ssh", "service")):
        rig.boards.answers[command] = net_started(command, scan)
    rig.boards.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7"),
                                     listed(1, "192.168.1.20")]
    rig.boards.answers["portscan -a -t 1"] = net_started("portscan -a -t 1", "ports",
                                                         address="192.168.1.20")
    return rig


def sweeping(rig, body=PING, sent=2):
    scan = joined(rig).start({**body, "confirm": True})["scan"]
    wait_until(lambda: rig.boards.watched() == 1 and len(rig.boards.sent) >= sent)
    return scan


def test_a_sweep_is_started_on_a_board_and_recorded(rig):
    scan = sweeping(rig)

    assert (scan["engine"], scan["state"], scan["label"], scan["command"], scan["targets"]) == (
        "radio", "running", "Ping sweep", "pingscan", [])
    assert rig.boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")]
    assert rig.audit.records[-1] == ("recon_start", {
        "ip": "127.0.0.1", "user": "admin", "scan": scan["id"], "engine": "radio",
        "board": "SIM7", "mode": "ping"})


def test_the_hosts_of_a_sweep_come_with_its_scan_while_it_runs_and_after(rig):
    scan = sweeping(rig, SSH)
    rig.boards.hear("SIM7", *host_up("192.168.1.7", "arp"))
    rig.boards.hear("SIM7", *port_open("192.168.1.7", 22))
    wait_until(lambda: [len(found["ports"]) for found in rig.get(
        f"/api/recon/scans/{scan['id']}").get_json()["scan"]["hosts"]] == [1])

    done = stopped(rig, scan["id"])["scan"]

    assert (done["state"], done["label"], done["command"]) == (
        "done", "Service sweep (ssh)", "portscan -s ssh")
    assert done["targets"] == ["192.168.1.0/24"]
    (found,) = done["hosts"]
    assert (found["status"], found["reason"], found["addresses"][0]["addr"]) == (
        "up", "marauder-arp-cache-hit", "192.168.1.7")
    (port,) = found["ports"]
    assert (port["port"], port["state"], port["reason"], port["service"]["name"],
            port["service"]["method"]) == (22, "open", "connect-success", "ssh", "table")
    (warning,) = done["warnings"]
    assert "does not say when a sweep is finished" in warning
    assert rig.audit.records[-2][1]["service"] == "ssh"
    assert rig.boards.sent == [("SIM7", "stopscan"), ("SIM7", "portscan -s ssh"),
                               ("SIM7", "stopscan")]


def test_every_port_of_an_address_is_started_from_the_board_s_list(rig):
    scan = sweeping(rig, PORTS, sent=3)

    assert (scan["label"], scan["command"]) == ("All ports of 192.168.1.20", "")
    assert rig.boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i"),
                               ("SIM7", "portscan -a -t 1")]
    assert rig.audit.records[-1][1] == {
        "ip": "127.0.0.1", "user": "admin", "scan": scan["id"], "engine": "radio",
        "board": "SIM7", "mode": "ports", "address": "192.168.1.20"}
    done = stopped(rig, scan["id"])["scan"]
    assert (done["state"], done["command"]) == ("cancelled", "portscan -a -t 1")


def test_an_address_the_board_does_not_list_fails_the_scan_with_what_to_do(rig):
    joined(rig)
    scan = rig.start({**PORTS, "address": "192.168.1.99", "confirm": True})["scan"]
    wait_until(lambda: scan["id"] not in rig.service._live)

    done = rig.get(f"/api/recon/scans/{scan['id']}").get_json()["scan"]

    assert done["state"] == "failed" and "Run a sweep first." in done["message"]
    assert rig.boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i")]


@pytest.mark.parametrize("body, notes", [
    (PING, [recon_api.JOINED_NOTE, recon_api.SWEEP_NOTE]),
    ({**PING, "mode": "arp"}, [recon_api.JOINED_NOTE, recon_api.ARP_NOTE]),
    (SSH, [recon_api.JOINED_NOTE, recon_api.SWEEP_NOTE]),
    (PORTS, [recon_api.JOINED_NOTE, recon_api.PORTS_NOTE]),
], ids=["ping", "arp", "service", "ports"])
def test_the_check_of_a_scan_by_a_board_says_what_the_board_will_do(rig, body, notes):
    checked = rig.post("/api/recon/check", body).get_json()
    assert checked["level"] == "intrusive" and checked["notes"] == notes
    assert "network traffic" in " ".join(checked["reasons"])
    assert "SIM7" in " ".join(checked["reasons"])
    assert body.get("address", body.get("service", "")) in " ".join(checked["reasons"])


def test_board_network_traffic_needs_acknowledgement_even_with_warnings_muted(rig, settings):
    settings["safety"]["suppress_all_warnings"] = True
    joined(rig)
    reply = rig.post("/api/recon/scans", PING)
    assert reply.status_code == 409 and reply.get_json()["error"] == "confirm_required"
    assert not rig.boards.sent and not rig.service.list()


@pytest.mark.parametrize("change, field", [
    ({"mode": "service"}, "service"), ({"mode": "service", "service": "gopher"}, "service"),
    ({"mode": "service", "service": "SSH"}, "service"),
    ({"mode": "service", "service": 22}, "service"),
    ({"mode": "ports"}, "address"), ({"mode": "ports", "address": "192.168.1"}, "address"),
    ({"mode": "ports", "address": "192.168.1.0/24"}, "address"),
    ({"mode": "ports", "address": "router.lan"}, "address"),
    ({"mode": "ports", "address": "192.168.01.20"}, "address"),
    ({"mode": "ports", "address": ["192.168.1.20"]}, "address"),
    ({"mode": "ports", "address": "192.168.1.20", "seconds": 60}, "seconds"),
    ({"mode": "ports", "address": "192.168.1.20", "service": "ssh"}, "service"),
    ({"mode": "ping", "service": "ssh"}, "service"),
    ({"mode": "ping", "address": "192.168.1.20"}, "address"),
    ({"mode": "arp", "seconds": 4}, "seconds"),
    ({"mode": "service", "service": "ssh", "address": "192.168.1.20"}, "address"),
    ({"mode": "wifi", "service": "ssh"}, "service"), ({"mode": "sweep"}, "mode"),
    ({"mode": "ping", "targets": "192.168.1.0/24"}, "targets"),
], ids=["no service", "a service the firmware does not know", "a service in capitals",
        "a service that is a number", "no address", "an address cut short", "a subnet",
        "a name", "an address with a leading nought", "an address in a list",
        "a length for every port", "a service for every port", "a service for a ping sweep",
        "an address for a ping sweep", "a length too short", "an address for a service sweep",
        "a service for a survey", "an unknown mode", "targets for a board"])
def test_a_request_for_a_board_s_scan_that_is_wrong_starts_nothing_and_names_the_field(
        rig, change, field):
    joined(rig)
    for path in ("/api/recon/check", "/api/recon/scans"):
        refused = rig.post(path, {"engine": "radio", "board": "SIM7", **change})

        assert refused.status_code == 400, refused.get_json()
        assert (refused.get_json()["error"], refused.get_json()["field"]) == ("invalid", field)
    assert rig.boards.sent == [] and rig.service.list() == []


def test_an_address_is_taken_with_spaces_round_it_and_a_sweep_takes_a_length(rig, monkeypatch):
    asked = []
    start = rig.service.start_radio_net

    def noted(port, plan, seconds, *, confirmed, stopped):
        assert confirmed is True
        asked.append((port, plan.kind, plan.service, plan.address, seconds))
        return start(port, plan, seconds, confirmed=confirmed, stopped=stopped)

    monkeypatch.setattr(rig.service, "start_radio_net", noted)
    joined(rig)

    for body in ({**PORTS, "address": " 192.168.1.20 "}, {**PING, "seconds": 30},
                 {**SSH, "seconds": 7.5}, {**PING, "mode": "arp"}):
        scan = rig.start({**body, "confirm": True})["scan"]
        stopped(rig, scan["id"])

    assert asked == [("SIM7", "ports", "", "192.168.1.20", None), ("SIM7", "ping", "", "", 30.0),
                     ("SIM7", "service", "ssh", "", 7.5), ("SIM7", "arp", "", "", None)]


def test_a_board_that_listens_takes_no_scan_of_its_network_and_the_other_way(rig):
    survey = listening(rig)
    joined(rig)

    refused = rig.post("/api/recon/scans", {**PING, "confirm": True})

    assert refused.status_code == 409 and refused.get_json()["error"] == "board"
    stopped(rig, survey["id"])
    sweep = sweeping(rig)
    again = rig.post("/api/recon/scans", WIFI)
    assert again.status_code == 409 and "already has a Recon job" in again.get_json()["message"]
    stopped(rig, sweep["id"])


def test_a_sweep_s_hosts_are_in_the_inventory_and_in_its_exports(rig):
    scan = sweeping(rig)
    rig.boards.hear("SIM7", *host_up("192.168.1.7"))
    wait_until(lambda: rig.get(f"/api/recon/scans/{scan['id']}").get_json()["scan"]["hosts"])
    stopped(rig, scan["id"])

    built = rig.get("/api/recon/inventory").get_json()
    as_json = rig.get(f"/api/recon/scans/{scan['id']}/export?format=json").get_json()
    as_csv = rig.get(f"/api/recon/scans/{scan['id']}/export?format=csv").get_data(as_text=True)
    as_xml = rig.get(f"/api/recon/scans/{scan['id']}/export?format=xml")

    assert [(known["key"], known["scans"]) for known in built["hosts"]] == [
        ("192.168.1.7", [scan["id"]])]
    assert as_json["hosts"][0]["addresses"][0]["addr"] == "192.168.1.7"
    assert as_json["sightings"] == []
    assert as_csv.split("\r\n")[0].startswith("address,hostname") and "192.168.1.7" in as_csv
    assert as_xml.status_code == 404 and as_xml.get_json()["error"] == "no_xml"


def test_a_scan_the_store_cannot_use_is_answered_as_not_saved_when_a_person_asks(
        rig, monkeypatch):
    scan, writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    writes.refuse = ()
    keeps = rig.service.store.save

    def save(scan_again, output=None):
        raise ValueError("The scan folder must be a direct child of C:/scans.")

    monkeypatch.setattr(rig.service.store, "save", save)

    response = rig.post(f"/api/recon/scans/{scan['id']}/save")

    assert response.status_code == 200
    answer = response.get_json()["scan"]
    assert (answer["state"], answer["saved"], answer["problem"]) == ("done", False, (
        "This scan's results could not be saved. The app could not use the scan's files. "
        "They are kept until the app closes."))
    monkeypatch.setattr(rig.service.store, "save", keeps)
    assert rig.post(f"/api/recon/scans/{scan['id']}/save").get_json()["scan"]["saved"] is True


def test_a_person_can_delete_a_scan_that_could_not_be_saved_when_its_folder_is_gone(
        rig, monkeypatch):
    scan, _writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    shutil.rmtree(rig.root / scan["id"])

    shown = rig.get(f"/api/recon/scans/{scan['id']}")
    deleted = rig.client.delete(f"/api/recon/scans/{scan['id']}", headers=HDR)

    assert shown.status_code == 200 and shown.get_json()["scan"]["saved"] is False
    assert deleted.status_code == 204
    assert rig.get("/api/recon/engines").get_json()["unsaved_scans"] == 0
    assert rig.get(f"/api/recon/scans/{scan['id']}").status_code == 404
    assert rig.audit.records[-1][0] == "recon_delete"


def test_the_close_of_the_app_tries_the_kept_scans_when_the_wait_for_work_gave_up(
        rig, monkeypatch):
    scan, writes = a_scan_that_ended_and_the_disk_refused(rig, monkeypatch)
    writes.refuse = ()

    def gave_up(_work, *_waits):
        raise RuntimeError("work was still running")

    monkeypatch.setattr(server_lifecycle.WorkTracker, "close", gave_up)

    with pytest.raises(RuntimeError, match="work was still running"):
        rig.close()

    assert rig.service.get(scan["id"])[0].saved is True


class _RigWhoseScansEndAtOnce(Rig):
    """The app with a service that runs a scan to its end inside the request that starts it."""

    def _service(self, start_thread):
        return super()._service(lambda run, _label: run())


def test_a_kept_scan_whose_folder_is_gone_is_listed_and_deleted_from_the_list(
        tmp_path, settings, monkeypatch):
    waits_not_made(monkeypatch)
    rig = _RigWhoseScansEndAtOnce(tmp_path)
    rig.engine.release.set()
    StoreWrites(rig.service.store, "save", lambda scan, output=None: scan.state,
                refuse=range(1, 1000))
    scan_id = rig.start(BUILTIN)["scan"]["id"]
    shutil.rmtree(rig.root / scan_id)

    shown = rig.get("/api/recon/scans").get_json()["scans"]

    assert [(one["id"], one["state"], one["saved"]) for one in shown] == [
        (scan_id, "done", False)]
    assert rig.client.delete(f"/api/recon/scans/{scan_id}", headers=HDR).status_code == 204
    assert rig.get("/api/recon/scans").get_json()["scans"] == []
    assert rig.audit.actions()[-1] == "recon_delete"
