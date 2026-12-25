"""A step's reply check answers just as Python's own search would, and never holds the app."""

from __future__ import annotations

import random
import re
import threading
import time

import pytest

from src.core.macro_recorder import (
    MAX_MACHINE,
    MAX_PATTERN,
    PATTERN_STATES,
    REPLY_SEARCHED,
    compile_reply_pattern,
    pattern_refusal,
)

SEED = 20261224
PATTERNS = 3000
REPLIES_EACH = 8

_LETTERS = ["a", "b", "A", "_", " ", "7", "\u00e9", "\n", "\\.", "\U0001F600"]
_CLASSES = ["[ab]", "[^a]", "[a-c]", "\\d", "\\w", "\\s", "\\W", "[^\\w]", ".", "[\U0001F600a]",
            "[^\\n]", "[_7]"]
_ANCHORS = ["^", "$", "\\b"]
_REPEATS = ["*", "+", "?", "{0}", "{0,}", "{1,2}", "{2}", "{0,3}", "{2,}", "*?", "+?", "??"]
_FLAGS = ["", "", "", "", "(?i)", "(?s)", "(?m)", "(?a)", "(?im)"]
_REPLY_ALPHABET = "abAB _7\u00e9\n.\U0001F600"


def _piece(rng: random.Random, depth: int) -> str:
    roll = rng.random()
    if roll < 0.12:
        return rng.choice(_ANCHORS)
    if roll < 0.22 and depth < 2:
        inner = "|".join(_sequence(rng, depth + 1) for _ in range(rng.randint(1, 3)))
        opening = rng.choice(["(", "(?:", "(?:", "(?i:"])
        atom = opening + inner + ")"
    else:
        atom = rng.choice(_LETTERS if rng.random() < 0.5 else _CLASSES)
    if rng.random() < 0.35:
        atom += rng.choice(_REPEATS)
    return atom


def _sequence(rng: random.Random, depth: int) -> str:
    return "".join(_piece(rng, depth) for _ in range(rng.randint(0, 4)))


def _patterns():
    rng = random.Random(SEED)
    made = 0
    while made < PATTERNS:
        pattern = rng.choice(_FLAGS) + _sequence(rng, 0)
        try:
            re.compile(pattern)
        except re.error:
            continue
        made += 1
        yield pattern, ["".join(rng.choice(_REPLY_ALPHABET) for _ in range(rng.randint(0, 10)))
                        for _ in range(REPLIES_EACH)]


def test_the_check_agrees_with_pythons_search_on_generated_patterns():
    checked = refused = 0
    disagreements = []
    for pattern, replies in _patterns():
        if pattern_refusal(pattern):
            refused += 1
            continue
        machine = compile_reply_pattern(pattern)
        for reply in replies:
            began = time.perf_counter()
            wanted = re.search(pattern, reply) is not None
            # The generated patterns and replies are short, so Python's search ends quickly.
            assert time.perf_counter() - began < 0.05
            checked += 1
            if machine.search(reply) != wanted:
                disagreements.append((pattern, reply, wanted))
    assert disagreements == []
    # Only constructs outside the allowed list, such as a repeated anchor, are refused.
    assert refused < PATTERNS // 10 and checked > PATTERNS * REPLIES_EACH * 9 // 10


