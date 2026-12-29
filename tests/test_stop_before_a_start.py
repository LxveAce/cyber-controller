"""An emergency stop through a second client while the first is still starting work."""
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace

import pytest

from src.core import safety
from src.core.broadcast import stop_lines
from src.core.device_manager import CTRL_C, MOST_PRESSES, presses_in
from src.core.hostradio import service, wifi_inventory, wifi_sweep
from src.core.macro_recorder import MacroRecorder
from src.core.recon import radio, radio_net
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService
from src.core.serial_handler import WriteDisposition
from src.protocols import PROTOCOLS, GenericProtocol
from src.ui.web import arm_api
from src.ui.web.workspace.handlers.wire_terminal import TERMINAL
from tests.test_hostradio_wifi import ADAPTER
from tests.test_lora_send import setup
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import INTENT, WAIT, Sender, soon
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import COMMANDS, INVOKE
from tests.workspace.test_wire_terminal import desk  # noqa: F401

CHAT = "/api/lora/chat"
MESSAGE = dict(network="meshtastic", text="hello", confirm=True)
SWEEP = "/api/hostradio/sweep"
ADAPTER_REQUEST = {"adapter": ADAPTER["interface"]}
REFUSED = "STOP ALL was pressed before this {} could start. It was not started and sent nothing."


@pytest.fixture
def radios(desk, tmp_path, monkeypatch):  # noqa: F811
    desk.board("COM7")
    desk.start()
    sender, listener, _, audit = setup(tmp_path, monkeypatch)
    listener.submission_lock = RLock()
    wifi = service.build(SimpleNamespace())
    seen = []
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [ADAPTER])
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda scanner: seen.append(scanner) or [])
    desk.field._services.update(lora_sender=sender, lora=listener, hostradio=wifi)
    return SimpleNamespace(send=Sender(desk.app, desk.client), field=desk.field, wifi=wifi,
                           seen=seen, sender=sender, listener=listener, audit=audit)


def stop(radios):
    radios.send._stop_all()
    assert radios.send.answers[-1].status_code == 200
    settle(radios.field)


@pytest.mark.parametrize("when", ["header", "body", "clearing", "after"])
def test_message(radios, when, monkeypatch):
    sender = radios.sender
    if when == "clearing":
        clear = sender._cancel.clear

        def clearing():
            radios.send._stop_all()
            clear()

        monkeypatch.setattr(sender._cancel, "clear", clearing)
    elif when == "after":
        queue = sender._send

        def after(*args):
            stop(radios)
            return queue(*args)

        monkeypatch.setattr(sender, "_send", after)
    post = radios.send
    if when in ("header", "body"):
        answer = post(CHAT, MESSAGE, stopped=True, token=when)
    else:
        answer = post.client.post(CHAT, json=MESSAGE, headers=post.headers)
    settle(radios.field)
    assert post.answers[0].status_code == 200
    radios.listener.offer()
    assert not radios.listener.device.frames
    assert not sender.running()
    if when == "after":
        return
    assert not radios.audit
    assert answer.status_code == 409
    assert answer.json == dict(ok=False, status=409, error=REFUSED.format("message"))
    if when == "clearing":
        monkeypatch.setattr(sender._cancel, "clear", clear)
    assert post.client.post(CHAT, json=MESSAGE, headers=post.headers).json["state"] == "queued"
    radios.listener.offer()
    assert radios.listener.device.frames


