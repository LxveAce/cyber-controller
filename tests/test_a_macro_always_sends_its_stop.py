"""A macro is checked whole when it is loaded, a run that ends early still sends the steps the
board's firmware reads as a stop, and a run holds its port while two boards can play at once."""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

import pytest

from src.core.device_manager import Origin, SendRefused
from src.core.macro_catalog import MacroInvalid
from src.core.macro_recorder import (
    NO_STOP_KNOWN,
    STOP_FROM_LABEL,
    Macro,
    MacroRecorder,
    MacroStep,
    Playback,
)
from tests.support.macro_runs import NO_BOARD
from tests.test_target_action_run import Bench
from tests.test_web_send_gate import settings  # noqa: F401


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
                            **{**NO_BOARD, **more})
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
                  complete_callback=lambda ok, message: ended.append((ok, message)), **NO_BOARD)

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

    recorder.play(macro, send, async_=False, **NO_BOARD)

    assert tried == ["scanap"]


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def _board_run(bench, port: str):
    bound = bench.dm.bind(port)
    return dict(
        port=port,
        hold=lambda on_stop: bench.dm.hold(port, bound, on_stop=on_stop),
        firmware="marauder",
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


def _ends_early(device_protocol: str, firmware: str, *stops: str):
    macro = Macro("m", device_protocol=device_protocol, steps=[
        MacroStep("scanap"), MacroStep("sniffbeacon", 0, "never printed"), *map(MacroStep, stops)])
    return _played(MacroRecorder(macros_dir=Path(tempfile.mkdtemp())), macro,
                   reply="nothing", firmware=firmware)


def test_the_connected_board_s_firmware_picks_the_stop_and_not_the_macro_s_label():
    _, sent, ended = _ends_early("marauder", "ghost-esp", "stopscan", "stop")

    assert sent == ["scanap", "sniffbeacon", "stop"]
    assert "Stop step 4 was sent." in ended[0][1]


def test_an_attack_label_gives_the_stop_of_its_firmware_when_the_board_s_is_not_known():
    _, sent, _ = _ends_early("marauder-attack", "", "stopscan")

    assert sent == ["scanap", "sniffbeacon", "stopscan"]


def test_a_board_whose_stop_line_is_not_known_ends_saying_no_stop_was_sent():
    _, sent, ended = _ends_early("", "", "stopscan")

    assert sent == ["scanap", "sniffbeacon"]
    assert ended[0][1].endswith(NO_STOP_KNOWN)


def test_a_failing_progress_display_does_not_end_the_run(tmp_path):
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("info"), MacroStep("stopscan")])

    def progress(_index, _total, _message):
        raise RuntimeError("the page went away")

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro,
                                   progress_callback=progress)

    assert started and sent == ["scanap", "info", "stopscan"]
    assert ended == [(True, "Playback complete")]


def test_a_caller_cannot_leave_out_the_port_or_its_hold(tmp_path):
    with pytest.raises(TypeError):
        MacroRecorder(macros_dir=tmp_path).play(Macro("m", steps=[MacroStep("scanap")]),
                                                lambda _line: None, async_=False)


def test_the_web_run_holds_the_port_for_the_whole_macro(monkeypatch, settings):  # noqa: F811
    from tests.test_web_send_gate import Rig

    apps: list = []
    rig = Rig(monkeypatch, apps)
    conn = rig.open("COM7", firmware="marauder")
    recorder = MacroRecorder(macros_dir=Path(tempfile.mkdtemp()))
    recorder.save_macro(Macro("two", device_protocol="marauder",
                              steps=[MacroStep("scanap"), MacroStep("scansta")]))
    held: list[str] = []
    hold = rig.dm.hold

    def watched(port, bound, **kwargs):
        held.append(port)
        return hold(port, bound, **kwargs)

    monkeypatch.setattr(rig.dm, "hold", watched)
    rig.start(macro_recorder=recorder)
    try:
        assert rig.post("/api/macros/run", {"name": "two", "port": "COM7"}).status_code == 202
        deadline = time.monotonic() + 5
        while len(conn.wire) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()

    assert held == ["COM7"]
    assert conn.wire == ["scanap\n", "scansta\n"]