HAND_CASES = [
    ("^OK$", ["OK", "OK\n", "OK\n\n", "xOK", "OK x", "", "\nOK"]),
    ("(?m)^OK$", ["x\nOK\ny", "x\nOK", "OKx\n", "\nOK\n"]),
    ("OK$", ["OK\nx", "OK\n", "OK"]),
    ("^", ["", "a"]), ("$", ["", "\n"]), ("^$", ["", "\n", "\n\n", "a"]),
    ("(?m)^$", ["a\n\nb", "a\nb"]),
    ("\\b", ["", " ", "a", " a", "a ", "_", "\u00e9", "7", "\U0001F600", "-"]),
    ("\\bOK\\b", ["(OK)", "xOK", "OK_", "OK.", "OK\u00e9", " OK "]),
    ("(?a)\\w\\b", ["\u00e9", "e", "e\u00e9"]),
    ("a\\b\\b\\bb", ["ab", "a b"]),
    ("[^a]", ["a", "\n", "b", "\U0001F600"]), ("[^\\w]", ["a", "_", "-", "\u00e9"]),
    ("a.b", ["a\nb", "ab", "a\U0001F600b"]), ("(?s)a.b", ["a\nb"]),
    ("x{0}", ["", "y"]), ("ax{0}b", ["ab", "axb"]), ("a{0,}b", ["b", "aab"]),
    ("a{2,3}b", ["ab", "aab", "aaaab"]), ("a{2}", ["a", "aa"]), ("a{0,2}$", ["", "aaa"]),
    ("(|a)b", ["b", "ab"]), ("(a|)*b", ["b", "aab"]), ("(?:|)", [""]), ("a(|b|c)d", ["ad", "acd"]),
    ("(ab)+c", ["abc", "ababc", "ac"]), ("(a|ab)(c|bcd)(d*)", ["abcd", "acd"]),
    ("(?i)ok", ["OK", "oK", "o"]), ("(?i:o)K", ["oK", "ok"]),
    (".*Scan started", ["foo Scan started", "Scan start"]),
    ("^\\d+\\s+OK", ["12  OK", "12OK", " 12 OK"]),
    ("Scan.*done", ["Scan ... done", "Scan\ndone"]),
    (".*error.*", ["an error here", "err"]),
    ("rssi: -?\\d+", ["rssi: -40", "rssi: x"]),
    ("(OK|ready) \\d+ dBm", ["ready 4 dBm", "OK dBm"]),
    ("ready|done", ["done", "dome"]),
]


@pytest.mark.parametrize("pattern, replies", HAND_CASES, ids=[case[0] for case in HAND_CASES])
def test_the_check_agrees_with_pythons_search_on_hand_cases(pattern, replies):
    assert pattern_refusal(pattern) == ""
    machine = compile_reply_pattern(pattern)
    for reply in replies:
        assert machine.search(reply) == (re.search(pattern, reply) is not None), reply


def test_the_starter_macros_reply_patterns_agree_with_pythons_search():
    import json
    from pathlib import Path

    folder = Path(__file__).resolve().parent.parent / "src" / "core" / "default_macros"
    patterns = {step.get("expected_response") for path in folder.glob("cc_*.json")
                for step in json.loads(path.read_text(encoding="utf-8"))["steps"]
                if step.get("expected_response")}
    replies = ["", "OK", "ready\n", "Scan started", "done", "> ", "error", "rssi: -40"]
    for pattern in patterns:
        assert pattern_refusal(pattern) == "", pattern
        machine = compile_reply_pattern(pattern)
        for reply in replies:
            assert machine.search(reply) == (re.search(pattern, reply) is not None)


WIDE = "".join(chr(0x10000 + i * 37) for i in range(120))

