import json
import logging
import time
from types import SimpleNamespace

import pytest

from src.core.field.files import atomic_write
from src.core.node_provision import VaultLockedError
from src.core.qmnode import wire
from src.core.qmnode.hub import Hub, build
from src.core.qmnode.registry import NodeRegistry

HUB = "aabbccddeeff"
CHILD = "112233445566"


class Ticket:
    def __init__(self, state="ok", detail=""):
        self.state = state
        self.detail = detail
        self.passed_on = True

    def wait(self, timeout):
        return self.state


class Links:
    def __init__(self):
        self.calls = []
        self.listener = None
        self.reply = Ticket()
        self.audit_calls = []
        self.direct = {HUB}
        self.connected = True

    def on_record(self, callback):
        self.listener = callback
        return lambda: None

    def links(self):
        return [{"port": "COM1", "node_id": HUB, "state": "ready"}] if self.connected else []

    def reach(self, node_id):
        if not self.connected:
            return None
        return {"port": "COM1", "via": "" if node_id in self.direct else HUB, "state": "ready"}

    def send(self, node_id, command, *args, origin, stopped=None):
        self.calls.append((node_id, command, args, origin))
        return self.reply

    def record(self, action, **details):
        self.audit_calls.append((action, details))


class Vault:
    def __init__(self):
        self.data = {}

    def get(self, key, default):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class Registry:
    def __init__(self):
        self.nodes = []
        self.active = None
        self.last = None

    def set_hub(self, node_id):
        self.active = node_id
        if node_id is not None:
            self.last = node_id

    def last_hub(self):
        return self.last

    def saved(self):
        return self.nodes

    def save(self, node_id, *, name, ble, led):
        self.nodes.append(SimpleNamespace(id=node_id, wireless=True, saved=True))


def setup():
    links, registry, vault = Links(), Registry(), Vault()
    hub = Hub(links, registry, lambda: vault, None)
    return hub, links, registry, vault


def report(links, record):
    source = record.origin if isinstance(record, wire.Relayed) else HUB
    links.listener("COM1", SimpleNamespace(id=source), record, time.time())


def test_hub_key_is_reused_and_never_in_result():
    hub, links, _, vault = setup()
    assert hub.make("COM1")["error"] == "confirm_required"
    assert not links.calls
    assert hub.make("COM1", confirmed=True)["ok"]
    key = links.calls[-1][2][1]
    assert len(key) == 32
    assert vault.data["qm_hub_keys"][HUB] == key
    assert hub.make("COM1", confirmed=True)["ok"]
    assert links.calls[-1][2][1] == key


def test_key_stays_only_in_vault_and_send(caplog):
    hub, links, _, vault = setup()
    with caplog.at_level(logging.DEBUG):
        result = hub.make("COM1", confirmed=True, user="Casey")
        refusal = hub.make("missing", confirmed=True)
    key = vault.data["qm_hub_keys"][HUB]
    assert links.calls[0][2] == ("6", key)
    original_send = links.send

    def failed_send(*args, **kwargs):
        raise RuntimeError("link failed")

    links.send = failed_send
    try:
        hub.make("COM1", confirmed=True)
    except RuntimeError as error:
        raised = repr(error)
    finally:
        links.send = original_send
    visible = (repr(result), repr(refusal), repr(links.audit_calls),
               raised,
               *(repr(value) for value in vars(hub).values()),
               *(record.getMessage() for record in caplog.records))
    assert all(key not in text for text in visible)


