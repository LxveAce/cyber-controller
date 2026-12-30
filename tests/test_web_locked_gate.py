"""While the access gate counts down after wrong answers, the older pages start and show nothing.
Every stop still works, and the workspace judges its own addresses."""

import html
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

pytest.importorskip("flask")

from flask import request
from werkzeug.exceptions import HTTPException

from src.core import host_shell
from src.core.alerts.finder import Radio
from src.core.field.geo import Fix
from src.security import access_gate, audit_trail
from src.security import physical_key as pk
from src.ui.web import door, gate_api
from src.ui.web.door import (
    EVENTS_GO_ON,
    OLD_PAGES,
    WHILE_SHUT,
    Answers,
    Ends,
    Shows,
    SignedIn,
    Undeclared,
    WebApp,
)
from tests.support.gate_home import GateHome
from tests.support.web_app import added
from tests.support.web_rows import while_shut
from tests.test_drive_service import field  # noqa: F401
from tests.test_stop_all_app_work import Provider, fake_queue, settle
from tests.test_web_send_gate import HDR
from tests.test_web_target_actions import Workspace, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import bootstrap

ADDRESS = "A4:C1:38:0B:22:7F"
ATTACK = {"command": "attack -t deauth", "ports": ["COM7"], "confirm": True}
PASSWORD = "test-pass-123"
UNREADABLE = ("The access gate's settings could not be read. Try again. If it stays so, close the app "
              "and start it again: the start says how to repair them.")
WORKSPACE = Path(door.__file__).parent / "workspace"
READS = {"GET", "HEAD", "OPTIONS"}


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """A gate with a password, asked by a clock that a test moves."""
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASSWORD)
    home = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.with_password("p0"))
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    home.now = [1_900_000_000.0]
    monkeypatch.setattr(pk, "_now", lambda: home.now[0])
    return home


def wrong(times=5):
    for _ in range(times):
        pk.record_failed_attempt(allow_wipe=False)


@pytest.fixture
def ws(gate, monkeypatch, safety_settings):  # noqa: F811
    apps = []
    made = Workspace(monkeypatch, apps)
    made.audit = audit_trail.app_trail()
    made.wire = made.board("COM7", "marauder").wire
    made.start(host_shell_loopback=True, auto_router=SimpleNamespace(list_rules=list))
    made.app.config["WORKSPACE_ENABLED"] = False
    made.field = made.app.extensions["cc_field"]
    yield made
    made.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def refused(answer, shown=False):
    body = answer.get_json()
    assert answer.status_code == 423, (answer.status, answer.data[:200])
    assert body["refused"] is True and body["gate"] == "locked"
    assert answer.headers["Retry-After"] == str(body["retry_after"]) and body["retry_after"] > 0
    assert body["error"] == (
        f"The access gate is locked for {access_gate.as_time(body['retry_after'])} after wrong "
        f"answers. {gate_api.NOT_SHOWN if shown else gate_api.NOTHING_STARTED}")
    return True


def test_an_attack_goes_until_the_fifth_wrong_answer(ws):
    wrong(4)
    assert ws.post("/api/broadcast", ATTACK).status_code == 200
    assert ws.wire == ["attack -t deauth\n"]
    wrong(1)

    refused(ws.post("/api/broadcast", ATTACK))
    refused(ws.post("/api/command", {"port": "COM7", "command": "attack -t deauth", "confirm": True}))
    refused(ws.post("/api/broadcast", {}))
    assert ws.wire == ["attack -t deauth\n"]

    assert ws.post("/api/command", {"port": "COM7", "command": "stopscan"}).status_code == 200
    assert ws.post("/api/broadcast", {"command": "stopscan", "ports": ["COM7"]}).status_code == 200
    assert ws.wire[1:] == ["stopscan\n", "stopscan\n"]
    refused(ws.post("/api/command", {"port": "COM7", "command": "stopscan; attack -t deauth"}))
    assert len(ws.wire) == 3


@pytest.mark.parametrize("path", [
    "/api/alerts/finder", "/api/alerts/recon/devices", f"/api/alerts/recon/devices/{ADDRESS}",
    "/api/alerts/evidence/export", "/api/alerts/evidence/export?source=recon"])
