"""A locked vault hides the node table. Even when unlocked, no response may contain key
material. Mutations require authentication and CSRF checks. Each test has its own
CC_GATE_CONFIG."""
from __future__ import annotations

import copy
import re
from contextlib import nullcontext

import pytest

pytest.importorskip("flask")

from src.core import node_provision
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.nodes_controller import NodesController
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.security import access_gate
from src.security.audit_trail import AuditTrail
from src.security.web_auth import new_csrf_token
from src.ui.web import gate_api
from src.ui.web.app import create_app
from tests.node_peer import Sensor

FAKE_KEY = bytes(range(32))


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class FakeVault:
    def __init__(self):
        self._d = {}

    def get(self, key, default=None):
        return copy.deepcopy(self._d.get(key, default))

    def set(self, key, value):
        self._d[key] = copy.deepcopy(value)


class MockGateway:
    def __init__(self, port="gw"):
        self.port = port
        self._state = ConnectionState.DISCONNECTED
        self._line_cbs, self._state_cbs = [], []
        self.sent = []

    @property
    def is_connected(self):
        return self._state == ConnectionState.CONNECTED

    @property
    def state(self):
        return self._state

    def on_line(self, cb):
        self._line_cbs.append(cb)

    def remove_line_callback(self, cb):
        try:
            self._line_cbs.remove(cb)
        except ValueError:
            pass

    def on_state_change(self, cb):
        self._state_cbs.append(cb)

    def connect(self):
        self._state = ConnectionState.CONNECTED
        for cb in list(self._state_cbs):
            cb(self._state)

    def disconnect(self):
        self._state = ConnectionState.DISCONNECTED

    def write(self, data):
        self.sent.append(data)


def _locked():
    raise node_provision.VaultLockedError("locked")


def _authed_client(controller, *, local=True, proxies=(), host="localhost", audit=None):
    """A test_client with an authenticated session + a valid CSRF token (returned for POST headers)."""
    app, _sio = create_app(controller._dm, FlashEngine(), EventBus(), TargetPool(),
                           nodes_controller=controller, host_shell_loopback=local,
                           trusted_proxies=proxies, audit=audit)
    client = app.test_client()
    token = new_csrf_token()
    with client.session_transaction(base_url=f"http://{host}") as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = token
    return client, token


def test_nodes_page_locked_shows_notice_no_key():
    ctrl = NodesController(DeviceManager(), vault_getter=_locked)
    client, _tok = _authed_client(ctrl)
    resp = client.get("/nodes")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Vault locked" in body
    assert "nodes-tbody" not in body
    assert FAKE_KEY.hex() not in body


def test_nodes_page_unlocked_key_free_rows():
    v = FakeVault()
    node_provision.provision_node(v, 2, key=FAKE_KEY, role="node", label="scanner")
    node_provision.provision_node(v, 1, key=FAKE_KEY, role="host", label="pager")
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, _tok = _authed_client(ctrl)
    resp = client.get("/nodes")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "nodes-tbody" in body
    assert "pager" in body and "scanner" in body
    assert FAKE_KEY.hex() not in body


def test_provision_delegates_with_csrf():
    v = FakeVault()
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    resp = client.post("/api/nodes/provision", json={"node_id": 5, "role": "host", "label": "relay"},
                       headers={"X-CSRF-Token": tok})
    assert resp.status_code == 200 and resp.get_json()["status"] == "ok"
    assert "5" in v.get("node_keys")
    assert FAKE_KEY.hex() not in resp.get_data(as_text=True)


