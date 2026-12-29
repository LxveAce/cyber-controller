"""Board-shaped report text must not make the redactor scan quadratically."""

from __future__ import annotations

import inspect
import itertools
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.core import redaction

HANG = 120
SIZES = (10000, 20000, 40000)
CHARS = ("-", " ", "A", "=", "1", "[", "\x1b", "\t")
SHAPES = [(c, c) for c in CHARS] + [(a + b, a + b) for a, b in itertools.combinations(CHARS, 2)]


def _run(name: str, pattern: re.Pattern[str], text: str) -> None:
    if name in {"_KEY_LINE", "_LAST_PART", "_SECRET_VALUE", "_TO_THE_LAST_SLASH", "_WORD"}:
        pattern.match(text)
    elif name in {"_ANY_CASE", "_GROUP", "_KEY_DATA", "_PAIRS"}:
        pattern.fullmatch(text)
    elif name in {"_DIGITS", "_BLANKS", "_LEADING_ZEROS"}:
        pattern.sub("0", text)
    elif name == "_NAME_PARTS":
        pattern.split(text)
    elif name == "_LINE_END":
        pattern.findall(text)
    elif name in {"_ADDRESS", "_ESCAPE_OF_A_URL", "_LINE", "_MAC", "_PORTS_CONFIG", "_PUTTY_PRIVATE"}:
        sum(1 for _ in pattern.finditer(text))
    else:
        pattern.search(text)


def _best(name: str, pattern: re.Pattern[str], text: str, floor: float) -> float:
    # Each measure runs until the clock shows *floor* seconds of work. A count taken from one
    # first run is too small whenever that run was slow, and the measure is then noise.
    measures = []
    for _ in range(3):
        runs = 0
        started = time.perf_counter()
        while True:
            _run(name, pattern, text)
            runs += 1
            spent = time.perf_counter() - started
            if spent >= floor:
                break
        measures.append(spent / runs)
    return min(measures)


def test_compiled_report_patterns_grow_less_than_threefold_per_doubling() -> None:
    patterns = sorted(
        (name, pattern) for name, pattern in vars(redaction).items()
        if name.startswith("_") and isinstance(pattern, re.Pattern)
    )
    patterns.extend((name, inspect.getclosurevars(rule).nonlocals["pattern"])
                    for name, rule in (("_HOME_CONFIG", redaction._home(("C:/Users/Example",))),
                                       ("_PORTS_CONFIG", redaction._ports((), {}))))
    # Threefold for each doubling, over the whole span. Work that grows with the text is
    # fourfold from the shortest sample to the longest and work that grows with its square is
    # sixteenfold. The ends are compared, since one slow measure of a middle sample then makes
    # one step look steep and the next flat, and says nothing about the pattern.
    limit = 3.0 ** (len(SIZES) - 1)
    worst = (0.0, "", "")
    for name, pattern in patterns:
        for label, unit in SHAPES:
            samples = [(unit * (size // len(unit) + 1))[:size] for size in SIZES]
            # A span that looks steep is measured again over more work before it counts.
            for floor in (0.01, 0.03, 0.1):
                times = [_best(name, pattern, sample, floor) for sample in samples]
                growth = times[-1] / times[0]
                if growth < limit:
                    break
            if growth > worst[0]:
                worst = (growth, name, repr(label))
            if growth >= limit:
                measurements = (name, repr(label), *(round(t, 6) for t in times),
                                round(growth, 2))
                pytest.fail(f"nonlinear={measurements}", pytrace=False)
    print(f"patterns={len(patterns)} shapes={len(SHAPES)} worst={worst}")


@pytest.mark.parametrize("shape", ("one_line", "before_begin", "two_lines"))
def test_adversarial_dashes_fit_the_report_time_limit(shape: str) -> None:
    script = """
import sys, time
from src.core import redaction
MIB = 1_048_576
begin = '-----BEGIN PRIVATE KEY-----'
shape = sys.argv[1]
text = {'one_line': '-' * MIB,
        'before_begin': '-' * MIB + '\\n' + begin,
        'two_lines': ('-' * (MIB // 2) + '\\n') * 2}[shape]
started = time.process_time()
done = redaction.redact(text, redaction.Known())
print(f'{time.process_time() - started:.6f} {done.key_lines}')
"""
    try:
        ran = subprocess.run([sys.executable, "-c", script, shape],
                             cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=HANG)
    except subprocess.TimeoutExpired:
        pytest.fail(f"shape={shape} exceeded {HANG}-second process bound", pytrace=False)
    if ran.returncode:
        pytest.fail(f"shape={shape} process exit={ran.returncode}", pytrace=False)
    seconds, marked = ran.stdout.strip().split()
    print(f"shape={shape} cpu_seconds={seconds} key_lines={marked}")
    if float(seconds) > 8:
        pytest.fail(f"shape={shape} cpu_seconds={seconds} exceeded 8-second CPU limit",
                    pytrace=False)
    if shape == "before_begin" and int(marked) != 1:
        pytest.fail(f"shape={shape} key_lines={marked} expected=1", pytrace=False)
