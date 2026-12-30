from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from flask import Flask

from src.core.cross_comm_hub import CrossCommHub
from src.core.qmnode import hub, registry, wire
from src.core.qmnode.run import OWNED_ELSEWHERE, ScannerRun
from src.core.stop_order import StopOrder
from src.ui.web import scanners_api
from tests.test_qm_run import Links, real_registry

BOARD = "012345abcdef"
API = "/api/scanners/"


@pytest.fixture
def panel():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test")
    engine = Mock()
    engine.is_port_busy.return_value = False
    app.config["cc_hub"] = CrossCommHub(Mock(), defer=True, busy=engine.is_port_busy)
    links = Mock()
    links.links.return_value = []
    links.candidates.return_value = []
    run = Mock()
    run.status.return_value = {"running": False, "session_id": None, "nodes": {}}
    registry = Mock()
    registry.snapshot.return_value = []
    hub = Mock()
    services = {"qm_links": links, "node_registry": registry, "scanners": run, "qm_hub": hub}
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          local_only=True, behind_proxy=False, starting=lambda: nullcontext(True),
                          admit=StopOrder().admit,
                          loaded_service=Mock(return_value=None), service=Mock(side_effect=services.get))
    scanners_api.register(app, ctx)
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = "operator"
    return SimpleNamespace(client=client, ctx=ctx, links=links, registry=registry, run=run,
                           hub=hub, engine=engine)


def test_state_is_cold_until_boards_are_requested(panel):
    for route in ("state", "hub", "plan"):
        assert panel.client.get(API + route).status_code == 200
    panel.ctx.service.assert_called_once_with("qm_links")
    node = Mock(id=BOARD)
    node.to_json.return_value = {"id": BOARD, "saved": True, "link_state": "ready",
                                 "capabilities": ["wifi24"], "protocol": "1"}
    panel.registry.snapshot.return_value = [node]
    panel.registry.firmware_status.return_value = "current"
    panel.run.preview = ScannerRun(panel.links, panel.registry, None).preview
    assert panel.client.post(API + "nodes", json={"action": "load"}).json["ok"]
    assert panel.client.get(API + "state").json["nodes"][0]["firmware_status"] == "current"
    options = {"country": "US", "bands": ["2.4"], "ble": False}
    plan = panel.client.post(API + "plan", json=options).json["plans"][BOARD]
    assert plan["version"] == 1 and plan["channels"]
    panel.run.start.assert_not_called()
    panel.run.start.return_value = panel.run.stop.return_value = {"ok": True}
    assert panel.client.post(API + "run", json={"action": "start", **options}).json["ok"]
    panel.run.start.assert_called_once_with(None, options, stopped=ANY)
    assert panel.client.post(API + "run", json={"action": "stop"}).json["ok"]
    panel.run.stop.assert_called_once_with()


