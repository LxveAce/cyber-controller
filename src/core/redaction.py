"""What a report takes out of a text before a person may post it.

``redact`` is pure: it takes out what it is handed in a ``Known`` and what its rules recognise,
puts a mark of its kind in each place, and says how many of each kind it took out.
``Known.here`` is the one function that reads the host: the home folder, the user name and the
computer's name.
"""

from __future__ import annotations

import getpass
import os
import platform
import re
import socket
from collections.abc import Callable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class Known:
    """What the app holds that no pattern can find: each value is looked for as it is."""

    secrets: tuple[str, ...] = ()
    network_names: tuple[str, ...] = ()
    device_names: tuple[str, ...] = ()
    user_names: tuple[str, ...] = ()
    computer_names: tuple[str, ...] = ()
    homes: tuple[str, ...] = ()
    ports: tuple[str, ...] = ()

    @classmethod
    def here(cls) -> Known:
        """The home folder, the user name and the computer's name of this host."""
        homes = {home for home in (os.path.expanduser("~"), os.environ.get("USERPROFILE", ""),
                                   os.environ.get("HOME", "")) if _below_a_root(home)}
        homes |= {os.path.realpath(home) for home in homes}
        users = {_login(), os.environ.get("USERNAME", ""), os.environ.get("USER", ""),
                 *(_parts(home)[-1] for home in homes)}
        host = {platform.node(), socket.gethostname()}
        computers = host | {name.split(".")[0] for name in host}
        return cls(user_names=_given(users), computer_names=_given(computers),
                   homes=_given(homes))


@dataclass(frozen=True)
class Redacted:
    """A text with what it held taken out. ``removed`` counts the marks put in, by kind, and
    ``not_looked_for`` the values handed in that were not looked for, by kind. ``ports`` are
    the port names in the order of their marks, to go on with in the next call."""

    text: str
    removed: dict[str, int]
    not_looked_for: dict[str, int]
    ports: tuple[str, ...]


#: A place in a text that a rule takes out: where it starts and ends, the mark put in its place,
#: and the kind the mark is counted under.
Found = tuple[int, int, str, str]
Rule = Callable[[str], Iterator[Found]]


def _marking(kind: str, pattern: re.Pattern[str]) -> Rule:
    """A rule that puts ``<kind>`` in the place of each match of *pattern*, or of its group
    ``v`` where it has one."""
    def rule(text: str) -> Iterator[Found]:
        for found in pattern.finditer(text):
            part = "v" if "v" in pattern.groupindex else 0
            yield found.start(part), found.end(part), f"<{kind}>", kind
    return rule


_HEX = "[0-9A-Fa-f]"
_BEFORE_NAMES: tuple[Rule, ...] = (
    _marking("github-token",
             re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    _marking("secret", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+")),
    _marking("secret", re.compile(
        r"(?i)\b(?:token|password|passwd|secret|api[_-]?key)\b\s*[=:]\s*(?P<v>\S+)")),
    _marking("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
)
_AFTER_NAMES: tuple[Rule, ...] = (
    _marking("mac", re.compile(rf"\b(?:{_HEX}{_HEX}[:-]){{5}}{_HEX}{_HEX}\b")),
)

#: A secret shorter than this is not looked for, nor a name shorter than the other: either would
#: take out every word it is part of.
SECRET_LEAST, NAME_LEAST = 4, 3
#: The most values one call looks for. The rest are counted as not looked for.
MOST_VALUES = 5000


def redact(text: str, known: Known, *, ports: tuple[str, ...] = ()) -> Redacted:
    """*text* with everything *known* holds and every rule finds taken out."""
    secrets, names, not_looked_for = _values(known)
    rules = (_by_value(secrets, SECRET_LEAST, folded=False), *_BEFORE_NAMES,
             _by_value(names, NAME_LEAST, folded=True), *_AFTER_NAMES)
    removed: dict[str, int] = {}
    pieces = [(text, False)]
    for rule in rules:
        pieces = _apply(rule, pieces, removed)
    return Redacted("".join(piece for piece, _ in pieces), removed, not_looked_for, ports)


def _values(known: Known) -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    """The secrets as they are and the names folded, each with its kind, and how many of each
    kind are not looked for."""
    secrets: dict[str, str] = {}
    names: dict[str, str] = {}
    not_looked_for: dict[str, int] = {}
    handed = [(known.secrets, "secret"), (known.user_names, "user"),
              (known.computer_names, "computer"), (known.network_names, "network-name"),
              (known.device_names, "device-name")]
    for values, kind in handed:
        into, least = (secrets, SECRET_LEAST) if kind == "secret" else (names, NAME_LEAST)
        for value in filter(None, values):
            key = value if into is secrets else _fold(value)
            if key in into:
                continue
            if len(value) < least or len(secrets) + len(names) >= MOST_VALUES:
                not_looked_for[kind] = not_looked_for.get(kind, 0) + 1
            else:
                into[key] = kind
    return secrets, names, not_looked_for


def _by_value(values: dict[str, str], least: int, *, folded: bool) -> Rule:
    """A rule that takes out each of *values*, the longest first. Folded values are names: they
    are matched with case ignored, and not inside a longer word."""
    starts: dict[str, list[str]] = {}
    for value in sorted(values, key=len, reverse=True):
        starts.setdefault(value[:least], []).append(value)

    def rule(text: str) -> Iterator[Found]:
        seen = _fold(text) if folded else text
        at = 0
        while at <= len(text) - least:
            for value in starts.get(seen[at:at + least], ()):
                end = at + len(value)
                if seen.startswith(value, at) and not (folded and _in_a_word(text, at, end)):
                    yield at, end, f"<{values[value]}>", values[value]
                    at = end
                    break
            else:
                at += 1
    return rule


def _fold(text: str) -> str:
    """*text* in small letters, each letter in the place it had. A letter that is longer in
    small letters is left as it is."""
    small = text.lower()
    if len(small) == len(text):
        return small
    return "".join(letter.lower() if len(letter.lower()) == 1 else letter for letter in text)


def _in_a_word(text: str, start: int, end: int) -> bool:
    """Whether the letters from *start* to *end* go on, on either side, into a longer word."""
    return (_word(text, start) and _word(text, start - 1)) or (
        _word(text, end - 1) and _word(text, end))


def _word(text: str, at: int) -> bool:
    return 0 <= at < len(text) and (text[at].isalnum() or text[at] == "_")


#: A text as the rules have left it: pieces of the text, each with whether it is a mark.
Pieces = list[tuple[str, bool]]


def _apply(rule: Rule, pieces: Pieces, removed: dict[str, int]) -> Pieces:
    """*rule* run over the pieces that are not marks, so that no rule matches a mark or reads
    across one."""
    out: Pieces = []
    for piece, marked in pieces:
        if marked:
            out.append((piece, marked))
            continue
        at = 0
        for start, end, mark, kind in rule(piece):
            out += [(piece[at:start], False), (mark, True)]
            removed[kind] = removed.get(kind, 0) + 1
            at = end
        out.append((piece[at:], False))
    return out


def _login() -> str:
    try:
        return getpass.getuser()
    except (ImportError, KeyError, OSError):
        return ""


def _parts(path: str) -> list[str]:
    return [part for part in re.split(r"[\\/]+", path) if part]


def _below_a_root(path: str) -> bool:
    """Whether *path* names a folder below a root, and not a drive, a root or nothing."""
    parts = _parts(path)
    return len(parts) >= 2 or (len(parts) == 1 and path[0] in "\\/")


def _given(values: set[str]) -> tuple[str, ...]:
    return tuple(sorted(values - {""}))
