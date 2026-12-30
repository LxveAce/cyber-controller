"""Every stop answers while another request holds the start lock for as long as its start takes."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from src.core.drive.store import SessionStore
from src.ui.web.field_wiring import FieldContext
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_dispatch import (
    COMMANDS,
    HOME,
    INVOKE,
    OfflineField,
    bootstrap,
    factory,
    sign_in,
)
from tests.workspace.test_drive_entry import document, draft
from tests.workspace.test_wire_drive_live import PAGE, opened


def while_a_start_goes_on(field, send):
    """What *send* gives while another thread is inside a start."""
    with ThreadPoolExecutor(max_workers=1) as pool, field.starting() as ready:
        assert ready
        return pool.submit(send).result(timeout=10)


def test_every_stop_answers_during_a_start(tmp_path):
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    stops = {item["id"]: item for item in
             book.registry.snapshot(Access("operator", "webview", {}))["commands"]
             if item["dangerClass"] == ["STOP"]}
    assert len(stops) > 20
    values = {"string": "example", "integer": 1, "boolean": False, "boolean?": False}
    waited = []
    with (patch.object(OfflineField, "service", FieldContext.service), factory() as app,
          patch("subprocess.Popen", side_effect=OSError("No process in this test."))):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_workspace_host"] = "webview"
        field = app.extensions["cc_field"]
        field._services["drive_store"] = SessionStore(tmp_path)
        field._attempted.add("drive_store")
        client, headers = sign_in(app)

        def answers(name, stop):
            free = stop()
            try:
                held = while_a_start_goes_on(field, stop)
            except TimeoutError:
                waited.append(name)
            else:
                assert held.status_code == free.status_code, (name, held.json)

        for name, item in stops.items():
            page = item["page"]
            panes = routes.PAGES[page][1].get("panes", {})
            pane = next((pane for pane, scope in panes.items() if scope == book.owners[name]), None)
            _, boot, _ = bootstrap(client, f"/work/{routes.PAGES[page][0]}/{page}"
                                   + (f"?pane={pane}" if pane else ""))
            event = dict(id=name, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=client.get(COMMANDS).json["revision"],
                         request={key: values[kind] for key, kind in item["requestSchema"].items()})
            answers(name, lambda event=event: client.post(INVOKE, headers=headers, json=event))
        answers("the older Stop listening",
                lambda: client.post("/api/lora/listen/stop", headers=headers, json={}))
    assert not waited


@pytest.mark.parametrize("command", ["drive.halt", "drive.finish", "inventory.driveStop"])
def test_a_recording_ends_during_another_start(tmp_path, command):
    with opened(tmp_path) as (client, headers, field, _):
        home = document(client, headers, HOME)
        data = draft(home, "USB-A")
        asked = home("inventory.driveStart", data).json["decision"]
        record = home("inventory.driveStart", data, asked).json["result"]["record"]
        send = home if command == "inventory.driveStop" else document(client, headers, PAGE)
        request = {} if command == "drive.halt" else {"record": record}

        ended = while_a_start_goes_on(field, lambda: send(command, request))

        assert ended.status_code == 200, ended.json
        assert not field.service("drive").running()
        assert field.service("drive_store").load(record).state == "stopped"
