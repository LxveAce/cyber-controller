"""Exercise connection receipts through the signed-in dashboard routes."""

from unittest.mock import MagicMock

import pytest

from src.core.deadman_auth import GateWatch
from src.core.device_manager import PortState
from src.core.handshake import HandshakeResult
from tests.workspace.test_wire_ports import desktop


def change(desk, action):
    return desk.client.post("/api/" + action, json={"port": "COM9"}, headers=desk.headers)


def test_loss_while_listening_is_not_a_live_web_connection():
    with desktop() as desk:
        def drop(port):
            desk.manager.close_connection(port)

        desk.manager.listen = drop
        response = change(desk, "connect")
        assert desk.manager.get_connection("COM9") is None
        assert response.json["status"] == "disconnected"
        assert response.status_code == 409 and response.json["error"]
        assert response.json["ownership"] == "lost"
        assert response.json["connected"] is response.json["web_owned"] is False
        desk.manager.identify.assert_not_called()


@pytest.mark.parametrize("sent", [1, None, 0])
def test_lost_connect_reports_the_probe_in_the_legacy_error(sent):
    with desktop() as desk:
        def identify(port, **kwargs):
            desk.manager.close_connection(port)
            if sent is None:
                raise RuntimeError("write outcome unavailable")
            return HandshakeResult(health="stale", sent=sent, gated=True, stale=True)

        desk.manager.listen = MagicMock(return_value=PortState.UNKNOWN)
        desk.manager.identify.side_effect = identify
        response = change(desk, "connect")
        assert response.status_code == 409
        assert response.json["ownership"] == "lost" and not response.json["connected"]
        assert response.json["probe"]["sent"] == sent
        assert response.json["gate"] is None
        error = response.json["error"]
        if sent is None:
            assert "unknown whether an identification command was sent" in error
        elif sent:
            assert "An identification command was sent" in error
            assert "may count as a failed password attempt" in error
        else:
            assert "No identification command was sent" in error
            assert "failed password attempt" not in error


def test_disconnect_without_web_ownership_leaves_terminal_alone():
    with desktop() as desk:
        link = desk.manager.open_connection("COM9", baud=115200, owner="terminal")
        desk.manager.set_arrival_note("COM9", "Waiting for Terminal")
        response = change(desk, "disconnect")
        assert desk.manager.get_connection("COM9") is link
        assert desk.manager.arrival_note("COM9") == "Waiting for Terminal"
        assert response.json["status"] == "connected"
        assert response.status_code == 409 and response.json["error"]
        assert response.json["ownership"] == "unchanged"
        assert response.json["connected"] and not response.json["web_owned"]
        link.disconnect.assert_not_called()


def test_web_ownership_can_end_during_listening_while_terminal_stays_connected():
    with desktop() as desk:
        gate = GateWatch("COM9")
        gate.feed("suicide-gate: locked for 30s.")

        def release(port):
            assert desk.manager.add_connection_owner(port, "terminal")
            desk.manager.close_connection(port, owner="web")
            return PortState.GATED

        desk.manager.listen = release
        desk.manager.gate = MagicMock(return_value=gate)
        response = change(desk, "connect")
        assert response.status_code == 409 and response.json["error"]
        assert response.json["ownership"] == "lost"
        assert response.json["status"] == "connected"
        assert response.json["connected"] and not response.json["web_owned"]
        assert response.json["gate"]["notice"] == gate.notice
        assert response.json["state"] == "gated"


def test_releasing_web_can_leave_the_connection_open():
    with desktop() as desk:
        desk.manager.listen = MagicMock(return_value=None)
        first = change(desk, "connect")
        assert first.status_code == 200
        assert first.json["ownership"] == "acquired"
        assert first.json["connected"] and first.json["web_owned"]
        link = desk.manager.get_connection("COM9")
        desk.manager.open_connection.side_effect = None
        desk.manager.open_connection.return_value = link
        assert change(desk, "connect").json["ownership"] == "retained"
        assert desk.manager.add_connection_owner("COM9", "terminal")
        released = change(desk, "disconnect")
        assert released.status_code == 200
        assert released.json["ownership"] == "released"
        assert released.json["status"] == "connected"
        assert released.json["connected"] and not released.json["web_owned"]
        assert desk.manager.get_connection("COM9") is link
        link.disconnect.assert_not_called()
