"""The computer's serial ports through the signed-in workspace and the older settings routes."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.models.device import Device
from src.ui.web import gate_api
from src.ui.web.app import create_app
from src.ui.web.workspace.kit import providers
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_dispatch import COMMANDS, bootstrap
from tests.workspace.test_wire_appearance import STATE, workspace

PAGE = "/work/settings/preferences"
COMMAND = "machine.ports"


def unexpected(*args, **kwargs):
    pytest.fail("A port listing tried to connect, transfer data, flash or write settings")


@contextmanager
def computer(root):
    def guarded(devices, engine, *args, **kwargs):
        engine.flash.side_effect = engine.flash_outcome.side_effect = unexpected
        return create_app(devices, engine, *args, **kwargs)

    with (patch("tests.workspace.test_dispatch.create_app", guarded),
          workspace(root) as (app, client, _)):
        field = app.extensions["cc_field"]
        scan = Mock(return_value=[])
        with (
            patch.object(field.device_manager, "scan_ports", scan),
            patch.object(field.device_manager, "open_connection", unexpected),
            patch("serial.Serial.open", unexpected),
            patch("src.core.flash_core.download_to", unexpected),
            patch("src.core.self_update.download_asset", unexpected),
            patch("src.core.update_checker.fetch_releases_bounded", unexpected),
            patch.object(settings, "patch_settings", unexpected),
            patch.object(settings, "save_settings", unexpected),
        ):
            yield client, field, scan


@pytest.fixture
def machine(tmp_path):
    with computer(tmp_path) as (client, field, scan):
        yield Bench(client, "preferences"), field, scan


def test_only_a_press_scans_and_only_public_port_details_are_shown(machine):
    bench, _, scan = machine
    item = next(row for row in bench.snapshot()["commands"] if row["id"] == COMMAND)
    assert item["roles"] == ["operator"] and item["prerequisites"] == []
    assert item["context"] == ["document"] and item["dangerClass"] == ["READ"]
    assert item["menuPath"] == ["Tools", "Settings", "This computer", "Refresh ports"]
    panel, = [p for p in bench.description()["panels"] if p["name"] == "machine"]
    assert panel["title"] == "This computer"
    assert [(entry["id"], entry["load"]) for entry in panel["commands"]] == [(COMMAND, "press")]
    scan.assert_not_called()
    scan.return_value = [
        Device("COM10", description="x" * 70),
        Device("COM9", description="USB\nboard\0", serial_number="private"),
        Device("COM9", description="Duplicate"),
        Device("/dev/ttyUSB0", description="Adapter"),
        *(Device(port) for port in ("", " COM2", "COM3 ", "C\nOM4", "a" * 65)),
    ]
    reply = bench.send(COMMAND, confirm=False)
    assert reply.state == "done" and not reply.review
    assert reply.result == dict(state="listed", message="3 ports found.", rows=[
        dict(id="/dev/ttyUSB0", port="/dev/ttyUSB0", name="Adapter"),
        dict(id="COM9", port="COM9", name="USB board"),
        dict(id="COM10", port="COM10", name="x" * 64),
    ])
    scan.assert_called_once_with()


def test_failure_is_not_an_empty_scan_and_the_next_press_scans_again(machine):
    bench, _, scan = machine
    scan.side_effect = [OSError("private"), [], [Device("COM4", description="USB")]]
    assert bench.send(COMMAND).result == dict(
        state="failed", message="The ports could not be read.", rows=[])
    assert bench.send(COMMAND).result == dict(
        state="empty", message="No serial port is plugged in.", rows=[])
    assert bench.send(COMMAND).result["message"] == "1 port found."
    assert scan.call_count == 3


def test_older_save_and_live_list_keep_their_failure_answers(machine):
    bench, _, scan = machine
    scan.side_effect = [OSError(), OSError(), [], [Device("COM9"), Device("COM10")]]

    def save():
        return bench.client.post("/api/settings", headers={"X-CSRF-Token": bench.csrf},
                                 json={"serial": {"default_port": "COM9"}})

    failed = save()
    assert failed.status_code == 503 and failed.json == {
        "ok": False, "errors": ["serial.default_port"],
        "error": "Could not check serial ports. Refresh ports and try again."}
    live = "/api/devices?ports=live"
    assert bench.client.get(live).status_code == 503
    assert save().status_code == 400
    assert bench.client.get(live).json == [{"port": "COM10"}, {"port": "COM9"}]
    assert scan.call_count == 4


@pytest.mark.parametrize("case", ["viewer", "forwarded", "network", "missing csrf"])
def test_denied_requests_never_scan(machine, case, monkeypatch):
    bench, field, scan = machine
    snapshot = bench.snapshot()
    assert COMMAND in {item["id"] for item in snapshot["commands"]}
    headers = {"X-CSRF-Token": bench.csrf}
    if case == "viewer":
        monkeypatch.setattr(gate_api, "state", lambda: {"locked": True})
    elif case == "network":
        monkeypatch.setattr(field, "local_only", False)
    elif case == "forwarded":
        headers["X-Forwarded-For"] = "192.0.2.1"
    else:
        headers.clear()
    if case != "missing csrf":
        current = bench.client.get(COMMANDS, headers=headers).json
        assert COMMAND not in {item["id"] for item in current["commands"]}
    event = dict(id=COMMAND, documentId=bench.document, revision=bench.boot["revision"],
                 registryRevision=snapshot["revision"], request={})
    denied = bench.client.post(INVOKE, json=event, headers=headers)
    assert denied.status_code == 403
    scan.assert_not_called()


@pytest.mark.parametrize("column", [False, True], ids=["installed", "authorized-column"])
def test_saved_equipment_pane_keeps_theme_and_layout(tmp_path, monkeypatch, column):
    authorize = providers.FieldDocuments.authorize

    def with_column(self, page, refs):
        return (page == "preferences" and refs == {"column": "port"}) or authorize(self, page, refs)

    layout = {"dockHeight": 180}
    if column:
        # The installed provider has no authorized column references on Preferences.
        monkeypatch.setattr(providers.FieldDocuments, "authorize", with_column)
        layout["columns"] = [dict(id="port", width=144, pinned=True, hidden=False)]
    with workspace(tmp_path) as (_, client, headers):
        state = client.get(STATE).json["state"]
        state.update(page="preferences", selection={"pane": "equipment"}, theme="light",
                     layouts={"preferences": layout})
        saved = client.put(STATE, headers=headers, json=dict(version=1, revision=0, state=state))
        assert saved.status_code == 200
        _, opened, _ = bootstrap(client, PAGE + "?pane=equipment")
        assert opened["scope"] == "equipment"
        assert opened["display"]["theme"] == "light"
        assert opened["display"]["layouts"] == state["layouts"]
        assert client.get(STATE).json["state"] == state


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    with TemporaryDirectory() as folder, computer(Path(folder)) as (client, _, scan):
        for line in sys.stdin:
            request = json.loads(line)
            if "tell" in request:
                scan.return_value = [Device(port, description="USB adapter") for port in request["tell"]]
                answer = scan.call_count
            else:
                answer = respond(client, request)
            print(json.dumps(answer), flush=True)
