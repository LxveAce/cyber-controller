"""Exercise the desktop enrollment boundary without a device or a real vault."""
from __future__ import annotations

import base64
import logging
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidTag

from src.core import node_provision as nodes
from src.core.nodes_controller import NodesController
from src.security import access_gate
from tests.node_peer import Sensor


class Vault(dict):
    fail = None

    def set(self, name, value):
        if self.fail == "before":
            raise OSError
        self[name] = value
        if self.fail == "after":
            self.fail = None
            raise OSError


class Gateway:
    def __init__(self):
        self.callbacks = []
        self.sent = []

    def on_line(self, callback):
        self.callbacks.append(callback)

    def remove_line_callback(self, callback):
        if callback in self.callbacks:
            self.callbacks.remove(callback)

    def write(self, line):
        self.sent.append(line)

    def deliver(self, line):
        for callback in self.callbacks.copy():
            callback(line)


@pytest.fixture
def vault(monkeypatch, tmp_path):
    store = Vault()
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    monkeypatch.setattr(access_gate, "vault_session", lambda: nullcontext(store))
    return store


def test_enroll_empty_sensor_and_exchange_authenticated_frames(vault, caplog):
    caplog.set_level(logging.DEBUG)
    peer = Sensor(7)
    assert not peer.enrolled
    assert nodes.list_nodes(vault) == []
    summary = nodes.enroll_node(7, peer, label="ridge")
    assert summary == {
        "node_id": 7, "label": "ridge", "role": "host", "tx_epoch": 0, "rx_epoch": None,
    }
    assert peer.enrolled
    gateway = Gateway()
    host = nodes.open_node_link(vault, 7, gateway)
    received = []
    host.on_line(received.append)
    host.write("temperature")
    request = gateway.sent[-1]
    assert peer.receive(request) == b"temperature\n"
    assert peer.receive(request) is None
    gateway.deliver(request)
    assert host.authenticated_at is None
    reply = peer.reply(b"19 C\n")
    assert peer.receive(reply) is None
    gateway.deliver(reply)
    assert received == ["19 C"]
    proof = host.authenticated_at
    assert proof is not None
    gateway.deliver(reply)
    assert received == ["19 C"]
    assert host.authenticated_at == proof
    assert not host.verified
    nodes.persist_rx_state(vault, 7, host)
    host.close()
    reopened = nodes.open_node_link(vault, 7, gateway)
    reopened.on_line(received.append)
    gateway.deliver(reply)
    assert reopened.authenticated_at is None
    reopened.write("again")
    assert peer.receive(gateway.sent[-1]) == b"again\n"
    gateway.deliver(peer.reply(b"20 C"))
    assert received == ["19 C", "20 C"]

    devices = SimpleNamespace(get_device=lambda port: None)
    rows = NodesController(devices, vault_getter=lambda: vault).list_rows()
    assert set(rows[0]) == {*summary, "connected", "attached", "port"}
    key = bytes.fromhex(vault["node_keys"]["7"]["key"])
    assert key not in peer.envelope
    public = repr((summary, rows, nodes.list_nodes(vault), gateway.sent, peer, caplog.text))
    for secret in (repr(key), key.hex(), base64.b64encode(key).decode()):
        assert secret not in public


def test_locked_vault_never_contacts_peer(vault, monkeypatch):
    peer = Sensor(7)
    monkeypatch.setattr(access_gate, "vault_session", lambda: nullcontext(None))
    for rotate in (False, True):
        with pytest.raises(nodes.VaultLockedError):
            nodes.enroll_node(7, peer, rotate=rotate)
    assert peer.offers == 0
    assert not vault


def test_mismatched_identity_never_receives_a_key(vault):
    other = Sensor(8)
    with pytest.raises(nodes.NodeProvisionError):
        nodes.enroll_node(7, other)
    assert not other.envelope
    assert not vault


@pytest.mark.parametrize("header", [{"node_id": 8}, {"version": 2}])
def test_authentic_but_misdirected_reply_does_not_advance_window(vault, header):
    peer = Sensor(7)
    nodes.enroll_node(7, peer)
    gateway = Gateway()
    host = nodes.open_node_link(vault, 7, gateway)
    lines = []
    host.on_line(lines.append)
    gateway.deliver(peer.reply(b"wrong", **header))
    assert host.authenticated_at is None
    assert host.rx_highest == -1
    gateway.deliver(peer.reply(b"right"))
    assert lines == ["right"]