def test_a_followed_device_is_not_shown(ws, path):
    ws.field.service("finder").begin(Radio("bluetooth", "", ADDRESS))
    assert ADDRESS in ws.client.get("/api/alerts/finder").get_data(as_text=True)
    wrong()

    answer = ws.client.get(path)

    refused(answer, shown=True)
    assert ADDRESS not in answer.get_data(as_text=True)


def test_the_finder_stops_and_does_not_say_what_it_followed(ws):
    finder = ws.field.service("finder")
    finder.begin(Radio("bluetooth", "", ADDRESS))
    wrong()
    for action in ({"action": "reset"}, {"action": "trim", "amount": 4}, {"action": "start", "key": ADDRESS}):
        refused(ws.post("/api/alerts/finder", action))
    assert finder.running()

    answer = ws.post("/api/alerts/finder", {"action": "stop"})

    assert answer.status_code == 200 and answer.get_json() == {"ok": True}
    assert not finder.running()


def _path(rule):
    return re.sub(r"<[^>]+>", "1", re.sub(r"<uuid:[^>]+>", str(UUID(int=1)), rule))


def _sweep(ws, peer):
    """What the hooks answer to a signed-in request for every rule, by the rule's name."""
    cookie = ws.client.get_cookie("session")
    found = {}
    for row in ws.app.access():
        for method in row.methods:
            with ws.app.test_request_context(
                    _path(row.rule), method=method, headers={**HDR, "Cookie": f"session={cookie.value}"},
                    environ_base={"REMOTE_ADDR": peer}):
                assert request.endpoint == row.endpoint, row
                try:
                    answer = ws.app.preprocess_request()
                except HTTPException as no_workspace:
                    answer = no_workspace
                found[method, row.rule] = row, answer and ws.app.make_response(answer)
                ws.app.do_teardown_request()
    return found


@pytest.mark.parametrize("peer", ["127.0.0.1", "192.0.2.7"])
def test_every_rule_does_what_the_record_says(ws, peer):
    wrong()
    counted = {}
    for (method, rule), (row, answer) in _sweep(ws, peer).items():
        kind = while_shut(ws.app, row.endpoint, method).partition(":")[0]
        counted[kind] = counted.get(kind, 0) + 1
        if kind == "by role":
            assert answer.status_code == 404, rule
        elif kind in ("refused", "hidden"):
            refused(answer, shown=method in READS)
        elif kind == "page":
            assert answer.status_code == 423 and answer.mimetype == "text/html", rule
        else:
            assert answer is None, (method, rule, answer.status)
    assert min(counted[kind] for kind in ("refused", "hidden", "page", "goes on", "its own", "shows")) > 5


def _no_gate(home):
    home.gate_file.unlink()


def _opened(home):
    wrong(4)
    pk.record_successful_unlock()
    wrong(1)


def _run_out(home):
    wrong(5)
    home.now[0] += 30


@pytest.mark.parametrize("arrange", [_no_gate, _opened, lambda home: wrong(4), _run_out],
                         ids=["no gate", "opened again", "four wrong answers", "the time ran out"])
def test_nothing_is_lost_while_the_gate_is_not_locked(ws, gate, arrange):
    arrange(gate)

    assert gate_api.shut() is None and gate_api.refusal() is None
    for (method, rule), (row, answer) in _sweep(ws, "127.0.0.1").items():
        assert answer is None or row.endpoint.startswith("workspace."), (method, rule)
    assert ws.client.get("/reform").status_code == 200
    assert ws.post("/api/broadcast", ATTACK).status_code == 200


def test_the_two_doors_agree(ws):
    ws.app.config["WORKSPACE_ENABLED"] = True
    assert bootstrap(ws.client)[1]["role"] == "operator"
    wrong()

    assert bootstrap(ws.client)[1]["role"] == "viewer"
    # An old address the workspace answers opens the workspace, not the locked page.
    for old in ("/", "/reform", "/devices"):
        opened = ws.client.get(old, follow_redirects=True)
        assert opened.status_code == 200 and b'id="workspace-config"' in opened.data, old
    refused(ws.post("/api/broadcast", ATTACK))