@pytest.mark.parametrize("action,control", [
    ("make", "hub_make"), ("pair", "hub_pair"), ("admit", "hub_admit"),
    ("forget", "hub_forget"), ("unpair", "hub_unpair"), ("to", "hub_relay"),
])
@pytest.mark.parametrize("user", ["Casey", None])
def test_control_records_requested_user_or_none(action, control, user):
    hub, links, registry, _ = setup()
    user_arg = {"user": user} if user is not None else {}
    if action != "make":
        assert hub.make("COM1", confirmed=True)["ok"]
        links.audit_calls.clear()
    if action == "make":
        result = hub.make("COM1", confirmed=True, **user_arg)
    elif action == "pair":
        result = hub.pair(60, confirmed=True, **user_arg)
    elif action == "admit":
        report(links, wire.Candidate(1, CHILD, -60, "1.3.0", "c5"))
        result = hub.admit(CHILD, confirmed=True, **user_arg)
    elif action == "forget":
        result = hub.forget(CHILD, confirmed=True, **user_arg)
    elif action == "unpair":
        result = hub.unpair(HUB, confirmed=True, **user_arg)
    else:
        report(links, wire.Member(1, CHILD, "up", 100, -60, 1, 0, None, 1))
        registry.save(CHILD, name="", ble=False, led=None)
        result = hub.to(CHILD, "IDENT", **user_arg)
    assert result["ok"]
    assert links.audit_calls == [("qm_node_control", {
        "node": CHILD if action == "to" else HUB,
        "control": control, "user": user, "result": "ok",
    })]


def test_build_defers_registry_until_first_use():
    links = Links()
    services = []

    def service(name):
        services.append(name)
        return links if name == "qm_links" else Registry()

    ctx = SimpleNamespace(service=service, vault=lambda: Vault(), audit=None)
    hub = build(ctx)
    assert services == ["qm_links"]
    assert hub.members() == []
    assert services == ["qm_links", "node_registry"]


def test_pair_zero_closes_window_without_unpairing():
    hub, links, _, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]
    assert hub.pair(0, confirmed=True)["ok"]
    assert links.calls[-1][1:3] == ("PAIR", ("0",))
    assert links.audit_calls[-1][1]["control"] == "hub_pair_close"


def test_unpair_needs_direct_ready_link_and_confirmation():
    hub, links, _, _ = setup()
    assert hub.unpair(CHILD)["error"] == "confirm_required"
    refusal = hub.unpair(CHILD, confirmed=True)
    assert "Plug the board in" in refusal["reason"]
    assert not links.calls
    links.direct.add(CHILD)
    assert hub.unpair(CHILD, confirmed=True)["ok"]
    assert links.calls[-1][0:3] == (CHILD, "UNPAIR", ())
    assert links.audit_calls[-1][1]["control"] == "hub_unpair"


def test_unpairing_the_hub_clears_its_active_role():
    hub, _, registry, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]
    assert registry.active == HUB
    assert hub.unpair(HUB, confirmed=True)["ok"]
    assert registry.active is None and registry.last_hub() == HUB


def test_remembered_hub_is_passive_until_its_cluster_report(tmp_path):
    settings = tmp_path / "settings.json"

    def load():
        return json.loads(settings.read_text("utf-8")) if settings.exists() else {"scanners": {"nodes": []}}

    def patch(changes):
        atomic_write(settings, json.dumps(changes).encode("utf-8"))

    registry = NodeRegistry(load, patch)
    registry.apply("COM1", wire.Hello(1, HUB, "1.3.0", "0.0", 4, 0,
                                      "c5", ("wifi24",), "US", 0, "idle"), time.time())
    links = Links()
    hub = Hub(links, registry, lambda: Vault(), None)
    assert hub.make("COM1", confirmed=True)["ok"]
    assert registry.last_hub() == HUB
    assert registry.saved()[0].is_hub
    assert "qm_hub_keys" not in settings.read_text("utf-8")

    restored_registry = NodeRegistry(load, patch)
    restored_links = Links()
    restored_links.connected = False
    restored = Hub(restored_links, restored_registry, lambda: Vault(), None)
    assert restored._hub_id == "" and restored_links.calls == []
    assert [(member.id, member.state) for member in restored.members()] == [(HUB, "lost")]
    assert restored.discrepancies() == [{"id": HUB, "kind": "hub_not_linked",
                                         "reason": "The remembered hub is not linked."}]
    restored_links.connected = True
    assert restored._hub_id == ""
    assert restored.discrepancies() == [{"id": HUB, "kind": "hub_role_unconfirmed",
                                         "reason": "The linked board has not reported a hub role."}]
    report(restored_links, wire.Cluster(1, 6, 0, 0, "idle", 0, 0))
    assert restored._hub_id == HUB and restored_links.calls == []
    assert restored.discrepancies() == []
    report(restored_links, wire.Ack(2, "USB", "ok", ""))
    assert restored_registry.last_hub() == HUB
    assert not restored_registry.saved()[0].is_hub
    assert restored._hub_id == ""


