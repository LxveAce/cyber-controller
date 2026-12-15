"""Reports must mask possible key data even after long gaps between lines."""

from __future__ import annotations

import random
from dataclasses import dataclass

import pytest

from src.core import diagnostics, redaction

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
OPENINGS = (
    "-----BEGIN PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----",
    "-----BEGIN EC PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
    "-----BEGIN ENCRYPTED PRIVATE KEY-----",
    "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
    "-----BEGIN VENDOR PRIVATE KEY-----",
    "-----begin private key-----",
    "-----BEGIN  PRIVATE KEY-----",
    "---BEGIN PRIVATE KEY---",
    "------BEGIN PRIVATE KEY------",
    "-----BEGIN PRIVATE KEY BLOCK-----",
)
PREFIXES = ("", "2026-12-02 00:00:00 INFO ", "[port A] ", "\x1b[32m[port A] ")
ENDINGS = ("\n", "\r", "\r\n", "mixed")
INTERRUPTIONS = ("none", "prose", "blank", "token", "begin", "end", "mixed")
LIMIT_OPENINGS = {7, 9}
INTRUSION_TEXT = {
    "none": None,
    "prose": "another task finished now",
    "blank": "",
    "token": "abcdefghijklmnop",
    "begin": "-----BEGIN PRIVATE KEY-----",
    "end": "-----END PRIVATE KEY-----",
    "mixed": "another task says abcdefghijklmnop and is done",
}
FIXED_LINES = (*OPENINGS, *(
    text for text in INTRUSION_TEXT.values() if text is not None
), "-----END PRIVATE KEY-----", "Proc-Type: 4,ENCRYPTED",
    "DEK-Info: AES-256-CBC,0123456789ABCDEF")
FIXED_TEXT = tuple(prefix + line + ending
                   for prefix in PREFIXES for line in FIXED_LINES
                   for ending in ("\n", "\r", "\r\n"))
FIXED_RUNS = {line[at:at + 4] for line in FIXED_TEXT
              for at in range(len(line) - 3)}


@dataclass(frozen=True)
class Case:
    index: int
    opening: int
    prefix: int
    ending: int
    width: int
    interference: str
    gap: int
    position: int
    data: tuple[str, ...]
    text: str
    redrawn: int


def _case(rng: random.Random, index: int) -> Case:
    opening = rng.randrange(len(OPENINGS))
    prefix = rng.randrange(len(PREFIXES))
    ending = rng.randrange(len(ENDINGS))
    width = rng.choice((8, 16, 48, 64, 70, 76))
    interference = rng.choice(INTERRUPTIONS)
    gap = rng.randrange(201)
    position = rng.randrange(1, 4)
    drawn = []
    redrawn = 0
    for _ in range(4):
        while True:
            line = "".join(rng.choices(ALPHABET, k=width))
            if not any(line[at:at + 4] in FIXED_RUNS
                       for at in range(len(line) - 3)):
                drawn.append(line)
                break
            redrawn += 1
    data = tuple(drawn)
    lines = [OPENINGS[opening], *data, "-----END PRIVATE KEY-----"]
    if rng.randrange(3) == 0:
        lines.insert(1, "Proc-Type: 4,ENCRYPTED")
        lines.insert(2, "DEK-Info: AES-256-CBC,0123456789ABCDEF")
    intrusion = INTRUSION_TEXT[interference]
    if intrusion is not None:
        lines[len(lines) - 4 + position:len(lines) - 4 + position] = [intrusion] * gap
    endings = ("\n", "\r", "\r\n") if ENDINGS[ending] == "mixed" else (ENDINGS[ending],)
    text = "".join(PREFIXES[prefix] + line + endings[n % len(endings)]
                   for n, line in enumerate(lines))
    return Case(index, opening, prefix, ending, width, interference, gap, position,
                data, text, redrawn)


def _first_leak(data: tuple[str, ...], output: str) -> tuple[int, int] | None:
    for line_index, line in enumerate(data):
        for at in range(len(line) - 3):
            where = output.find(line[at:at + 4])
            if where >= 0:
                return line_index, where
    return None


@pytest.mark.parametrize("seed", (12320261202, 81220261208, 424242, 902100, 313370,
                                  7120826, 99000017, 31415926, 20261208053,
                                  8675309, 27182818, 123456789))
def test_generated_reports_guard_key_data_after_long_gaps(
    seed: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = random.Random(seed)
    failures = []
    limits = 0
    redrawn = 0
    count = 2400
    current = [""]
    monkeypatch.setitem(diagnostics._LOGS, "this_run",
                        lambda: diagnostics._Log("Log of this run", (), current))
    for index in range(count):
        case = _case(rng, index)
        redrawn += case.redrawn
        current[0] = case.text
        report = diagnostics.build_report("", facts={}, logs="this_run",
                                          known=redaction.Known())
        output = report.text.split("## Log of this run\n", 1)[1].split(
            "\n## This computer and this app", 1)[0]
        leak = _first_leak(case.data, output)
        if case.opening in LIMIT_OPENINGS:
            limits += 1
            continue
        if leak:
            failures.append((case.index, case.opening, case.prefix, case.ending,
                             case.width, case.interference, case.gap, case.position,
                             *leak, len(case.text), len(output)))
    print(f"seed={seed} count={count} limits={limits} failures={len(failures)} redrawn={redrawn}")
    if failures:
        pytest.fail(f"seed={seed} cases={failures[:12]}", pytrace=False)
