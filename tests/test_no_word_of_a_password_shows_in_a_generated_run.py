"""Check entire runs for password words and four-character fragments after removing redaction
markers. Quotes, whitespace and case folding can disguise repeats across lines. Commands must
keep their original prefixes and runs without passwords must survive unchanged.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass

import pytest

from src.core.command_secrets import REMOVED, lines_without_secrets

SEEDS = (2718, 31337, 4242)
#: The commands that take a password, each as the text before it, the same with the password's
#: flag joined by an equals sign when it has one, and its own words.
RULES = [
    ("join -a 4 -p", "join -a 4 -p=", "join"),
    ("attack -s", "attack -s=", "attack"),
    ("attack -g Guest", "attack -g=Guest ", "attack"),
    ("connect Guest", None, "connect"),
    ("saeflood", None, "saeflood"),
    ("apcred Guest", None, "apcred"),
    ("wigle api", None, "wigle api"),
    ("wifi add Guest", None, "wifi add"),
    ("decrypt vault", None, "decrypt"),
    ("encrypt vault", None, "encrypt"),
    ("crypto decrypt_from_file vault", None, "crypto decrypt_from_file"),
    ("crypto encrypt_to_file vault", None, "crypto encrypt_to_file"),
    ("crypto type_from_file vault", None, "crypto type_from_file"),
    ("unlock", None, "unlock"),
    ('AT+CWJAP="Guest",', None, "AT+CWJAP"),
    ('AT+CWSAP="Guest",', None, "AT+CWSAP"),
]
MANNERS = ("bare", "double", "single", "joined", "capitals")
HARMLESS = ["scanall", "stopscan", "list -a", "channel -s 6", "select -a 3", "ssid -a -n Guest"]
#: Lines with no password that a run may end with: a command whose password was left off, and a
#: flag joined to a value its command does not read.
LAST = ["join -a 4 -p", "attack -g Guest", "apcred Guest", "unlock", 'AT+CWJAP="Guest"',
        "apcred -x=Guest", "connect -x=Guest", "wifi add -x=Guest",
        "crypto encrypt_to_file -x=Guest"]
FORMS = ("one word", "words", "second secret", "again later", "again earlier", "other case",
         "white space before an AT argument", "next line", "no password")
LETTERS = "ZQXJKW23456789ßéΩ中"


@dataclass
class Generated:
    lines: list[str]
    secrets: tuple[str, ...]
    starts: list[str | None]  # the words each line must still begin with


def word(rng: random.Random) -> str:
    return "Zq" + "".join(rng.choices(LETTERS, k=rng.randint(4, 8)))


def quoted(text: str, manner: str) -> str:
    return {"double": f'"{text}"', "single": f"'{text}'"}.get(manner, text)


def spelled(text: str, rng: random.Random) -> str:
    """*text* as a person may type it again: in another case, quoted, or after other white
    space."""
    how = rng.choice(["swapcase", "upper", "quoted", "tab", "no-break space"])
    if how in ("swapcase", "upper"):
        return getattr(text, how)()
    if how == "quoted":
        return quoted(text, rng.choice(["double", "single"]))
    return ("\t" if how == "tab" else " ") + text


def password_lines(rule, manner: str, password: str, rng, *, second: str | None = None,
                   next_line: bool = False) -> tuple[list[str], list[str | None]]:
    before, joined, words = rule
    if before.startswith("AT+"):
        value = quoted(password, "single" if manner == "single" else "double")
        tail = ",1,3" if before.startswith("AT+CWSAP") else ""
        if next_line:
            return [before, value + tail], [words, None]
        return [before + value + tail], [words]
    if manner == "joined" and joined:
        before, value = joined, password
        glue = ""
    else:
        if manner == "capitals":
            before, words = before.upper(), words.upper()
        value, glue = quoted(password, manner), " "
    end = f" {rng.choice(['--token', '--key'])} {second}" if second else ""
    if next_line:
        return [before.rstrip(" "), value + end], [words, None]
    return [before + glue + value + end], [words]


def generated(seed: int, form: str):
    rng = random.Random(f"{seed} {form}")
    for rule in RULES:
        for manner in MANNERS:
            before = rng.sample(HARMLESS, rng.randint(0, 2))
            after = rng.sample([c for c in HARMLESS if c not in before], rng.randint(0, 2))
            if form == "no password":
                last = rng.choice(LAST)
                lines = [*before, *after, last]
                yield Generated(lines, (), [None] * (len(lines) - 1) + [last.split("=")[0]])
                continue
            count = 1 if form in ("one word", "other case") else rng.randint(2, 3)
            parts = [word(rng) for _ in range(count)]
            if form == "other case":
                parts = [parts[0] + "ß"]
            password = " ".join(parts)
            at = rule[0].startswith("AT+")
            # An AT command's arguments are set by the firmware: no second secret follows.
            second = word(rng) if form == "second secret" and not at else None
            if form == "white space before an AT argument" and at:
                name, space = parts[0], rng.choice(["\t", " ", " \t"])
                own = [f'{rule[2]}={space}"{name}",{space}{quoted(password, "double")}']
                lines, starts = own, [rule[2]]
            else:
                lines, starts = password_lines(rule, manner, password, rng, second=second,
                                               next_line=form == "next line")
            again = {"other case": [parts[0].replace("ß", "SS").lower(),
                                    parts[0].upper()],
                     "second secret": [spelled(second, rng)] if second else [],
                     "again later": [spelled(rng.choice(parts), rng)],
                     "again earlier": [spelled(rng.choice(parts), rng)],
                     "next line": [spelled(parts[-1], rng)],
                     "words": [spelled(parts[-1], rng)]}.get(form, [])
            repeats = [f"ssid -a -n {text}" for text in again]
            if form in ("again earlier", "second secret"):
                lines, starts = [*repeats, *lines], [None] * len(repeats) + starts
            else:
                lines, starts = [*lines, *repeats], starts + [None] * len(repeats)
            lines = [*before, *lines, *after]
            starts = [None] * len(before) + starts + [None] * len(after)
            yield Generated(lines, (password, *filter(None, [second])), starts)


def compared(text: str) -> str:
    return text.strip(" \t \"'").casefold()


def wrong(run: Generated) -> list[str]:
    shown, removed = lines_without_secrets(run.lines)
    found = []
    if not run.secrets and (shown, removed) != (run.lines, False):
        found.append("a run with no password was changed")
    visible = [line.replace(REMOVED, " ") for line in shown]
    words = {compared(text) for line in visible for text in re.split(r"[\s,=]+", line)}
    for secret in run.secrets:
        found += [f"the word {part!r} shows" for part in secret.split()
                  if compared(part) in words]
        folded = secret.casefold()
        found += [f"{folded[i:i + 4]!r} shows" for i in range(len(folded) - 3)
                  if folded[i:i + 4] in "\n".join(visible).casefold()]
    found += [f"{line!r} lost its command's words" for line, start in zip(shown, run.starts)
              if start is not None and not line.startswith(start)]
    if run.secrets and not removed:
        found.append("it says nothing was left out")
    return found


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("seed", SEEDS)
def test_no_word_of_a_password_shows_in_a_generated_run(seed, form):
    runs = list(generated(seed, form))
    failed = [(run.lines, lines_without_secrets(run.lines)[0], found) for run in runs
              if (found := wrong(run))]

    assert len(runs) == len(RULES) * len(MANNERS)
    assert not failed, failed[:3]