def test_stop_all_waits_for_nothing(ws):
    wrong()
    ws.app.extensions["cc_field"].limited = pytest.fail

    refused(ws.post("/api/broadcast/intent", {"verb": "find_aps"}))
    whole = ws.post("/api/broadcast/intent", {"verb": "stop_all"})
    checked = ws.post("/api/broadcast/intent", {"verb": "stop_all", "ports": ["COM7"]})

    assert [whole.status_code, checked.status_code] == [200, 200]
    assert ws.wire == ["stopscan\n", "stopscan\n"]


@pytest.mark.parametrize(("path", "stops", "starts"), [
    ("/api/arm", {"step": "disarm", "port": "COM7"}, {"step": "request", "port": "COM7"}),
    ("/api/rules/toggle", {"name": "none"}, {"name": "none", "enabled": True}),
    ("/api/aircraft/capture", {"on": False}, {"on": True}),
    ("/api/hostradio/ble", {"action": "off"}, {"action": "on"}),
    ("/api/hostradio/deepscan", {"action": "stop"}, {"action": "start"}),
    ("/api/scanners/nodes/1/control", {"action": "stop"}, {"action": "restart", "confirm": True}),
    ("/api/scanners/link", {"port": "COM9", "action": "close"}, {"port": "COM9", "action": "open"}),
    ("/api/scanners/run", {"action": "stop"}, {"action": "start"}),
    ("/api/sdr/listen/1/record", {"on": False}, {"on": True, "acknowledged": True}),
])
def test_a_view_with_a_stop_beside_a_start(ws, path, stops, starts):
    before = ws.post(path, stops)
    wrong()

    after = ws.post(path, stops)

    assert after.status_code == before.status_code != 423
    refused(ws.post(path, starts))


def test_the_gate_still_answers_for_itself(ws, gate):
    wrong()

    state = ws.client.get("/api/gate-status")
    change = ws.post("/api/gate/password", {"new": "p1", "current": "p0"})

    assert state.status_code == 200 and state.get_json()["locked"] is True
    assert change.status_code == 403 and change.get_json()["error"] == "not_proved"


def test_sign_in_comes_first(ws):
    wrong()
    for path in ("/", "/api/alerts/finder", "/api/targets/export"):
        assert ws.app.test_client().get(path).status_code == 401
    assert ws.app.test_client().get("/", auth=("admin", "wrong")).status_code == 401
    attempts = pk.lockout_status()["failed_attempts"]

    fresh = ws.app.test_client()
    refused(fresh.get("/api/alerts/finder", auth=("admin", PASSWORD)), shown=True)

    with fresh.session_transaction() as signed:
        assert signed["authenticated"] is True
    page = ws.app.test_client().get("/", auth=("admin", PASSWORD))
    assert page.status_code == 423 and "locked" in page.get_data(as_text=True)
    assert ws.app.test_client().get("/api/version", auth=("admin", PASSWORD)).status_code == 200
    assert pk.lockout_status()["failed_attempts"] == attempts == 5


@pytest.mark.parametrize("path", ["/", "/reform", "/devices", "/terminal/COM7", "/remote"])
def test_an_old_page_says_why_and_keeps_the_way_out(ws, path):
    wrong()

    page = ws.client.get(path)
    text = page.get_data(as_text=True)

    assert page.status_code == 423 and page.headers["Cache-Control"] == "no-store"
    assert page.headers["Retry-After"] == str(gate_api.shut().wait)
    assert gate_api.shut().says(True) in text
    assert "Boards may still be transmitting. A write does not confirm a stop." in text
    assert 'id="stop-all"' in text and "COM7" not in text and "marauder" not in text.lower()
    assert "/work/devices/inventory" not in text
    ws.app.config["WORKSPACE_ENABLED"] = True
    offered = ws.client.get("/terminal/COM7").get_data(as_text=True)
    assert "/work/devices/inventory" in offered


def test_a_gate_that_cannot_be_read_is_shut(ws, monkeypatch):
    def broken():
        raise OSError("a disk that does not answer")

    monkeypatch.setattr(pk, "load_config", broken)

    answer = ws.post("/api/broadcast", ATTACK)

    assert answer.status_code == 423 and ws.wire == []
    assert answer.get_json() == {
        "error": UNREADABLE, "refused": True, "gate": "unreadable", "retry_after": 0}
    assert "Retry-After" not in answer.headers


