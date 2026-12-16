"""NodesController registers links with DeviceManager and saves replay state on detach. A locked
gate must block access and no row may expose a key. The fixtures use synthetic keys.
"""
from __future__ import annotations

import copy
import logging
from contextlib import nullcontext

import pytest

from src.core import node_provision
from src.core.device_manager import DeviceManager, Origin, SendRefused
from src.core.node_link import NodeLink
from src.core.nodes_controller import DEFAULT_MASKS, AlreadyAttachedError, NodesController
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.security import access_gate
from tests.node_peer import Sensor

FAKE_KEY = bytes(range(32))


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

    def remove_state_callback(self, cb):
        if cb in self._state_cbs:
            self._state_cbs.remove(cb)

    def connect(self):
        self._state = ConnectionState.CONNECTED
        for cb in list(self._state_cbs):
            cb(self._state)

    def disconnect(self):
        self._state = ConnectionState.DISCONNECTED
        for cb in list(self._state_cbs):
            cb(self._state)

    def write(self, data):
        self.sent.append(data)

    def deliver(self, line):
        for cb in list(self._line_cbs):
            cb(line)


def _locked():
    raise node_provision.VaultLockedError("gate locked")


def _ctrl(vault=None):
    v = vault if vault is not None else FakeVault()
    dm = DeviceManager()
    return NodesController(dm, vault_getter=lambda: v), v, dm


def test_rx_persister_throttles_to_every_n(monkeypatch):
    # Writing to the vault for every accepted frame would stall the reader. Persist the replay
    # head every _RX_PERSIST_EVERY frames.
    from src.core import node_provision
    ctrl, _v, _dm = _ctrl()
    calls: list[int] = []
    monkeypatch.setattr(node_provision, "persist_rx_state", lambda vault, nid, link: calls.append(nid))
    persist = ctrl._make_rx_persister(7, object())
    n = NodesController._RX_PERSIST_EVERY

    for _ in range(n - 1):
        persist()
    assert calls == [], "must not persist before the throttle threshold"
    persist()  # the Nth accepted frame
    assert calls == [7], "must persist on the Nth accepted frame"
    for _ in range(n):
        persist()
    assert calls == [7, 7], "must persist once per N frames thereafter"


def test_is_unlocked_reflects_gate():
    ok, _, dm = _ctrl()
    assert ok.is_unlocked() is True
    locked = NodesController(dm, vault_getter=_locked)
    assert locked.is_unlocked() is False


def test_every_op_fails_closed_when_locked():
    dm = DeviceManager()
    c = NodesController(dm, vault_getter=_locked)
    with pytest.raises(node_provision.VaultLockedError):
        c.list_rows()
    with pytest.raises(node_provision.VaultLockedError):
        c.provision(1)
    with pytest.raises(node_provision.VaultLockedError):
        c.rotate(1)
    with pytest.raises(node_provision.VaultLockedError):
        c.attach(1, MockGateway())


def test_list_rows_is_key_free_and_reflects_state():
    c, v, dm = _ctrl()
    c.provision(2, role="node", label="scanner")
    c.provision(1, role="host", label="pager")
    rows = c.list_rows()
    assert [r["node_id"] for r in rows] == [1, 2]
    assert all("key" not in r for r in rows)
    r1 = rows[0]
    assert r1["label"] == "pager" and r1["role"] == "host"
    assert r1["port"] == "node:1" and r1["connected"] is False and r1["attached"] is False


def test_masks_catalogue():
    c, _, _ = _ctrl()
    assert c.masks() == list(DEFAULT_MASKS)


def test_provision_rotate_deprovision():
    c, v, dm = _ctrl()
    summ = c.provision(5, label="relay")
    assert "key" not in summ and summ["node_id"] == 5
    k1 = v.get("node_keys")["5"]["key"]
    c.rotate(5)
    assert v.get("node_keys")["5"]["key"] != k1
    assert c.deprovision(5) is True
    assert c.list_rows() == []


def test_attach_registers_device_and_tracks_state():
    c, v, dm = _ctrl()
    c.provision(7, role="host", label="pager")
    gw = MockGateway()
    link = c.attach(7, gw)
    assert isinstance(link, NodeLink) and link.port == "node:7"
    assert dm.get_device("node:7") is not None
    assert c.attached_ids() == [7]
    assert c.list_rows()[0]["attached"] is True

    gw.connect()
    assert dm.get_device("node:7").connected is True
    assert c.list_rows()[0]["connected"] is True


