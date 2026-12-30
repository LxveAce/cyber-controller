"""Devices / Firmware / Jobs starts board work through the workspace door into the app's own
flash, backup, restore and erase routes.

The flash engine is faked at its boundary, as the route tests fake it: each piece of work is
answered with a record and noted, and no tool starts, no port opens and nothing reaches a board.
"""

import hashlib
import io
import json
import sys
import threading
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core import backup, firmware_files, flash_core, tool_process
from src.core.cross_comm_hub import CrossCommHub
from src.core.cyd_detect import CydResult
from src.core.device_manager import DeviceManager, HotPlugMonitor
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FlashEngine,
    FlashOutcome,
    RestoreOutcome,
    _AnotherBoard,
    another_board,
)
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.workspace.handlers import wire_firmware_run as run
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests.job_events import local_events
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/firmware?pane=jobs"
FILES = "/work/devices/firmware?pane=files"
DETECT = "firmware-jobs.detect"
MARAUDER = "ESP32 Marauder"
STARTS = [run.BACKUP, run.ERASE, run.FLASH, run.UPDATE, run.FILE, run.RESTORE]


class Engine(FlashEngine):
    """Answers each piece of work with a record and notes what it was asked. *hold*, when set,
    keeps work running until it is released."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.asked = []
        self.hold = None
        self.panel_error = False
        # Set by a test: runs on the work's thread before the work holds its port.
        self.before = None
        self.saved = threading.Event()

    def _note(self, work_id, same_board, *asked):
        if self.before is not None:
            self.before()
        # The port is held for the work as the engine holds it, so its Stop finds it, and the
        # board on it is checked as the engine checks it.
        with self._port_guard(asked[1], asked[0], work_id, same_board):
            self.asked.append(asked)
            if self.hold is not None:
                self.hold.wait(60)

    def board(self, port, progress_callback=None, *, work_id=""):
        self.asked.append(("board", port))
        return flash_core.Board("esp32", 4)

    def _answer(self, progress, refused, done, work_id, same_board, *asked):
        try:
            self._note(work_id, same_board, *asked)
        except _AnotherBoard:
            progress(0, another_board(asked[1]))
            return replace(refused, message=another_board(asked[1]))
        return done

    def flash_outcome(self, port, profile, progress_callback=None, *, work_id="",
                      pre_backup=False, same_board=None):
        return self._answer(progress_callback, FlashOutcome(False, wrote=False),
                            FlashOutcome(ok=True, wrote=True, verified=True), work_id, same_board,
                            "flash", port, profile.name, profile.variant, profile.flash_mode,
                            pre_backup)

    def backup_outcome(self, port, progress_callback=None, *, label="", baud=921600,
                       work_id="", same_board=None):
        done = BackupOutcome(ok=True, name="new.bin", size=64)
        result = self._answer(progress_callback, BackupOutcome(False), done, work_id, same_board,
                              "backup", port)
        if result.ok:
            kept_backup(result.name, label=label)
            self.saved.set()
        return result

    def restore_outcome(self, port, name, progress_callback=None, *, baud=921600, work_id="",
                        same_board=None, sha256=""):
        return self._answer(progress_callback, RestoreOutcome(False, wrote=False),
                            RestoreOutcome(ok=True, wrote=True, verified=True), work_id,
                            same_board, "restore", port, name)

    def erase_outcome(self, port, progress_callback=None, *, chip="auto", work_id="",
                      same_board=None):
        return self._answer(progress_callback, EraseOutcome(False, started=False),
                            EraseOutcome(ok=True, started=True), work_id, same_board, "erase",
                            port)

    def flash_file_outcome(self, port, name, progress_callback=None, *, baud=921600, place=None,
                           work_id="", same_board=None, sha256=""):
        return self._answer(progress_callback, FlashOutcome(False, wrote=False),
                            FlashOutcome(ok=True, wrote=True, verified=True), work_id, same_board,
                            "flash-file", port, name, place)

    def detect_cyd(self, port, **how):
        """The engine's own detection, with the probe's write and read noted, not made."""
        if self.before is not None:
            self.before()

        def probe(port, **_how):
            self.asked.append(("detect", port))
            if self.panel_error:
                raise OSError("simulated missing response")
            return CydResult(responded=True)
        with patch("src.core.cyd_detect.detect_cyd", probe):
            return super().detect_cyd(port, **how)


# Marauder's answer to a version read, as v1.21.1 gives it, here saying v1.0.0.
FIXTURE = Path(__file__).parents[1] / "fixtures/marauder/v1_21_1_protocolinfo_647_657.txt"
FIXTURE_TOKEN = "0123456789abcdef0123456789abcdef"
VERSION_REPLY = FIXTURE.read_text(encoding="utf-8").splitlines()[1].replace("v1.21.1", "v1.0.0")


class Marauder:
    """A stand-in for the app's connection to a Marauder board: it answers a version read with
    the request's own echo and reply, and notes every line written to it."""

    def __init__(self, port):
        self.port, self.is_connected, self.wire, self._lines = port, True, [], []

    def on_line(self, callback):
        self._lines.append(callback)

    def remove_line_callback(self, callback):
        if callback in self._lines:
            self._lines.remove(callback)

    def on_state_change(self, _callback):
        pass

    def disconnect(self):
        self.is_connected = False

    def write(self, text):
        self.wire.append(text)
        if text.startswith("protocolinfo --machine "):
            token = text.rsplit(" ", 1)[1]
            for line in ("> #" + text, VERSION_REPLY.replace(FIXTURE_TOKEN, token)):
                for callback in list(self._lines):
                    callback(line)


def connect(desk, port="USB-A"):
    """The app connects to the Marauder board on *port*, as Inventory's Connect does."""
    conn = Marauder(port)
    desk.manager.close_connection(port)
    with desk.manager._lock:
        desk.manager._connections[port] = conn
    desk.manager.get_device(port).connected = True
    return conn


