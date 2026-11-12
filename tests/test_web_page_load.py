"""Opening the workspace does no hidden work on the host: no socket connect, no child process.

The page is the HTML plus the reads its script issues while loading. The reads come from the real
script, run under Node by ``_reform_load_harness.js``, and are replayed here against the real
server with ``socket`` and ``subprocess`` refusing to work.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app

_HARNESS = Path(__file__).parent / "_reform_load_harness.js"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
    return client


@pytest.fixture
def host_work(monkeypatch):
    """Record, and refuse, every socket connect and child process from here on."""
    seen = []

    def connect(_sock, address, *_args):
        seen.append(("socket connect", address))
        raise OSError("refused by the test")

    def popen(_self, args, *_args, **_kwargs):
        seen.append(("process", args))
        raise OSError("refused by the test")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect)
    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    return seen


def _script_load_requests():
    node = shutil.which("node") or next(
        (p for p in (r"C:\nvm4w\nodejs\node.exe", "/c/nvm4w/nodejs/node.exe") if os.path.exists(p)), None)
    if not node:
        pytest.skip("node is not available to run the workspace script")
    done = subprocess.run([node, str(_HARNESS)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def test_rendering_the_workspace_page_does_no_host_work(client, host_work):
    assert client.get("/reform").status_code == 200
    assert host_work == []


def test_loading_the_workspace_does_no_host_work(client):
    requests = _script_load_requests()        # before the patches: this starts node
    assert requests, "the script reads at least the OS image catalogue while loading"
    seen = []

    def connect(_sock, address, *_args):
        seen.append(("socket connect", address))
        raise OSError("refused by the test")

    def popen(_self, args, *_args, **_kwargs):
        seen.append(("process", args))
        raise OSError("refused by the test")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket.socket, "connect_ex", connect)
        patch.setattr(subprocess.Popen, "__init__", popen)
        assert client.get("/reform").status_code == 200
        for url in requests:
            assert client.get(url).status_code == 200, url
    assert seen == [], f"loading the page reached the host: {seen}"