def test_gateway_survives_direct_owner_release_until_node_detaches():
    # A node borrows the gateway. Its reference must keep the port open after the Devices tab
    # disconnects.
    from src.models.device import Device
    c, _v, dm = _ctrl()
    c.provision(7, role="host", label="pager")
    gw = MockGateway("COM_DONGLE")
    gw.connect()
    dm.attach_connection(Device(port=gw.port, name="dongle"), gw, owner="devices_tab")  # Devices tab opens it
    c.attach(7, gw)

    dm.close_connection(gw.port, owner="devices_tab")
    assert dm.get_connection(gw.port) is gw, "gateway must stay open while a node still rides it"
    assert gw.is_connected is True

    assert c.detach(7) is True  # The last borrower releases the port.
    assert dm.get_connection(gw.port) is None
    assert gw.is_connected is False


def test_untagged_gateway_is_left_untouched_on_node_detach():
    # An untagged owner has no reference count. Detaching a borrowing node must leave the port
    # open for that owner.
    from src.models.device import Device
    c, _v, dm = _ctrl()
    c.provision(9, role="host", label="pager")
    gw = MockGateway("COM_UNTAGGED")
    gw.connect()
    dm.attach_connection(Device(port=gw.port, name="dongle"), gw)
    c.attach(9, gw)
    assert c.detach(9) is True
    assert dm.get_connection(gw.port) is gw, "an untagged gateway must survive a node detach"
    assert gw.is_connected is True


def test_attach_reserves_epoch_crash_safe():
    c, v, dm = _ctrl()
    c.provision(3, role="host")
    assert v.get("node_keys")["3"]["tx_epoch"] == 0
    c.attach(3, MockGateway())
    assert v.get("node_keys")["3"]["tx_epoch"] == 1          # reserved before the link was returned


def test_refuse_double_attach():
    c, v, dm = _ctrl()
    c.provision(4, role="host")
    c.attach(4, MockGateway())
    with pytest.raises(AlreadyAttachedError):
        c.attach(4, MockGateway())


def test_detach_persists_rx_and_unregisters():
    c, v, dm = _ctrl()
    # provision with a known key so a peer (same key, opposite role) can talk to it
    node_provision.provision_node(v, 8, key=FAKE_KEY, role="host")
    gw = MockGateway()
    host = c.attach(8, gw)
    host.connect()
    got = []
    host.on_line(got.append)

    # a peer node (same key, opposite role) sends a frame so the receiver window advances
    peer_gw = MockGateway("peer")
    peer = NodeLink(peer_gw, FAKE_KEY, 8, role="node")
    peer.connect()
    peer.write("hello")
    for line in peer_gw.sent:
        gw.deliver(line)
    assert got == ["hello"]

    rx_epoch, rx_highest = host.rx_epoch, host.rx_highest
    assert c.detach(8) is True
    rec = v.get("node_keys")["8"]
    assert rec["rx_epoch"] == rx_epoch and rec["rx_highest"] == rx_highest
    assert dm.get_device("node:8") is None
    assert c.attached_ids() == []
    assert c.detach(8) is False                              # idempotent


def test_detach_quiesces_rx_window_before_persisting(monkeypatch):
    """Detach before reading the replay window. Otherwise the reader thread could rotate the epoch
    between the two reads and save an epoch and counter that never belonged together.
    """
    c, v, dm = _ctrl()
    node_provision.provision_node(v, 8, key=FAKE_KEY, role="host")
    gw = MockGateway()
    link = c.attach(8, gw)
    assert link._on_gateway_line in gw._line_cbs

    seen = {}
    real_persist = node_provision.persist_rx_state

    def spy_persist(vault, node_id, lk):
        seen["attached_at_persist"] = lk._on_gateway_line in gw._line_cbs
        return real_persist(vault, node_id, lk)

    monkeypatch.setattr(node_provision, "persist_rx_state", spy_persist)

    assert c.detach(8) is True
    assert seen.get("attached_at_persist") is False, (
        "detach persisted the replay head while the link was still attached to the gateway — the RX "
        "thread could be mutating the (non-thread-safe) window during the two-property read"
    )
    assert dm.get_device("node:8") is None
    assert c.attached_ids() == []


