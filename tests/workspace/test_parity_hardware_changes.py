"""Exercise receiver discovery and diagnostics through the signed-in desktop."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import tool_process
from src.core.field.sdr import Receiver
from src.core.sdr import discovery, programs
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import HOME, blocked

COMMAND = "receivers.hardwareChanges"
FIRST = Receiver("rtlsdr:private-a", "rtlsdr", 0, "private-a", "RTLSDRBlog Blog V4", "",
                 "private-location", None, None, None, None)
SECOND = replace(FIRST, id="rtlsdr:private-b", serial="private-b", index=1, product="RTL-SDR")


@contextmanager
def desktop():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(discovery, "list_receivers", return_value=[FIRST, SECOND]) as devices,
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(programs, "find", return_value=SimpleNamespace(path="rtl_test")),
        patch.object(tool_process, "capture") as capture,
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        owner = ReceiverOwner()
        app.extensions["cc_field"]._services["receiver_owner"] = owner
        client, headers = sign_in(app)
        desk = SimpleNamespace(client=client, headers=headers, owner=owner, devices=devices,
                               capture=capture, output="")
        capture.side_effect = lambda argv, whole: SimpleNamespace(
            stdout=f"{argv[-1]}: Radio, SN: private-{'ab'[int(argv[-1])]}\n{desk.output}",
            stderr="", code=tool_process.TIMED_OUT, seen_gone=True)
        yield desk


def event(desk):
    _, boot, _ = bootstrap(desk.client, HOME)
    registry = desk.client.get(COMMANDS).json
    assert "fixture" not in boot["capabilities"] and COMMAND not in registry["disabled"]
    return dict(id=COMMAND, registryRevision=registry["revision"], documentId=boot["documentId"],
                revision=boot["revision"], request={"receiver": ""})


def read(desk, body, receiver="", status=200):
    response = desk.client.post(INVOKE, headers=desk.headers,
                                json=body | dict(request={"receiver": receiver}))
    assert response.status_code == status, response.json
    assert b"private-" not in response.data
    if status == 200:
        return response.json["result"]["devices"]
    assert response.json["refused"]


def test_inventory_follows_identity_across_reordering_and_disappearance():
    with desktop() as desk:
        body = event(desk)
        first, second = read(desk, body)
        assert first["key"] != second["key"] and first["check"] is None
        desk.devices.return_value = [replace(SECOND, index=0)]
        assert read(desk, body) == [second]
        desk.devices.return_value = [SECOND, FIRST]
        assert read(desk, body) == [second, first]
        desk.devices.side_effect = OSError("private-error")
        read(desk, body, status=503)
        desk.capture.assert_not_called()


@pytest.mark.parametrize(("output", "state"), [
    ("", "driver"), ("Failed to open", "open"), ("USB claim failed. Library error", "transfer"),
    ("RTL-SDR Blog V4 Detected", "silent"),
    ("RTL-SDR Blog V4 Detected\nReading samples", "samples"),
])
def test_driver_evidence_and_cached_check(output, state):
    with desktop() as desk:
        body = event(desk)
        first, second = read(desk, body)
        desk.output = output
        checked, other = read(desk, body, first["key"])
        assert checked["check"]["state"] == state and checked["check"]["at"] > 0
        assert other == second and read(desk, body) == [checked, other]
        desk.capture.assert_called_once_with(["rtl_test", "-d", "0"], whole=5)
        assert desk.owner.owner_of(FIRST.id) is None


def test_expired_missing_busy_ambiguous_and_foreign_requests_never_check_a_device():
    with desktop() as desk:
        body = event(desk)
        assert desk.client.post(INVOKE, json=body).status_code == 403
        foreign = desk.headers | {"Forwarded": "for=192.0.2.1"}
        assert desk.client.post(INVOKE, headers=foreign, json=body).status_code == 403
        read(desk, body, FIRST.id, 403)
        first, _ = read(desk, body)
        desk.devices.return_value = [SECOND]
        read(desk, body, first["key"], 409)
        desk.devices.return_value = [FIRST, FIRST]
        read(desk, body, first["key"], 409)
        desk.devices.return_value = [FIRST]
        claim = desk.owner.claim(FIRST.id, "recording")
        read(desk, body, first["key"], 409)
        assert desk.owner.owner_of(FIRST.id) == "recording" and not claim.cancel.is_set()
        for _ in range(4):
            bootstrap(desk.client)
        read(desk, body, status=409)
        desk.capture.assert_not_called()


def test_incomplete_inventory_and_an_index_cannot_identify_a_receiver():
    with desktop() as desk:
        body = event(desk)
        desk.devices.return_value = [replace(FIRST, id="rtlsdr:index0", serial="")]
        row, = read(desk, body)
        assert not row["stable"] and row["check"] is None
        read(desk, body, row["key"], 409)
        desk.devices.return_value = [
            replace(FIRST, id=f"rtlsdr:s{index}", serial=f"s{index}") for index in range(501)
        ]
        read(desk, body, status=409)
        desk.capture.assert_not_called()


def browser(desk):
    for line in sys.stdin:
        req = json.loads(line)
        path, headers = req["path"], req["headers"]
        if path == INVOKE:
            assert json.loads(req["body"])["id"] == COMMAND
            stage = req["stage"]
            desk.devices.return_value = {
                "empty": [], "gone": [SECOND], "one": [FIRST],
            }.get(stage, [FIRST, SECOND])
            desk.output = "RTL-SDR Blog V4 Detected\nReading samples" if stage == "fixed" else ""
            if stage == "expired":
                for _ in range(4):
                    bootstrap(desk.client)
            response = desk.client.post(INVOKE, headers=headers, data=req["body"])
            assert b"private-" not in response.data
        else:
            assert path in (HOME, COMMANDS) or path.startswith("/work/assets/")
            response = desk.client.get(path, headers=headers)
        with response:
            print(json.dumps(dict(status=response.status_code, body=response.get_data(as_text=True),
                                  contentType=response.content_type)), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), desktop() as session:
        browser(session)
