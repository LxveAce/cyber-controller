"""Exercise the installed Firmware extension with the signed-in desktop client."""

import hashlib
import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.device_manager import DeviceManager
from src.core.toolkit import board_match, skid_release
from src.core.toolkit.board_match import BoardManifest, ProcessorImage, match_board
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.workspace.kit.dispatch import redact
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/firmware"
COMMAND = "firmware.boardFit"
CATALOGUE = dict(source="catalogue", reference="", candidate="", releaseUrl="")
WITHHELD = {"path", "gui_path", "configured_path_missing", "next_step"}


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        manager = DeviceManager()
        manager._devices = {"USB-A": Device("USB-A", firmware="sample", connected=False)}
        flash = MagicMock()
        for write in (flash.flash, flash.flash_outcome, flash.flash_file_outcome, flash.flash_sd_image):
            write.side_effect = AssertionError("Unexpected write")
            blocked.append(write)
        with redirect_stderr(StringIO()):
            app, _ = create_app(manager, flash, MagicMock(), MagicMock(), desktop_token="one-use",
                                host_shell_loopback=True, field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        calls = stack.enter_context(patch.object(board_match, "match_board", wraps=match_board))
        yield SimpleNamespace(client=client, headers=headers, calls=calls, manager=manager, app=app)
    for operation in blocked:
        operation.assert_not_called()


def event(desk, data):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    assert not boot["capabilities"].get("fixture")
    commands = {item["id"]: item for item in snapshot["commands"]}
    assert "firmware.catalog" not in commands and "firmware.flash" not in commands
    assert COMMAND not in snapshot["disabled"]
    item = commands[COMMAND]
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=data)


def submit(desk, message, **changes):
    return desk.client.post(INVOKE, json=message | changes, headers=desk.headers)


def manifest():
    main = ProcessorImage.from_bytes("main", "chip-a", "display", "1.0", b"sample screen")
    radio = ProcessorImage.from_bytes("radio", "chip-b", "receiver", "2.0", b"sample radio")
    return BoardManifest("board-a", "A", "panel-1", (main, radio))


def comparison():
    text = json.dumps(asdict(manifest()))
    return dict(source="manifests", reference=text, candidate=text, releaseUrl="")


def evidence(report):
    return dict(verdict=report.verdict, clock_consistent=report.clock_consistent,
                checks=[dict(asdict(row), state=row.state) for row in report.checks],
                reported_versions=[dict(asdict(row), state=row.state)
                                   for row in report.reported_versions])


def test_local_catalogue_preserves_reasons_and_withholds_tool_locations():
    with desktop() as desk:
        result = submit(desk, event(desk, CATALOGUE)).json["result"]
        listing = desk.client.get("/api/firmware-list").json
        assert listing["rows"] and result["catalogue"] == redact(listing, WITHHELD)
        assert "[withheld]" in json.dumps(result["catalogue"])
        coverage = desk.client.get("/api/firmware-files?coverage=1").json["coverage"]
        assert coverage and result["coverage"] == coverage
        assert all(row["reason"] for row in coverage if row["status"] != "Verified offline")
        desk.calls.assert_not_called()


def test_two_processor_evidence_and_missing_values_are_independent():
    with desktop() as desk:
        data = comparison()
        message = event(desk, data)
        same = submit(desk, message).json["result"]
        assert same == dict(evidence(match_board(manifest(), manifest())), release=same["release"])
        assert same["verdict"] == "manifest_match" and same["release"]["unavailable"]
        candidate = json.loads(data["candidate"])
        candidate["revision"] = "B"
        candidate["images"][0]["chip"] = "chip-c"
        candidate["images"][1]["sha256"] = hashlib.sha256(b"changed").hexdigest()
        data["candidate"] = json.dumps(candidate)
        changed = submit(desk, message).json["result"]
        assert changed["verdict"] == "conflict"
        assert {row["field"] for row in changed["checks"] if row["state"] == "conflict"} == {
            "revision", "main.chip", "radio.sha256"}
        partial = dict(data, source="dragon", candidate="{}")
        missing = submit(desk, message, request=partial).json["result"]
        assert missing["verdict"] == "incomplete"
        assert "Dragon Detector" in missing["release"]["unavailable"]
        assert desk.calls.call_count == 3
        assert submit(desk, message, id="firmware.flash", request={}).status_code == 403