def test_available_gateways_excludes_nodes_and_disconnected():
    from src.models.device import Device

    c, v, dm = _ctrl()
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="Marauder", connected=True), gw)
    dm.attach_connection(Device(port="COM8", name="Off"), MockGateway("COM8"))         # gateway not connected
    c.provision(1, role="host")
    c.attach(1, MockGateway("gwX"))
    ports = {g["port"] for g in c.available_gateways()}
    assert "COM7" in ports          # connected non-node with a live connection
    assert "COM8" not in ports      # disconnected
    assert "node:1" not in ports    # a node link can't be a gateway (no self-attach loop)
    assert all("key" not in g for g in c.available_gateways())


def test_attach_via_port_guards_and_delegates():
    from src.models.device import Device

    c, v, dm = _ctrl()
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="Marauder", connected=True), gw)
    node_provision.provision_node(v, 5, key=FAKE_KEY, role="host")
    link = c.attach_via_port(5, "COM7")
    assert link.port == "node:5" and 5 in c.attached_ids()
    with pytest.raises(ValueError):
        c.attach_via_port(6, "node:5")     # a node link can't be a gateway
    c.provision(7, role="host")
    with pytest.raises(ValueError):
        c.attach_via_port(7, "COM404")     # no live connection on that port


def test_custom_port_node_link_cannot_be_a_gateway():
    """A custom port name can hide a NodeLink. Check the connection type to prevent a node from
    acting as its own gateway.
    """
    c, v, dm = _ctrl()
    node_provision.provision_node(v, 1, key=FAKE_KEY, role="host")
    gwA = MockGateway("gwA")
    gwA.connect()
    c.attach(1, gwA, port="custom:1")
    assert all(g["port"] != "custom:1" for g in c.available_gateways())
    node_provision.provision_node(v, 2, key=FAKE_KEY, role="host")
    with pytest.raises(ValueError):
        c.attach_via_port(2, "custom:1")
    with pytest.raises(ValueError):
        c.attach(2, c._links[1])


def test_attach_via_port_fails_closed_when_locked():
    from src.models.device import Device

    dm = DeviceManager()
    gw = MockGateway("COM7")
    gw.connect()
    dm.attach_connection(Device(port="COM7", name="dongle", connected=True), gw)
    c = NodesController(dm, vault_getter=_locked)
    with pytest.raises(node_provision.VaultLockedError):
        c.attach_via_port(5, "COM7")


def test_deprovision_detaches_first():
    c, v, dm = _ctrl()
    c.provision(9, role="host")
    c.attach(9, MockGateway())
    assert c.deprovision(9) is True
    assert dm.get_device("node:9") is None
    assert node_provision.is_provisioned(v, 9) is False


def test_detach_completes_teardown_when_persist_fails():
    """Another process may remove the node before its replay state is saved. Even if persistence
    fails, detach must close the link and unregister the device.
    """
    c, v, dm = _ctrl()
    node_provision.provision_node(v, 7, key=FAKE_KEY, role="host")
    gw = MockGateway()
    c.attach(7, gw)
    assert len(gw._line_cbs) == 1
    node_provision.deprovision_node(v, 7)              # another process removes the record
    assert c.detach(7) is True
    assert dm.get_device("node:7") is None
    assert gw._line_cbs == []
    assert c.attached_ids() == []


def test_detach_while_locked_still_tears_down():
    c, v, dm = _ctrl()
    node_provision.provision_node(v, 6, key=FAKE_KEY, role="host")
    gw = MockGateway()
    c.attach(6, gw)
    c._vault_getter = _locked                           # gate locks mid-session
    assert c.detach(6) is True
    assert dm.get_device("node:6") is None
    assert gw._line_cbs == []


def test_deprovision_while_attached_survives_persist_failure():
    c, v, dm = _ctrl()
    node_provision.provision_node(v, 9, key=FAKE_KEY, role="host")
    c.attach(9, MockGateway())
    node_provision.deprovision_node(v, 9)              # record vanishes (another process)
    assert c.deprovision(9) is False
    assert dm.get_device("node:9") is None
    assert c.attached_ids() == []


def test_reattach_after_detach_advances_epoch():
    c, v, dm = _ctrl()
    c.provision(3, role="host")
    l1 = c.attach(3, MockGateway())
    e1 = l1.tx_epoch
    c.detach(3)
    l2 = c.attach(3, MockGateway())
    assert l2.tx_epoch == e1 + 1