def test_remote_requests_never_reach_ports_or_folders(panel, monkeypatch):
    manifest = Mock()
    monkeypatch.setattr(scanners_api.firmware, "read_manifest", manifest)
    for route, data in (("link", {"action": "open", "port": "COM5"}),
                        ("firmware/folder", {"folder": "builds"})):
        response = panel.client.post(API + route, json=data,
                                     environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
        assert response.status_code == 403 and response.json["error"] == "not_here"
    manifest.assert_not_called()
    panel.engine.is_port_busy.assert_not_called()
    panel.links.open_port.assert_not_called()
    panel.links.open_port.return_value = {"ok": True}
    assert panel.client.post(API + "link", json={"action": "open", "port": "COM5"}).json["ok"]
    panel.links.open_port.assert_called_once_with("COM5", "scanners")


def test_flash_holds_the_port_before_a_scanner_link_can_open(panel):
    panel.engine.is_port_busy.return_value = True
    response = panel.client.post(API + "link", json={"action": "open", "port": "COM5"})
    assert response.status_code == 409
    assert "COM5" in response.json["error"] and "flash" in response.json["error"]
    panel.engine.is_port_busy.assert_called_once_with("COM5")
    panel.links.open_port.assert_not_called()


def test_remembered_hub_and_plan_reports_reach_the_panel(panel):
    ctx = panel.ctx
    ctx.load_settings = lambda: {"scanners": {"nodes": [{"id": BOARD, "hub": True}]}}
    ctx.patch_settings = ctx.audit = ctx.vault = Mock()
    nodes = registry.build(ctx)
    services = {"qm_links": panel.links, "scanners": panel.run, "node_registry": nodes}
    ctx.service.side_effect = services.get
    services["qm_hub"] = hub.build(ctx)
    receive = panel.links.on_record.call_args.args[0]
    panel.links.reach.return_value = None
    assert panel.client.post(API + "nodes", json={"action": "load"}).json["ok"]
    offline = panel.client.get(API + "hub").json
    assert offline["last_hub"] == BOARD
    assert offline["discrepancies"][0]["kind"] == "hub_not_linked"
    assert offline["members"][0]["state"] == "lost"

    panel.links.reach.return_value = {"port": "COM5", "state": "ready", "via": ""}
    hello = wire.Hello(1, BOARD, "1.3.0", "c3", 4, 0, "c3", ("wifi24",), "US", 0, "idle")
    source = nodes.apply("COM5", hello, 1.0)
    nodes.apply("COM5", wire.Ack(1, "HELLO", "ok", ""), 2.0)
    pending = panel.client.get(API + "hub").json
    assert pending["discrepancies"][0]["kind"] == "hub_role_unconfirmed"
    receive("COM5", source, wire.Cluster(2, 6, 0, 0, "hub", 0, 0), 3.0)
    assert panel.client.get(API + "hub").json["discrepancies"] == []
    for state in ("sent", "accepted", "rejected:country"):
        nodes.set_plan_state(BOARD, 3, state)
        health = panel.client.get(API + "state").json["nodes"][0]["health"]
        assert (health["plan_version"], health["plan_state"]) == (3, state)


def test_confirmation_comes_from_the_service_and_user_from_the_session(panel):
    panel.links.reach.return_value = {"running": True}
    path = API + f"nodes/{BOARD}/control"
    data = {"action": "restart", "user": "other"}
    response = panel.client.post(path, json=data)
    assert response.status_code == 409 and response.json["error"] == "confirm_required"
    assert panel.client.post(path, json=dict(data, confirm="false")).status_code == 400
    panel.links.send.assert_not_called()
    ticket = panel.links.send.return_value
    ticket.wait.return_value = "ok"
    ticket.detail = ticket.via = ""
    assert panel.client.post(path, json=dict(data, confirm=True)).json["ok"]
    assert panel.links.record.call_args.kwargs["user"] == "operator"


@pytest.mark.parametrize("action, method, args", [
    ("make", "make", ("COM5",)),
    ("pair", "pair", (0,)),
    ("admit", "admit", (BOARD,)),
    ("forget", "forget", (BOARD,)),
    ("unpair", "unpair", (BOARD,)),
    ("hello", "to", (BOARD, "HELLO")),
])
def test_hub_controls_use_the_signed_in_user(panel, action, method, args):
    control = getattr(panel.hub, method)
    control.return_value = {"ok": True}
    data = {"action": action, "port": "COM5", "seconds": 0, "id": BOARD,
            "confirm": True, "user": "other"}
    assert panel.client.post(API + "hub", json=data).json["ok"]
    held = {} if action in ("forget", "unpair") else {"stopped": ANY}
    control.assert_called_once_with(*args, confirmed=True, user="operator", **held)


def test_events_advance_only_over_the_returned_rows(panel):
    receive = panel.links.on_record.call_args.args[0]
    for seq in range(501):
        receive("COM5", SimpleNamespace(id=BOARD), wire.Note(seq, str(seq)), 1.0)
    first = panel.client.get(API + "events?cursor=0&limit=1").json
    assert first["next_cursor"] == 2 and first["dropped"] == 1
    second = panel.client.get(API + "events?cursor=2&limit=1").json
    assert [page["rows"][0]["detail"] for page in (first, second)] == ["1", "2"]


def test_state_finds_a_registry_loaded_by_another_page(panel):
    panel.ctx.loaded_service.side_effect = RuntimeError("failed to load")
    assert not panel.client.get(API + "state").json["loaded"]
    panel.ctx.service.assert_called_once_with("qm_links")
    panel.ctx.loaded_service.side_effect = None
    panel.ctx.loaded_service.return_value = panel.registry
    node = Mock(id=BOARD)
    node.to_json.return_value = {"id": BOARD, "link_state": "lost"}
    panel.registry.snapshot.return_value = [node]
    panel.registry.firmware_status.return_value = "current"
    for _ in range(2):
        assert panel.client.get(API + "state").json["nodes"][0]["link_state"] == "lost"
    assert panel.ctx.loaded_service.call_count == 2


def test_a_run_another_page_owns_says_where_it_is_stopped(panel):
    panel.run.status.return_value = {"running": True, "session_id": "drive", "nodes": {}}
    answer = panel.client.post(API + "run", json={"action": "stop"})
    assert (answer.status_code, answer.json) == (409, {"ok": False, "reason": OWNED_ELSEWHERE})
    assert "Drive" in OWNED_ELSEWHERE and "Evidence" in OWNED_ELSEWHERE
    panel.run.stop.assert_not_called()


def test_the_plan_shown_is_the_one_the_next_start_sends(panel):
    links, nodes = Links(), real_registry(BOARD)
    scan = ScannerRun(links, nodes, None)
    panel.ctx.service.side_effect = {"node_registry": nodes, "scanners": scan}.get
    options = {"bands": ["2.4"], "country": "US", "ble": False}
    for version in (1, 2):
        shown = panel.client.post(API + "plan", json=options).json["plans"][BOARD]
        started = panel.client.post(API + "run", json={"action": "start", **options}).json
        assert shown["version"] == started["nodes"][BOARD]["version"] == version
        assert shown["channels"] == list(scan.channels(BOARD))
        assert panel.client.post(API + "run", json={"action": "stop"}).json["ok"]
    # A run leaves this board out, and so does what is shown for it.
    assert panel.client.post(API + "plan", json={**options, "bands": ["5"]}).json["plans"] == {}


def test_a_plan_with_no_scanner_service_is_unavailable(panel):
    panel.ctx.service.side_effect = {"node_registry": panel.registry}.get
    assert panel.client.post(API + "plan", json={}).status_code == 503