ONCE_SLOW = {
    "an open repeat before a long required one": ".*[ab]{341,}",
    "choices before a long required repeat": "a{0,2}a{0,2}.*[ab]{341,}",
    "two long required repeats": "[ab]{500,}[ab]{500,}",
    "boundaries after an open repeat": "[ab ]{0,3}.*" + "\\b" * 120 + "X",
    "empty groups after an open repeat": ".*" + "()" * 120 + "X",
    "a negated class of emoji": "[^" + WIDE + "]*X",
    "the largest machine allowed": "(?:\\w|\\b){0,%d}X" % ((MAX_MACHINE - 2) // 10),
    "many empty choices under a count": "(?:" + "|" * 40 + "){0,22}X",
    "many empty choices under two counts": "(?:(?:" + "|" * 40 + "){0,4}){0,4}X",
    "many empty choices under two counts, nothing after": "(?:(?:" + "|" * 40 + "){0,4}){0,4}",
    "many empty choices under two counts of ten": "(?:(?:" + "|" * 48 + "){0,10}){0,10}X",
    "many empty choices under two large counts": "(?:(?:" + "|" * 40 + "){0,30}){0,30}X",
    "one choice many times": "(?:" + "|".join(["a"] * 20) + "){0,38}X",
    "two open repeats": ".*.*.*X",
}


def _worst_replies():
    size = REPLY_SEARCHED
    yield ("ab" * size)[:size]
    yield "a" * size
    yield ("a " * size)[:size]
    yield "\U0001F600" * size
    run = "a" * 340 + "z"
    yield (run * 4)[:size]


def _longest_hold(work) -> float:
    """The longest a thread that wakes every 10 ms waits past its time while *work* runs."""
    done = threading.Event()
    late = [0.0]

    def tick():
        while not done.is_set():
            began = time.perf_counter()
            time.sleep(0.01)
            late[0] = max(late[0], time.perf_counter() - began - 0.01)

    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    time.sleep(0.03)
    try:
        work()
    finally:
        done.set()
        ticker.join(5)
    return late[0]


@pytest.mark.parametrize("pattern", ONCE_SLOW.values(), ids=ONCE_SLOW.keys())
def test_a_once_slow_pattern_is_refused_or_answered_without_holding_the_app(pattern):
    refusal = pattern_refusal(pattern)
    if refusal:
        assert refusal == PATTERN_STATES or len(pattern) > MAX_PATTERN
        return
    machine = compile_reply_pattern(pattern)
    # Each character follows each state and edge at most once; the match state is not counted.
    assert machine.size <= MAX_MACHINE + 1

    def run():
        for reply in _worst_replies():
            began = time.perf_counter()
            machine.search(reply[-REPLY_SEARCHED:])
            # Measured at most about 90 ms at the bound; the ceiling leaves room for a busy machine.
            assert time.perf_counter() - began < 0.5
    assert _longest_hold(run) < 0.05


def test_pythons_own_search_held_the_app_where_the_check_does_not():
    pattern, reply = ".*.*.*X", "a" * 600
    assert _longest_hold(lambda: re.search(pattern, reply)) > 0.05
    machine = compile_reply_pattern(pattern)
    assert _longest_hold(lambda: machine.search(reply)) < 0.05


REFUSED_WITH_ADVICE = {
    "(?=ready)": "such as ready instead of (?=ready)",
    "(?<=a)b": "Write the text you expect in its place",
    "(ab)\\1": "such as (ab)ab instead of (ab)\\1",
    "(a)?(?(1)b|c)": "Write the choices with |",
    "(?>ab)": "such as a* instead of a*+",
    "a*+": "such as a* instead of a*+",
    "\\Aok": "with ^, not \\A",
    "ok\\Z": "with $, not \\Z",
    "a\\Bb": "such as a[a-z] for a\\B",
    "a{2000}": "such as \\d+ for \\d{1,5000}",
    "\\d{1,500}": "such as \\d+ instead of \\d{1,200}",
    "(": "put a backslash before it",
    "x" * (MAX_PATTERN + 1): "such as Scan started instead of the whole line",
}


@pytest.mark.parametrize("pattern, advice", REFUSED_WITH_ADVICE.items(),
                         ids=[repr(key[:12]) for key in REFUSED_WITH_ADVICE])
def test_a_refused_pattern_says_what_to_write_instead(pattern, advice):
    assert advice in pattern_refusal(pattern)


@pytest.mark.parametrize("pattern", [".*Scan started", "^\\d+\\s+OK", "(?i)ready|done",
                                     "(ab)+c", "(OK|ready)*!"])
def test_patterns_a_person_writes_are_accepted(pattern):
    assert pattern_refusal(pattern) == ""


NESTED_EMPTY = {
    "an empty group counted four deep": "((((){1000}){1000}){1000}){1000}",
    "an empty plain group counted four deep": "((((?:){1000}){1000}){1000}){1000}",
    "a count of none counted three deep": "(((a{0}){1000}){1000}){1000}",
    "a boundary counted two deep": "((\\b){1000}){1000}",
}


@pytest.mark.parametrize("pattern", NESTED_EMPTY.values(), ids=NESTED_EMPTY.keys())
def test_a_counted_empty_part_is_refused_or_built_without_holding_the_app(pattern):
    finished = threading.Event()

    def check_and_build():
        if not pattern_refusal(pattern):
            compile_reply_pattern(pattern).search("a" * REPLY_SEARCHED)
        finished.set()

    def run():
        # The work runs on its own thread so that a build that never ends fails here.
        threading.Thread(target=check_and_build, daemon=True).start()
        assert finished.wait(5)
    assert _longest_hold(run) < 0.05
    assert pattern_refusal(pattern) == PATTERN_STATES


@pytest.mark.parametrize("pattern", ["()", "(?:)", "a{0}b", "()()()", "(){100}"])
def test_an_empty_part_a_person_writes_is_still_accepted(pattern):
    assert pattern_refusal(pattern) == ""
    assert compile_reply_pattern(pattern).search("ab") == (re.search(pattern, "ab") is not None)


def test_a_stop_ends_a_search_at_the_bound_within_a_character():
    machine = compile_reply_pattern("(?:\\w|\\b){0,%d}X" % ((MAX_MACHINE - 2) // 10))
    reply = "a" * REPLY_SEARCHED
    stop = threading.Event()
    set_at = []

    def stop_soon():
        time.sleep(0.005)
        set_at.append(time.perf_counter())
        stop.set()

    threading.Thread(target=stop_soon, daemon=True).start()
    found = machine.search(reply, stop.is_set)
    returned = time.perf_counter()

    assert found is None
    # Measured well under a millisecond; the ceiling leaves room for a busy machine.
    assert returned - set_at[0] < 0.02


def test_a_stop_during_a_reply_check_ends_the_run_by_the_stop_path(tmp_path):
    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
    from tests.support.macro_runs import NO_BOARD

    recorder = MacroRecorder(macros_dir=tmp_path)
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap", 0, "(?:\\w|\\b){0,%d}X" % ((MAX_MACHINE - 2) // 10)),
        MacroStep("sniffbeacon"), MacroStep("stopscan")])
    sent: list[str] = []
    ended: list[tuple[bool, str]] = []

    def reply(_timeout):
        def stop_soon():
            time.sleep(0.005)
            recorder.stop_playback()
        threading.Thread(target=stop_soon, daemon=True).start()
        return "a" * REPLY_SEARCHED

    recorder.play(macro, sent.append, armed=True, async_=False, read_response=reply,
                  complete_callback=lambda ok, message: ended.append((ok, message)),
                  **{**NO_BOARD, "firmware": "marauder"})

    assert sent == ["scanap", "stopscan"]
    [(ok, message)] = ended
    assert ok is False and message.startswith("Stopped at step 1/3")
    assert "did not match" not in message and " met " not in message


@pytest.mark.parametrize("reply, when", [("nothing here", "on its last look"),
                                         ("Scan started", "after it answered")],
                         ids=["no match, stop on the search's last look",
                              "a match, stop right after the search answered"])
def test_a_stop_that_comes_as_a_reply_check_ends_wins_over_its_answer(tmp_path, monkeypatch,
                                                                     reply, when):
    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep, ReplyPattern
    from tests.support.macro_runs import NO_BOARD

    recorder = MacroRecorder(macros_dir=tmp_path)
    search = ReplyPattern.search

    def search_then_stop(self, text, stopped=None):
        looks = [0]

        def last_look():
            looks[0] += 1
            if when == "on its last look" and looks[0] == len(text) + 1:
                recorder.stop_playback()
                return False
            return stopped()
        found = search(self, text, last_look)
        assert found is not None
        if when == "after it answered":
            recorder.stop_playback()
        return found

    monkeypatch.setattr(ReplyPattern, "search", search_then_stop)
    macro = Macro("m", device_protocol="marauder", steps=[
        MacroStep("scanap", 0, "Scan started"), MacroStep("sniffbeacon"), MacroStep("stopscan")])
    sent: list[str] = []
    ended: list[tuple[bool, str]] = []

    recorder.play(macro, sent.append, armed=True, async_=False,
                  read_response=lambda _timeout: reply,
                  complete_callback=lambda ok, message: ended.append((ok, message)),
                  **{**NO_BOARD, "firmware": "marauder"})

    assert sent == ["scanap", "stopscan"]
    [(ok, message)] = ended
    assert ok is False and message.startswith("Stopped at step 1/3")
    assert "did not match" not in message and " met " not in message
