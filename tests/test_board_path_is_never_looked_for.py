"""A path a board names is the board's words, never a file of this computer.

Anything near a board can make it print a line, and the path in such a line can name a share
on a host: asking Windows whether that is a file signs the person in to that host. So the host
here is a made-up name, and every call that could reach it is a stand-in that counts the call
and never passes the path on.
"""
from __future__ import annotations

import builtins
import io
import json
import os
import subprocess

import pytest

pytest.importorskip("flask")

from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.target_ingest import TargetIngestor
from src.protocols.base import ParsedEvent
from src.ui.web.app import create_app

HOST = "no-such-host.invalid"
BOARD_PATH = "\\\\" + HOST + "\\share\\hs.pcap"
BSSID = "AA:BB:CC:DD:EE:FF"
TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _names_the_host(value) -> bool:
    if isinstance(value, (list, tuple)):
        return any(_names_the_host(item) for item in value)
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    return isinstance(value, str) and HOST in value.lower()


@pytest.fixture
def share_calls(monkeypatch):
    """Every call that could open a file or a share, each in place of the real one. A call that
    names the made-up host is counted and answered as for a file that is not there. Every other
    call goes to the real function."""
    calls: list[tuple[str, tuple]] = []

    def stand_in(name, real, answer):
        def call(*args, **kwargs):
            if _names_the_host(list(args) + list(kwargs.values())):
                calls.append((name, args))
                return answer()
            return real(*args, **kwargs)
        return call

    def not_there():
        raise FileNotFoundError(BOARD_PATH)

    for module, name in ((os.path, "isfile"), (os.path, "exists"), (os.path, "isdir"),
                         (os.path, "getsize")):
        monkeypatch.setattr(module, name, stand_in(f"os.path.{name}", getattr(module, name),
                                                   lambda: False))
    for module, name in ((os, "stat"), (os, "lstat"), (builtins, "open"), (io, "open"),
                         (subprocess, "Popen")):
        monkeypatch.setattr(module, name, stand_in(name, getattr(module, name), not_there))
    return calls


class _Board:
    """A protocol that reads each line as the event the test gave it."""

    def __init__(self, events: dict[str, ParsedEvent]) -> None:
        self._events = events

    def parse_line(self, line: str) -> ParsedEvent | None:
        return self._events.get(line)


class _Port:
    def __init__(self) -> None:
        self.port = "COM7"
        self._readers: list = []

    def on_line(self, reader) -> None:
        self._readers.append(reader)

    def feed(self, line: str) -> None:
        for reader in self._readers:
            reader(line)


def _ingested(store: CaptureStore, *lines: str) -> CaptureStore:
    """Feed the lines through the ingestor: a handshake line, and a line naming the share."""
    events = {
        "handshake": ParsedEvent(event_type="handshake_captured", data={"bssid": BSSID},
                                 raw="handshake"),
        "saved": ParsedEvent(event_type="pcap_saved", data={"path": BOARD_PATH},
                             raw="PCAP saved to " + BOARD_PATH),
    }
    port = _Port()
    TargetIngestor(TargetPool(EventBus()), captures=store).attach(port, _Board(events))
    for line in lines:
        port.feed(line)
    return store


#: After a handshake the board's path goes onto its record, and with none before it onto a
#: record of its own with no BSSID.
AFTER_A_HANDSHAKE, ON_ITS_OWN = ("handshake", "saved"), ("saved",)


def _client(store: CaptureStore):
    app, socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                               capture_store=store)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
        sess["user"] = "admin"
    return client, socketio


@pytest.mark.parametrize("lines", [AFTER_A_HANDSHAKE, ON_ITS_OWN],
                         ids=["after a handshake", "on its own"])
def test_a_capture_whose_board_named_a_share_is_listed_as_not_crackable(share_calls, lines):
    store = _ingested(CaptureStore(), *lines)
    assert [c.pcap_path for c in store.all()] == [BOARD_PATH]
    client, _socketio = _client(store)

    answer = client.get("/api/captures")

    assert answer.status_code == 200
    assert [row["crackable"] for row in answer.get_json()["captures"]] == [False]
    assert HOST not in json.dumps(answer.get_json())
    assert share_calls == []
