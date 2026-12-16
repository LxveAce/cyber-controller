"""Exercise connection receipts through the signed-in dashboard routes."""

from unittest.mock import MagicMock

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
        def release(port):
            assert desk.manager.add_connection_owner(port, "terminal")
            desk.manager.close_connection(port, owner="web")

        desk.manager.listen = release
        response = change(desk, "connect")
        assert response.status_code == 409 and response.json["error"]
        assert response.json["ownership"] == "lost"
        assert response.json["status"] == "connected"
        assert response.json["connected"] and not response.json["web_owned"]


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