@pytest.mark.parametrize("written", [b"{", b"[]", b'{"version": 1, "policy": "none"}'])
def test_a_gate_file_that_is_not_one_is_shut(ws, gate, written):
    gate.gate_file.write_bytes(written)

    answer = ws.post("/api/broadcast", ATTACK)

    assert answer.status_code == 423 and answer.get_json()["gate"] == "unreadable" and ws.wire == []
    assert ws.client.get("/api/alerts/finder").get_json()["error"] == UNREADABLE
    page = ws.client.get("/reform")
    assert page.status_code == 423 and "Retry-After" not in page.headers
    assert UNREADABLE in html.unescape(page.get_data(as_text=True))
    assert "until then" not in page.get_data(as_text=True)
    assert ws.post("/api/gate/policy", {"policy": "both"}).get_json()["message"] == UNREADABLE
    assert ws.post("/api/command", {"port": "COM7", "command": "stopscan"}).status_code == 200


def test_a_first_read_that_fails_does_not_open_a_locked_gate(ws, monkeypatch):
    wrong()
    monkeypatch.setattr(pk, "_read_config", lambda **how: ("corrupt", {**pk._defaults(), "__corrupt__": True}))

    assert gate_api.shut().state == "unreadable"


def test_one_failed_read_does_not_open_a_locked_gate(ws, monkeypatch):
    """The gate was seen to be set. A read after that one which fails gives the defaults, and those
    hold no wrong answers."""
    wrong()
    real, read = pk._read_config, []

    def then_fails(**how):
        read.append(real(**how))
        return read[0] if len(read) == 1 else ("corrupt", {**pk._defaults(), "__corrupt__": True})

    monkeypatch.setattr(pk, "_read_config", then_fails)

    assert gate_api.shut() is not None


def test_a_clock_that_went_back_does_not_keep_it_shut(ws, gate):
    gate.now[0] += 10 ** 6
    wrong()
    gate.now[0] -= 10 ** 6
    assert gate_api.shut().wait == 30
    gate.now[0] += 31

    assert gate_api.shut() is None


@pytest.fixture
def driving(ws, field, tmp_path):  # noqa: F811
    """A drive that is recording, with automatic uploads on."""
    provider = Provider()
    queue = fake_queue(tmp_path, provider, automatic=True)
    field.services.update(uploads=queue, position=SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True}))
    store = field.service("drive_store")
    added = dict(uploads=queue, drive=field.drive, drive_store=store)
    ws.field._services.update(added)
    ws.field._attempted.update(added)
    answer = ws.post("/api/drive/sessions", {"sources": ["boards"]})
    assert answer.status_code == 200, answer.data
    field.ingestor.publish("ap_found", {"bssid": "02:00:00:00:00:AB", "rssi": -50})
    yield SimpleNamespace(id=answer.json["id"], drive=field.drive, store=store, queue=queue,
                          provider=provider, url=f"/api/drive/sessions/{answer.json['id']}/stop")
    for name in added:
        ws.field._services.pop(name, None)
    settle(ws.field)
    queue.close()


KEEP, DISCARD = {"keep": True}, {"keep": False, "confirm_discard": True}
KEPT = "The access gate is locked: the files were kept. None was removed or sent."


@pytest.mark.parametrize("body", [KEEP, DISCARD, {"keep": False}])
@pytest.mark.parametrize("damaged", [False, True])
def test_a_drive_ends_and_keeps_its_files_while_the_gate_is_shut(ws, gate, driving, damaged, body):
    if damaged:
        gate.gate_file.write_bytes(b"{")
    else:
        wrong()

    answer = ws.post(driving.url, body)

    assert answer.status_code == 200, answer.data
    saved = answer.get_json()
    assert saved["state"] == "stopped" and saved["warnings"][-1]["text"] == KEPT
    assert not driving.drive.running()
    kept = driving.store.load(driving.id)
    assert kept.state == "stopped" and [part.rows for part in kept.parts] == [1]
    assert len(driving.store.read(driving.id, "observations", 0, 10).rows) == 1
    assert driving.queue.wait_idle(5) and driving.provider.sent == []
    assert driving.drive.state()["uploads"]["files"] == []