class _ClockBreaks(threading.Event):
    def wait(self, timeout=None):
        raise RuntimeError("the clock broke")


def test_an_error_between_two_sends_still_sends_the_stop_steps(tmp_path):
    playback = Playback(0)
    playback.stopped = _ClockBreaks()
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("info", delay_ms=10), MacroStep("stopscan")])

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro, playback=playback)

    assert started and sent == ["scanap", "stopscan"]
    assert ended[0][0] is False and ended[0][1].startswith("Playback error: the clock broke")
    assert "Stop step 3 was sent." in ended[0][1]


@pytest.mark.parametrize("pattern, rule", [
    ("a" * 257, "at most 256 characters"),
    (r"(ok)\1", "may hold only"),
    (r"OK(?=\r)", "may hold only"),
    (r"(a+)+b", "repeat only one character"),
    (r"(?:x|(\d*)*)y", "repeat only one character"),
    (r"(a|aa)*b", "repeat only one character"),
    (r"(?:a|.)*b", "repeat only one character"),
    (r".*.*.*X", "more than one open-ended repeat"),
    (r".*.*X", "more than one open-ended repeat"),
    (r"\w*\w*-", "more than one open-ended repeat"),
    ("(a|aa)" * 40 + "X", "too many ways"),
    ("(a|aa)" * 5 + "X", "too many ways"),
    ("a?" * 20 + "X", "too many ways"),
    (r"x{2000}", "at most 1000"),
    (r"a{99999999999}", "not a valid pattern"),
], ids=["too long", "backreference", "lookahead", "nested repeat", "nested repeat in a branch",
        "repeated choice", "repeated choice with any", "three open repeats", "two open repeats",
        "two open word repeats", "forty choices", "five choices", "twenty optionals", "count",
        "count past any size"])
def test_a_pattern_whose_search_has_no_bound_is_refused_at_load(tmp_path, pattern, rule):
    recorder = MacroRecorder(macros_dir=tmp_path)
    path = _saved(tmp_path, "slow", [
        {"command": "scanap", "delay_ms": 0, "expected_response": ""},
        {"command": "info", "delay_ms": 0, "expected_response": pattern}])

    with pytest.raises(MacroInvalid) as refused:
        recorder.load_macro(path)

    words = str(refused.value)
    assert "slow.json" in words and "steps[1]" in words and rule in words
    assert recorder.list_saved_macros() == []


def test_a_handed_macro_with_a_nested_repeat_sends_nothing(tmp_path):
    macro = Macro("m", device_protocol="marauder",
                  steps=[MacroStep("scanap"), MacroStep("info", 0, "(a+)+b")])

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro)

    assert (started, sent) == (False, [])
    assert "repeat only one character" in ended[0][1]


def test_only_the_end_of_a_long_reply_is_searched(tmp_path):
    macro = Macro("m", device_protocol="marauder", steps=[MacroStep("scanap", 0, "Scan started")])

    _, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro,
                             reply="Scan started" + "." * 1024, firmware="marauder")

    assert sent == ["scanap"]
    assert ended[0][0] is False and "did not match" in ended[0][1]


@pytest.mark.parametrize("value", ["lab\nreboot", "lab\rreboot", "lab\x00"],
                         ids=["line feed", "carriage return", "nul"])
def test_a_value_that_puts_a_control_character_in_a_line_is_not_sent(tmp_path, value):
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("ssid -a -n {{TARGET_SSID}}"), MacroStep("stopscan")])

    started, sent, ended = _played(MacroRecorder(macros_dir=tmp_path), macro,
                                   variables={"TARGET_SSID": value}, firmware="marauder")

    assert started and sent == ["scanap", "stopscan"]
    [(ok, message)] = ended
    assert ok is False
    assert "Step 2 of 3 was not sent" in message and "TARGET_SSID" in message
    assert "Stop step 3 was sent." in message and value not in message