@pytest.fixture
def paired(monkeypatch):
    ctrl, vault, dm = _ctrl()
    monkeypatch.setattr(access_gate, "vault_session", lambda: nullcontext(vault))
    gateway = MockGateway()
    gateway.connect()
    dm.attach_connection(Device(port=gateway.port, name="relay"), gateway, owner="panel")
    peer = Sensor(1)
    node_provision.enroll_node(1, peer)
    host = ctrl.attach_via_port(1, gateway.port)
    return ctrl, gateway, peer, host


def _answer(ctrl, gateway, peer):
    ctrl.request_status(peer.node_id)
    request = peer.receive(gateway.sent[-1])
    assert request.startswith(b"status? ")
    return b"status " + request[8:-1] + b" ok\n"


def test_only_exact_fresh_status_reply_proves_the_link(paired):
    ctrl, gateway, peer, host = paired
    heard = []
    host.on_line(heard.append)
    gateway.deliver(peer.reply(b"online"))
    assert heard == ["online"] and not host.verified
    for before, after in ((b"name: ", b""), (b"", b"name"), (b"name\n", b"name")):
        expected = _answer(ctrl, gateway, peer)
        gateway.deliver(peer.reply(before + expected + after))
        assert not host.verified
    old = _answer(ctrl, gateway, peer)
    current = _answer(ctrl, gateway, peer)
    gateway.deliver(peer.reply(old))
    assert not host.verified
    gateway.deliver(peer.reply(current))
    assert not host.verified
    expected = _answer(ctrl, gateway, peer)
    heard.clear()
    gateway.deliver(peer.reply(expected))
    assert host.verified and not heard
    gateway.deliver(peer.reply(expected))
    assert not host.verified


def test_wrong_peer_or_version_revokes_proof(paired):
    ctrl, gateway, peer, host = paired
    other = Sensor(2)
    node_provision.enroll_node(2, other)
    for wrong in (lambda body: peer.reply(body, node_id=2), other.reply,
                  lambda body: other.reply(body, node_id=1),
                  lambda body: peer.reply(body, version=2)):
        body = _answer(ctrl, gateway, peer)
        gateway.deliver(peer.reply(body))
        assert host.verified
        gateway.deliver(wrong(body))
        assert not host.verified and host.authenticated_at is None


def test_replay_preserves_proof_and_cannot_answer_a_new_request(paired, caplog):
    ctrl, gateway, peer, host = paired
    heard = []
    host.on_line(heard.append)
    reply = peer.reply(_answer(ctrl, gateway, peer))
    gateway.deliver(reply)
    proof = host.authenticated_at
    head = host.rx_epoch, host.rx_highest
    assert host.verified and proof is not None

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="src.core.node_link"):
        for _ in range(4):
            gateway.deliver(reply)
    assert host.verified and host.authenticated_at == proof
    assert (host.rx_epoch, host.rx_highest) == head
    assert not heard
    assert [r.message for r in caplog.records if r.name == "src.core.node_link"] == [
        f"NodeLink node:1 rejected a replayed or stale frame (total {n})" for n in (1, 2, 4)]
    assert reply not in caplog.text

    current = peer.reply(_answer(ctrl, gateway, peer))
    gateway.deliver(reply)
    assert not host.verified and host.authenticated_at == proof
    gateway.deliver(current)
    assert host.verified and not heard


def test_reconnect_cancels_inflight_and_verified_status(paired):
    ctrl, gateway, peer, host = paired
    gateway.deliver(peer.reply(_answer(ctrl, gateway, peer)))
    assert host.verified
    gateway.disconnect()
    assert not host.verified and not ctrl.list_rows()[0]["connected"]
    with pytest.raises(ValueError):
        ctrl.request_status(1)
    gateway.connect()
    assert not host.verified
    late = peer.reply(_answer(ctrl, gateway, peer))
    gateway.disconnect()
    gateway.connect()
    gateway.deliver(late)
    assert not host.verified and host.authenticated_at is None
    gateway.deliver(peer.reply(_answer(ctrl, gateway, peer)))
    assert host.verified
    ctrl.detach(1)
    assert not host.verified and host.authenticated_at is None


def test_status_uses_guarded_send_and_cancels_refused_request(paired, monkeypatch):
    ctrl, gateway, peer, host = paired
    gateway.deliver(peer.reply(_answer(ctrl, gateway, peer)))
    assert host.verified

    def refuse(port, conn, payload, *, origin):
        assert port == host.port and conn is host and origin is Origin.PERSON
        raise SendRefused("unavailable")

    monkeypatch.setattr(ctrl._dm, "send_bytes", refuse)
    with pytest.raises(SendRefused):
        ctrl.request_status(1)
    assert not host.verified and len(gateway.sent) == 1


