"""Hosts & services runs a real netscan through the workspace door and the app's recon service.

Every probe goes through an injected transport that admits only loopback addresses and holds
the ones a test names, to a listener the test starts. Discovery (ping and the neighbour table)
is refused outright, so no process starts.
"""

import asyncio
import ipaddress
import socket
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core import netscan
from src.core.device_manager import DeviceManager
from src.core.netscan import engine
from src.core.recon.model import Scan, new_scan_id
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.workspace.handlers import wire_scan_run
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.decisions import Decisions
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/scan/hosts"
ENDED = {"completed", "stopped", "failed", "state unknown"}
QUIET = "--no-discovery --profile fast"


class Trail:
    def __init__(self):
        self.records = []

    def record(self, action, details=None):
        self.records.append((action, dict(details or {})))

    def record_repeat(self, action, details=None, **_):
        self.record(action, details)

    def of(self, action):
        return [details for name, details in self.records if name == action]


@contextmanager
def listener(address="127.0.0.1", port=0, greeting=b"SSH-2.0-Example_1.2\r\n"):
    server = socket.create_server((address, port))
    server.settimeout(0.1)
    done = threading.Event()

    def serve():
        while not done.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.sendall(greeting)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        done.set()
        thread.join(2)
        server.close()


@pytest.fixture
def wire(monkeypatch):
    """The probe transport: loopback only, and a held address never answers."""
    sent, held = [], set()
    real = asyncio.open_connection

    async def transport(host, port, *args, **kwargs):
        assert ipaddress.ip_address(host).is_loopback, host
        sent.append((host, port))
        if host in held:
            await asyncio.Event().wait()
        return await real(host, port, *args, **kwargs)

    async def no_ping(*_):
        raise AssertionError("discovery ran")

    def no_table():
        raise AssertionError("discovery ran")

    monkeypatch.setattr(asyncio, "open_connection", transport)
    monkeypatch.setattr(engine, "_icmp", no_ping)
    monkeypatch.setattr(engine, "read_neighbours", no_table)
    return SimpleNamespace(sent=sent, held=held)


