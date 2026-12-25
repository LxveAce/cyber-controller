"""A macro is checked whole when it is loaded, a run that ends early still sends the steps the
board's firmware reads as a stop, and a run holds its port while two boards can play at once."""
from __future__ import annotations

import json
import threading

import pytest

from src.core.device_manager import Origin, SendRefused
from src.core.macro_catalog import MacroInvalid
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from tests.test_target_action_run import Bench


def _saved(folder, name: str, steps: list[dict]) -> str:
    path = folder / f"{name}.json"
    path.write_text(json.dumps({"name": name, "description": "", "device_protocol": "marauder",
                                "created_at": "2026-01-01T00:00:00+00:00", "steps": steps}),
                    encoding="utf-8")
    return str(path)


def _played(recorder: MacroRecorder, macro: Macro, *, reply: str = "", **more):
    sent: list[str] = []
    ended: list[tuple[bool, str]] = []
    started = recorder.play(macro, sent.append, armed=True, async_=False,
                            read_response=lambda _timeout: reply,
                            complete_callback=lambda ok, message: ended.append((ok, message)),
                            **more)
    return started, sent, ended


def test_a_macro_whose_second_step_has_a_broken_pattern_is_refused_at_load(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    path = _saved(tmp_path, "broken", [
        {"command": "scanap", "delay_ms": 0, "expected_response": ""},
        {"command": "stopscan", "delay_ms": 0, "expected_response": "["}])

    with pytest.raises(MacroInvalid) as refused:
        recorder.load_macro(path)

    assert "broken.json" in str(refused.value) and "steps[1]" in str(refused.value)
    assert recorder.list_saved_macros() == []


def test_a_hand_edited_step_with_a_key_no_step_has_is_refused_at_load(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    path = _saved(tmp_path, "odd", [{"command": "scanap", "repeat": 3}])

    with pytest.raises(MacroInvalid) as refused:
        recorder.load_macro(path)

    assert "odd.json" in str(refused.value) and "steps[0]" in str(refused.value)
    assert recorder.list_saved_macros() == []


def test_a_macro_handed_to_playback_with_a_broken_pattern_sends_nothing(tmp_path):
    macro = Macro("m", steps=[MacroStep("scanap"), MacroStep("info", 0, "[")],
                  device_protocol="marauder")

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro)

    assert (started, sent) == (False, [])
    assert ended and ended[0][0] is False and "step 2" in ended[0][1].lower()


@pytest.mark.parametrize("speed", [-1.0, 0.0, float("nan"), float("inf"), 1000.0, True])
def test_a_speed_that_is_not_a_bounded_positive_number_is_refused(tmp_path, speed):
    macro = Macro("m", steps=[MacroStep("scanap"), MacroStep("info", 500, "ok")])

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro, reply="ok",
                                   speed_multiplier=speed)

    assert (started, sent) == (False, [])
    assert ended and ended[0][0] is False


def test_an_expectation_that_fails_at_step_two_still_sends_the_trailing_stop(tmp_path):
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("sniffbeacon", 0, "never printed"),
        MacroStep("info"), MacroStep("stopscan")])

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro, reply="nothing")

    assert started and sent == ["scanap", "sniffbeacon", "stopscan"]
    [(ok, message)] = ended
    assert ok is False
    assert "Step 2 of 4" in message
    assert "Stop step 4 was sent." in message and "Step 3 was not sent." in message


def test_a_stopped_run_still_sends_its_stop_step(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("info", 100), MacroStep("stopscan")])
    sent: list[str] = []
    ended: list[tuple[bool, str]] = []

    def send(command: str) -> None:
        sent.append(command)
        if command == "scanap":
            recorder.stop_playback()

    recorder.play(macro, send, async_=False,
                  complete_callback=lambda ok, message: ended.append((ok, message)))

    assert sent == ["scanap", "stopscan"]
    assert "Stop step 3 was sent." in ended[0][1]


def test_a_run_whose_first_step_never_went_sends_no_stop(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("stopscan")])
    tried: list[str] = []

    def send(command: str) -> None:
        tried.append(command)
        raise SendRefused("COM3 has no live connection. Nothing was sent.")

    recorder.play(macro, send, async_=False)

    assert tried == ["scanap"]


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def _board_run(bench, port: str):
    bound = bench.dm.bind(port)
    return dict(
        port=port,
        hold=lambda: bench.dm.hold(port, bound),
        send_command=lambda text: bench.dm.send_text(port, text, origin=Origin.STEP,
                                                     bound=bound),
    )


def test_two_boards_play_at_once(bench, tmp_path):
    first, second = bench.plug("COM3"), bench.plug("COM4")
    recorder = MacroRecorder(macros_dir=tmp_path)
    go_on = threading.Event()
    ended: dict[str, tuple[bool, str]] = {}
    done = {port: threading.Event() for port in ("COM3", "COM4")}

    def finish(port):
        def complete(ok, message):
            ended[port] = (ok, message)
            done[port].set()
        return complete

    first.on_write = lambda: go_on.wait(5)
    one = _board_run(bench, "COM3")
    assert recorder.play(Macro("a", steps=[MacroStep("scanap")]), one.pop("send_command"),
                         complete_callback=finish("COM3"), **one)
    two = _board_run(bench, "COM4")
    assert recorder.play(Macro("b", steps=[MacroStep("scansta")]), two.pop("send_command"),
                         complete_callback=finish("COM4"), **two)
    assert done["COM4"].wait(5)
    go_on.set()
    assert done["COM3"].wait(5)

    assert ended["COM3"][0] and ended["COM4"][0]
    assert (first.wire, second.wire) == (["scanap"], ["scansta"])


def test_a_second_writer_waits_for_the_run_to_let_go_of_the_port(bench, tmp_path):
    board = bench.plug("COM3")
    recorder = MacroRecorder(macros_dir=tmp_path)
    finished = threading.Event()
    typed: list[threading.Thread] = []

    def type_a_line():
        bench.dm.send_text("COM3", "info", origin=Origin.PERSON)

    def after_first_line():
        if not typed:
            typed.append(threading.Thread(target=type_a_line, daemon=True))
            typed[0].start()

    board.on_write = after_first_line
    run = _board_run(bench, "COM3")
    assert recorder.play(Macro("m", steps=[MacroStep("scanap"), MacroStep("scansta", 300)]),
                         run.pop("send_command"),
                         complete_callback=lambda ok, message: finished.set(), **run)
    assert finished.wait(5)
    typed[0].join(5)

    assert board.wire == ["scanap", "scansta", "info"]


def test_a_run_on_a_port_another_action_holds_sends_nothing_and_says_so(bench, tmp_path):
    board = bench.plug("COM3")
    recorder = MacroRecorder(macros_dir=tmp_path)
    ended: list[tuple[bool, str]] = []
    finished = threading.Event()
    run = _board_run(bench, "COM3")

    def complete(ok, message):
        ended.append((ok, message))
        finished.set()

    with bench.dm.hold("COM3", bench.dm.bind("COM3")):
        recorder.play(Macro("m", steps=[MacroStep("scanap")]), run.pop("send_command"),
                      complete_callback=complete, **run)
        assert finished.wait(5)

    assert board.wire == []
    assert ended[0][0] is False and "COM3" in ended[0][1]
