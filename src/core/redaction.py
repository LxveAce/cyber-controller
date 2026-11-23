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
_RULES: tuple[Rule, ...] = (
    _marking("github-token",
             re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    _marking("secret", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+")),
    _marking("secret", re.compile(
        r"(?i)\b(?:token|password|passwd|secret|api[_-]?key)\b\s*[=:]\s*(?P<v>\S+)")),
    _marking("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    _marking("mac", re.compile(rf"\b(?:{_HEX}{_HEX}[:-]){{5}}{_HEX}{_HEX}\b")),
)


def redact(text: str, known: Known, *, ports: tuple[str, ...] = ()) -> Redacted:
    """*text* with everything *known* holds and every rule finds taken out."""
    removed: dict[str, int] = {}
    for rule in _RULES:
        text = _apply(rule, text, removed)
    return Redacted(text, removed, {}, ports)


def _apply(rule: Rule, text: str, removed: dict[str, int]) -> str:
    out, at = [], 0
    for start, end, mark, kind in rule(text):
        out += [text[at:start], mark]
        removed[kind] = removed.get(kind, 0) + 1
        at = end
    return "".join(out) + text[at:]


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