def test_rotate_and_deprovision_delegate():
    v = FakeVault()
    node_provision.provision_node(v, 6, key=FAKE_KEY, role="host")
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    k1 = v.get("node_keys")["6"]["key"]
    r = client.post("/api/nodes/rotate", json={"node_id": 6}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200
    assert v.get("node_keys")["6"]["key"] != k1
    r2 = client.post("/api/nodes/deprovision", json={"node_id": 6}, headers={"X-CSRF-Token": tok})
    assert r2.status_code == 200 and r2.get_json()["removed"] is True
    assert "6" not in v.get("node_keys")


def test_attach_detach_delegate_key_free():
    v = FakeVault()
    node_provision.provision_node(v, 3, key=FAKE_KEY, role="host")
    dm = DeviceManager()
    ctrl = NodesController(dm, vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="Marauder", connected=True), gw)

    r = client.post("/api/nodes/attach", json={"node_id": 3, "gateway_port": "COM7"},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 200
    assert 3 in ctrl.attached_ids()
    assert FAKE_KEY.hex() not in client.get("/nodes").get_data(as_text=True)

    r2 = client.post("/api/nodes/detach", json={"node_id": 3}, headers={"X-CSRF-Token": tok})
    assert r2.status_code == 200 and r2.get_json()["detached"] is True
    assert 3 not in ctrl.attached_ids()


def test_mutation_fails_closed_when_locked():
    ctrl = NodesController(DeviceManager(), vault_getter=_locked)
    client, tok = _authed_client(ctrl)
    r = client.post("/api/nodes/provision", json={"node_id": 5, "role": "host"},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 403 and r.get_json()["error"] == "vault is locked"


def test_attach_bad_gateway_rejected_key_free():
    v = FakeVault()
    node_provision.provision_node(v, 5, key=FAKE_KEY, role="host")
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    r = client.post("/api/nodes/attach", json={"node_id": 5, "gateway_port": "node:5"},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400                              # a node link is not a gateway
    assert FAKE_KEY.hex() not in r.get_data(as_text=True)


def test_invalid_node_id_rejected():
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)
    for bad in ({"node_id": "abc"}, {"node_id": 70000}, {}, {"node_id": True}):
        r = client.post("/api/nodes/rotate", json=bad, headers={"X-CSRF-Token": tok})
        assert r.status_code == 400, bad


def test_post_without_csrf_is_rejected():
    v = FakeVault()
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, _tok = _authed_client(ctrl)
    r = client.post("/api/nodes/provision", json={"node_id": 5})
    assert r.status_code == 403
    assert v.get("node_keys") in (None, {})


def test_post_without_auth_is_rejected():
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    app, _sio = create_app(ctrl._dm, FlashEngine(), EventBus(), TargetPool(), nodes_controller=ctrl)
    client = app.test_client()
    r = client.post("/api/nodes/provision", json={"node_id": 5}, headers={"X-CSRF-Token": "x"})
    assert r.status_code == 401


def test_non_object_json_body_is_clean_400_not_500():
    """Valid JSON can still lack object fields. Reject it before calling mapping methods."""
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)
    for body in ("5", "\"x\"", "[1,2]", "true"):
        r = client.post("/api/nodes/provision", data=body,
                        headers={"X-CSRF-Token": tok, "Content-Type": "application/json"})
        assert r.status_code == 400, body


def test_oversize_label_rejected():
    v = FakeVault()
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    r = client.post("/api/nodes/provision", json={"node_id": 8, "label": "x" * 65},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400
    assert v.get("node_keys") in (None, {})


def test_label_with_html_is_escaped_no_xss():
    v = FakeVault()
    node_provision.provision_node(v, 9, key=FAKE_KEY, role="host", label='<script>"x"')
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, _tok = _authed_client(ctrl)
    body = client.get("/nodes").get_data(as_text=True)
    assert "<script>\"x\"" not in body
    assert "&lt;script&gt;" in body
    assert FAKE_KEY.hex() not in body


def test_api_nodes_response_is_no_store():
    v = FakeVault()
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    r = client.post("/api/nodes/provision", json={"node_id": 5}, headers={"X-CSRF-Token": tok})
    assert r.headers.get("Cache-Control") == "no-store"


def test_all_mutations_fail_closed_when_locked():
    dm = DeviceManager()
    ctrl = NodesController(dm, vault_getter=_locked)
    client, tok = _authed_client(ctrl)
    # The gateway check must pass for this request to reach the locked vault.
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="Marauder", connected=True), gw)
    for path, body in (
        ("/api/nodes/provision", {"node_id": 5}),
        ("/api/nodes/rotate", {"node_id": 5}),
        ("/api/nodes/deprovision", {"node_id": 5}),
        ("/api/nodes/attach", {"node_id": 5, "gateway_port": "COM7"}),
    ):
        r = client.post(path, json=body, headers={"X-CSRF-Token": tok})
        assert r.status_code == 403, path


WHY_TODAY = (
    "Wireless nodes cannot be used yet. The app cannot put a key into a node, and the node "
    "firmware in firmware/node does not use the keys the app uses, so no message gets through."
)


