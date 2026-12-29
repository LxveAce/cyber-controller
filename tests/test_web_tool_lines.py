"""What the same job tells a signed-in page here and one on another computer."""

import errno
import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import serial

from src.core.backends import sd_backend
from src.core.cross_comm import EventBus, TargetPool
from src.core.cyd_detect import CydResult, _read_report
from src.core.device_manager import DeviceManager
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FlashEngine,
    FlashOutcome,
    RestoreOutcome,
)
from src.core.redaction import Known
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.crack_file_api import HERE
from src.ui.web.server_lifecycle import WorkTracker
from src.ui.web.tool_lines import ELSEWHERE, ToolLines
from tests.test_sd_workspace import DRIVE, IMAGE
from tests.test_web_board_api import PORT, TOKEN, kept, mine

PRIVATE = r'Robin 02:13:24:35:46:57 "C:\Users\Robin\desk\private.bin" password=made-up-value'
COMMAND = "$ program --private-flag " + PRIVATE
WRONG = ("A fatal error occurred: Failed to connect to ESP32: Wrong boot mode detected (0x13)! "
         "The chip needs to be in download mode.")
USEFUL = [
    "Erasing flash (this may take a while)...",
    "Writing at 0x00000000... (100 %)",
    "Wrote 1048576 bytes at 0x00000000 in 1.0 seconds.",
    "Hash of data verified.",
    "esptool.py can not exit the download mode over USB. To run the app, reset the chip manually.",
    "A fatal error occurred: No serial data received.",
    WRONG,
    "[hint] HOLD the BOOT button",
    "[note] Press the board's reset button to start it.",
    "[variant] Board A",
    "[exit 2]",
    "[error] the image needs 8MB of flash",
    "[arriving] 2 MB of 8 MB",
    "Flash complete",
    "Flash failed",
]


def signed_in(app, io, address):
    client = app.test_client()
    client.environ_base.update(REMOTE_ADDR=address, HTTP_HOST="localhost")
    with client.session_transaction() as session:
        session.update(authenticated=True, cred_gen=app.extensions["cc_web_credentials"].generation,
                       csrf="tok", user="admin", sd_drives=[DRIVE])
    page = io.test_client(app, flask_test_client=client, auth={"csrf": "tok"},
                          headers={"Host": "localhost"})
    assert page.is_connected()
    return client, page


@pytest.fixture
def pages(monkeypatch, tmp_path, request):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    known = Known(user_names=("Robin",), homes=(r"C:\Users\Robin",))
    monkeypatch.setattr(Known, "here", lambda: known)
    monkeypatch.setattr(WorkTracker, "dispatch", lambda self, start, work, *a, **kw: work())
    manager = DeviceManager()
    manager.add_device(Device(port=PORT, name="test board"))
    manager.scan_ports = manager.list_devices
    engine = FlashEngine()
    app, io = create_app(manager, engine, EventBus(), TargetPool(), host_shell_loopback=True,
                         trusted_proxies=getattr(request, "param", None))
    try:
        client, local = signed_in(app, io, "127.0.0.1")
        _, remote = signed_in(app, io, "192.0.2.5")
        yield client, engine, local, remote
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def received(page):
    return [(event["name"], event["args"][0]) for event in page.get_received()
            if event["name"].endswith(("_progress", "_busy"))]


def check_pages(pages, path, body, event, messages):
    client, _, local, remote = pages
    response = client.post(path, json=body, headers=TOKEN)
    assert response.status_code == 200, response.json
    here, away = received(local), received(remote)
    assert [data["message"] for _, data in here] == messages
    assert len(away) == len(here)
    for private in ("Robin", "02:13:24:35:46:57", "Users", "desk", "private.bin", "made-up-value",
                    "--private-flag"):
        assert private not in repr(away)
    progress = "flash_progress" if event == "flash_busy" else event
    assert [name for name, _ in here] == [progress] * (len(here) - 1) + [event]
    key = "flash" if "flash" in response.json else "work"
    for (name, raw), (other, safe) in zip(here, away, strict=True):
        assert other == name
        assert raw[key] == response.json[key]
        assert safe == {**raw, "message": raw["masked"]}
        if raw["message"] == COMMAND:
            assert safe["message"] == "$ [withheld]"
        elif raw["message"] != PRIVATE:
            assert safe["message"] == raw["message"]
    return here


@pytest.mark.parametrize("busy", [False, True])
def test_flash(pages, busy):
    lines = [COMMAND, *USEFUL, PRIVATE]

    def flash(port, profile, progress_callback, **options):
        for line in lines:
            progress_callback(37, line)
        return FlashOutcome(False, message=PRIVATE, busy=busy, wrote=False)

    pages[1].flash_outcome = flash
    events = check_pages(pages, "/api/flash", {"profile_id": "Bruce", "port": PORT},
                         "flash_busy" if busy else "flash_progress", [*lines, PRIVATE])
    assert all(data["percent"] == 37 for _, data in events[:-1])
    assert bool(events[-1][1].get("done")) is not busy


@pytest.mark.parametrize("job, outcome", [
    ("backup", BackupOutcome(False, PRIVATE)),
    ("restore", RestoreOutcome(False, PRIVATE)),
    ("erase", EraseOutcome(False, PRIVATE)),
    ("flash-file", FlashOutcome(False, PRIVATE)),
])
def test_board_job(pages, job, outcome):
    def run(*args, **options):
        progress = args[-1]
        progress(30, COMMAND)
        progress(48, PRIVATE)
        return outcome

    body = {"port": PORT, "confirm": True}
    if job == "restore":
        body["name"] = kept()
    if job == "flash-file":
        mine()
        body["name"] = "mine.bin"
    name = job.replace("-", "_")
    setattr(pages[1], name + "_outcome", run)
    events = check_pages(pages, "/api/" + job, body, name + "_progress",
                         [COMMAND, PRIVATE, PRIVATE])
    assert [data["percent"] for _, data in events] == [30, 48, 0]
    assert events[-1][1]["done"]