class _Cut(BaseException):
    """An interruption outside the Exception hierarchy, like Ctrl+C or SystemExit."""


def test_a_send_cut_by_an_interruption_still_sends_the_stop_steps_then_goes_on(tmp_path):
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("info"), MacroStep("stopscan")])
    sent: list[str] = []

    def send(command: str) -> None:
        sent.append(command)
        if command == "info":
            raise _Cut()

    ended: list[tuple[bool, str]] = []
    with pytest.raises(_Cut):
        MacroRecorder(macros_dir=tmp_path).play(
            macro, send, async_=False, armed=True,
            complete_callback=lambda ok, message: ended.append((ok, message)),
            **{**NO_BOARD, "firmware": "marauder"})

    assert sent == ["scanap", "info", "stopscan"]
    assert "Stop step 3 was sent." in ended[0][1]


def test_a_run_cut_in_a_delay_still_sends_the_stop_steps(tmp_path):
    playback = Playback(0)

    class _CutWait(threading.Event):
        def wait(self, timeout=None):
            raise _Cut()

    playback.stopped = _CutWait()
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("info", delay_ms=10), MacroStep("stopscan")])

    sent: list[str] = []
    with pytest.raises(_Cut):
        MacroRecorder(macros_dir=tmp_path).play(
            macro, sent.append, async_=False, armed=True, playback=playback,
            **{**NO_BOARD, "firmware": "marauder"})

    assert sent == ["scanap", "stopscan"]


def test_a_stop_picked_from_the_label_is_not_called_the_board_s_stop(tmp_path):
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap"), MacroStep("sniffbeacon", 0, "never printed"), MacroStep("stopscan")])

    _, sent, by_label = _played(MacroRecorder(macros_dir=tmp_path), macro, reply="nothing",
                                firmware="")
    _, _, by_board = _played(MacroRecorder(macros_dir=tmp_path), macro, reply="nothing",
                             firmware="marauder")

    assert sent == ["scanap", "sniffbeacon", "stopscan"]
    assert by_label[0][1].endswith(STOP_FROM_LABEL)
    assert "Stop step 3 was sent." in by_board[0][1] and STOP_FROM_LABEL not in by_board[0][1]


@pytest.mark.parametrize("pattern", ["", "^OK$", "ready|done", r"rssi: -?\d+",
                                     r"(OK|ready) \d+ dBm", r"\d+ dBm", ".*error.*",
                                     "Scan.*done", r"\bOK\b", r"(?:a|b)*c"])
def test_a_plain_pattern_is_accepted(pattern):
    from src.core.macro_recorder import pattern_refusal

    assert pattern_refusal(pattern) == ""