@pytest.mark.parametrize("when", ["header", "body", "registering", "after"])
def test_sweep(radios, when, monkeypatch):
    wifi, post = radios.wifi, radios.send
    if when == "registering":
        class Manual(dict):
            def __setitem__(self, key, value):
                post._stop_all()
                super().__setitem__(key, value)

        wifi._manual = Manual()
    elif when == "after":
        monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: stop(radios) or [ADAPTER])
    if when in ("header", "body"):
        answer = post(SWEEP, ADAPTER_REQUEST, stopped=True, token=when)
    else:
        answer = post.client.post(SWEEP, json=ADAPTER_REQUEST, headers=post.headers)
    settle(radios.field)
    assert post.answers[0].status_code == 200
    assert not radios.seen and not wifi.running()
    assert answer.status_code == 409
    if when == "after":
        assert answer.json["reason"] == "Wi-Fi sweep cancelled."
        return
    assert answer.json == dict(ok=False, reason=REFUSED.format("sweep"))
    if when == "registering":
        wifi._manual = {}
    assert post.client.post(SWEEP, json=ADAPTER_REQUEST, headers=post.headers).json["ok"]
    assert len(radios.seen) == 1


def test_no_stop(radios):
    for path, data in [(CHAT, MESSAGE), (SWEEP, ADAPTER_REQUEST)]:
        assert radios.send(path, data, stopped=False).json["ok"]
    radios.listener.offer()
    assert radios.listener.device.frames and len(radios.seen) == 1


COMMAND = "/api/command"
PORT = "COM7"


