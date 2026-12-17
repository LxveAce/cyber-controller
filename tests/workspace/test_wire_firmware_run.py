"""Devices / Firmware / Jobs starts board work through the workspace door into the app's own
flash, backup, restore and erase routes.

The flash engine is faked at its boundary, as the route tests fake it: each piece of work is
answered with a record and noted, and no tool starts, no port opens and nothing reaches a board.
"""

import io
import json
import sys
import threading
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core import backup, firmware_files, flash_core
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FlashEngine,
    FlashOutcome,
    RestoreOutcome,
)
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.workspace.handlers import wire_firmware_run as run
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/firmware?pane=jobs"
MARAUDER = "ESP32 Marauder"
STARTS = [run.BACKUP, run.ERASE, run.FLASH, run.UPDATE, run.FILE, run.RESTORE]


class Engine(FlashEngine):
    """Answers each piece of work with a record and notes what it was asked. *hold*, when set,
    keeps work running until it is released."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.asked = []
        self.hold = None

    def _note(self, work_id, *asked):
        # The port is held for the work as the engine holds it, so its Stop finds it.
        with self._port_guard(asked[1], asked[0], work_id):
            self.asked.append(asked)
            if self.hold is not None:
                self.hold.wait(5)

    def board(self, port, progress_callback=None, *, work_id=""):
        self.asked.append(("board", port))
        return flash_core.Board("esp32", 4)

    def flash_outcome(self, port, profile, progress_callback=None, *, work_id="",
                      pre_backup=False):
        self._note(work_id, "flash", port, profile.name, profile.variant, profile.flash_mode, pre_backup)
        return FlashOutcome(ok=True, wrote=True, verified=True)

    def backup_outcome(self, port, progress_callback=None, *, label="", baud=921600,
                       work_id=""):
        self._note(work_id, "backup", port)
        return BackupOutcome(ok=True, name="new.bin", size=64)

    def restore_outcome(self, port, name, progress_callback=None, *, baud=921600, work_id=""):
        self._note(work_id, "restore", port, name)
        return RestoreOutcome(ok=True, wrote=True, verified=True)

    def erase_outcome(self, port, progress_callback=None, *, chip="auto", work_id=""):
        self._note(work_id, "erase", port)
        return EraseOutcome(ok=True, started=True)

    def flash_file_outcome(self, port, name, progress_callback=None, *, baud=921600, place=None,
                           work_id=""):
        self._note(work_id, "flash-file", port, name, place)
        return FlashOutcome(ok=True, wrote=True, verified=True)


def kept_backup(name="kept.bin", content=b"\x5a" * 64):
    path = Path(backup.folder(), name)
    path.write_bytes(content)
    backup.write_meta(str(path), chip="esp32", port="USB-A", flash_size="0x40",
                      size_detected=True)
    return path


def kept_file(name="mine.bin", content=b"\xe9" + b"\x00" * 63):
    return firmware_files.take(name, len(content), io.BytesIO(content).read)


@contextmanager
def desktop(capture=True):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        for store in (backup, firmware_files):
            for item in Path(store.folder()).iterdir():
                item.unlink()
        arbiter = PortArbiter()
        manager = DeviceManager(arbiter=arbiter)
        manager.add_device(Device("USB-A", serial_number="private-number", firmware="marauder"))
        manager.add_device(Device("USB-B", firmware="ghostesp"))
        engine = Engine(arbiter=arbiter)
        hub = CrossCommHub(manager, busy=engine.is_port_busy, defer=True)
        audit = MagicMock()
        with redirect_stderr(StringIO()):
            app, io_ = create_app(manager, engine, MagicMock(), MagicMock(), audit=audit,
                                  desktop_token="one-use", host_shell_loopback=True,
                                  field=OfflineField)
        events = []
        if capture:
            io_.emit = lambda name, payload=None, **_how: events.append((name, payload))
        app.config.update(WORKSPACE_ENABLED=True, cc_hub=hub)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        client, headers = sign_in(app)
        desk = SimpleNamespace(app=app, engine=engine, manager=manager, client=client,
                               headers=headers, audit=audit, events=events, io=io_)
        desk.boot = bootstrap(client, PAGE)[1]
        yield desk
    for operation in blocked:
        operation.assert_not_called()



def ask(desk, command, boot=None, **request):
    boot = boot or desk.boot
    body = dict(id=command, request=request, documentId=boot["documentId"],
                revision=boot["revision"], registryRevision=desk.client.get(
                    COMMANDS, headers={"X-Workspace-Document": boot["documentId"]}).json["revision"])

    def post(decision=None, headers=None, **changes):
        extra = {"X-Workspace-Decision": decision,
                 "X-Workspace-Confirm": "true"} if decision else {}
        return desk.client.post(INVOKE, json=body | changes,
                                headers=(desk.headers if headers is None else headers) | extra)
    return post


def reviewed(desk, command, **request):
    post = ask(desk, command, **request)
    review = post()
    assert review.status_code == 428, review.json
    return review.json, post, post(review.json["decision"])


def requests():
    return {
        run.BACKUP: dict(port="USB-A"),
        run.ERASE: dict(port="USB-A"),
        run.FLASH: dict(port="USB-A", profile=MARAUDER, variant="", mode="app", preBackup=False,
                        unproven=False),
        run.UPDATE: dict(port="USB-A", variant=""),
        run.FILE: dict(port="USB-A", name="mine.bin"),
        run.RESTORE: dict(port="USB-A", name="kept.bin"),
    }


def finished(desk):
    """Close the app, which waits for the work it started, and give what the engine did."""
    desk.app.extensions["cc_begin_close"]()
    desk.app.extensions["cc_finish_close"]()
    return desk.engine.asked


def test_production_binds_each_start_reviewed_with_the_app_classes():
    access = Access("operator", "browser", {})
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    live = {c["id"]: c for c in book.registry.snapshot(access)["commands"]
            if c["id"].startswith("firmware-jobs.")}
    assert set(run.bind(None)) <= set(book.bind(None))
    expected = {run.BACKUP: ["WRITES"], run.ERASE: ["ERASES"]}
    for command in STARTS:
        item = live[command]
        assert item["confirmation"] == "required" and item["roles"] == ["operator"]
        assert item["dangerClass"] == expected.get(command, ["WRITES", "ERASES"])
    for command in (run.LOOK, run.BUILDS, run.CHIP, run.VERSION):
        assert live[command]["dangerClass"] == ["READ"]
        assert live[command]["confirmation"] == "none"


def test_look_lists_the_boards_the_firmware_kept_files_and_backups_and_starts_nothing():
    with desktop() as desk:
        kept_backup()
        kept_file()
        answer = ask(desk, run.LOOK)()
        assert answer.status_code == 200, answer.json
        result = answer.json["result"]
        assert [(b["port"], b["firmware"]) for b in result["boards"]] == [
            ("USB-A", "marauder"), ("USB-B", "ghostesp")]
        names = {row["name"]: row for row in result["firmware"]}
        assert result["update"] == MARAUDER and not names[MARAUDER]["reason"]
        assert names["RayHunter"]["portless"] is True
        assert "requirements" not in json.dumps(result["firmware"])
        assert [f["name"] for f in result["files"]] == ["mine.bin"]
        assert [b["name"] for b in result["backups"]] == ["kept.bin"]
        assert "hold BOOT" in result["notes"]["warnings"]
        assert "private-number" not in answer.get_data(as_text=True)
        # The backups are listed only at this computer, and so is this panel.
        forwarded = ask(desk, run.LOOK)(headers=desk.headers | {"X-Forwarded-For": "10.0.0.9"})
        assert forwarded.status_code == 403 and forwarded.json["refused"] is True
        assert finished(desk) == []


@pytest.mark.parametrize("command", STARTS)
def test_each_start_is_reviewed_with_its_board_its_target_and_the_warnings(command):
    with desktop() as desk:
        kept_backup()
        kept_file()
        request = requests()[command]
        post = ask(desk, command, **request)
        review = post()
        assert review.status_code == 428, review.json
        words = review.json["consequences"]
        assert "Board: USB-A, known to the app as marauder." in words
        assert "Keep the board connected" in words and "hold BOOT" in words
        assert "unable to boot" in words
        if command == run.FILE:
            assert firmware_files.path_of("mine.bin") and "SHA-256 " in words
        if command == run.RESTORE:
            assert backup.known()[0]["sha256"] in words
        if command == run.UPDATE:
            assert "SPIFFS" in words
        # Nothing ran before the confirmation.
        assert desk.engine.asked == []
        sent = post(review.json["decision"])
        assert sent.status_code == 200, sent.json
        receipt = sent.json["result"]
        assert receipt["kind"] == "firmware-start" and receipt["port"] == "USB-A"
        assert len(receipt["work"]) == 8
        asked = finished(desk)
        assert len(asked) == 1 and asked[0][1] == "USB-A"
        expected = {run.BACKUP: ("backup", "USB-A"), run.ERASE: ("erase", "USB-A"),
                    run.FLASH: ("flash", "USB-A", MARAUDER, "", "app", False),
                    run.UPDATE: ("flash", "USB-A", MARAUDER, "", "app", False),
                    run.FILE: ("flash-file", "USB-A", "mine.bin", None),
                    run.RESTORE: ("restore", "USB-A", "kept.bin")}
        assert asked[0] == expected[command]
        actions = [call.args[0] for call in desk.audit.record.call_args_list]
        assert {"workspace_review", "workspace_accepted", "workspace_started"} <= set(actions)


@pytest.mark.parametrize("command", STARTS)
def test_a_forged_or_replayed_start_is_refused(command):
    with desktop() as desk:
        kept_backup()
        kept_file()
        request = requests()[command]
        post = ask(desk, command, **request)
        # No request token.
        assert post(headers={}).status_code in (400, 403)
        # A decision that was never issued.
        assert post("forged-decision").status_code == 403
        review = post().json
        # The decision is for this request only.
        other = dict(request, port="USB-B")
        changed = post(review["decision"], request=other)
        assert changed.status_code in (403, 409) and changed.json["refused"] is True
        # A decision is used once, whether or not it was accepted.
        assert post(review["decision"]).status_code == 403
        review = post().json
        assert post(review["decision"]).status_code == 200
        replay = post(review["decision"])
        assert replay.status_code == 403 and replay.json["error"] == "Decision expired or changed."
        assert len(finished(desk)) == 1


def test_the_job_shows_in_the_job_list_while_it_runs():
    with desktop() as desk:
        desk.engine.hold = threading.Event()
        _, _, sent = reviewed(desk, run.BACKUP, port="USB-A")
        work = sent.json["result"]["work"]
        try:
            listed = ask(desk, "firmware-jobs.refresh")().json["result"]["ports"]
            jobs = {row["port"]: row["jobs"] for row in listed}
            assert [job["kind"] for job in jobs["USB-A"]] == ["backup"] and not jobs["USB-B"]
            stop = ask(desk, "firmware-jobs.stop", port="USB-A", work=work)()
            assert stop.json["result"]["receipt"]["cancel_requested"] is True
        finally:
            desk.engine.hold.set()
        assert finished(desk) == [("backup", "USB-A")]
        assert any(name == "backup_progress" and payload.get("done") and payload["work"] == work
                   for name, payload in desk.events)


def test_no_update_is_offered_to_a_board_the_app_knows_as_other_firmware():
    with desktop() as desk:
        refused = ask(desk, run.UPDATE, port="USB-B", variant="")()
        assert refused.status_code == 409 and refused.json["refused"] is True
        assert "as ghostesp, not Marauder" in refused.json["error"]
        version = ask(desk, run.VERSION, port="USB-B")().json["result"]
        assert version["refused"] == "not_marauder" and version["running"] is None
        assert finished(desk) == []


def test_a_restore_is_bound_to_the_backup_the_review_named():
    with desktop() as desk:
        path = kept_backup()
        post = ask(desk, run.RESTORE, port="USB-A", name="kept.bin")
        review = post().json
        kept_backup(content=b"\x00" * 64)
        assert path.exists()
        changed = post(review["decision"])
        assert changed.status_code == 403 and changed.json["refused"] is True
        assert changed.json["error"] == "Decision expired or changed."
        assert finished(desk) == []


def test_a_kept_file_changed_after_the_review_is_not_written():
    with desktop() as desk:
        kept_file()
        post = ask(desk, run.FILE, port="USB-A", name="mine.bin")
        review = post().json
        Path(firmware_files.path_of("mine.bin")).write_bytes(b"\xe9" + b"\x01" * 63)
        changed = post(review["decision"])
        assert changed.status_code == 403 and changed.json["refused"] is True
        assert finished(desk) == []


def test_the_route_refusal_after_the_review_says_refused_and_nothing_starts():
    with desktop() as desk:
        post = ask(desk, run.ERASE, port="USB-A")
        review = post().json
        with desk.engine._port_guard("USB-A", "flash", "ab123456"):
            refused = post(review["decision"])
        assert refused.status_code == 409 and refused.json["refused"] is True
        assert "busy" in refused.json["error"]
        assert finished(desk) == []


def test_a_start_whose_route_answer_is_not_a_receipt_is_unknown_not_refused():
    with desktop() as desk:
        post = ask(desk, run.ERASE, port="USB-A")
        review = post().json
        desk.app.view_functions["api_erase"] = lambda: ({"status": "erase"}, 202)
        lost = post(review["decision"])
        assert lost.status_code == 503 and lost.json["interrupted"] is True
        assert "refused" not in lost.json
        assert lost.json["error"] == "Interrupted. State unknown."


def test_a_board_outside_the_document_cannot_be_chosen():
    with desktop() as desk:
        only = bootstrap(desk.client, PAGE)[1]
        device = [row for row in ask(desk, run.LOOK, boot=only)().json["result"]["boards"]
                  if row["port"] == "USB-B"][0]["id"]
        one = bootstrap(desk.client, PAGE + "&device=" + device)[1]
        boards = ask(desk, run.LOOK, boot=one)().json["result"]["boards"]
        assert [b["port"] for b in boards] == ["USB-B"]
        refused = ask(desk, run.ERASE, boot=one, port="USB-A")()
        assert refused.status_code == 403
        assert ask(desk, run.CHIP, boot=one, port="USB-A")().status_code == 403
        assert finished(desk) == []


def test_reads_report_the_chip_and_the_builds():
    with desktop() as desk, patch("src.core.flash_engine.FlashEngine.builds_of") as listed:
        listed.return_value = SimpleNamespace(
            builds=[{"name": "esp32_marauder_v1_21_1_old_hardware.bin", "label": "Old hardware",
                     "chip": "esp32", "kept": ""}],
            fetched=True, problem="", asked=False, not_asked="", wait_until="", release="v1.21.1")
        board = ask(desk, run.CHIP, port="USB-A")().json["result"]
        assert (board["chip"], board["flashMb"]) == ("esp32", 4)
        builds = ask(desk, run.BUILDS, profile=MARAUDER)().json["result"]
        assert builds["release"] == "v1.21.1"
        assert [v["name"] for v in builds["variants"]] == [
            "esp32_marauder_v1_21_1_old_hardware.bin"]
        unknown = ask(desk, run.BUILDS, profile="Not a firmware")()
        assert unknown.status_code in (403, 404)
        assert finished(desk) == [("board", "USB-A")]


def test_a_build_that_sends_the_flash_to_a_drive_is_refused_before_any_review():
    # A Meshtastic build of a UF2 board is written by the UF2 tool to whatever drive it finds,
    # not to the board on the chosen port, even where the person says it is meant.
    with desktop() as desk:
        for variant in ("rak4631", " rak4631 ", "nrf52840"):
            refused = ask(desk, run.FLASH, port="USB-A", profile="Meshtastic", variant=variant,
                          mode="", preBackup=False, unproven=True)()
            assert refused.status_code == 409, refused.json
            assert refused.json["refused"] is True and refused.json["error"] == run.PORTLESS_BUILD
        actions = [call.args[0] for call in desk.audit.record.call_args_list]
        assert "workspace_review" not in actions
        # A build for a board on a serial port is still reviewed, and names its backend.
        review = ask(desk, run.FLASH, port="USB-A", profile="Meshtastic", variant="tbeam",
                     mode="", preBackup=False, unproven=False)()
        assert review.status_code == 428, review.json
        assert finished(desk) == []


def test_the_build_list_marks_the_builds_flashed_by_their_own_tool():
    with desktop() as desk, patch("src.core.flash_engine.FlashEngine.builds_of") as listed:
        listed.return_value = SimpleNamespace(
            builds=[{"name": "firmware-tbeam-2.5.0.bin", "label": "T-Beam", "chip": "esp32",
                     "kept": ""},
                    {"name": "firmware-rak4631-2.5.0.uf2", "label": "RAK4631",
                     "chip": "nrf52840", "kept": ""}],
            fetched=True, problem="", asked=False, not_asked="", wait_until="", release="")
        builds = ask(desk, run.BUILDS, profile="Meshtastic")().json["result"]
        assert [(v["name"], v["portless"]) for v in builds["variants"]] == [
            ("firmware-tbeam-2.5.0.bin", False), ("firmware-rak4631-2.5.0.uf2", True)]
        assert finished(desk) == []


def test_the_review_of_a_firmware_marked_dangerous_carries_its_label():
    with desktop() as desk:
        listed = {row["name"]: row for row in ask(desk, run.LOOK)().json["result"]["firmware"]}
        assert listed["POSEIDON"]["danger"] == "illegal-tx"
        review = ask(desk, run.FLASH, port="USB-A", profile="POSEIDON", variant="", mode="",
                     preBackup=False, unproven=False)()
        assert review.status_code == 428, review.json
        assert run.DANGER["illegal-tx"] in review.json["consequences"]
        plain = ask(desk, run.FLASH, **requests()[run.FLASH])().json["consequences"]
        assert "This firmware is marked" not in plain
        assert finished(desk) == []


def test_detect_chip_closes_the_connection_and_the_next_start_is_not_stale():
    with desktop() as desk:
        desk.manager.get_device("USB-A").connected = True
        boot = bootstrap(desk.client, PAGE)[1]
        assert ask(desk, run.CHIP, boot=boot, port="USB-A")().status_code == 200
        # The chip read let go of the app's connection, as the existing card's does.
        assert desk.manager.get_device("USB-A").connected is False
        post = ask(desk, run.ERASE, boot=boot, port="USB-A")
        review = post()
        assert review.status_code == 428, review.json
        sent = post(review.json["decision"])
        assert sent.status_code == 200, sent.json
        assert finished(desk) == [("board", "USB-A"), ("erase", "USB-A")]


def test_the_board_list_still_says_whether_a_board_is_connected():
    with desktop() as desk:
        desk.manager.get_device("USB-A").connected = True
        boards = ask(desk, run.LOOK)().json["result"]["boards"]
        assert [(b["port"], b["connected"]) for b in boards] == [("USB-A", True),
                                                                 ("USB-B", False)]


# The headless browser test drives this app through the page. Each line on stdin is a request
# the page made, or a step of the test; each line on stdout is the answer.

def exchange(desk, data):
    path = data["path"]
    assert path.split("?")[0] in ("/work/devices/firmware", COMMANDS, INVOKE,
                                  "/static/vendor/socket.io.min.js") or path.startswith(
        "/work/assets/")
    if path == INVOKE:
        response = desk.client.post(path, headers=data["headers"], data=data["body"])
    else:
        response = desk.client.get(path, headers=data["headers"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


def browser():
    with desktop(capture=False) as desk, patch("src.core.flash_engine.FlashEngine.builds_of") as listed:
        meshtastic = SimpleNamespace(
            builds=[{"name": "firmware-tbeam-2.5.0.bin", "label": "T-Beam", "chip": "esp32",
                     "kept": ""},
                    {"name": "firmware-rak4631-2.5.0.uf2", "label": "RAK4631",
                     "chip": "nrf52840", "kept": ""}],
            fetched=True, problem="", asked=False, not_asked="", wait_until="", release="")
        marauder = SimpleNamespace(
            builds=[{"name": "esp32_marauder_v1_22_0_old_hardware.bin", "label": "Old hardware",
                     "chip": "esp32", "kept": ""}],
            fetched=True, problem="", asked=False, not_asked="", wait_until="", release="v1.22.0")
        listed.side_effect = lambda profile: (meshtastic if profile.name == "Meshtastic"
                                              else marauder)
        kept_backup()
        kept_file()
        desk.engine.hold = threading.Event()
        peer = None
        for line in sys.stdin:
            data = json.loads(line)
            if "auth" in data:
                peer = desk.io.test_client(desk.app, flask_test_client=desk.client,
                                           auth=data["auth"])
                result = {}
            elif "release" in data:
                desk.engine.hold.set()
                finished(desk)
                result = peer.get_received() if peer else []
            elif "asked" in data:
                result = desk.engine.asked
            elif "plug" in data:
                # Another board is registered: the document changes under the page.
                desk.manager.add_device(Device(data["plug"], firmware="bruce"))
                result = {}
            else:
                result = exchange(desk, data)
            print(json.dumps(result, default=str), flush=True)


if __name__ == "__main__":
    browser()