def test_panel(pages):
    def detect(port, progress, **options):
        progress(PRIVATE)
        return CydResult(responded=True)

    pages[1].detect_cyd = detect
    check_pages(pages, "/api/board/cyd", {"port": PORT, "confirm": True}, "cyd_progress",
                ["Detecting panel…", "Probe reported no CYD display."])


def test_panel_report_lock_conflict_keeps_the_firmware_warning(pages, monkeypatch):
    def refuse(handle):
        raise serial.SerialException(errno.EAGAIN, PRIVATE)

    monkeypatch.setattr(serial.Serial, "open", refuse)
    pages[1].detect_cyd = lambda port, **options: _read_report(port)
    warning = ("Another program holds the port. The firmware state is unknown. "
               "Check the board before retrying.")
    events = check_pages(pages, "/api/board/cyd", {"port": PORT, "confirm": True},
                         "cyd_progress", [warning])
    assert events[-1][1]["status"] == "unknown"


def test_card(pages, monkeypatch):
    def write(profile, asset, device, progress_callback, **options):
        progress_callback(20, "[sd] writing")
        progress_callback(50, COMMAND)
        progress_callback(60, PRIVATE)
        return False

    pages[1].flash_sd_image = write
    monkeypatch.setattr(sd_backend, "discover_images", lambda profile, log: [IMAGE])
    body = {"profile": "pwnagotchi", "device": DRIVE["device"], "confirm": True,
            "image": IMAGE["name"], "url": IMAGE["url"]}
    events = check_pages(pages, "/api/sd/write", body, "sd_progress",
                         ["[sd] writing", COMMAND, PRIVATE, PRIVATE])
    assert events[1][1]["phase"] == "writing"
    assert events[-1][1]["verified"] is False


@pytest.mark.parametrize("pages", [["127.0.0.1"]], indirect=True)
def test_even_loopback_gets_masked_lines_behind_a_trusted_proxy(pages):
    client, engine, local, remote = pages
    engine.flash_outcome = lambda *a, **kw: FlashOutcome(False, COMMAND)
    response = client.post("/api/flash", json={"port": PORT, "profile_id": "Bruce"}, headers=TOKEN)
    assert response.status_code == 200, response.json
    events = received(local)
    assert events == received(remote)
    assert events[0][1]["message"] == events[0][1]["masked"] == "$ [withheld]"


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


ENDINGS = Path(__file__).parent / "golden/flash/endings"


@pytest.mark.parametrize("path", sorted(ENDINGS.rglob("*.json")), ids=lambda path: path.name)
def test_golden_endings(path):
    lines = ToolLines(Known())
    values = list(strings(json.loads(path.read_text(encoding="utf-8"))))
    assert values
    changes = {line: masked for line in values if (masked := lines.masked(line)) != line}
    assert changes == {}


def test_firmware_card_lines():
    lines = ToolLines(Known())
    path = Path(__file__).parent / "fixtures/flash_tool_lines.json"
    for event in json.loads(path.read_text(encoding="utf-8")):
        assert lines.masked(event["message"]) == event["masked"]


@pytest.mark.parametrize("phrase", [
    "Failed to connect to ESP32-S3: ",
    "Pre-flash backup did not pass: ",
    "[backup] WARNING: could NOT detect flash size, or pass an explicit size. ",
])
def test_a_reason_after_fixed_words_is_still_private(phrase):
    lines = ToolLines(Known(user_names=("Robin",)))
    masked = lines.masked(phrase + PRIVATE)
    for private in ("Robin", "02:13:24:35:46:57", "Users", "desk", "private.bin", "made-up-value"):
        assert private not in masked


def test_only_the_fixed_words_survive_between_private_details():
    lines = ToolLines(Known(user_names=("Robin",)))
    assert lines.masked("Robin: " + WRONG) == "<user>: " + WRONG
    warning = "[backup] WARNING: could NOT detect flash size for Robin, or pass an explicit size."
    assert lines.masked(warning) == warning.replace("Robin", "<user>")
    assert "made-up-value" not in lines.masked("pass made-up-value")
    assert "made-up-value" not in lines.masked("connect network made-up-value")


@pytest.mark.parametrize("payload", [{}, {"message": None}, {"message": 42}])
def test_without_a_text_message_both_rooms_get_the_original(payload):
    io = Mock()
    ToolLines(Known()).tell(io, "event", payload)
    assert io.emit.call_args_list == [call("event", payload, to=HERE),
                                      call("event", payload, to=ELSEWHERE)]


def test_one_mask_for_both_rooms():
    io = Mock()
    lines = ToolLines(Known())
    lines.masked = Mock(return_value="safe")
    payload = {"message": PRIVATE}
    lines.tell(io, "event", payload)
    lines.masked.assert_called_once_with(PRIVATE)
    assert io.emit.call_args_list == [
        call("event", {"message": PRIVATE, "masked": "safe"}, to=HERE),
        call("event", {"message": "safe", "masked": "safe"}, to=ELSEWHERE),
    ]
    assert payload == {"message": PRIVATE}


def test_pre_flash_failure_can_include_the_programmers_diagnosis():
    line = ("Pre-flash backup did not pass: Backup failed. esptool said: "
            "Failed to connect to ESP32: No serial data received. Nothing was written.")
    assert ToolLines(Known()).masked(line) == line


def test_a_diagnostic_inside_a_labelled_password_does_not_end_the_password():
    line = 'password="Failed to connect to ESP32: made-up-value"'
    assert "made-up-value" not in ToolLines(Known()).masked(line)
