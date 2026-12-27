"""Authenticated accessory reads with no socket, port or process access."""

import json
import sys
from base64 import b64encode
from contextlib import contextmanager, redirect_stderr
from dataclasses import asdict
from datetime import datetime
from io import StringIO
from unittest.mock import patch

from src.core import qflipper_tool
from src.core.device_manager import DeviceManager
from src.core.toolkit import board_sources, cell_review, expansion_cards, kalcard_board
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/accessories"
SAVED = "accessories.saved"
REFERENCE = "accessories.reference"


def blocked(*args, **kwargs):
    raise AssertionError("Unexpected external access")


@contextmanager
def offline():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch.object(DeviceManager, "open_connection", blocked),
        patch.object(DeviceManager, "send_text", blocked),
        patch.object(DeviceManager, "send_bytes", blocked),
        patch.object(qflipper_tool, "find_qflipper", return_value=qflipper_tool.QFlipperTools(
            "private/cli", None, "provisioned")),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        manager = app.extensions["cc_field"].device_manager
        manager.get_device("USB-A").runtime_capabilities = frozenset({"gps", "ble"})
        client, headers = sign_in(app)
        yield client, headers, manager


def event_for(client, command, request, headers=None):
    _, boot, _ = bootstrap(client, PAGE, headers=headers)
    snapshot = client.get(COMMANDS, headers=headers).get_json()
    assert "fixture" not in boot["capabilities"]
    assert [item["dangerClass"] for item in snapshot["commands"]
            if item["id"] == command] == [["READ"]]
    return dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=request)


def observation(level, start=0, version=2):
    rows = [
        {"report_version": version, "analyzers": [{"name": "cell"}]},
        {"packet_timestamp": f"2026-01-01T00:{start:02}:30Z", "subscriber": "private",
         "events": [{"event_type": level, "message": "withheld text"}]},
    ]
    data = "\n".join(map(json.dumps, rows)).encode()
    begin, end = (f"2026-01-01T00:{minute:02}:00Z" for minute in (start, start + 1))
    return (dict(start=begin, end=end, daemon_version="0.12.0", data=b64encode(data).decode()),
            cell_review.SavedReport(datetime.fromisoformat(begin), datetime.fromisoformat(end),
                                    "0.12.0", data))


def test_changed_observations_duplicate_gap_and_loss():
    with offline() as (client, headers, _):
        event = event_for(client, SAVED, {})
        for level in ("Low", "High"):
            items, reports = zip(observation(level), observation(level), observation("Medium", 3, 99))
            event["request"] = {"reports": json.dumps(items)}
            answer = client.post(INVOKE, json=event, headers=headers)
            assert answer.status_code == 200
            result = answer.json["result"]
            assert result == cell_review.summarize_reports(reports)
            assert result["warning_classes"][level] == sum(result["warning_classes"].values()) == 1
            assert result["timeline"][2]["kind"] == "gap"
            assert result["timeline"][3]["coverage_reasons"] == ["unsupported-report-version"]
            assert b"private" not in answer.data and b"withheld text" not in answer.data


def test_bad_input_and_untrusted_metadata():
    with offline() as (client, headers, _):
        event = event_for(client, SAVED, {})
        item, _ = observation("High", version={"untrusted": "private"})
        for invalid in ([], [dict(item, path="device")], [dict(item, data="!")],
                        [dict(item, end=item["start"])], [dict(item, end="2026-01-01")]):
            event["request"] = {"reports": json.dumps(invalid)}
            assert "error" in client.post(INVOKE, json=event, headers=headers).json["result"]
        event["request"] = {"reports": json.dumps([item])}
        result = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert result["timeline"][0]["report_version"] is None
        assert "private" not in json.dumps(result)


def test_refusal_precedes_engine():
    with offline() as (client, headers, _), patch.object(cell_review, "summarize_reports",
                                                       side_effect=blocked) as engine:
        request = {"reports": json.dumps([observation("High")[0]])}
        event = event_for(client, SAVED, request)
        assert client.post(INVOKE, json=event).status_code == 403
        extra = event | dict(request=dict(request, path="device"))
        assert client.post(INVOKE, json=extra, headers=headers).status_code == 409
        for _ in range(4):
            bootstrap(client, PAGE)
        assert client.post(INVOKE, json=event, headers=headers).status_code == 409
        remote = {"X-Forwarded-For": "192.0.2.10"}
        denied = event_for(client, SAVED, request, remote)
        assert client.post(INVOKE, json=denied, headers=headers | remote).status_code == 403
        engine.assert_not_called()


def test_exact_references_and_unknown_cards():
    with offline() as (client, headers, _):
        event = event_for(client, REFERENCE, {})

        def read(board, revision, card="", version=""):
            event["request"] = dict(board=board, revision=revision, accessory=card,
                                    accessoryRevision=version)
            return client.post(INVOKE, json=event, headers=headers).json["result"]

        for revision in ("K132", "K132-V11", "K132-V"):
            expected = board_sources.board_references("M5Stack", "Cardputer", revision)
            assert read("Cardputer", revision) == json.loads(json.dumps(asdict(expected)))
        for name, version in (("CardConverter", "1"), ("CardConverter", "2"), ("PALPack", "")):
            expected = expansion_cards.expansion_reference(name, "Cardputer-Adv", "K132-Adv", version)
            assert read("Cardputer-Adv", "K132-Adv", name, version) == json.loads(json.dumps(asdict(expected)))
        assert read("Cardputer-Adv", "K132", "PALPack")["card"] is None
        assert read("Cardputer-Adv", "K132-Adv", "Other")["mismatch"]
        for module in ("C6", "unknown"):
            assert read("KALCARD", module) == {"kalcard": kalcard_board.kalcard_reference(module)}


def test_registered_devices_only_and_no_tool_paths():
    with offline() as (client, headers, manager):
        event = event_for(client, "accessories.capabilities", {})
        result = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert result["devices"] == [
            dict(port="USB-A", connected=True, runtime_capabilities=["ble", "gps"]),
            dict(port="USB-B", connected=False, runtime_capabilities=[]),
        ]
        manager._devices = {}
        assert client.post(INVOKE, json=event, headers=headers).json["result"] == {"devices": []}
        event = event_for(client, "accessories.flipper.status", {})
        reply = client.post(INVOKE, json=event, headers=headers)
        assert reply.json["result"]["cli"] is True and b"private" not in reply.data


if __name__ == "__main__":
    # Headless browser requests cross stdin instead of opening a listening socket.
    with offline() as (client, _, _):
        for line in sys.stdin:
            request = json.loads(line)
            path = request["path"]
            assert (request["method"] == "GET" and (
                path in {PAGE, COMMANDS, "/api/work/describe?page=accessories"} or path.startswith("/work/assets/")
            )) or (request["method"] == "POST" and path == INVOKE)
            response = client.open(**request)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