def read_version(desk, port="USB-A"):
    """Connect to the board on *port* and read its running version: the reading's name."""
    connect(desk, port)
    answer = ask(desk, run.VERSION, port=port)()
    assert answer.status_code == 200, answer.json
    return answer.json["result"]["reading"]


def kept_backup(name="kept.bin", content=b"\x5a" * 64, label=""):
    path = Path(backup.folder(), name)
    path.write_bytes(content)
    backup.write_meta(str(path), chip="esp32", port="USB-A", flash_size="0x40",
                      size_detected=True, label=label)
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
        manager.scan_ports = manager.list_devices
        engine = Engine(arbiter=arbiter)
        hub = CrossCommHub(manager, busy=engine.is_port_busy, defer=True)
        audit = MagicMock()
        with redirect_stderr(StringIO()):
            app, io_ = create_app(manager, engine, MagicMock(), MagicMock(), audit=audit,
                                  desktop_token="one-use", host_shell_loopback=True,
                                  field=OfflineField)
        events = []
        if capture:
            io_.emit = local_events(events)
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


def requests(desk=None):
    """The request of each start. An update's names a version read of the board, made on *desk*
    when one is given."""
    reading = {run.UPDATE: read_version(desk)} if desk else {}
    return {
        run.BACKUP: dict(port="USB-A", label=""),
        run.ERASE: dict(port="USB-A"),
        run.FLASH: dict(port="USB-A", profile=MARAUDER, variant="", mode="app", preBackup=False,
                        unproven=False),
        run.UPDATE: dict(port="USB-A", variant="", reading=reading.get(run.UPDATE, "0" * 32)),
        run.FILE: dict(port="USB-A", name="mine.bin"),
        run.RESTORE: dict(port="USB-A", name="kept.bin"),
    }


def finished(desk):
    """Close the app, which waits for the work it started, and give what the engine did."""
    desk.app.extensions["cc_begin_close"]()
    desk.app.extensions["cc_finish_close"]()
    return desk.engine.asked


@pytest.mark.parametrize("page, command", [(FILES, "firmware-files.detect"), (PAGE, DETECT)])
def test_no_disabled_panel_detection_in_either_menu(page, command):
    with desktop() as desk:
        boot = bootstrap(desk.client, page)[1]
        menu = desk.client.get(COMMANDS, headers={"X-Workspace-Document": boot["documentId"]}).json
        assert command not in menu["disabled"], menu["disabled"].get(command)
        ids = {item["id"] for item in menu["commands"]}
        assert (command in ids) == (page == PAGE)
        assert finished(desk) == []


def panel_request(desk):
    row = ask(desk, run.LOOK)().json["result"]["boards"][0]
    return dict(port=row["port"], board=row["panelId"])


def test_only_the_confirmed_panel_review_starts_detection_once():
    with desktop() as desk:
        desk.manager.get_device("USB-A").name = "Bench display\n\u202e" + "x" * 120
        request = panel_request(desk)
        post = ask(desk, DETECT, **request)
        assert post(headers={}).status_code == 403
        assert post(request={"port": "USB-A"}).status_code == 409
        for wrong in (dict(board="Bench display"), dict(port="USB-B")):
            assert post(request=request | wrong).status_code in (403, 409)
        erase = ask(desk, run.ERASE, port="USB-A")
        assert post(erase().json["decision"]).status_code == 403
        assert erase(post().json["decision"]).status_code == 403
        review = post()
        assert review.status_code == 428
        words = review.json["consequences"]
        for phrase in ("Write or change", "Erase data", "Bench display", "USB-A", "marauder",
                       "overwrites", "working firmware", "separately", "Keep the board connected"):
            assert phrase in words
        assert "private-number" not in words and "\u202e" not in words and "x" * 65 not in words
        assert post(headers=desk.headers | {
            "X-Workspace-Decision": review.json["decision"]}).status_code == 403
        assert desk.engine.asked == []
        decision = post().json["decision"]
        sent = post(decision)
        assert sent.status_code == 200, sent.json
        started = sent.json["result"]
        assert started["job"] == "cyd-detect" and started["port"] == "USB-A"
        assert started["kind"] == "firmware-start" and len(started["work"]) == 8
        assert post(decision).status_code == 403
        assert finished(desk) == [("detect", "USB-A")]
        end, = [data for name, data in desk.events if name == "cyd_progress" and data["done"]]
        assert end["work"] == started["work"] and end["status"] == "not_cyd"
        assert end["firmware_changed"] is True