def test_status_answer_says_not_usable_locked_and_unlocked():
    for getter in (_locked, lambda: FakeVault()):
        ctrl = NodesController(DeviceManager(), vault_getter=getter)
        client, _tok = _authed_client(ctrl)
        body = client.get("/api/nodes-status").get_json()
        assert body["usable"] is False and body["why"] == WHY_TODAY
        assert set(body) == {"unlocked", "rows", "gateways", "usable", "why"}


def test_status_answer_carries_no_key_byte():
    v = FakeVault()
    node_provision.provision_node(v, 2, key=FAKE_KEY, role="host", label="scanner")
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, _tok = _authed_client(ctrl)
    text = client.get("/api/nodes-status").get_data(as_text=True)
    assert FAKE_KEY.hex() not in text
    assert set(client.get("/api/nodes-status").get_json()["rows"][0]) <= {
        "node_id", "label", "role", "tx_epoch", "rx_epoch", "rx_highest", "port", "connected",
        "attached",
    }


def test_status_answer_when_the_read_fails_still_says_not_usable(monkeypatch):
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    monkeypatch.setattr(ctrl, "list_rows", lambda: 1 / 0)
    client, _tok = _authed_client(ctrl)
    body = client.get("/api/nodes-status").get_json()
    assert body["unlocked"] is False and body["usable"] is False and body["why"] == WHY_TODAY


def _page_context(client):
    from flask import template_rendered
    seen = []

    def record(sender, template, context, **extra):
        seen.append((template.name, dict(context)))

    template_rendered.connect(record, client.application)
    try:
        assert client.get("/nodes").status_code == 200
    finally:
        template_rendered.disconnect(record, client.application)
    return dict(seen)["nodes.html"]


def test_nodes_page_hands_usable_and_why_to_its_template():
    for getter in (_locked, lambda: FakeVault()):
        ctrl = NodesController(DeviceManager(), vault_getter=getter)
        client, _tok = _authed_client(ctrl)
        context = _page_context(client)
        assert context["usable"] is False and context["why"] == WHY_TODAY


def test_each_answer_that_ends_ok_says_not_usable():
    v = FakeVault()
    node_provision.provision_node(v, 3, key=FAKE_KEY, role="host")
    dm = DeviceManager()
    ctrl = NodesController(dm, vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="Marauder", connected=True), gw)
    answers = [
        client.post("/api/nodes/provision", json={"node_id": 4}, headers={"X-CSRF-Token": tok}),
        client.post("/api/nodes/rotate", json={"node_id": 4}, headers={"X-CSRF-Token": tok}),
        client.post("/api/nodes/attach", json={"node_id": 3, "gateway_port": "COM7"},
                    headers={"X-CSRF-Token": tok}),
        client.post("/api/nodes/detach", json={"node_id": 3}, headers={"X-CSRF-Token": tok}),
        client.post("/api/nodes/deprovision", json={"node_id": 4}, headers={"X-CSRF-Token": tok}),
    ]
    for answer in answers:
        body = answer.get_json()
        assert answer.status_code == 200 and body["status"] == "ok", body
        assert body["usable"] is False and body["why"] == WHY_TODAY
    assert answers[3].get_json()["detached"] is True
    assert answers[4].get_json()["removed"] is True


def test_an_answer_that_is_not_ok_says_what_it_said_before():
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)
    refused = client.post("/api/nodes/rotate", json={"node_id": "abc"},
                          headers={"X-CSRF-Token": tok})
    assert refused.status_code == 400
    assert refused.get_json() == {"error": "node_id must be an integer"}
    locked_ctrl = NodesController(DeviceManager(), vault_getter=_locked)
    client, tok = _authed_client(locked_ctrl)
    locked = client.post("/api/nodes/provision", json={"node_id": 5}, headers={"X-CSRF-Token": tok})
    assert locked.status_code == 403
    assert locked.get_json() == {"error": "vault is locked"}


def test_a_node_action_is_not_refused_because_nodes_cannot_be_used():
    v = FakeVault()
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    answer = client.post("/api/nodes/provision", json={"node_id": 5, "role": "node", "label": "x"},
                         headers={"X-CSRF-Token": tok})
    assert answer.status_code == 200
    assert v.get("node_keys")["5"]["role"] == "node"