def test_a_bad_pattern_in_one_macro_leaves_the_others_listed(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    _saved(tmp_path, "slow", [{"command": "info", "delay_ms": 0,
                               "expected_response": "a{99999999999}"}])
    _saved(tmp_path, "fine", [{"command": "info", "delay_ms": 0, "expected_response": "^OK$"}])

    assert [entry["name"] for entry in recorder.list_saved_macros()] == ["fine"]


# Characters beyond U+FFFF, which a class tests one by one.
WIDE = "".join(chr(0x10000 + i * 37) for i in range(60))
CATEGORIES = r"\w\W\s\S\d\D" * 40

WORST_ACCEPTED = {
    "four ways before an open repeat": "[ab]{0,3}.*[ab][XY]",
    "an open repeat then classes": ".*" + "[ab]" * 7 + "[XY]",
    "an open repeat then a count": ".*[ab]{7}[XY]",
    "an optional then an open repeat": "[ab]?.*[ab][ab][ab][XY]",
    "a required open repeat then classes": "[ab]+" + "[ab]" * 7 + "[XY]",
    "an open repeat then letters": ".*aaaaaaaX",
    "sixteen ways and no open repeat": "(ab|a)(ab|a)(ab|a)(ab|a)" + "a" * 200 + "X",
    "an open repeat then empty groups": ".*" + "(?:)" * 60 + "X",
    "an open repeat of eight emoji and categories": "[" + WIDE[:8] + CATEGORIES[:200] + "]*X",
    "an open repeat then a category": r".*\W[ab]{3}X",
    "an open repeat then classes ignoring case": r"(?i).*[ab]{3}X",
}


def _replies():
    """Replies a search does the most work on: the pattern's own letters, runs of them broken
    by a letter or a space at several spacings, emoji, and letters that change with case."""
    size = 1024
    yield ("ab" * size)[:size]
    yield "a" * size
    yield ("a " * size)[:size]
    yield "\U0001F600" * size
    yield ("\U0001F600a 7" * size)[:size]
    yield ("\u00e9\u0130\u212a" * size)[:size]
    for every in (2, 32, 128, 341):
        run = ("ab" * every)[:every - 1] + "z"
        yield (run * (size // every + 1))[:size]


@pytest.mark.parametrize("pattern", WORST_ACCEPTED.values(), ids=WORST_ACCEPTED.keys())
def test_the_slowest_accepted_patterns_search_a_full_reply_quickly(pattern):
    import re

    from src.core.macro_recorder import MAX_PATTERN, REPLY_SEARCHED, pattern_refusal

    assert pattern_refusal(pattern) == "" and len(pattern) <= MAX_PATTERN
    compiled = re.compile(pattern)
    for reply in _replies():
        began = time.perf_counter()
        compiled.search(reply[-REPLY_SEARCHED:])
        # Measured at most about 31 ms here; the ceiling leaves room for a busy machine.
        assert time.perf_counter() - began < 0.25


@pytest.mark.parametrize("pattern, rule", [
    (r".*[ab]{341,}", "more than one open-ended repeat"),
    ("[ab ]{0,3}.*" + r"\b" * 120 + "X", "searched quickly"),
    (".*" + "()" * 120 + "X", "searched quickly"),
    ("[ab]{0,3}.*" + "a{0}" * 60 + "X", "searched quickly"),
    ("[ab]{0,3}.*" + "^" * 240 + "X", "searched quickly"),
    ("[^" + WIDE[:40] + "]*X", "beyond U+FFFF"),
    ("[ab]{0,3}.*[" + WIDE[:9] + "]", "beyond U+FFFF"),
    (".*[^" + WIDE[:8] + "]{7}X", "searched quickly"),
    (r".*\W{7}X", "searched quickly"),
    (r"(?i).*[ab]{7}X", "searched quickly"),
    (r".*(?i:[a-z]{7})X", "searched quickly"),
    (r"a{0,2}a{0,2}.*[ab]{341,}", "more than one open-ended repeat"),
    (r"[ab]{500,}[ab]{500,}", "more than one open-ended repeat"),
    (r"[ab]{0,7}.*[XY]", "searched quickly"),
    (r"[ab]{0,15}.*[XY]", "searched quickly"),
    (".*" + "[ab]" * 9 + "[XY]", "searched quickly"),
    (".*" + "a" * 70 + "X", "searched quickly"),
], ids=["a long required repeat at the end", "boundaries after an open repeat",
        "empty groups after an open repeat", "empty repeats after an open repeat",
        "a run of anchors after an open repeat", "a negated class of forty emoji",
        "a class of nine emoji", "a negated class of eight emoji after an open repeat",
        "a category after an open repeat", "classes ignoring case after an open repeat",
        "a group ignoring case after an open repeat", "choices then a long required repeat at the end",
        "two long required repeats", "eight ways before an open repeat",
        "sixteen ways before an open repeat", "ten classes after an open repeat",
        "seventy letters after an open repeat"])
def test_a_pattern_whose_search_costs_too_much_is_refused(pattern, rule):
    from src.core.macro_recorder import pattern_refusal

    assert rule in pattern_refusal(pattern)


@pytest.mark.parametrize("pattern", [r".*[ab]{341,}", r"a{0,2}a{0,2}.*[ab]{341,}"])
def test_the_reported_patterns_are_refused_before_any_search(pattern):
    from src.core.macro_recorder import pattern_refusal

    assert pattern_refusal(pattern) != ""
