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


def _best(name: str, pattern: re.Pattern[str], text: str) -> float:
    started = time.perf_counter()
    _run(name, pattern, text)
    pilot = time.perf_counter() - started
    repeats = 1 if pilot >= 0.01 else min(1000, max(1, int(0.01 / max(pilot, 1e-6))))
    measures = []
    for _ in range(3):
        started = time.perf_counter()
        for _ in range(repeats):
            _run(name, pattern, text)
        measures.append((time.perf_counter() - started) / repeats)
    return min(measures)


def test_compiled_report_patterns_grow_less_than_threefold_per_doubling() -> None:
    patterns = sorted(
        (name, pattern) for name, pattern in vars(redaction).items()
        if name.startswith("_") and isinstance(pattern, re.Pattern)
    )
    patterns.extend((name, inspect.getclosurevars(rule).nonlocals["pattern"])
                    for name, rule in (("_HOME_CONFIG", redaction._home(("C:/Users/Example",))),
                                       ("_PORTS_CONFIG", redaction._ports((), {}))))
    worst = (0.0, "", "")
    for name, pattern in patterns:
        for label, unit in SHAPES:
            samples = [(unit * (size // len(unit) + 1))[:size] for size in SIZES]
            for _ in range(3):
                times = [_best(name, pattern, sample) for sample in samples]
                ratios = [times[1] / times[0], times[2] / times[1]]
                ratio = max(ratios)
                if ratio < 3:
                    break
            if ratio > worst[0]:
                worst = (ratio, name, repr(label))
            if ratio >= 3:
                measurements = (name, repr(label), *(round(t, 6) for t in times),
                                *(round(r, 2) for r in ratios))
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
started = time.perf_counter()
done = redaction.redact(text, redaction.Known())
print(f'{time.perf_counter() - started:.6f} {done.key_lines}')
"""
    try:
        ran = subprocess.run([sys.executable, "-c", script, shape],
                             cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        pytest.fail(f"shape={shape} exceeded 10-second process bound", pytrace=False)
    if ran.returncode:
        pytest.fail(f"shape={shape} process exit={ran.returncode}", pytrace=False)
    seconds, marked = ran.stdout.strip().split()
    print(f"shape={shape} seconds={seconds} key_lines={marked}")
    if float(seconds) > 8:
        pytest.fail(f"shape={shape} seconds={seconds} exceeded 8-second scan bound",
                    pytrace=False)
    if shape == "before_begin" and int(marked) != 1:
        pytest.fail(f"shape={shape} key_lines={marked} expected=1", pytrace=False)