def test_panel_review_is_local_and_requires_the_same_operator_and_document():
    with desktop() as desk:
        assert desk.app.test_client().post(INVOKE, json={}).status_code == 401
        request = panel_request(desk)
        post = ask(desk, DETECT, **request)
        field = desk.app.extensions["cc_field"]
        for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "X-Forwarded-Host"):
            assert post(post().json["decision"], headers=desk.headers | {
                header: "127.0.0.1"}).status_code == 403
        for blocked in (patch.object(field, "local_only", False),
                        patch.object(field, "behind_proxy", True),
                        patch.dict(desk.client.environ_base, REMOTE_ADDR="192.0.2.3"),
                        patch("src.ui.web.gate_api.state", return_value={"locked": True})):
            decision = post().json["decision"]
            with blocked:
                assert post(decision).status_code == 403
        decision = post().json["decision"]
        with patch.object(field, "limited", return_value=True):
            assert post(decision).status_code == 429
        decision = post().json["decision"]
        assert post(decision, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        other = bootstrap(desk.client, PAGE)[1]
        assert ask(desk, DETECT, boot=other, **request)(post().json["decision"]).status_code == 403
        decision = post().json["decision"]
        desk.manager.add_device(Device("USB-C"))
        assert post(decision).status_code == 409
        assert finished(desk) == []


def test_a_panel_request_cannot_leave_its_board_or_use_a_stale_list():
    with desktop() as desk:
        request = panel_request(desk)
        other = shown(desk)["USB-B"]
        only = bootstrap(desk.client, PAGE + "&device=" + other)[1]
        assert ask(desk, DETECT, boot=only, **request)().status_code == 403
        desk.manager.get_device(request["port"]).serial_number = "replaced"
        assert ask(desk, DETECT, **request)().status_code == 409
        assert finished(desk) == []


@pytest.mark.parametrize("change", ["vid", "pid", "serial_number", "generation", "connection",
                                   "ambiguous", "at handoff", "before reservation"])
def test_panel_selection_must_still_identify_one_board(change):
    with desktop() as desk:
        manager = desk.manager
        port = "USB-A"
        connect(desk)
        post = ask(desk, DETECT, **panel_request(desk))
        decision = post().json["decision"]
        if change == "generation":
            manager.add_device(replace(manager.get_device(port)))
        elif change == "connection":
            connect(desk)
        elif change == "at handoff":
            changed_at_the_route(desk, "api_detect_cyd", lambda: another_board_on(desk))
        elif change == "before reservation":
            desk.engine.before = lambda: another_board_on(desk)
        elif change == "ambiguous":
            rows = manager.list_devices()
            manager.list_devices = lambda: rows + [rows[0]]
            desk.boot = bootstrap(desk.client, PAGE)[1]
            assert ask(desk, DETECT, **panel_request(desk))().status_code in (403, 409)
        else:
            setattr(manager.get_device(port), change, "replacement")
        sent = post(decision)
        if change == "before reservation":
            assert sent.status_code == 200
        else:
            assert sent.status_code in (403, 409), sent.json
        assert finished(desk) == []
        if change == "before reservation":
            end, = [data for name, data in desk.events if name == "cyd_progress" and data["done"]]
            assert end["firmware_changed"] is False and end["status"] == "unknown"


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


def test_backup_label_is_optional_bounded_and_private(caplog):
    label = "FieldSample" + "x" * 69
    with desktop() as desk:
        for invalid in (label + "x", "FieldSample\nchip=wrong"):
            assert ask(desk, run.BACKUP, port="USB-A", label=invalid)().status_code == 403
        _, _, started = reviewed(desk, run.BACKUP, port="USB-A", label=label)
        assert started.status_code == 200
        assert finished(desk) == [("backup", "USB-A")]
        assert backup.known()[0]["label"] == label
        assert "FieldSample" not in str(desk.audit.mock_calls) + caplog.text


def test_backup_label_accepts_a_joined_emoji():
    label = "Before update \U0001f469\u200d\U0001f527"
    with desktop() as desk:
        _, _, started = reviewed(desk, run.BACKUP, port="USB-A", label=label)
        assert started.status_code == 200
        assert finished(desk) == [("backup", "USB-A")]
        assert backup.known()[0]["label"] == label


def test_a_label_change_while_writing_the_restore_review_refuses_the_review():
    with desktop() as desk:
        kept_backup(label="Before update")
        read = run._read

        def relabel_after_listing(endpoint, *args, **query):
            result = read(endpoint, *args, **query)
            if endpoint == "api_backups":
                kept_backup(label="After update")
            return result

        with patch.object(run, "_read", relabel_after_listing):
            review = ask(desk, run.RESTORE, **requests()[run.RESTORE])()
        assert review.status_code == 409
        assert "decision" not in review.json
        assert desk.engine.asked == []


def test_restore_reviews_the_current_label_and_keeps_it_out_of_logs(caplog):
    with desktop() as desk:
        name = "esp32_OldName.bin"
        kept_backup(name, label="FieldSample before update")
        post = ask(desk, run.RESTORE, port="USB-A", name=name)
        review = post().json
        assert "FieldSample before update" in review["consequences"]
        kept_backup(name, label="FieldSample after update")
        assert post(review["decision"]).status_code == 403
        assert desk.engine.asked == []
        review, _, started = reviewed(desk, run.RESTORE, port="USB-A", name=name)
        assert "FieldSample after update" in review["consequences"]
        assert started.status_code == 200
        assert finished(desk) == [("restore", "USB-A", name)]
        assert "OldName" not in str(desk.audit.mock_calls)
        assert "FieldSample" not in str(desk.audit.mock_calls) + caplog.text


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
        request = requests(desk if command == run.UPDATE else None)[command]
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
        request = requests(desk if command == run.UPDATE else None)[command]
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
        if command == run.UPDATE:
            # The reading went with the update. Nothing is offered from it again.
            assert replay.status_code == 409 and "Read the version again" in replay.json["error"]
        else:
            assert replay.status_code == 403
            assert replay.json["error"] == "Decision expired or changed."
        assert len(finished(desk)) == 1


def test_the_job_shows_in_the_job_list_while_it_runs():
    with desktop() as desk:
        desk.engine.hold = threading.Event()
        _, _, sent = reviewed(desk, run.BACKUP, port="USB-A", label="")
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
        refused = ask(desk, run.UPDATE, port="USB-B", variant="", reading="0" * 32)()
        assert refused.status_code == 409 and refused.json["refused"] is True
        assert "as ghostesp, not Marauder" in refused.json["error"]
        version = ask(desk, run.VERSION, port="USB-B")().json["result"]
        assert version["refused"] == "not_marauder" and version["running"] is None
        assert finished(desk) == []


def test_an_update_is_offered_from_a_version_read_on_the_connection_it_goes_to():
    """Update names the version read it was offered from. A reconnect on the same port, to the
    board the app still knows as Marauder, is another connection: the reading offers it nothing,
    and a new read does."""
    with desktop() as desk:
        first = connect(desk)
        version = ask(desk, run.VERSION, port="USB-A")().json["result"]
        assert version["running"] == "v1.0.0" and version["reading"]
        assert len(first.wire) == 1
        update = dict(port="USB-A", variant="", reading=version["reading"])
        connect(desk)
        refused = ask(desk, run.UPDATE, **update)()
        assert refused.status_code == 409 and refused.json["refused"] is True, refused.json
        assert "Read the version again" in refused.json["error"]
        # Reviewed on one connection, confirmed after a reconnect: refused, nothing written.
        update["reading"] = read_version(desk)
        post = ask(desk, run.UPDATE, **update)
        review = post()
        assert review.status_code == 428, review.json
        connect(desk)
        refused = post(review.json["decision"])
        assert refused.status_code in (403, 409) and refused.json["refused"] is True
        assert desk.engine.asked == []
        # Read again on the live connection: reviewed, confirmed and flashed, the app alone.
        update["reading"] = read_version(desk)
        _, _, sent = reviewed(desk, run.UPDATE, **update)
        assert sent.status_code == 200, sent.json
        assert finished(desk) == [("flash", "USB-A", MARAUDER, "", "app", False)]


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


@contextmanager
def staged_for_real(desk):
    """The engine stages kept files and backups as it does, and the board read that would come
    next is noted and answers that nothing was read: no tool starts and nothing is written."""
    read = []

    def board_read(port, _on_line=None):
        read.append(port)
        return flash_core.Board(None, None, "no-reply", "")
    with patch.object(Engine, "flash_file_outcome", FlashEngine.flash_file_outcome), \
            patch.object(Engine, "restore_outcome", FlashEngine.restore_outcome), \
            patch("src.core.flash_core.read_board", board_read):
        yield read


def changed_at_the_route(desk, endpoint, change):
    """*change* happens as the start reaches the app's route, after the handler's last check."""
    route = desk.app.view_functions[endpoint]

    def changed():
        change()
        return route()
    desk.app.view_functions[endpoint] = changed


@pytest.mark.parametrize("command", [run.FILE, run.RESTORE])
def test_bytes_changed_after_the_last_check_are_not_staged_for_the_board(command):
    """The review named the file's SHA-256. Bytes that change after the handler's last check,
    with the name and the size the same, are refused once staged and before the board is read."""
    with desktop() as desk, staged_for_real(desk) as read:
        if command == run.FILE:
            path = Path(firmware_files.path_of(kept_file()))
            change = lambda: path.write_bytes(b"\xe9" + b"\x00" * 62 + b"\x01")  # noqa: E731
            endpoint, event = "api_flash_file", "flash_file_progress"
        else:
            kept_backup()
            # The backup and its record are put in place together, so they agree.
            change = lambda: kept_backup(content=b"\x5a" * 63 + b"\x00")  # noqa: E731
            endpoint, event = "api_restore", "restore_progress"
        review, post = None, ask(desk, command, **requests()[command])
        review = post()
        assert review.status_code == 428, review.json
        changed_at_the_route(desk, endpoint, change)
        started = post(review.json["decision"])
        assert started.status_code == 200, started.json
        finished(desk)
        assert read == []
        last = [payload for name, payload in desk.events if name == event and payload.get("done")]
        assert len(last) == 1 and last[0]["success"] is False and last[0]["wrote"] is False
        assert "not the one reviewed" in last[0]["message"], last[0]["message"]


@pytest.mark.parametrize("listed", [False, True], ids=["port and name", "listed SHA-256"])
def test_an_older_pages_restore_is_held_to_the_backup_its_route_accepted(listed):
    """The Backups page posts the port, the name and the SHA-256 it lists. A backup put in its
    place with a record of its own before the work stages it is not written."""
    with desktop() as desk, staged_for_real(desk) as read:
        kept_backup()
        body = {"port": "USB-A", "name": "kept.bin", "confirm": True}
        if listed:
            body["sha256"] = backup.known()[0]["sha256"]

        def replaced_then_restored(self, *args, **kwargs):
            kept_backup(content=b"\x5a" * 63 + b"\x00")
            return FlashEngine.restore_outcome(self, *args, **kwargs)
        with patch.object(Engine, "restore_outcome", replaced_then_restored):
            answer = desk.client.post("/api/restore", json=body, headers=desk.headers)
            assert answer.status_code == 200, answer.json
            finished(desk)
        assert read == []
        last = [payload for name, payload in desk.events
                if name == "restore_progress" and payload.get("done")]
        assert len(last) == 1 and last[0]["success"] is False and last[0]["wrote"] is False
        assert "not the one reviewed" in last[0]["message"]


def test_an_older_pages_file_flash_is_held_to_the_bytes_its_route_accepted():
    """The older pages post the port and the name of a kept file. Bytes changed under that name
    after the route accepted the work, before the work stages its copy, are not written."""
    with desktop() as desk, staged_for_real(desk) as read:
        path = Path(firmware_files.path_of(kept_file()))

        def changed_then_flashed(self, *args, **kwargs):
            path.write_bytes(b"\xe9" + b"\x00" * 62 + b"\x01")
            return FlashEngine.flash_file_outcome(self, *args, **kwargs)
        with patch.object(Engine, "flash_file_outcome", changed_then_flashed):
            answer = desk.client.post("/api/flash-file", json={
                "port": "USB-A", "name": path.name, "confirm": True}, headers=desk.headers)
            assert answer.status_code == 200, answer.json
            finished(desk)
        assert read == []
        last = [payload for name, payload in desk.events
                if name == "flash_file_progress" and payload.get("done")]
        assert len(last) == 1 and last[0]["success"] is False and last[0]["wrote"] is False
        assert "not the one reviewed" in last[0]["message"]


@pytest.mark.parametrize("command", [run.FILE, run.RESTORE])
def test_the_review_shows_the_bytes_its_decision_is_bound_to(command):
    """The review's words come from the target the decision was made on: a file that changes
    while the review is written is not shown with another digest."""
    with desktop() as desk:
        if command == run.FILE:
            path = Path(firmware_files.path_of(kept_file()))
            original = path.read_bytes()
            change = lambda: path.write_bytes(b"\xe9" + b"\x00" * 62 + b"\x01")  # noqa: E731
            listing = "api_firmware_files"
        else:
            path = kept_backup()
            original = path.read_bytes()
            change = lambda: kept_backup(content=b"\x5a" * 63 + b"\x00")  # noqa: E731
            listing = "api_backups"
        listed = run._read
        seen = []

        def read_once_then_change(endpoint, *args, **query):
            if endpoint == listing:
                seen.append(endpoint)
                if len(seen) == 2:
                    change()
            return listed(endpoint, *args, **query)
        with patch.object(run, "_read", read_once_then_change):
            review = ask(desk, command, **requests()[command])()
        assert review.status_code == 428, review.json
        assert hashlib.sha256(original).hexdigest() in review.json["consequences"]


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


def test_a_firmware_that_attacks_unasked_is_marked_in_the_list_and_in_its_review():
    """Two of the three cannot be flashed from here and have no review to warn in."""
    with desktop() as desk:
        listed = {row["id"]: row for row in ask(desk, run.LOOK)().json["result"]["firmware"]}
        for name in ("m5gotchi", "minigotchi", "pwnagotchi"):
            assert listed[name]["danger"] == "lab-only", name
        assert listed["m5gotchi"]["why"] in ("", "not shown")
        for name in ("minigotchi", "pwnagotchi"):
            assert listed[name]["reason"] and listed[name]["why"] != "not shown", name
        review = ask(desk, run.FLASH, port="USB-A", profile="M5Gotchi", variant="", mode="",
                     preBackup=False, unproven=False)()
        assert review.status_code == 428, review.json
        assert ("This firmware is marked lab-only: its transmissions are for an authorized, "
                "controlled lab only.") in review.json["consequences"]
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


ROUTES = {run.BACKUP: "api_backup", run.ERASE: "api_erase", run.FLASH: "api_flash",
          run.FILE: "api_flash_file", run.RESTORE: "api_restore"}


def another_board_on(desk, port="USB-A"):
    """Another board of the same firmware is registered on *port*, as a swap of cables does."""
    desk.manager.add_device(Device(port, serial_number="another-number", firmware="marauder"))


@pytest.mark.parametrize("command", list(ROUTES))
def test_a_board_put_on_the_port_after_the_review_gets_nothing(command):
    """The review was of one board. Another one registered on its port as the start reaches the
    app's route inherits nothing of it."""
    with desktop() as desk:
        kept_backup()
        kept_file()
        post = ask(desk, command, **requests()[command])
        review = post()
        assert review.status_code == 428, review.json
        route = desk.app.view_functions[ROUTES[command]]

        def swapped():
            another_board_on(desk)
            return route()
        desk.app.view_functions[ROUTES[command]] = swapped
        refused = post(review.json["decision"])
        assert refused.status_code == 409 and refused.json["refused"] is True, refused.json
        assert "changed" in refused.json["error"]
        assert finished(desk) == []


@pytest.mark.parametrize("command", list(ROUTES))
def test_a_board_put_on_the_port_before_the_work_holds_it_gets_nothing(command):
    """The route accepted the reviewed board. Another one registered on its port before the work
    holds the port is refused there, before anything is read from or written to it."""
    with desktop() as desk:
        kept_backup()
        kept_file()
        desk.engine.before = lambda: another_board_on(desk)
        _, _, sent = reviewed(desk, command, **requests()[command])
        assert sent.status_code == 200, sent.json
        assert finished(desk) == []
        last = [payload for _name, payload in desk.events
                if isinstance(payload, dict) and payload.get("done")]
        assert len(last) == 1 and last[0]["success"] is False and not last[0].get("busy")
        assert "changed" in last[0]["message"]


OLDER_STARTS = [
    ("/api/erase", {"confirm": True}, "erase_progress"),
    ("/api/backup", {}, "backup_progress"),
    ("/api/restore", {"name": "kept.bin", "confirm": True}, "restore_progress"),
    ("/api/flash-file", {"name": "mine.bin"}, "flash_file_progress"),
    ("/api/flash", {"profile_id": MARAUDER, "mode": "app"}, "flash_progress"),
    ("/api/board/cyd", {"confirm": True}, "cyd_progress"),
]


@pytest.mark.parametrize("path, body, event", OLDER_STARTS)
def test_the_older_pages_starts_hold_to_the_board_their_route_accepted(path, body, event):
    """A start that names no board is for the board the route accepted, and the work holds the
    port for that one: another one put there meanwhile gets nothing, and an unchanged board is
    worked on. The CYD detection probe overwrites the firmware, and is held so too."""
    with desktop() as desk:
        kept_backup()
        kept_file()
        desk.engine.before = lambda: another_board_on(desk)
        answer = desk.client.post(path, json={"port": "USB-A", **body}, headers=desk.headers)
        assert answer.status_code == 200, answer.json
        assert finished(desk) == []
        last = [payload for name, payload in desk.events if name == event and payload.get("done")]
        assert len(last) == 1 and last[0].get("success") is not True, last
        assert last[0].get("firmware_changed") is not True and "changed" in last[0]["message"]
    with desktop() as desk:
        kept_backup()
        kept_file()
        answer = desk.client.post(path, json={"port": "USB-A", **body}, headers=desk.headers)
        assert answer.status_code == 200, answer.json
        assert len(finished(desk)) == 1


def shown(desk):
    """The board the app's device list names on each port, as an older page shows it."""
    with patch.object(desk.manager, "scan_ports", return_value=[]):
        listed = desk.client.get("/api/devices", headers=desk.headers)
    assert listed.status_code == 200, listed.json
    return {row["port"]: row.get("board") for row in listed.json}


def test_the_device_list_names_each_board_as_the_workspace_does():
    """An older page and the workspace name a board alike, and the name changes with the board
    on the port."""
    with desktop() as desk:
        boards = {b["port"]: b["id"] for b in ask(desk, run.LOOK)().json["result"]["boards"]}
        assert shown(desk) == boards and all(isinstance(name, str) for name in boards.values())
        another_board_on(desk)
        assert shown(desk)["USB-A"] != boards["USB-A"]


@pytest.mark.parametrize("path, body, event", OLDER_STARTS)
def test_an_older_pages_start_is_for_the_board_it_showed(path, body, event):
    """A page names the board it showed when the person reviewed the work. Another board put on
    the port before the start reaches the route gets nothing, and the shown board is worked on.
    A name that is not of the board there is refused, and one that is no name at all."""
    with desktop() as desk:
        kept_backup()
        kept_file()
        board = shown(desk)["USB-A"]
        another_board_on(desk)
        refused = desk.client.post(path, json={"port": "USB-A", "board": board, **body},
                                   headers=desk.headers)
        assert refused.status_code == 409 and refused.json["error"] == "board_changed", \
            refused.json
        forged = desk.client.post(path, json={"port": "USB-A", "board": "f" * 64, **body},
                                  headers=desk.headers)
        assert forged.status_code == 409 and forged.json["error"] == "board_changed"
        garbled = desk.client.post(path, json={"port": "USB-A", "board": "board-a", **body},
                                   headers=desk.headers)
        assert garbled.status_code == 400, garbled.json
        assert finished(desk) == []
        assert not [payload for name, payload in desk.events if name == event]
    with desktop() as desk:
        kept_backup()
        kept_file()
        answer = desk.client.post(path, json={"port": "USB-A", "board": shown(desk)["USB-A"],
                                              **body}, headers=desk.headers)
        assert answer.status_code == 200, answer.json
        assert len(finished(desk)) == 1


def test_the_flash_page_names_the_board_it_lists_on_each_port():
    """The standalone Flash page lists the ports a scan finds. A start from it names the board
    the page listed, even before it is registered."""
    with desktop() as desk:
        names = shown(desk)
        scanned = [Device("USB-A"), Device("USB-C")]
        # The page is served while the workspace is not.
        with patch.object(desk.manager, "scan_ports", return_value=scanned), \
                patch.dict(desk.app.config, WORKSPACE_ENABLED=False):
            page = desk.client.get("/flash", headers=desk.headers).get_data(as_text=True)
        assert f'<option value="USB-A" data-board="{names["USB-A"]}">' in page
        assert '<option value="USB-C" data-board="' in page
        assert "...(board ? {board} : {})" in page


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
    assert path.startswith("/work/assets/") or path in (
        PAGE, FILES, COMMANDS, INVOKE, "/static/vendor/socket.io.min.js",
        "/api/work/describe?page=firmware")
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
        ended = threading.Event()
        emit = desk.io.emit

        def watch(name, payload=None, **how):
            emit(name, payload, **how)
            if name == "cyd_progress" and payload.get("done"):
                ended.set()

        desk.io.emit = watch
        peer = None
        for line in sys.stdin:
            data = json.loads(line)
            if "auth" in data:
                peer = desk.io.test_client(desk.app, flask_test_client=desk.client,
                                           auth=data["auth"])
                result = {}
            elif "waitForBackup" in data:
                desk.engine.hold.set()
                result = desk.engine.saved.wait(10)
            elif "panelError" in data:
                desk.engine.panel_error = data["panelError"]
                result = {}
            elif "panelEnd" in data:
                assert ended.wait(10)
                result = [e for e in peer.get_received() if e["name"] == "cyd_progress"]
            elif "release" in data:
                desk.engine.hold.set()
                finished(desk)
                result = peer.get_received() if peer else []
            elif "asked" in data:
                result = desk.engine.asked
            elif "connect" in data:
                # The app connects to the Marauder board on the port, as Inventory's Connect does.
                connect(desk, data["connect"])
                result = {}
            elif "plug" in data:
                # Another board is registered: the document changes under the page.
                desk.manager.add_device(Device(data["plug"], firmware="bruce"))
                result = {}
            else:
                result = exchange(desk, data)
            print(json.dumps(result, default=str), flush=True)


if __name__ == "__main__":
    browser()


@contextmanager
def completion(desk):
    done = threading.Event()
    emit = desk.io.emit

    def watch(name, payload=None, **how):
        emit(name, payload, **how)
        if isinstance(payload, dict) and payload.get("done"):
            done.set()

    with patch.object(desk.io, "emit", watch):
        yield
        assert done.wait(10)


@pytest.mark.parametrize("when", [
    "before reservation", "after chip", "before echo", "tool echo", "unchanged",
])
def test_erase_checks_usb_at_each_tool(when):
    with desktop() as desk:
        manager = desk.manager
        original = manager.get_device("USB-A")
        visible = [original]
        manager.scan_ports = lambda: visible
        calls = []

        def change():
            visible[:] = [replace(original, serial_number="different")]

        def chip(port, on_line):
            if when == "after chip":
                manager.remove_device(port, gone=True)
                change()
                manager.add_device(visible[0])
            return flash_core.Board("esp32", 4)

        lines = []

        def echo(line):
            lines.append(line)
            if when == "tool echo" and isinstance(line, tool_process.CommandEcho):
                change()

        def erase(port, chip, capture, mark):
            if when == "before echo":
                change()
            return tool_process.run(tool_process.Command(["fake"], mark), echo, echo="fake",
                                    name="fake", silence=1)

        def tool(*args):
            calls.append(visible[0].serial_number)
            raise OSError("test tool")

        post = ask(desk, run.ERASE, port="USB-A")
        decision = post().json["decision"]
        if when == "before reservation":
            change()
        with patch.object(Engine, "erase_outcome", FlashEngine.erase_outcome), \
                patch.object(flash_core, "read_board", chip), \
                patch.object(flash_core, "erase", erase), \
                patch.object(tool_process, "_Tree", tool), completion(desk):
            assert post(decision).status_code == 200
        assert calls == (["private-number"] if when == "unchanged" else [])
        assert any(isinstance(line, tool_process.CommandEcho) for line in lines) == (
            when in ("tool echo", "unchanged"))
        assert not desk.engine.is_port_busy("USB-A")
        if when != "unchanged":
            last = [p for n, p in desk.events if n == "erase_progress" and p.get("done")][-1]
            assert "serial" in last["message"] and not last["success"]


@pytest.mark.parametrize("field", ["vid", "pid", "serial_number", "gone"])
def test_file_staging_never_hands_a_changed_port_to_chip_detection(field):
    with desktop() as desk, staged_for_real(desk) as reads:
        kept_file()
        original = desk.manager.get_device("USB-A")
        copy = flash_core.copy_into

        def stage(*args):
            path = copy(*args)
            visible = [] if field == "gone" else [replace(original, **{field: "1234"})]
            desk.manager.scan_ports = lambda: visible
            return path

        with patch.object(flash_core, "copy_into", stage), completion(desk):
            assert reviewed(desk, run.FILE, **requests()[run.FILE])[2].status_code == 200
        assert reads == []


def test_a_port_listed_before_registration_is_bound_to_its_usb_identity():
    with desktop() as desk:
        scan = [Device("USB-C", serial_number="first")]
        desk.manager.scan_ports = lambda: scan
        rows = desk.client.get("/api/devices", headers=desk.headers).json
        name = next(row for row in rows if row["port"] == "USB-C")["board"]
        body = dict(port="USB-C", confirm=True, board=name)
        scan[0] = Device("USB-C", serial_number="next")
        assert desk.client.post("/api/erase", headers=desk.headers, json=body).status_code == 409
        scan[0] = Device("USB-C", serial_number="first")
        with completion(desk):
            assert desk.client.post("/api/erase", headers=desk.headers, json=body).status_code == 200
        assert len(desk.engine.asked) == 1


def test_a_cable_change_during_pre_backup_stops_the_next_chip_read():
    with desktop() as desk:
        reads = []

        def chip(port, on_line):
            reads.append(port)
            return flash_core.Board("esp32", 1) if len(reads) == 1 else flash_core.Board(None, None)

        def save(argv, capture, **options):
            assert "read_flash" in argv
            Path(argv[-1]).write_bytes(bytes(1024 * 1024))
            desk.manager.scan_ports = lambda: [Device("USB-A", serial_number="other")]
            return 0

        body = requests()[run.FLASH] | {"preBackup": True}
        with patch.object(Engine, "flash_outcome", FlashEngine.flash_outcome), \
                patch.object(flash_core, "read_board", chip), \
                patch.object(flash_core, "esptool_argv", lambda *args: args), \
                patch.object(flash_core, "_run_stream", save), completion(desk):
            assert reviewed(desk, run.FLASH, **body)[2].status_code == 200
        assert reads == ["USB-A"] and len(backup.known()) == 1
        assert any("serial" in p.get("message", "") for n, p in desk.events
                   if n == "flash_progress" and p.get("done"))


@pytest.mark.parametrize("record", ["missing", "empty", "malformed"])
def test_no_restore_decision_can_adopt_a_later_digest(record):
    with desktop() as desk:
        path = Path(backup.folder(), "kept.bin")
        path.write_bytes(b"A" * 64)
        if record != "missing":
            digest = "" if record == "empty" else "z" * 64
            Path(str(path) + ".meta").write_text("chip=esp32\nsha256=" + digest, encoding="utf-8")
        post = ask(desk, run.RESTORE, **requests()[run.RESTORE])
        response = post()
        if response.status_code == 428:
            changed_at_the_route(desk, "api_restore", lambda: kept_backup(content=b"B" * 64))
            response = post(response.json["decision"])
        assert response.status_code == 409 and "SHA-256" in response.json["error"]
        assert finished(desk) == []


@pytest.mark.parametrize("action", ["restore", "flash-file"])
@pytest.mark.parametrize("when", ["blank", "no record"])
def test_an_image_start_needs_a_digest_even_on_the_older_routes(action, when):
    with desktop() as desk, staged_for_real(desk) as reads:
        if action == "restore":
            path = Path(backup.folder(), "kept.bin")
            if when == "blank":
                kept_backup()
            else:
                path.write_bytes(b"A" * 64)
        else:
            path = Path(firmware_files.path_of(kept_file()))
        conn = connect(desk)
        body = dict(name=path.name, port="USB-A", confirm=True)
        if when == "blank":
            body["sha256"] = ""
        with ExitStack() as stack:
            if action == "flash-file" and when == "no record":
                stack.enter_context(patch.object(flash_core, "_sha256_file", side_effect=OSError))
            answer = desk.client.post("/api/" + action, json=body, headers=desk.headers)
        assert answer.status_code == (400 if when == "blank" else 409)
        assert conn.is_connected and finished(desk) == [] and reads == []


@pytest.mark.parametrize("action", ["restore", "flash-file"])
def test_a_staged_image_changed_while_the_chip_is_read_never_reaches_the_writer(action):
    with desktop() as desk, staged_for_real(desk):
        kept_backup()
        kept_file()
        staged = []
        copy = flash_core.copy_into

        def stage(*args):
            staged.append(Path(copy(*args)))
            return str(staged[0])

        def chip(*args):
            staged[0].write_bytes(b"B" * 64)
            return flash_core.Board("esp32", 4)

        body = dict(port="USB-A", confirm=True)
        if action == "restore":
            body.update(name="kept.bin")
        else:
            body.update(name="mine.bin", place="0x1000")
        with patch.object(flash_core, "copy_into", stage), \
                patch.object(flash_core, "read_board", chip), \
                patch.object(flash_core, "esptool_argv", lambda *args: args), \
                patch.object(flash_core, "_run_stream", return_value=1) as writer, completion(desk):
            result = desk.client.post("/api/" + action, json=body, headers=desk.headers)
            assert result.status_code == 200
        assert staged and not writer.called
        assert any(p.get("wrote") is False and "SHA-256" in p.get("message", "")
                   for _, p in desk.events if isinstance(p, dict) and p.get("done"))


def test_reload_tells_the_page_whether_its_reading_still_holds_without_giving_it_out():
    with desktop() as desk:
        def listed():
            return ask(desk, run.LOOK)().json["result"]["boards"][0]

        assert not listed().get("readingId")
        reading = read_version(desk)
        live = listed()
        assert live.get("readingId") and reading not in json.dumps(live)
        connect(desk)
        assert not listed().get("readingId")
        read_version(desk)
        assert listed()["readingId"] != live["readingId"]
        ask(desk, run.CHIP, port="USB-A")()
        assert not listed().get("readingId")


def test_shared_board_id_depends_on_port_and_generation_but_firmware_checks_usb_too():
    with desktop() as desk:
        port = "USB-A"
        board = ask(desk, run.LOOK)().json["result"]["boards"][0]
        generation = desk.manager.generation(port)
        assert board["id"] == hashlib.sha256(json.dumps([port, generation]).encode()).hexdigest()
        post = ask(desk, run.ERASE, port=port)
        decision = post().json["decision"]
        desk.manager.get_device(port).serial_number = "replacement"
        assert post(decision).status_code in (403, 409)
        assert finished(desk) == []


@pytest.mark.parametrize("field", ["vid", "pid", "serial_number"])
@pytest.mark.parametrize("initial", [True, False])
def test_a_same_port_swap_needs_one_new_choice_then_allows_work(field, initial):
    with desktop() as desk:
        port = "USB-A"
        manager = desk.manager
        first = manager.get_device(port)
        link = connect(desk)
        old = shown(desk)[port]
        new = Device(port, name="next", serial_number=first.serial_number)
        setattr(new, field, "1234")
        changes = []
        manager.on_device_connected(lambda device: changes.append(device.name))
        monitor = HotPlugMonitor(manager, interval=0)
        scans = [[new] if initial else [first], [new], [replace(new)]]

        def scan():
            row = scans.pop(0)
            if not scans:
                monitor._stop_event.set()
            return row

        manager.scan_ports = scan
        monitor.run()
        manager.scan_ports = lambda: [new]
        assert changes == ["next"] and not link.is_connected
        assert manager.get_device(port) is new and new.firmware != first.firmware
        current = shown(desk)[port]
        assert current != old
        body = dict(port=port, confirm=True, board=old)
        assert desk.client.post("/api/erase", json=body, headers=desk.headers).status_code == 409
        with completion(desk):
            body["board"] = current
            response = desk.client.post("/api/erase", json=body, headers=desk.headers)
            assert response.status_code == 200
        assert finished(desk) == [("erase", port)]


@pytest.mark.parametrize("action", ["restore_outcome", "flash_file_outcome"])
@pytest.mark.parametrize("how", [{}, {"sha256": ""}, {"sha256": "bad"}, {"sha256": None}])
def test_engine_refuses_unbound_images_before_reserving_a_port(action, how):
    with desktop() as desk, staged_for_real(desk) as reads:
        kept_backup()
        kept_file()
        name = "kept.bin" if action == "restore_outcome" else "mine.bin"
        progress = []
        take = desk.engine._arbiter.reserve
        with patch.object(desk.engine._arbiter, "reserve", wraps=take) as reserve:
            outcome = getattr(desk.engine, action)(
                "USB-A", name, lambda _, line: progress.append(line), **how)
        assert not reserve.called and not reads
        assert outcome.wrote is False and not outcome.ok
        assert progress == [outcome.message] and "SHA-256" in outcome.message


@pytest.mark.parametrize("when", ["before first poll", "after removal", "USB details delayed"])
def test_chip_detection_survives_the_next_usb_poll(when):
    with desktop() as desk:
        dm = desk.manager
        monitor = HotPlugMonitor(dm)
        port = "USB-C"
        board = Device(port, name="adapter", vid="10C4", pid="EA60", serial_number="AAAA")
        others = dm.list_devices()
        visible = list(others)
        dm.scan_ports = lambda: [replace(device) for device in visible]
        if when != "before first poll":
            visible.append(board)
        monitor._poll(initial=True)
        if when == "before first poll":
            visible.append(board)
        else:
            dm.remove_device(port)
        assert dm.get_device(port) is None

        if when == "USB details delayed":
            with patch.object(dm, "scan_ports", return_value=others):
                record = dm.set_detected_chip(port, "esp32s3")
        else:
            record = dm.set_detected_chip(port, "esp32s3")
        detected = record.name, record.serial_number
        generation = dm.generation(port)
        link = connect(desk, port)
        events = []
        dm.on_device_disconnected(lambda d: events.append(("left", d.port)))
        dm.on_device_connected(lambda d: events.append(("connected", d.port)))
        dm.on_device_arrived(lambda d: events.append(("arrived", d.port)))

        monitor._poll()
        assert events == []
        assert dm.get_device(port) is record and record.detected_chip == "esp32s3"
        assert dm.generation(port) == generation
        assert dm.get_connection(port) is link and link.is_connected
        if when != "USB details delayed":
            assert detected == (board.name, "AAAA")
        rows = desk.client.get("/api/devices", headers=desk.headers).json
        row = next(item for item in rows if item["port"] == port)
        assert (row["vid"], row["pid"], row["serial_number"]) == ("10C4", "EA60", "AAAA")
        assert row["connected"] and row["detected_chip"] == "esp32s3"

        board.serial_number = "BBBB"
        monitor._poll()
        assert dm.get_device(port).serial_number == "BBBB"
        assert dm.generation(port) != generation and not link.is_connected
        assert events == [("left", port), ("connected", port), ("arrived", port)]