def test_locked_gate_refuses_without_disturbing_running_hub():
    hub, links, _, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]

    def locked():
        raise VaultLockedError("locked")

    hub._vault = locked
    before = len(links.calls)
    assert hub.pair(confirmed=True)["reason"] == "unlock the access gate first"
    assert hub.make("COM1", confirmed=True)["reason"] == "unlock the access gate first"
    assert len(links.calls) == before


def test_candidate_member_and_confirmed_forget():
    hub, links, registry, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]
    report(links, wire.Cluster(1, 6, 60, 0, "idle", 0, 0))
    report(links, wire.Candidate(2, CHILD, -61, "jcmk", "c5"))
    assert hub.members()[0].state == "pending"
    assert hub.members()[0].foreign
    assert hub.admit(CHILD, confirmed=True)["ok"]
    report(links, wire.Member(3, CHILD, "up", 100, -60, 4, 0, HUB, 2))
    report(links, wire.Relayed(CHILD, wire.Hello(1, CHILD, "1.3.0", "0.0", 0, 0,
                                                "c5", ("wifi24",), "US", 0, "idle")))
    member = hub.members()[0]
    assert member.state == "admitted" and member.hops == 2
    assert registry.nodes[0].id == CHILD
    assert links.audit_calls[-1][1]["control"] == "hub_admit"
    assert not hub.forget(CHILD, confirmed=False)["ok"]
    assert hub.forget(CHILD, confirmed=True)["ok"]
    assert links.calls[-1][1] == "FORGET"
    assert links.audit_calls[-1][1]["control"] == "hub_forget"


def test_discrepancy_is_shown_without_automatic_forget():
    hub, links, _, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]
    report(links, wire.Member(1, CHILD, "up", 200, -70, 1, 0, None, 1))
    assert hub.discrepancies() == [{"id": CHILD, "kind": "not_saved_here"}]
    assert [call[1] for call in links.calls] == ["HUB"]
    report(links, wire.Cluster(2, 6, 0, 0, "idle", 0, 0))
    assert hub.discrepancies() == []


def test_child_error_is_not_hub_success():
    hub, links, registry, _ = setup()
    assert hub.make("COM1", confirmed=True)["ok"]
    report(links, wire.Member(1, CHILD, "up", 200, -70, 1, 0, None, 1))
    registry.save(CHILD, name="", ble=False, led=None)
    links.reply = Ticket("err", "jcmk")
    result = hub.to(CHILD, "PLAN", "1")
    assert result["state"] == "err" and not result["ok"]
    assert result["passed_on"] is True
    assert links.audit_calls[-1][1]["control"] == "hub_relay"
    assert links.audit_calls[-1][1]["node"] == CHILD


def test_removed_member_stays_found_on_another_report():
    settings = {"scanners": {"nodes": [{"id": HUB, "hub": True}]}}
    nodes = NodeRegistry(lambda: settings, settings.update)
    links = Links()
    hub = Hub(links, nodes, lambda: Vault(), None)

    def deliver(record):
        nodes.apply("COM1", record, time.time())
        report(links, record)

    def hello(key):
        return wire.Hello(1, key, "1.3.0", "0.0", 8, 0, "c5", ("wifi24",), "US", 0, "idle")

    deliver(hello(HUB))
    deliver(wire.Cluster(1, 6, 60, 0, "idle", 0, 0))
    deliver(wire.Candidate(2, CHILD, -60, "1.3.0", "c5"))
    assert hub.admit(CHILD, confirmed=True)["ok"]
    deliver(wire.Member(3, CHILD, "up", 100, -60, 4, 0, HUB, 1))
    deliver(wire.Relayed(CHILD, hello(CHILD)))
    assert {n.id for n in nodes.saved()} == {HUB, CHILD}
    nodes.remove(CHILD)
    deliver(wire.Member(4, CHILD, "up", 120, -60, 6, 0, HUB, 1))
    deliver(wire.Relayed(CHILD, hello(CHILD)))
    assert [n.id for n in nodes.saved()] == [HUB]
    assert [n.id for n in nodes.found()] == [CHILD]