def skid_example():
    version = "2.1.0"
    profile = skid_release.skid_release_profile("esp32c3", "xiao_c3", version)
    image = ProcessorImage("main", "esp32c3", profile["id"], version,
                           profile["firmware_sha256"][version])
    board = BoardManifest("xiao_c3", "A", profile["boards"][0]["matrix"], (image,))
    return board, profile["firmware_urls"][version], profile


def test_published_release_requires_both_pins_even_if_the_manifests_agree():
    with desktop() as desk:
        board, published_url, profile = skid_example()
        text = json.dumps(asdict(board))
        data = dict(source="skid", reference=text, candidate=text, releaseUrl=published_url)
        message = event(desk, data)
        assert submit(desk, message).json["result"]["release"] == {"profile": profile}
        for url in ("", "https://example.invalid/another"):
            result = submit(desk, message, request=dict(data, releaseUrl=url)).json["result"]
            assert "URL" in result["release"]["unavailable"]
        for digest in (None, hashlib.sha256(b"other").hexdigest()):
            changed = asdict(board)
            changed["images"][0]["sha256"] = digest
            data["reference"] = data["candidate"] = json.dumps(changed)
            result = submit(desk, message).json["result"]
            assert result["verdict"] == ("incomplete" if digest is None else "manifest_match")
            assert "SHA-256" in result["release"]["unavailable"]


def test_denied_and_stale_requests_do_not_reach_the_engine():
    with desktop() as desk:
        message = event(desk, comparison())
        assert desk.app.test_client().post(INVOKE, json=message).status_code == 401
        assert desk.client.post(INVOKE, json=message).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.5"}
        assert desk.client.post(INVOKE, headers=remote, json=message).status_code == 403
        assert submit(desk, message, documentId="expired").status_code == 409
        assert submit(desk, message, revision=message["revision"] + 1).status_code == 409
        assert submit(desk, message, registryRevision="expired").status_code == 409
        # The firmware page does not count the app's connection; a board that arrives counts.
        desk.manager._devices["USB-B"] = Device("USB-B", firmware="sample")
        assert submit(desk, message).status_code == 409
        desk.calls.assert_not_called()


def test_unknown_operations_or_malformed_evidence_never_select_an_engine():
    with desktop() as desk:
        message = event(desk, comparison())
        for changes in [dict(source="flash"), dict(candidate='{"revision":"A","revision":"B"}'),
                        dict(candidate='{"images":[{"processor":"main","sha256":"bad"}]}'),
                        dict(reference='{"path":"file"}'), dict(source="catalogue"),
                        dict(candidate='{"images":[{"processor":"other"}]}')]:
            assert submit(desk, message, request=comparison() | changes).status_code == 400
        desk.calls.assert_not_called()


def browser_request(desk, message):
    if message.get("published"):
        board, url, profile = skid_example()
        return dict(board=asdict(board), url=url, profile=profile)
    if message.get("changeSelection"):
        # A board arrives. The firmware page does not count the app's connection.
        desk.manager._devices["USB-B"] = Device("USB-B", firmware="sample")
        return {}
    path = message["path"]
    assert path.startswith("/work/assets/") or path in {
        PAGE, COMMANDS, INVOKE, "/api/work/describe?page=firmware"}
    if path == INVOKE:
        response = desk.client.post(path, data=message["body"], headers=message["headers"])
    else:
        response = desk.client.get(path, headers=message["headers"])
    with response:
        result = dict(status=response.status_code, contentType=response.content_type,
                      body=response.get_data(as_text=True))
        if path == INVOKE:
            result["calls"] = desk.calls.call_count
            if response.status_code == 200 and "checks" in response.json["result"]:
                result["engine"] = evidence(match_board(*desk.calls.call_args.args))
        return result


if __name__ == "__main__":
    with desktop() as desk:
        for line in sys.stdin:
            print(json.dumps(browser_request(desk, json.loads(line))), flush=True)