@pytest.mark.parametrize("body", [KEEP, DISCARD])
@pytest.mark.parametrize("damaged", [False, True])
def test_a_drive_ends_when_no_status_can_be_read(ws, gate, driving, monkeypatch, damaged, body):
    def unavailable(*_args):
        raise RuntimeError("no status")

    monkeypatch.setattr(driving.drive._ctx.service("position"), "status", unavailable)
    monkeypatch.setattr(driving.drive._uploads, "status", unavailable)
    monkeypatch.setattr(driving.drive, "state", unavailable)
    if damaged:
        gate.gate_file.write_bytes(b"{")
    else:
        wrong()

    answer = ws.post(driving.url, body)

    assert answer.status_code == 200, answer.data
    assert answer.get_json()["warnings"][-1]["text"] == KEPT
    assert not driving.drive.running() and driving.store.load(driving.id).state == "stopped"
    assert driving.queue.wait_idle(5) and driving.provider.sent == []


def test_another_drive_s_stop_ends_nothing_while_the_gate_is_shut(ws, driving):
    wrong()

    assert ws.post("/api/drive/sessions/another/stop", KEEP).status_code == 400
    assert driving.drive.running()


def test_a_drive_is_sent_or_discarded_as_asked_while_the_gate_is_open(ws, driving):
    assert ws.post(driving.url, {"keep": False}).status_code == 400
    assert ws.post(driving.url, KEEP).get_json()["state"] == "stopped"
    assert driving.queue.wait_idle(5) and len(driving.provider.sent) == 1


def test_a_discard_deletes_while_the_gate_is_open(ws, driving):
    assert ws.post(driving.url, DISCARD).get_json()["state"] == "discarded"
    with pytest.raises(FileNotFoundError):
        driving.store.load(driving.id)
    assert driving.queue.wait_idle(5) and driving.provider.sent == []


def test_a_new_target_is_shown_to_no_page_while_the_gate_is_locked(ws, gate):
    def heard(page):
        ws.bus.publish("target.added", {"target_type": "ble", "mac": ADDRESS, "ssid": "private"})
        return [event["args"][0]["mac"] for event in page.get_received()
                if event["name"] == "target_discovered"]

    before = _socket(ws)
    assert heard(before) == [ADDRESS]
    wrong()
    after = _socket(ws)
    assert heard(before) == heard(after) == []

    gate.now[0] += gate_api.shut().wait + 1

    assert heard(before) == [ADDRESS]
    before.disconnect()
    after.disconnect()


def _socket(ws):
    return ws.sio.test_client(ws.app, flask_test_client=ws.client, auth={"csrf": "tok"})


def test_typed_lines_start_nothing_and_stops_still_go(ws):
    page = _socket(ws)
    wrong()
    page.get_received()

    page.emit("send_command", {"port": "COM7", "command": "attack -t deauth", "confirm": True})
    told = [event["args"][0]["line"] for event in page.get_received() if event["name"] == "serial_output"]

    assert ws.wire == [] and told == [f"[{gate_api.shut().says()}]"]
    page.emit("send_command", {"port": "COM7", "command": "stopscan"})
    assert ws.wire == ["stopscan\n"]
    page.disconnect()


def test_followed_lines_keep_arriving(ws):
    wrong()
    page = _socket(ws)
    assert page.emit("subscribe_serial", {"port": "COM7"}, callback=True)["following"] is True
    page.disconnect()


def test_the_host_shell_takes_no_line_and_still_closes(gate, monkeypatch, safety_settings):  # noqa: F811
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    started = []

    class Shell:
        is_alive = True

        def __init__(self, *args, **kwargs):
            self.typed, self.killed = [], False
            started.append(self)

        def start(self):
            pass

        def write(self, text):
            self.typed.append(text)

        def kill(self):
            self.killed = True

    monkeypatch.setattr(host_shell, "HostShellSession", Shell)
    apps = []
    ws = Workspace(monkeypatch, apps)
    ws.start(hub=False, host_shell_loopback=True)
    try:
        first, second = _socket(ws), _socket(ws)
        first.emit("host_shell_open")
        first.emit("host_shell_input", {"data": "dir\r"})
        assert len(started) == 1 and started[0].typed == ["dir\r"]
        wrong()
        first.get_received(), second.get_received()

        first.emit("host_shell_input", {"data": "del x\r"})
        second.emit("host_shell_open")

        words = f"[{gate_api.shut().says()}]\r\n"
        assert [e["args"][0] for e in first.get_received()] == [{"text": words}]
        assert [e["args"][0] for e in second.get_received()] == [{"text": words}, {"open": False}]
        assert len(started) == 1 and started[0].typed == ["dir\r"]
        first.emit("host_shell_close")
        assert started[0].killed
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()