class Page:
    def __init__(self, app, service, trail, wire):
        self.app, self.service, self.trail, self.wire = app, service, trail, wire
        self.client, self.headers = sign_in(app)
        self.boot = bootstrap(self.client, PAGE)[1]

    def send(self, command_id, **request):
        body = dict(id=command_id, request=request, documentId=self.boot["documentId"],
                    revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"])

        def post(decision=None, **changes):
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            return self.client.post(INVOKE, json=body | changes, headers=self.headers | extra)
        return post

    def run(self, scope, line):
        post = self.send("hosts.run", scope=scope, line=line)
        review = post()
        assert review.status_code == 428, review.json
        started = post(review.json["decision"])
        assert started.status_code == 200, started.json
        return review.json, started.json["result"]

    def follow(self, run_id, until=None, seconds=15):
        until = until or (lambda report: report["state"] in ENDED and report["output"]["done"])
        offset, text = 0, ""
        deadline = time.monotonic() + seconds
        while True:
            reply = self.send("hosts.runFollow", runId=run_id, offset=offset)()
            assert reply.status_code == 200, reply.json
            report = reply.json["result"]
            text += report["output"]["text"]
            offset = report["output"]["next"]
            if until(report):
                return report, text
            assert time.monotonic() < deadline, report
            time.sleep(0.02)


@pytest.fixture
def hosts(tmp_path, wire):
    made, trail = {}, Trail()

    def recon(start_thread):
        made["service"] = ReconService(ScanStore(tmp_path / "scans"),
                                       find_nmap=lambda _path: None, start_thread=start_thread)
        return made["service"]

    devices = DeviceManager()
    devices._devices = {"USB-A": Device("USB-A", firmware="demo", connected=True)}
    devices.scan_ports = MagicMock(side_effect=AssertionError)
    with patch("src.security.win_acl._run_icacls", return_value=False):
        app, _ = create_app(devices, *(MagicMock() for _ in range(3)), audit=trail,
                            desktop_token="one-use", host_shell_loopback=True,
                            field=OfflineField, recon=recon)
    app.config["WORKSPACE_ENABLED"] = True
    # The app hands its own scan service to the workspace.
    assert app.extensions[wire_scan_run.SERVICE] is made["service"]
    try:
        yield Page(app, made["service"], trail, wire)
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_production_menu_runs_a_tx_scan_and_preview_keeps_the_fixture():
    access = Access("operator", "browser", {})
    production = bindings.catalogue(routes.ROOT, required={"context.filter"})
    preview = bindings.catalogue(routes.ROOT, preview=True)
    live = {c["id"]: c for c in production.registry.snapshot(access)["commands"]
            if c["page"] == "hosts"}
    sample = {c["id"] for c in preview.registry.snapshot(access)["commands"]
              if c["page"] == "hosts"}
    assert {"hosts.run", "hosts.runFollow", "hosts.runStop"} <= set(live)
    assert not {"hosts.scan", "hosts.stop", "hosts.open"} & set(live)
    run = live["hosts.run"]
    assert (run["dangerClass"], run["qualifiers"], run["confirmation"], run["shortcut"]) == (
        ["TX"], ["lab-only"], "required", "F5")
    assert live["hosts.runStop"]["dangerClass"] == ["STOP"]
    assert {"hosts.scan", "hosts.stop"} <= sample and not {"hosts.run", "hosts.runStop"} & sample
    assert production.free_text["hosts.run"] == ("scope", "line")
    assert set(production.bind(None)) >= set(live)


def test_a_reviewed_scan_runs_on_a_loopback_listener_and_streams_raw_output_first(hosts):
    with listener() as port:
        line = f"netscan 127.0.0.1 --ports {port} {QUIET}"
        review, started = hosts.run("127.0.0.1", line)
        assert "Transmit a signal." in review["consequences"]
        assert "Run scan" in review["consequences"]
        assert started["started"] is True and started["state"] == "running"
        report, text = hosts.follow(started["runId"])
    assert report["state"] == "completed"
    assert text.startswith("Active inventory scan by ")
    assert f"TCP {port};" in text and text.rstrip().endswith("done")
    assert [(h["address"], h["state"]) for h in report["hosts"]] == [("127.0.0.1", "up")]
    assert [(s["port"], s["state"], s["service"]) for s in report["services"]] == [
        (port, "open", "ssh")]
    assert hosts.wire.sent == [("127.0.0.1", port)]
    begun = hosts.trail.of("recon_start")
    assert begun == [{"ip": "127.0.0.1", "scan": started["runId"], "engine": "netscan",
                      "targets": "127.0.0.1", "level": "lab-only"}]
    accepted = hosts.trail.of("workspace_accepted")
    assert accepted[0]["workspace_command"] == "hosts.run"
    assert accepted[0]["subjects"][0].startswith("netscan:1:")


def test_two_inputs_bind_two_decisions(hosts):
    with listener() as first, listener() as second:
        one = hosts.run("127.0.0.0/30", f"netscan 127.0.0.1 --ports {first} {QUIET}")[1]
        two = hosts.run("127.0.0.0/30", f"netscan 127.0.0.1 --ports {second} {QUIET}")[1]
        for started in (one, two):
            assert hosts.follow(started["runId"])[0]["state"] == "completed"
    subjects = [entry["subjects"] for entry in hosts.trail.of("workspace_started")]
    assert len(subjects) == 2 and subjects[0] != subjects[1]
    assert sorted(hosts.wire.sent) == sorted([("127.0.0.1", first), ("127.0.0.1", second)])


@pytest.mark.parametrize("scope, line, status, words", [
    ("127.0.0.1", f"netscan 127.0.0.1,127.0.0.2 {QUIET}", 403, "127.0.0.2 is outside the scope"),
    ("127.0.0.0/30", f"netscan 10.0.0.1 {QUIET}", 403, "10.0.0.1 is outside the scope"),
    ("127.0.0.1-3", f"netscan 127.0.0.0/29 {QUIET}", 403, "outside the scope"),
    ("127.0.0.1", f"netscan localhost {QUIET}", 400, "not names: localhost"),
    ("127.0.0.0/30", f"netscan 127.0.0.1 --exclude example.test {QUIET}", 400, "not names"),
    ("127.0.0.1", "nmap -sV 127.0.0.1", 400, "Start the line with netscan"),
    ("127.0.0.1", f"netscan 127.0.0.1 --script vuln {QUIET}", 400, "no option --script"),
    ("127.0.0.1", f"netscan 127.0.0.1 --started-by other {QUIET}", 400, "--started-by"),
    ("127.0.0.1", "netscan '127.0.0.1'", 400, "nothing needs quoting"),
    ("127.0.0.1", "netscan 127.0.0.1;calc", 400, "nothing needs quoting"),
    ("127.0.0.1", f"netscan 127.0.0.1 127.0.0.2 {QUIET}", 400, "one word"),
    ("127.0.0.1", f"netscan 127.0.0.1 --ports 0 {QUIET}", 400, "1 to 65535"),
    ("127.0.0.1", "netscan 127.0.0.1 --profile insane", 400, "profile"),
    ("127.0.0.1", f"netscan 127.0.0.1 --udp 22 {QUIET}", 400, "UDP probes"),
    ("127.0.0.1", f"netscan 127.0.0.1 --ports {QUIET}", 400, "--ports needs a value"),
    ("fe80::1%eth0", f"netscan 127.0.0.1 {QUIET}", 400, "Scope entry"),
    ("", f"netscan 127.0.0.1 {QUIET}", 400, "Set the scope"),
])
def test_scope_and_line_are_checked_before_anything_is_sent(hosts, scope, line, status, words):
    reply = hosts.send("hosts.run", scope=scope, line=line)()
    assert reply.status_code == status, reply.json
    assert words in reply.json["error"] and reply.json["refused"] is True
    assert hosts.wire.sent == [] and hosts.service.list() == []


def test_the_decision_is_bound_to_the_scope_line_and_revision(hosts):
    line = f"netscan 127.0.0.1 --ports 9 {QUIET}"
    post = hosts.send("hosts.run", scope="127.0.0.1", line=line)
    decision = post().json["decision"]
    wider = post(decision, request={"scope": "127.0.0.0/24", "line": line})
    assert wider.status_code == 403 and "changed" in wider.json["error"]
    other = post(post().json["decision"], request={"scope": "127.0.0.1",
                                                   "line": line.replace("9", "10")})
    assert other.status_code == 403
    decision = post().json["decision"]
    hosts.app.extensions["cc_field"].device_manager._firmware_generation["USB-A"] = 7
    stale = post(decision)
    assert stale.status_code == 409 and stale.json["stale"] is True
    assert hosts.wire.sent == [] and hosts.service.list() == []


def test_stop_ends_the_run_and_keeps_its_partial_results(hosts):
    hosts.wire.held.add("127.0.0.2")
    with listener() as port:
        line = f"netscan 127.0.0.1,127.0.0.2 --ports {port} --no-discovery --profile polite"
        started = hosts.run("127.0.0.1-2", line)[1]
        run_id = started["runId"]
        first, _ = hosts.follow(run_id, until=lambda r: r["hosts"] or r["state"] in ENDED)
        assert first["state"] == "running", first
        stop = hosts.send("hosts.runStop", runId=run_id)()
        assert stop.status_code == 200 and stop.json["result"]["state"] == "stopping"
        report, text = hosts.follow(run_id)
    assert report["state"] == "stopped"
    assert text.rstrip().endswith("cancelled")
    assert [h["address"] for h in report["hosts"]] == ["127.0.0.1"]
    assert [(s["address"], s["state"]) for s in report["services"]] == [("127.0.0.1", "open")]
    # The held address may not have had its turn before the stop.
    assert hosts.wire.sent[0] == ("127.0.0.1", port)
    assert {host for host, _ in hosts.wire.sent} <= {"127.0.0.1", "127.0.0.2"}
    assert hosts.trail.of("recon_cancel") == [{"ip": "127.0.0.1", "scan": run_id}]
    again = hosts.send("hosts.runStop", runId=run_id)()
    assert again.status_code == 409 and "not running" in again.json["error"]


def test_a_run_left_by_a_restart_reads_as_state_unknown_and_is_not_resumed(hosts):
    now = datetime.now(timezone.utc)
    left = Scan(id=new_scan_id(now, b"\x00\x01"), engine="netscan", label="Earlier",
                targets=["127.0.0.1"], state="running", started_at=now.isoformat())
    hosts.service.store.create(left)
    report, _ = hosts.follow(left.id)
    assert report["state"] == "state unknown"
    assert "not resumed" in report["message"]
    assert hosts.service._live == {}
    stop = hosts.send("hosts.runStop", runId=left.id)()
    assert stop.status_code == 409
    assert hosts.wire.sent == []


@pytest.mark.parametrize("run_id", ["../scans", "20260101-000000-zzzz", "20260101-000000-0001"])
def test_follow_and_stop_reach_only_runs_of_this_page(hosts, run_id):
    for command, extra in (("hosts.runFollow", {"offset": 0}), ("hosts.runStop", {})):
        reply = hosts.send(command, runId=run_id, **extra)()
        assert reply.status_code in {400, 404}, reply.json
        assert reply.json["refused"] is True


def test_without_the_scan_service_the_page_says_so_and_sends_nothing(hosts):
    del hosts.app.extensions[wire_scan_run.SERVICE]
    reply = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 {QUIET}")()
    assert reply.status_code == 503
    assert reply.json["error"] == wire_scan_run.UNWIRED
    follow = hosts.send("hosts.runFollow", runId="20260101-000000-0001", offset=0)()
    assert follow.status_code == 503
    assert hosts.wire.sent == []


@pytest.mark.parametrize("through", ["route", "door"])
def test_stop_all_stops_a_running_scan_with_the_engine_s_own_stop(hosts, through):
    hosts.wire.held.add("127.0.0.2")
    with listener() as port:
        line = f"netscan 127.0.0.1,127.0.0.2 --ports {port} --no-discovery --profile polite"
        run_id = hosts.run("127.0.0.1-2", line)[1]["runId"]
        first, _ = hosts.follow(run_id, until=lambda r: r["hosts"] or r["state"] in ENDED)
        assert first["state"] == "running", first
        if through == "route":
            reply = hosts.client.post("/api/broadcast/intent", headers=hosts.headers,
                                      json={"verb": "stop_all"})
        else:
            reply = hosts.send("stop-all")()
        # This window has no device layer: no board is reached, and the scan stops all the same.
        assert reply.status_code == 503, reply.json
        assert reply.json["scans_stopped"] == [run_id]
        report, text = hosts.follow(run_id)
    assert report["state"] == "stopped"
    assert text.rstrip().endswith("cancelled")
    assert [entry["scan"] for entry in hosts.trail.of("recon_cancel")] == [run_id]
    again = hosts.client.post("/api/broadcast/intent", headers=hosts.headers,
                              json={"verb": "stop_all"})
    assert "scans_stopped" not in again.json


def test_an_excluded_address_stays_out_under_another_spelling(hosts, monkeypatch):
    request = {"scope": "::1-::2", "line": f"netscan ::1,::2 --exclude 0:0:0:0:0:0:0:1 {QUIET}"}
    assert wire_scan_run.plan(request).scope.addresses == ("::2",)
    real = netscan.parse_scope

    async def keeps_exclusions(targets, _exclusions, **options):
        return await real(targets, "", **options)

    monkeypatch.setattr(netscan, "parse_scope", keeps_exclusions)
    reply = hosts.send("hosts.run", **request)()
    assert reply.status_code == 403, reply.json
    assert "::1 is excluded" in reply.json["error"] and reply.json["refused"] is True
    assert hosts.wire.sent == [] and hosts.service.list() == []


def test_stop_all_after_the_confirmation_keeps_the_scan_from_starting(hosts, monkeypatch):
    begin, asked = hosts.service._begin, []

    def stop_all_just_before_registration(*args, **kwargs):
        asked.append(hosts.service.cancel_network())
        return begin(*args, **kwargs)

    monkeypatch.setattr(hosts.service, "_begin", stop_all_just_before_registration)
    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    started = post(post().json["decision"])
    assert started.status_code == 409, started.json
    assert "STOP ALL was pressed" in started.json["error"] and started.json["refused"] is True
    assert asked == [[]]
    assert hosts.service.list() == [] and hosts.service._live == {} and hosts.wire.sent == []
    assert hosts.trail.of("recon_start") == []


def test_stop_all_as_the_door_admits_the_scan_keeps_it_from_starting(hosts, monkeypatch):
    record, asked = hosts.trail.record, []

    def stop_all_before_the_handler(action, details=None):
        record(action, details)
        if action == "workspace_started":
            asked.append(hosts.service.cancel_network())

    monkeypatch.setattr(hosts.trail, "record", stop_all_before_the_handler)
    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    started = post(post().json["decision"])
    assert asked == [[]]
    assert started.status_code == 409, started.json
    assert "STOP ALL was pressed" in started.json["error"] and started.json["refused"] is True
    assert hosts.service.list() == [] and hosts.service._live == {} and hosts.wire.sent == []
    assert hosts.trail.of("recon_start") == []


@pytest.mark.parametrize("side", ["as it waits", "once it is let in"])
def test_stop_all_at_the_door_of_a_confirmed_scan_keeps_it_from_starting(hosts, side):
    field, asked, entries = hosts.app.extensions["cc_field"], [], []
    starting = field.starting

    @contextmanager
    def stop_all_at_the_first_admission():
        entries.append(side)
        first = len(entries) == 1
        if first and side == "as it waits":
            asked.append(hosts.service.cancel_network())
        with starting() as admitted:
            if first and side == "once it is let in":
                asked.append(hosts.service.cancel_network())
            yield admitted

    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    decision = post().json["decision"]
    field.starting = stop_all_at_the_first_admission
    try:
        started = post(decision)
    finally:
        field.starting = starting
    assert asked == [[]]
    assert started.status_code == 409, started.json
    assert "STOP ALL was pressed" in started.json["error"] and started.json["refused"] is True
    assert hosts.service.list() == [] and hosts.service._live == {} and hosts.wire.sent == []
    assert hosts.trail.of("recon_start") == []


def test_stop_all_while_a_confirmed_scan_s_scope_is_read_keeps_it_from_starting(hosts, monkeypatch):
    # Reading a scope can wait on a name lookup for seconds, before the door is reached.
    real, asked, confirmed = netscan.parse_scope, [], []

    async def stop_all_during_the_lookup(*args, **options):
        if confirmed and not asked:
            asked.append(hosts.service.cancel_network())
        return await real(*args, **options)

    monkeypatch.setattr(netscan, "parse_scope", stop_all_during_the_lookup)
    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    decision = post().json["decision"]
    confirmed.append(True)
    started = post(decision)
    assert asked == [[]]
    assert started.status_code == 409, started.json
    assert "STOP ALL was pressed" in started.json["error"] and started.json["refused"] is True
    assert hosts.service.list() == [] and hosts.service._live == {} and hosts.wire.sent == []
    assert hosts.trail.of("recon_start") == []


@pytest.mark.parametrize("when", ["before take", "after take", "after body"])
def test_stop_all_during_confirmation_prevents_registration(hosts, monkeypatch, when):
    hosts.wire.held.add("127.0.0.1")
    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    decision = post().json["decision"]
    stops = []
    take = Decisions.take
    read = hosts.app.request_class.get_data

    def interrupt(point):
        if point == when:
            stops.append(hosts.service.cancel_network())

    def taking(self, token):
        interrupt("before take")
        challenge = take(self, token)
        interrupt("after take")
        return challenge

    def reading(self, *args, **kwargs):
        data = read(self, *args, **kwargs)
        if self.path == INVOKE:
            interrupt("after body")
        return data

    monkeypatch.setattr(Decisions, "take", taking)
    monkeypatch.setattr(hosts.app.request_class, "get_data", reading)
    reply = post(decision)
    assert stops == [[]]
    assert reply.status_code == 409 and "STOP ALL was pressed" in reply.json["error"]
    assert hosts.service.list() == [] and hosts.service._live == {} and hosts.wire.sent == []


def test_stop_all_before_the_confirmation_leaves_the_confirmed_scan_to_start(hosts):
    hosts.wire.held.add("127.0.0.1")
    post = hosts.send("hosts.run", scope="127.0.0.1", line=f"netscan 127.0.0.1 --ports 9 {QUIET}")
    decision = post().json["decision"]
    assert hosts.service.cancel_network() == []
    started = post(decision)
    assert started.status_code == 200, started.json
    assert started.json["result"]["started"] is True
    hosts.service.cancel_network()
    hosts.follow(started.json["result"]["runId"])


def test_a_stop_of_checked_boards_leaves_the_network_scans_and_stop_all_ends_them(hosts):
    hosts.wire.held.add("127.0.0.2")
    with listener() as port:
        line = f"netscan 127.0.0.1,127.0.0.2 --ports {port} --no-discovery --profile polite"
        run_id = hosts.run("127.0.0.1-2", line)[1]["runId"]
        first, _ = hosts.follow(run_id, until=lambda r: r["hosts"] or r["state"] in ENDED)
        assert first["state"] == "running", first
        checked = hosts.client.post("/api/broadcast/intent", headers=hosts.headers,
                                    json={"verb": "stop_all", "ports": ["USB-A"]})
        assert checked.status_code == 503 and "scans_stopped" not in checked.json
        assert not hosts.service._live[run_id].cancel.is_set()
        assert hosts.trail.of("recon_cancel") == []
        everything = hosts.client.post("/api/broadcast/intent", headers=hosts.headers,
                                       json={"verb": "stop_all"})
        assert everything.json["scans_stopped"] == [run_id]
        report, _ = hosts.follow(run_id)
    assert report["state"] == "stopped"
