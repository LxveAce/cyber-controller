"""A report must never expose four consecutive characters of key data after a recognized header. A
header cut short inside PRIVATE is outside the mask's vocabulary, so those cases are counted
separately.
"""

from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timezone

import pytest

from src.core import diagnostics, redaction

COUNT = 3000
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
DRESSES = ("", "2026-12-08 12:00:00 INFO ", "[port Alpha] ", "\x1b[32m[port Alpha] ",
           "I (135) board: ")
ENDINGS = ("\n", "\r", "\r\n", "mixed")
OPENINGS = {
    "pem": "-----BEGIN PRIVATE KEY-----",
    "rsa": "-----BEGIN RSA PRIVATE KEY-----",
    "ec": "-----BEGIN EC PRIVATE KEY-----",
    "dsa": "-----BEGIN DSA PRIVATE KEY-----",
    "encrypted": "-----BEGIN ENCRYPTED PRIVATE KEY-----",
    "openssh": "-----BEGIN OPENSSH PRIVATE KEY-----",
    "pgp": "-----BEGIN PGP PRIVATE KEY BLOCK-----",
    "ssh2": "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
}
BETWEEN = ("other task finished at channel six", "", "192.168.2.30", "00 11 22 33 44 55 66 77",
           "access_token=harmlessvalue", "-----END PRIVATE KEY-----",
           "-----BEGIN PRIVATE KEY-----")
GAPS = (0, 1, 2, 31, 32, 33, 64, 120, 200, 350)
PUTTY_HEAD = ["PuTTY-User-Key-File-3: ssh-rsa", "Encryption: none", "Comment: test",
              "Public-Lines: 1", "AAAAB3NzaC1yc2EAAAADAQABAAA=", "Private-Lines: 4"]
PUTTY_MAC = "Private-MAC: 0000000000000000000000000000000000000000"
ENCRYPTED_HEAD = ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,0123456789ABCDEF"]


def _grams(text: str) -> set[str]:
    return {text[at:at + 4] for at in range(len(text) - 3)}


def _clear(report_words: str) -> set[str]:
    """Four-character runs already present in the report or surrounding text could give false
    positives.
    """
    return _grams("\n".join((*OPENINGS.values(), *BETWEEN, *DRESSES, *PUTTY_HEAD, PUTTY_MAC,
                             *ENCRYPTED_HEAD, report_words)))


def _draw(rng: random.Random, width: int, clear: set[str]) -> str:
    while True:
        line = "".join(rng.choices(ALPHABET, k=width))
        if not _grams(line) & clear:
            return line


def _case(rng: random.Random, index: int, clear: set[str]) -> tuple[str, list[str], tuple]:
    """A source holding one key, its four lines of data, and what the source was made of."""
    kind = (*OPENINGS, "putty")[index % 9]
    dress = rng.randrange(len(DRESSES))
    ending = ENDINGS[rng.randrange(len(ENDINGS))]
    gap = GAPS[rng.randrange(len(GAPS))]
    between = rng.randrange(len(BETWEEN))
    variant = ("plain" if kind == "putty" else
               rng.choice(("plain", "plain", "plain", "cut_dashes", "doubled", "cut_word")))
    width = rng.choice((16, 24, 48, 64, 76))
    data = [_draw(rng, width, clear) for _ in range(4)]
    if kind == "putty":
        lines = [*PUTTY_HEAD, *data, PUTTY_MAC]
        insert_at = 7 + rng.randrange(3)
    else:
        opening = OPENINGS[kind]
        if variant == "cut_dashes":
            opening = opening.rstrip("-")
        elif variant == "cut_word":
            opening = opening[:opening.find("PRIVATE") + 3]
        lines = [opening, opening] if variant == "doubled" else [opening]
        if kind in {"encrypted", "ssh2"}:
            lines += ENCRYPTED_HEAD
        lines += [*data, "-----END PRIVATE KEY-----"]
        insert_at = lines.index(data[1]) + rng.randrange(3)
    lines[insert_at:insert_at] = [BETWEEN[between]] * gap
    ends = ("\n", "\r", "\r\n") if ending == "mixed" else (ending,)
    text = "".join(DRESSES[dress] + line + ends[at % len(ends)] for at, line in enumerate(lines))
    return text, data, (kind, variant, dress, ending, gap, between)


@pytest.mark.parametrize("seed", (170120261208, 882143, 700031, 81226, 5150, 2718281))
def test_no_four_letters_of_a_key_after_a_known_first_line_are_in_a_report(seed, monkeypatch):
    log = [""]
    monkeypatch.setitem(diagnostics._LOGS, "this_run",
                        lambda: diagnostics._Log("Log of this run", (), log))
    words = diagnostics.build_report("-----BEGIN PRIVATE KEY-----", facts={}, logs="this_run",
                                     known=redaction.Known(), now=NOW).text
    clear = _clear(words)
    rng = random.Random(seed)
    shown: Counter[tuple] = Counter()
    cut_word = cut_word_shown = 0
    for index in range(COUNT):
        log[0], data, made = _case(rng, index, clear)
        text = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known(),
                                        now=NOW).text
        found = any(line[at:at + 4] in text for line in data for at in range(len(line) - 3))
        if made[1] == "cut_word":
            cut_word += 1
            cut_word_shown += found
        elif found:
            shown[made] += 1
    print(f"seed={seed} reports={COUNT} judged={COUNT - cut_word} shown={sum(shown.values())} "
          f"cut_word={cut_word} cut_word_shown={cut_word_shown}")
    print(f"by_kind={Counter(made[0] for made in shown.elements())}")
    assert sum(shown.values()) == 0