def test_a_refusal_by_the_controller_carries_its_words_and_nothing_else():
    v = FakeVault()
    node_provision.provision_node(v, 5, key=FAKE_KEY, role="host")
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: v)
    client, tok = _authed_client(ctrl)
    r = client.post("/api/nodes/attach", json={"node_id": 5, "gateway_port": "node:5"},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400
    assert r.get_json() == {"error": "a node link cannot be used as a gateway"}


NODE_POSTS = (
    ("provision", {}), ("rotate", {}), ("deprovision", {}),
    ("attach", {"gateway_port": "COM7"}), ("detach", {}),
    ("pair", {}), ("status", {}),
)


def test_a_failure_nobody_expected_answers_internal_error_and_nothing_else(monkeypatch):
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)

    def fails(*_args, **_kwargs):
        raise RuntimeError("what went wrong, in words nobody should be shown")

    for name in ("provision", "rotate", "deprovision", "attach_via_port", "detach",
                 "pair", "request_status"):
        monkeypatch.setattr(ctrl, name, fails)
    for route, extra in NODE_POSTS:
        r = client.post(f"/api/nodes/{route}", json={"node_id": 5, **extra},
                        headers={"X-CSRF-Token": tok})
        assert r.status_code == 500, route
        assert r.get_json() == {"error": "internal error"}, route


@pytest.mark.parametrize("route,extra", NODE_POSTS)
def test_each_route_says_what_is_wrong_with_a_node_id_in_its_own_words(route, extra):
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)
    for body, words in (
        ({}, "node_id is required"),
        ({"node_id": True}, "node_id is required"),
        ({"node_id": "abc"}, "node_id must be an integer"),
        ({"node_id": 70000}, "node_id out of range (0–65535)"),
    ):
        r = client.post(f"/api/nodes/{route}", json={**extra, **body},
                        headers={"X-CSRF-Token": tok})
        assert r.status_code == 400, (route, body)
        assert r.get_json() == {"error": words}, (route, body)


def test_provision_and_attach_say_what_else_is_wrong_in_their_own_words():
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: FakeVault())
    client, tok = _authed_client(ctrl)
    too_long = client.post("/api/nodes/provision", json={"node_id": 8, "label": "x" * 65},
                           headers={"X-CSRF-Token": tok})
    assert too_long.status_code == 400
    assert too_long.get_json() == {"error": "label too long"}
    no_port = client.post("/api/nodes/attach", json={"node_id": 8}, headers={"X-CSRF-Token": tok})
    assert no_port.status_code == 400
    assert no_port.get_json() == {"error": "gateway_port is required"}


def test_node_changes_require_local_proof_before_touching_vault(monkeypatch):
    attempts, reads = [], []

    def refuse(value):
        attempts.append(value)
        return False, "Proof required."

    monkeypatch.setattr(access_gate, "prove", refuse)
    ctrl = NodesController(DeviceManager(), vault_getter=lambda: reads.append(1))
    for local, proxies, headers, address in (
        (False, (), {}, "127.0.0.1"),
        (True, ("127.0.0.1",), {}, "127.0.0.1"),
        (True, (), {"X-Forwarded-For": "127.0.0.1"}, "127.0.0.1"),
        (True, (), {"Host": "example.invalid"}, "127.0.0.1"),
        (True, (), {}, "192.0.2.8"),
        (True, (), {}, "127.0.0.1"),
    ):
        client, token = _authed_client(ctrl, local=local, proxies=proxies,
                                       host=headers.get("Host", "localhost"))
        for route, extra in NODE_POSTS:
            response = client.post(
                f"/api/nodes/{route}", json={"node_id": 5, "current": "answer", **extra},
                headers={"X-CSRF-Token": token, **headers},
                environ_overrides={"REMOTE_ADDR": address},
            )
            assert response.status_code == 403, route
            assert "answer" not in response.get_data(as_text=True)
    assert attempts == ["answer"] * len(NODE_POSTS)
    assert not reads


def test_node_changes_require_login_and_csrf_before_proof(monkeypatch):
    ctrl = NodesController(DeviceManager(), vault_getter=_locked)
    client, token = _authed_client(ctrl)
    guest = client.application.test_client()
    monkeypatch.setattr(gate_api, "proved", lambda data: pytest.fail("unexpected proof"))
    for route, extra in NODE_POSTS:
        url = f"/api/nodes/{route}"
        body = {"node_id": 5, **extra}
        assert guest.post(url, json=body, headers={"X-CSRF-Token": token}).status_code == 401
        assert client.post(url, json=body).status_code == 403