def test_status_needs_pairing_and_the_original_idle_gateway(paired):
    ctrl, gateway, peer, host = paired
    ctrl.provision(2)
    ctrl.attach_via_port(2, gateway.port)
    with pytest.raises(ValueError, match="Pair"):
        ctrl.request_status(2)
    with pytest.raises(SendRefused):
        ctrl.request_status(1, busy=lambda port: port == gateway.port)
    assert not gateway.sent
    gateway.deliver(peer.reply(_answer(ctrl, gateway, peer)))
    assert host.verified
    replacement = MockGateway(gateway.port)
    replacement.connect()
    ctrl._dm.attach_connection(Device(port=gateway.port, name="other"), replacement)
    assert not ctrl.list_rows()[0]["verified"]
    with pytest.raises(ValueError, match="gateway changed"):
        ctrl.request_status(1)
    assert not host.verified and not replacement.sent and len(gateway.sent) == 1


def test_shared_relay_keeps_proof_and_ownership_separate(paired):
    ctrl, gateway, first, host = paired
    second = Sensor(2)
    node_provision.enroll_node(2, second)
    sibling = ctrl.attach_via_port(2, gateway.port)
    ctrl._dm.close_connection(gateway.port, owner="panel")
    a = first.reply(_answer(ctrl, gateway, first))
    b = second.reply(_answer(ctrl, gateway, second))
    gateway.deliver(b)
    gateway.deliver(a)
    assert host.verified and sibling.verified
    proofs = host.authenticated_at, sibling.authenticated_at
    gateway.deliver(a)
    assert host.verified and sibling.verified
    assert (host.authenticated_at, sibling.authenticated_at) == proofs
    assert ctrl.detach(1)
    assert gateway.is_connected and sibling.verified
    assert host._on_gateway_line not in gateway._line_cbs
    assert host._emit_state not in gateway._state_cbs
    gateway.deliver(second.reply(_answer(ctrl, gateway, second)))
    assert ctrl.list_rows()[1]["verified"]
    assert ctrl.detach(2) and not gateway.is_connected


def test_list_rows_reads_live_link_port(monkeypatch):
    c, v, dm = _ctrl()
    c.provision(5, role="host")
    gw = MockGateway()
    c.attach(5, gw, port="custom:5")
    gw.connect()
    row = c.list_rows()[0]
    assert row["port"] == "custom:5" and row["attached"] is True and row["connected"] is True


WHY_TODAY = (
    "Wireless nodes cannot be used yet. The app cannot put a key into a node, and the node "
    "firmware in firmware/node does not use the keys the app uses, so no message gets through."
)


def _vault_never_read():
    raise AssertionError("readiness must not read the vault")


def test_readiness_says_wireless_nodes_cannot_be_used_yet():
    ctrl = NodesController(DeviceManager(), vault_getter=_vault_never_read)
    assert ctrl.readiness() == {"usable": False, "why": WHY_TODAY}


def test_readiness_is_the_same_locked_or_unlocked():
    locked = NodesController(DeviceManager(), vault_getter=_locked)
    unlocked, _v, _dm = _ctrl()
    assert locked.readiness() == unlocked.readiness()


def test_readiness_sentence_is_built_from_the_reasons(monkeypatch):
    from src.core import nodes_controller as nc_mod
    ctrl, _v, _dm = _ctrl()
    key_only = (nc_mod.NO_KEY_WRITE,)
    firmware_only = (nc_mod.KEYS_DIFFER,)
    monkeypatch.setattr(nc_mod, "REASONS", key_only)
    assert ctrl.readiness() == {
        "usable": False,
        "why": "Wireless nodes cannot be used yet. The app cannot put a key into a node.",
    }
    monkeypatch.setattr(nc_mod, "REASONS", firmware_only)
    assert ctrl.readiness() == {
        "usable": False,
        "why": "Wireless nodes cannot be used yet. The node firmware in firmware/node does not use "
               "the keys the app uses, so no message gets through.",
    }
    monkeypatch.setattr(nc_mod, "REASONS", ())
    assert ctrl.readiness() == {
        "usable": False,
        "why": "Wireless nodes have not been tried on a board yet.",
    }
