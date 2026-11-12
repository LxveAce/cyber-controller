"""Both Socket.IO clients stay on long-polling.

The server runs in threading mode, where a WebSocket upgrade does not hold: the connection goes
quiet right after the handshake and flash progress or serial output never arrives. The workspace
script pins the transport. The older pages share one client in their base template and must pin
the same options. Source text only, nothing is served.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_WEB = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"


@pytest.mark.parametrize("source", ["static/reform.js", "templates/base.html"])
def test_socket_client_pins_the_polling_transport(source):
    text = (_WEB / source).read_text(encoding="utf-8")
    (options,) = re.findall(r"\bio\((\{.*?\})\);", text)
    assert 'transports: ["polling"], upgrade: false' in options