def test_pairing_needs_a_trusted_adapter_and_an_open_vault():
    peer = Sensor(5)
    for getter, adapter, expected in ((lambda: FakeVault(), None, 400), (_locked, peer, 403)):
        ctrl = NodesController(DeviceManager(), vault_getter=getter, enrollment=adapter)
        client, token = _authed_client(ctrl)
        response = client.post("/api/nodes/pair", json={"node_id": 5},
                               headers={"X-CSRF-Token": token})
        assert response.status_code == expected
    assert peer.offers == 0


class Relay(MockGateway):
    def __init__(self, sensor):
        super().__init__("relay")
        self.sensor = sensor
        self.requests = []

    def write(self, data):
        super().write(data)
        request = self.sensor.receive(data)
        assert re.fullmatch(rb"status\? [0-9a-f]{32}\n", request)
        self.requests.append(request)
        self.response = self.sensor.reply(b"status " + request[8:-1] + b" ok\n")

    def deliver(self, line):
        for cb in self._line_cbs.copy():
            cb(line)


def test_local_pair_and_status_round_trip(monkeypatch):
    store, peer, dm = FakeVault(), Sensor(5), DeviceManager()
    monkeypatch.setattr(access_gate, "vault_session", lambda: nullcontext(store))
    monkeypatch.setattr(access_gate, "prove", lambda value: (value == "answer", "Proof required."))
    ctrl = NodesController(dm, vault_getter=lambda: store, enrollment=peer)
    audit = AuditTrail()
    client, token = _authed_client(ctrl, audit=audit)
    relay = Relay(peer)
    relay.connect()
    dm.attach_connection(Device(port=relay.port, name="relay"), relay)

    def change(action, **fields):
        response = client.post(f"/api/nodes/{action}", headers={"X-CSRF-Token": token},
                               json={"node_id": 5, "current": "answer", **fields})
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["usable"] is False
        assert "answer" not in response.get_data(as_text=True)
        assert store.get("node_keys")["5"]["key"] not in response.get_data(as_text=True)

    def row():
        response = client.get("/api/nodes-status")
        assert response.get_json()["usable"] is False
        assert store.get("node_keys")["5"]["key"] not in response.get_data(as_text=True)
        return response.get_json()["rows"][0]

    change("pair", label="ridge")
    assert peer.enrolled and not relay.sent
    assert audit.entries[-1].action == "node_provision"
    assert audit.entries[-1].details["pairing"] is True
    assert audit.entries[-1].details["role"] == "host"
    refused = client.post("/api/nodes/status", headers={"X-CSRF-Token": token},
                          json={"node_id": 5, "current": "answer"})
    assert refused.status_code == 400
    assert not any(entry.action == "serial_command" for entry in audit.entries)
    change("attach", gateway_port=relay.port)
    assert row()["verified"] is False and not relay.sent
    change("status")
    assert len(relay.sent) == 1 and row()["verified"] is False
    entry = audit.entries[-1]
    assert entry.action == "serial_command"
    assert entry.details["port"] == "node:5" and entry.details["command"] == "status?"
    assert entry.details["node_id"] == 5
    records = repr(audit.entries)
    assert "answer" not in records and store.get("node_keys")["5"]["key"] not in records
    assert relay.requests[0][8:-1].decode() not in records
    assert relay.requests[0].decode().strip() not in relay.sent[0]
    relay.deliver(relay.response)
    assert row()["verified"] is True
    relay.deliver(relay.response)
    assert row()["verified"] is True
    change("status")
    assert row()["verified"] is False
    assert relay.requests[0] != relay.requests[1]
    relay.deliver(relay.response)
    assert row()["verified"] is True
    change("pair", rotate=True)
    assert audit.entries[-1].action == "node_rotate"
    assert audit.entries[-1].details["pairing"] is True
    assert not row()["attached"]
    change("attach", gateway_port=relay.port)
    assert row()["verified"] is False
    change("status")
    relay.deliver(relay.response)
    assert row()["verified"] is True

    def interrupted(data):
        raise OSError("Write interrupted")

    monkeypatch.setattr(relay, "write", interrupted)
    failed = client.post("/api/nodes/status", headers={"X-CSRF-Token": token},
                         json={"node_id": 5, "current": "answer"})
    assert failed.status_code == 500 and not row()["verified"]
    uncertain = audit.entries[-1]
    assert uncertain.action == "serial_command"
    assert uncertain.details["command"] == "" and uncertain.details["not_known"] == "status?"
    change("detach")
    assert not row()["attached"]