def _nothing():
    return ""


@pytest.mark.parametrize(("table", "pages", "why"), [
    ({"gone": Ends("work")}, (), "gone in WHILE_SHUT has no rule"),
    ({"read": Ends("work")}, (), "read in WHILE_SHUT: Ends is for a rule that writes"),
    ({"read": Answers("itself")}, (), "read in WHILE_SHUT: Answers is for a rule that writes"),
    ({"write": Shows("a state")}, (), "write in WHILE_SHUT: Shows is for a rule that reads"),
    ({"write": "goes on"}, (), "write in WHILE_SHUT needs Ends, Answers or Shows"),
    ({"workspace.read": Shows("a state")}, (), "the workspace judges its own addresses"),
    ({}, ("gone",), "gone in OLD_PAGES has no GET rule"),
    ({}, ("write",), "write in OLD_PAGES has no GET rule"),
])
def test_a_wrong_table_fails_when_the_app_is_built(table, pages, why):
    app = WebApp(__name__, while_shut=table, old_pages=frozenset(pages))
    app.route("/read", endpoint="read")(app.guarded(lambda: "", door.Made(SignedIn())))
    app.post("/write", endpoint="write")(app.guarded(lambda: "", door.Made(SignedIn(), "header")))
    with pytest.raises(Undeclared, match=why):
        app._check_while_shut()


@pytest.mark.parametrize("kind", [Ends, Answers, Shows])
def test_a_reason_cannot_be_blank(kind):
    with pytest.raises(Undeclared):
        kind(" ")


def test_a_new_address_is_shut_without_being_named(gate, monkeypatch, safety_settings):  # noqa: F811
    def register(app, sockets):
        guards = app.extensions["cc_field"]
        app.get("/api/new", endpoint="new_read")(guards.requires_auth(lambda: pytest.fail("shown")))
        app.post("/api/new", endpoint="new_write")(
            guards.requires_auth(guards.requires_csrf(lambda: pytest.fail("started"))))

    apps = []
    ws = Workspace(monkeypatch, apps)
    with added(register):
        ws.start(hub=False)
    try:
        wrong()
        refused(ws.client.get("/api/new"), shown=True)
        refused(ws.post("/api/new", {}))
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()


def test_every_older_read_that_goes_on_is_one_the_workspace_makes(ws):
    scripts = {path: path.read_text("utf-8") for path in WORKSPACE.rglob("*.js")}
    # The workspace's shell loads this one from the older pages' folder.
    everything = "\n".join([*scripts.values(), (WORKSPACE.parent / "static/sign_out.js").read_text("utf-8")])
    rules = {row.endpoint: row.rule for row in ws.app.access() if "GET" in row.methods}
    for endpoint, why in WHILE_SHUT.items():
        if isinstance(why, Shows) and not endpoint.startswith(("gate_", "api_gate_")):
            fixed = [part for part in re.split(r"<[^>]+>", rules[endpoint]) if part.strip("/")]
            assert all(part in everything for part in fixed), endpoint

    # Asked with no command, so with no role either, and read by a person who may only look.
    asked = {address for text in scripts.values() for address in re.findall(
        r"""(?:fetch|send)\(\s*["'`](/api/[^"'`?$]+)""", text)}
    fixed = {rule.partition("<")[0]: endpoint for endpoint, rule in rules.items()}
    left = {address for address in asked if not address.startswith("/api/work/")
            and not isinstance(WHILE_SHUT.get(fixed.get(address)), Shows)}
    assert left == {"/api/first-run", "/api/alerts/", "/api/settings", "/api/broadcast/intents"}


def test_events_that_go_on_say_why():
    assert all(why.strip() for why in EVENTS_GO_ON.values())
    assert OLD_PAGES.isdisjoint(WHILE_SHUT)