@pytest.mark.parametrize("token", ["header", "body"])
def test_command_body(desk, token):  # noqa: F811
    board = desk.board(PORT)
    desk.start()
    post = Sender(desk.app, desk.client)
    request = dict(port=PORT, command="help")
    answer = post(COMMAND, request, stopped=True, token=token)
    assert post.answers[0].status_code == 200
    assert board.wire == ["stopscan\n"]
    assert answer.status_code == 409
    assert answer.json == {"error": REFUSED.format("command"),
                           "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}
    assert post.client.post(COMMAND, json=request, headers=post.headers).status_code == 200
    assert board.wire[-1] == "help\n"


def typed(desk, door, command):  # noqa: F811
    request = dict(port=PORT, command=command)
    if door == "socket":
        peer = desk.sio.test_client(desk.app, flask_test_client=desk.client,
                                    auth={"csrf": desk.headers["X-CSRF-Token"]})
        try:
            peer.emit("send_command", dict(request, confirm=True))
            return [event["args"][0]["line"] for event in peer.get_received()
                    if event["name"] == "serial_output"]
        finally:
            peer.disconnect()
    if door == "terminal":
        reading = desk.read(TERMINAL, PORT, command)
        post = desk.ask(reading["send"]["id"], **request)
        reply = post()
        return post(reply.json["decision"]) if reply.status_code == 428 else reply
    return desk.client.post(COMMAND, json=dict(request, confirm=True), headers=desk.headers)


@pytest.mark.parametrize("door", ["route", "socket", "terminal"])
@pytest.mark.parametrize("line", ["help", "stopscan; help", "stopscan", CTRL_C,
                                  CTRL_C * MOST_PRESSES, CTRL_C + "help", "help" + CTRL_C])
def test_waiting_for_macro(desk, tmp_path, monkeypatch, door, line):  # noqa: F811
    flipper = CTRL_C in line
    board = desk.board(PORT, "flipper" if flipper else "marauder")
    first = "info" + board.line_ending
    last = (CTRL_C * MOST_PRESSES).encode() if flipper else "stopscan\n"
    recorder = MacroRecorder(macros_dir=tmp_path)
    desk.start(macro_recorder=recorder)
    post = Sender(desk.app, desk.client)
    held, waiting, release = Event(), Event(), Event()
    original = desk.dm._admitted

    def at_lock(*args, **kwargs):
        waiting.set()
        return original(*args, **kwargs)

    def macro():
        with desk.dm.hold(PORT, desk.dm.bind(PORT)):
            board.write("info")
            held.set()
            assert release.wait(WAIT)

    with ThreadPoolExecutor(2) as pool:
        run = pool.submit(macro)
        try:
            assert held.wait(WAIT)
            monkeypatch.setattr(desk.dm, "_admitted", at_lock)
            reply = pool.submit(typed, desk, door, line)
            assert waiting.wait(WAIT)

            def stop_playback():
                release.set()
                run.result(WAIT)
                reply.result(WAIT)

            with monkeypatch.context() as changes:
                changes.setattr(recorder, "stop_playback", stop_playback)
                post._stop_all()
        finally:
            release.set()
        answer = reply.result(WAIT)
    assert post.answers[0].status_code == 200
    if line in (CTRL_C, CTRL_C * MOST_PRESSES):
        assert board.wire == [first, line.encode(), last]
    elif line == "stopscan":
        assert board.wire == [first, "stopscan\n", last]
    else:
        assert board.wire == [first, last]
        if door == "socket":
            assert f"[{REFUSED.format('command')}]" in answer
        else:
            assert answer.status_code == 409
            assert answer.json["error"] == REFUSED.format("command")


def test_presses_are_one_write_and_never_a_macro_step(desk, tmp_path):  # noqa: F811
    board = desk.board(PORT, "flipper")
    recorder = MacroRecorder(macros_dir=tmp_path)
    desk.start(macro_recorder=recorder)
    recorder.start_recording(PORT)
    assert typed(desk, "route", CTRL_C * 2).status_code == 200
    refused = typed(desk, "route", CTRL_C * (MOST_PRESSES + 1))
    assert refused.status_code == 400
    assert refused.json["disposition"] == WriteDisposition.DEFINITELY_NOT_WRITTEN
    assert board.wire == [(CTRL_C * 2).encode()]
    assert recorder.recording_status()["steps"] == 0


def event(desk, action, **request):  # noqa: F811
    return dict(id=action, request=request, documentId=desk.boot["documentId"],
                revision=desk.boot["revision"],
                registryRevision=desk.client.get(COMMANDS).json["revision"])


def test_terminal_before_the_body_without_review(desk):  # noqa: F811
    board = desk.board(PORT)
    desk.start()
    post = Sender(desk.app, desk.client)
    fields = event(desk, TERMINAL[()], port=PORT, command="help")
    reply = post(INVOKE, fields, stopped=True)
    assert post.answers[0].status_code == 200
    assert reply.status_code == 409 and reply.json["error"] == REFUSED.format("command")
    assert board.wire == ["stopscan\n"]
    assert post.client.post(INVOKE, json=fields, headers=post.headers).status_code == 200
    assert board.wire[-1] == "help\n"


def test_stop_during_version_request(desk):  # noqa: F811
    board = desk.board(PORT)
    desk.start(page="/work/devices/firmware?pane=jobs")
    post = Sender(desk.app, desk.client)
    fields = event(desk, "firmware-jobs.version", port=PORT)
    reply = post(INVOKE, fields, stopped=True)
    assert post.answers[0].status_code == 200
    assert reply.status_code == 200, reply.json
    assert reply.json["result"]["message"] == REFUSED.format("command")
    assert board.wire == ["stopscan\n"]


def overtaken(desk, monkeypatch, firmware, door, line):  # noqa: F811
    """Send *line* by *door* while a second client's STOP ALL lands inside the send."""
    board = desk.board(PORT, firmware)
    desk.start()
    post = Sender(desk.app, desk.client)
    original = desk.dm.send_text

    def interrupted(port, text, **kwargs):
        if kwargs.get("stop") is None:
            post._stop_all()
        return original(port, text, **kwargs)

    monkeypatch.setattr(desk.dm, "send_text", interrupted)
    answer = typed(desk, door, line)
    assert len(post.answers) == 1
    return board, answer, post.answers[0]


@pytest.mark.parametrize("door", ["route", "socket", "terminal"])
@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("firmware,line", [
    ("marauder", "stopscan"), ("lxveos", "disarm"), ("ghost-esp", "blespam -s"),
    ("bw16", "AT+STOP"), ("bruce", "reboot"), ("ghost-esp", "karma stop"),
    ("ghost-esp", "dhcpstarve stop"),
])
def test_stopping_lines_after_stop(desk, monkeypatch, known, door, firmware, line):  # noqa: F811
    board, answer, _ = overtaken(desk, monkeypatch, firmware if known else "unknown", door, line)
    if door == "socket":
        assert f"> {line}" in answer
    else:
        assert answer.status_code == 200, answer.json
    assert board.wire[-1].strip() == line


@pytest.mark.parametrize("door", ["route", "socket", "terminal"])
@pytest.mark.parametrize("known", [True, False])
def test_switching_a_plug_off_is_not_sent_after_stop(desk, monkeypatch, known, door):  # noqa: F811
    line = "tplinktest off"
    board, answer, stopped = overtaken(
        desk, monkeypatch, "ghost-esp" if known else "unknown", door, line)
    # STOP ALL has no line for a board of unknown firmware, and says so with a 409.
    assert stopped.status_code == (200 if known else 409)
    if door == "socket":
        assert f"[{REFUSED.format('command')}]" in answer
        assert f"> {line}" not in answer
    else:
        assert answer.status_code == 409, answer.json
        assert answer.json["error"] == REFUSED.format("command")
    if door == "route":
        assert answer.json["disposition"] == WriteDisposition.DEFINITELY_NOT_WRITTEN
    assert not [text for text in board.wire if line in text]


def test_checked_boards_and_shutdown_leave_the_count_alone(desk):  # noqa: F811
    desk.board(PORT)
    desk.start()
    before = desk.field.admit()
    reply = desk.client.post(INTENT, json={"verb": "stop_all", "ports": [PORT]},
                             headers=desk.headers)
    assert reply.status_code == 200
    desk.field.stop_all()
    assert not before()
    post = Sender(desk.app, desk.client)
    assert post(INTENT, {"verb": "stop_all"}, stopped=True).status_code == 200
    assert before()


def test_checked_stop_after_global_stop(desk):  # noqa: F811
    checked = desk.board(PORT, "flipper")
    other = desk.board("COM8")
    desk.start(page="/work/operate/broadcast")
    post = Sender(desk.app, desk.client)
    fields = event(desk, "broadcast.stop", ports='["COM7"]')
    reply = post(INVOKE, fields, stopped=True)
    assert post.answers[0].status_code == 200
    assert reply.status_code == 200, reply.json
    assert reply.json["result"]["checkedStop"] is True
    assert checked.wire == [(CTRL_C * MOST_PRESSES).encode()] * 2
    assert other.wire == ["stopscan\n"]


def test_lora_stop_and_macro_stop_still_work(radios):
    post = radios.send
    for path in [CHAT + "/stop", "/api/macros/stop"]:
        reply = Sender(post.client.application, post.client)(path, {}, stopped=True, token="body")
        assert reply.status_code == 200


def test_disarm_after_global_stop(desk, monkeypatch):  # noqa: F811
    board = desk.board(PORT, "lxveos")
    desk.start()
    monkeypatch.setattr(arm_api, "answered_within", lambda *args: False)
    post = Sender(desk.app, desk.client)
    reply = post("/api/arm", {"port": PORT, "step": "disarm"}, stopped=True)
    assert reply.status_code == 200
    assert board.wire.count("disarm\n") == 2


@pytest.mark.parametrize("line", [
    "stopscan; stopportal", "  RECON  STOP ", "#STOP*1C", "csimotion stop",
    "loader close", "badusb jiggle_stop", "example ramp-stop", "#TO,3,STOP",
    "AT+STOP", "stopunknown", "customstop", "disconnect", "gpio set PA7 0",
])
def test_ending(line):
    assert safety.ends_something(line)


@pytest.mark.parametrize("line", [CTRL_C, CTRL_C * 2, CTRL_C * MOST_PRESSES,
                                  CTRL_C + "stopscan", "disarm" + CTRL_C])
def test_interrupt_or_stopping_text(line):
    assert safety.ends_something(line)


@pytest.mark.parametrize("line", [
    "", " ; ", "stopscan; help", "stopscan & help", "stopscan | help", "help",
    CTRL_C + "help", "help" + CTRL_C, CTRL_C + "stopscan; help",
    "AT+BEACON=stop", "startportal BusStop", "beaconspam stop", "join -a 0 -p stop",
    "subghz scan 7 stop", "scanap stop", "#TO,3,START", "webauth off", "webuiap off",
    "settings reset", "apps reset 7", "factory_reset", "attack -t sleep", "clearlist",
    "watch clear", "subghz mfcodes clear", "pair clear", "sinkhole log on",
    "gpio set PA7 1", "AT+BLEINIT=1", "AT+BLEINIT=2", "AT+BLESCAN=1",
    "tplinktest off", "TPLINKTEST  OFF", "#to,3,tplinktest off", "tplinktest off; stopscan",
])
def test_held(line):
    assert not safety.ends_something(line)


def test_ending_lines():
    # A held row points into the existing catalogue. Only endings need a concrete command.
    entries = Counter()
    names = {}
    stops = set()
    for firmware, protocol in PROTOCOLS.items():
        if protocol is GenericProtocol:
            continue
        for entry in protocol().get_commands():
            key = firmware, entry.name
            entries[key] += 1
            names[firmware, sha256(entry.name.encode()).hexdigest()[:16]] = entry.name
        stops.update(stop_lines(firmware))
        heard = protocol.HEARS
        if heard:
            stops.update(" ".join(words) for words in (*heard.stops, *heard.restarts))

    listed = Counter()
    endings = set()
    with Path(__file__).with_name("ending_lines.tsv").open(encoding="utf-8") as table:
        for firmware, name, line, verdict in csv.reader(table, delimiter="\t"):
            if line == "=":
                name = names[firmware, name]
                line = name
            listed[firmware, name] += 1
            assert verdict in {"", "ends"}
            assert safety.ends_something(line) == bool(verdict), (firmware, name, line)
            if verdict:
                endings.add(line.casefold())
    assert entries == listed, (entries - listed, listed - entries)
    for stop in stops:
        assert safety.ends_something(stop), stop
        if not presses_in(stop):
            assert stop.casefold() in endings, stop


SCANS = "/api/recon/scans"


@pytest.fixture
def survey(desk, tmp_path):  # noqa: F811
    board = desk.board(PORT)
    desk.start(recon=lambda start_thread: ReconService(
        ScanStore(tmp_path / "scans"), start_thread=start_thread))
    desk.hub._attach_ingestor(PORT, board)
    return SimpleNamespace(board=board, post=Sender(desk.app, desk.client),
                           service=desk.app.extensions["cc_recon"])


@pytest.mark.parametrize("token", ["header", "body"])
def test_survey_body(survey, token):
    post = survey.post
    request = dict(engine="radio", board=PORT, mode="wifi")
    answer = post(SCANS, request, stopped=True, token=token)
    assert post.answers[0].status_code == 200
    if answer.status_code == 202:
        soon(lambda: len(survey.board.wire) > 1)
    assert survey.board.wire == ["stopscan\n"]
    assert answer.status_code == 409
    assert answer.json == {"error": "busy", "message": REFUSED.format("scan")}
    assert not survey.service.list()
    assert post.client.post(SCANS, json=request, headers=post.headers).status_code == 202
    soon(lambda: len(survey.board.wire) > 1)


@pytest.mark.parametrize("mode", ["wifi", "ping"])
def test_registered_job_cannot_write_after_stop(survey, monkeypatch, mode):
    post, service = survey.post, survey.service

    def stopped(*args):
        post._stop_all()
        return ""

    if mode == "ping":
        monkeypatch.setattr(radio_net, "_quiet", stopped)
    else:
        launch = service._launch

        def delaying(*args):
            stopped()
            return launch(*args)

        monkeypatch.setattr(service, "_launch", delaying)
    answer = post.client.post(SCANS, json=dict(engine="radio", board=PORT, mode=mode, confirm=True),
                              headers=post.headers)
    assert answer.status_code == 202, answer.json
    scan = answer.json["scan"]["id"]
    soon(lambda: scan not in service._live)
    assert post.answers[0].status_code == 200
    assert survey.board.wire == ["stopscan\n"] * (2 if mode == "ping" else 1)
    result = service.get(scan)[0]
    assert result.state == "failed"
    assert result.message.startswith(REFUSED.format("command"))


def stop_the_board(post):
    post.answers.append(post.other.post(
        INTENT, json={"verb": "stop_all", "ports": [PORT]}, headers=post.headers))
    assert post.answers[-1].json["sent"] == 1


@pytest.mark.parametrize("mode", ["wifi", "ping"])
def test_a_job_older_than_a_stop_for_its_board_writes_no_start_line(survey, monkeypatch, mode):
    post, service = survey.post, survey.service
    if mode == "ping":
        def quiet(*args):
            stop_the_board(post)
            return ""
        monkeypatch.setattr(radio_net, "_quiet", quiet)
    else:
        launch = service._launch

        def delaying(*args):
            stop_the_board(post)
            return launch(*args)
        monkeypatch.setattr(service, "_launch", delaying)
    request = dict(engine="radio", board=PORT, mode=mode, confirm=True)
    answer = post.client.post(SCANS, json=request, headers=post.headers)
    assert answer.status_code == 202, answer.json
    scan = answer.json["scan"]["id"]
    soon(lambda: scan not in service._live or len(survey.board.wire) > 2)
    assert survey.board.wire == ["stopscan\n"] * (2 if mode == "ping" else 1)
    result = service.get(scan)[0]
    assert result.state == "failed"
    assert result.message.startswith(safety.STOPPED_BOARD.format(PORT, "command"))


def test_a_survey_whose_body_arrives_during_a_stop_for_its_board_is_not_started(survey):
    post = survey.post
    post._stop_all = lambda: stop_the_board(post)
    request = dict(engine="radio", board=PORT, mode="wifi")
    answer = post(SCANS, request, stopped=True)
    assert (answer.status_code, answer.json) == (
        409, {"error": "board", "message": safety.STOPPED_BOARD.format(PORT, "scan")})
    assert not survey.service.list()
    assert survey.board.wire == ["stopscan\n"]
    assert post.client.post(SCANS, json=request, headers=post.headers).status_code == 202
    soon(lambda: len(survey.board.wire) > 1)


@pytest.mark.parametrize("how", ["global", "cancel", "close"])
def test_survey_can_always_send_its_stop(survey, how, monkeypatch):
    post, service = survey.post, survey.service
    started = Event()

    def wait(link, wanted, *args, **kwargs):
        if wanted == radio.MODES["wifi"].started:
            started.set()
        return True

    monkeypatch.setattr(radio.Link, "wait_for", wait)
    answer = post(SCANS, dict(engine="radio", board=PORT, mode="wifi"), stopped=False)
    assert answer.status_code == 202, answer.json
    scan = answer.json["scan"]["id"]
    assert started.wait(WAIT)
    if how == "global":
        post._stop_all()
        assert post.answers[0].status_code == 200
    if how == "close":
        post.client.application.extensions["cc_begin_close"]()
    else:
        reply = post.client.post(f"{SCANS}/{scan}/cancel", json={}, headers=post.headers)
        assert reply.status_code == 200
    soon(lambda: scan not in service._live)
    assert survey.board.wire == ["scanall\n"] + ["stopscan\n"] * (2 if how == "global" else 1)


def test_stop_during_survey_confirmation(desk, survey):  # noqa: F811
    desk.open_page("/work/scan/wifi")
    fields = event(desk, "wifi.start", port=PORT)
    review = desk.client.post(INVOKE, json=fields, headers=desk.headers)
    assert review.status_code == 428, review.json
    headers = {"X-Workspace-Confirm": "true", "X-Workspace-Decision": review.json["decision"]}
    reply = survey.post(INVOKE, fields, stopped=True, headers=headers)
    assert survey.post.answers[0].status_code == 200
    assert reply.status_code == 409 and reply.json["error"] == REFUSED.format("scan")
    assert not survey.service.list()
    assert survey.board.wire == ["stopscan\n"]