def test_rotation_rejects_retired_traffic_and_stale_link(vault):
    peer = Sensor(7)
    nodes.enroll_node(7, peer, label="ridge")
    gateway = Gateway()
    old = nodes.open_node_link(vault, 7, gateway)
    lines = []
    old.on_line(lines.append)
    gateway.deliver(peer.reply(b"first"))
    old.write("old")
    late = peer.reply(b"late")
    summary = nodes.enroll_node(7, peer, rotate=True)
    assert summary["label"] == "ridge"
    assert summary["tx_epoch"] == 0
    assert summary["rx_epoch"] is None
    assert old.authenticated_at is None
    with pytest.raises(RuntimeError):
        old.write("retired")
    nodes.persist_rx_state(vault, 7, old)
    new = nodes.open_node_link(vault, 7, gateway)
    new.on_line(lines.append)
    assert peer.receive(gateway.sent[-1]) is None
    gateway.deliver(late)
    assert new.authenticated_at is None
    assert lines == ["first"]
    new.write("new")
    assert peer.receive(gateway.sent[-1]) == b"new\n"
    gateway.deliver(peer.reply(b"second"))
    assert lines == ["first", "second"]
    with pytest.raises(nodes.NodeProvisionError):
        nodes.rotate_key(vault, 7)
    with pytest.raises(nodes.NodeProvisionError):
        nodes.provision_node(vault, 7, overwrite=True)


@pytest.mark.parametrize("fault", ["tamper", "receipt", "disconnect", "before", "after", "exit"])
def test_interrupted_rotation_keeps_both_keys_and_cursors(vault, fault, monkeypatch, caplog):
    peer = Sensor(7)
    nodes.enroll_node(7, peer)
    gateway = Gateway()
    host = nodes.open_node_link(vault, 7, gateway)
    host.write("first")
    assert peer.receive(gateway.sent[-1]) == b"first\n"
    first = peer.reply(b"one")
    gateway.deliver(first)
    nodes.persist_rx_state(vault, 7, host)
    previous = vault["node_keys"]["7"].copy()
    install = peer.install

    @contextmanager
    def interrupt(envelope):
        if fault == "tamper":
            envelope = envelope[:-1] + bytes([envelope[-1] ^ 1])
        with install(envelope) as receipt:
            if fault == "disconnect":
                raise OSError(previous["key"])
            yield bytes(len(receipt)) if fault == "receipt" else receipt
            if fault == "exit":
                raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(peer, "install", interrupt)
        patch.setattr(vault, "fail", fault)
        with pytest.raises(nodes.NodeProvisionError) as exc:
            nodes.enroll_node(7, peer, rotate=True)
    assert previous["key"] not in str(exc.value) + caplog.text
    assert vault["node_keys"]["7"] == previous
    assert peer.receive(gateway.sent[-1]) is None
    assert host.authenticated_at is not None
    host.close()
    resumed = nodes.open_node_link(vault, 7, gateway)
    assert resumed.tx_epoch == 1
    resumed.write("resume")
    assert peer.receive(gateway.sent[-1]) == b"resume\n"
    lines = []
    resumed.on_line(lines.append)
    gateway.deliver(first)
    gateway.deliver(peer.reply(b"two"))
    assert lines == ["two"]
    nodes.enroll_node(7, peer, rotate=True)


def test_offer_is_single_use_and_rotation_requires_the_prior_pair(vault, monkeypatch):
    peer = Sensor(7)
    nodes.enroll_node(7, peer)
    with pytest.raises(ValueError), peer.install(peer.envelope):
        pytest.fail("reused offer")
    with pytest.raises(nodes.NodeExistsError):
        nodes.enroll_node(7, peer)
    other = Sensor(7)
    with pytest.raises(nodes.NodeProvisionError):
        nodes.enroll_node(7, other, rotate=True)
    assert not other.enrolled
    with monkeypatch.context() as patch:
        patch.setattr(access_gate, "vault_session", lambda: nullcontext(Vault()))
        nodes.enroll_node(7, other)
    with pytest.raises(nodes.NodeProvisionError):
        nodes.enroll_node(7, other, rotate=True)
    nodes.enroll_node(7, peer, rotate=True)
    previous = peer.envelope
    peer.offer()
    with pytest.raises(InvalidTag), peer.install(previous):
        pytest.fail("replayed rotation")


def test_failed_first_save_leaves_empty_sensor_and_allows_retry(vault):
    peer = Sensor(7)
    vault.fail = "after"
    with pytest.raises(nodes.NodeProvisionError):
        nodes.enroll_node(7, peer)
    assert not peer.enrolled
    assert nodes.list_nodes(vault) == []
    nodes.enroll_node(7, peer)
    assert peer.enrolled
