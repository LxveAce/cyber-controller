"""What of a device command may be written into the activity log.

A command is recorded as typed, except for a password in it. Which commands carry one is read from
the firmware command tables (``src/protocols``). The entry ``join -a <idx> -p <pwd>`` says that
for ``join`` the word after ``-p`` is a password, and ``apcred <ssid> <pwd>`` that the second word
after ``apcred`` is one. ``ALSO`` holds the commands that carry one and are in no table.

Whatever the firmware, what follows a word that names a secret is taken out too: ``--password x``,
``ap_psk x``, ``token=x``.

The command is cut at the password and ``[removed]`` is put in its place. Everything from there to
the end goes with it, because a password may hold spaces and where it ends cannot be told. The
lines of a run are commands of their own, each cut at its own password, and a line that ends
where its password is due takes the next line with it. A word that is the same as what was taken
out, or as one of its words, in its command or in another line of the run, goes too, its case
and the quotes and white space around it aside: a network name typed as its own password would
show it, and so would the second word of a password with a space. The words a table knows a
command by stay at the start of its line, the name of an AT command too: every such command has
them.

``lines_without_secrets`` masks the lines of a run it is given at once. A caller that meets the
lines of a run one at a time keeps one ``Run`` for the run's life: a line is then masked by what
it and the lines met before it held, and a record already written stays as it was. Nothing is
kept from one run to the next.

A command is split at every space and, for an AT command, at every comma, whatever quotes it has.
A firmware that reads quotes sees fewer and longer words than that, never more, so the cut falls
at the start of the password or before it and never after. A flag joined to its value by an
equals sign, ``join -a 0 -p=x``, is read as the flag with the value after it, so the password is
cut there too, but only for a flag the command's own table entry reads: ``apcred -x=Guest`` is a
network's name and no password. Held against a password, the value of any such flag is a word
of its own. A flag joined by a colon is not read so: no table writes one.

A Quartermaster node command (``#HUB,6,<key>*5A``) is split at every comma and at the ``*`` of
its checksum as well, an empty argument still counting as one, as the node counts it. Its key is
looked for wherever the command stands in a line: after other text with no space between
(``cmd=#HUB,6,<key>``), in quotes, and passed on to another board, anywhere in the line after
``#TO`` (``#TO,<id>,HUB,6,<key>``). Where ``#HUB`` is not followed by a comma, a channel and a
key, as in ``#HUB,<key>`` and ``#HUB;6;<key>``, everything after the name goes: where the key is
cannot be told. Each run of letters and digits in what went is then held against the other lines
of the run, so that the key goes from a line where it stands alone.

Not removed: a card key, a Sub-GHz code, the data of an RFID tag, text typed through BadUSB. A
command that is in no table and names no secret is recorded as typed.

``password_start`` asks the same tables of a line that holds commands among other words, as a log
line does: a diagnostics report takes a password out with it.
"""

from __future__ import annotations

import re
from bisect import bisect
from collections.abc import Iterable, Iterator, Sequence
from functools import lru_cache
from itertools import takewhile
from typing import NamedTuple

from src.protocols import get_protocol, list_protocols

REMOVED = "[removed]"
#: A placeholder of a command table with one of these names stands for a password.
SECRET_NAMES = frozenset({"password", "pwd", "pass", "passphrase", "psk", "token"})
#: The words that say a secret follows them, as a whole name or as a part of one between ``_``
#: and ``-``: ``ap_psk`` and ``X-Auth-Token`` are read so. A diagnostics report reads the same.
SECRET_WORDS = SECRET_NAMES | {"passwd", "secret", "key", "apikey", "sid", "cookie", "auth",
                               "authorization"}
#: Commands that carry a password and are in no table: the answer to a Dead Man's Switch gate,
#: and the ESP-AT command that joins a network.
ALSO = ("unlock <password>", 'AT+CWJAP="<ssid>","<pwd>"')
#: The words a command starts with, the flag its password follows (None when the password is
#: counted from the start), and how many fields after that the password comes.
Rule = tuple[tuple[str, ...], str | None, int]

_PLACEHOLDER = re.compile(r"[<\[]([^<>\[\]]*)[>\]]")
_NAME = re.compile(r"-{0,2}[A-Za-z][A-Za-z0-9_-]*")
_WORD = re.compile(r"\S+")
_AT = re.compile(r"\s*AT\+", re.IGNORECASE)
#: A Quartermaster node command starts with ``#`` and its name. No other firmware's does.
_NODE = re.compile(r"\s*#[A-Za-z]")
#: What ends an argument of a node command: a comma, or the ``*`` its checksum follows.
_NODE_END = re.compile(r"[,*]")
#: The name of the node command that carries a key, and of the one that passes a command on to
#: another board, wherever they stand in a line. A name is letters, and ends where they do.
_HUB = re.compile(r"#hub(?![A-Za-z])", re.IGNORECASE)
_TO = re.compile(r"#to(?![A-Za-z])", re.IGNORECASE)
#: The command a board is passed, named without its ``#``: ``#TO,<id>,HUB,6,<key>``.
_PASSED_HUB = re.compile(r"hub(?![A-Za-z])", re.IGNORECASE)
#: What a hub command has before its key: a channel of two digits at most, or nothing.
_CHANNEL = re.compile(r"\d{0,2}")
#: A cut can leave an alphanumeric fragment after a checksum marker. Any non-alphanumeric
#: character ends the fragment.
_PIECE = re.compile(r"(\*?)([^\W_]+)")
_LETTER_OR_DIGIT = re.compile(r"\w")
#: Split on spaces, commas and equals signs so an embedded AT command is still checked.
_PART = re.compile(r"[^\s,=]+")
#: The quotes and white space at an end of a field, left aside when it is held against a password.
_EDGE = re.compile(r"[\s\"']*")


def _fields(line: str, joined: frozenset[str] | None = None) -> list[tuple[int, str]]:
    """*line* as its fields, each with where it starts. An AT command is its name and the
    arguments between its commas. Any other line is its words, and a flag joined to its value by
    an equals sign (``-p=x``) is two of them, the flag and the value: every such flag, or only
    those of *joined*, in small letters. The words of a node command are cut at its commas too."""
    if not _AT.match(line):
        words = []
        for found in _WORD.finditer(line):
            flag, equals, value = found.group().partition("=")
            if not (equals and flag.startswith("-") and _NAME.fullmatch(flag)
                    and (joined is None or flag.lower() in joined)):
                words.append((found.start(), found.group()))
                continue
            words.append((found.start(), flag))
            if value:
                words.append((found.start() + len(flag) + 1, value))
        return _node_fields(words) if _NODE.match(line) else words
    name, equals, arguments = line.partition("=")
    fields = [(len(name) - len(name.lstrip()), name.strip())]
    start = len(name) + 1
    for argument in arguments.split(",") if equals else ():
        fields.append((start, argument))
        start += len(argument) + 1
    return fields


def _node_fields(words: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """*words* of a node command as its fields: each cut at its commas and at the ``*`` of a
    checksum. What stands between two commas is a field when it is empty too: the node counts
    its arguments so, and takes ``#HUB,,<key>`` for a key with no channel before it."""
    fields = []
    for start, word in words:
        for part in _NODE_END.split(word):
            fields.append((start, part))
            start += len(part) + 1
    return fields


def _key_start(line: str, end: int) -> int | None:
    """Where the key starts of the hub command whose name ends at *end* of *line*: the field
    after its channel. None where nothing follows the name, or a channel and nothing after it.

    Where a key cannot be placed, *end* itself, so that nothing after the name is kept: what
    follows the name is not a comma and a channel, as in ``#HUB,<key>``, ``#HUB 6 <key>``,
    ``#HUB;6;<key>``, ``#HUB6,<key>`` and ``"#HUB","6","<key>"``."""
    if not _LETTER_OR_DIGIT.search(line, end):
        return None
    fields = _node_fields([(found.start(), found.group()) for found in _WORD.finditer(line, end)])
    if not line.startswith(",", end) or not _CHANNEL.fullmatch(fields[1][1]):
        return end
    return fields[2][0] if len(fields) > 2 else None


def _key_starts(line: str) -> Iterator[int]:
    """Where the key starts of each hub command in *line*, wherever the command stands: at the
    line's start, after other text with no space between (``cmd=#HUB,6,<key>``), in quotes, or
    passed on to another board with or without its ``#`` (``#TO,<id>,HUB,6,<key>``).

    A command passed on is looked for in all of the line after ``#TO``, whatever stands between:
    ``#TO <id> HUB 6 <key>`` and ``"#TO","<id>","HUB","6","<key>"`` are found too."""
    if "#" not in line:
        return
    ends = [name.end() for name in _HUB.finditer(line)]
    for name in _TO.finditer(line):
        ends += [passed.end() for passed in _PASSED_HUB.finditer(line, name.end())]
    for end in ends:
        if (at := _key_start(line, end)) is not None:
            yield at


def _key_pieces(line: str, at: int) -> tuple[str, ...]:
    """What the key may be of a hub command of *line* cut at *at*: each run of letters and digits
    of the line from there. Where the key was placed it is the first of them. Where it was not,
    it is one of them, whatever stands between: ``#HUB;6;<key>`` and ``"#HUB","6","<key>"`` give
    ``6`` and the key. A run holds each against its other lines.

    A checksum is no piece: two characters at most after a ``*``. No other piece is too short
    to hold. One character is held, as one word of any other password is."""
    return tuple(piece for star, piece in _PIECE.findall(line, at)
                 if not (star and len(piece) <= 2))


def _holds_password(field: str) -> bool:
    return any(name.lower() in SECRET_NAMES for name in _PLACEHOLDER.findall(field))


def _names_a_secret(word: str) -> bool:
    """Whether *word* is a flag or the name of a setting that says a secret follows it."""
    return bool(_NAME.fullmatch(word)) and not SECRET_WORDS.isdisjoint(
        re.split("[_-]+", word.lower()))


def rule_for(template: str) -> Rule | None:
    """Where the password is in a command of this table entry. None for an entry with none.

    Raises:
        ValueError: the entry starts with no word a command could be told by, so its rule would
            take the end off every command there is.
    """
    fields = [text for _start, text in _fields(template)]
    at = next((i for i, field in enumerate(fields) if _holds_password(field)), None)
    if at is None:
        return None
    head = tuple(field.lower() for field in takewhile(
        lambda field: not field.startswith("-") and not _PLACEHOLDER.search(field), fields))
    if not head:
        raise ValueError(f"{template!r} starts with no word of its own")
    flag = next((i for i in range(at - 1, len(head) - 1, -1) if fields[i].startswith("-")), None)
    if flag is None:
        return head, None, at
    return head, fields[flag].lower(), at - flag


@lru_cache(maxsize=1)
def _rules() -> frozenset[Rule]:
    templates = [info.name for name in list_protocols()
                 for info in get_protocol(name).get_commands()]
    return frozenset(filter(None, map(rule_for, (*templates, *ALSO))))


def _table_starts(fields: list[tuple[int, str]], begins: Iterable[int]) -> Iterator[int]:
    """Where a password starts in each command of the tables that begins at one of *begins*, an
    index of *fields*. A flag is looked for after the command's start."""
    words = [text.lower() for _start, text in fields]
    flags: dict[str, list[int]] = {}
    for begin in begins:
        for head, flag, offset in _rules():
            if tuple(words[begin:begin + len(head)]) != head:
                continue
            if flag is None:
                at = begin + offset
            else:
                if flag not in flags:
                    flags[flag] = [index for index, word in enumerate(words) if word == flag]
                after = bisect(flags[flag], begin)
                if after == len(flags[flag]):
                    continue
                at = flags[flag][after] + offset
            if at < len(fields):
                yield fields[at][0]


def password_start(line: str) -> int | None:
    """Where the first password in *line* starts, a command of the tables beginning at any of its
    words. The line is split at commas and equals signs as well as spaces, so the cut falls at the
    start of the password or before it, never after. The key of a node's hub command is found
    wherever the command stands (see ``_key_starts``)."""
    fields = [(found.start(), found.group()) for found in _PART.finditer(line)]
    firsts = {head[0] for head, _flag, _offset in _rules()}
    begins = [index for index, (_start, text) in enumerate(fields) if text.lower() in firsts]
    return min((*_table_starts(fields, begins), *_key_starts(line)), default=None)


def is_hub_command(line: str) -> bool:
    """Whether the scanner-node hub rule finds a key in this command."""
    return next(_key_starts(line), None) is not None


@lru_cache(maxsize=1)
def _by_first_word() -> dict[str, list[Rule]]:
    """The rules of the tables by the word their command starts with."""
    rules: dict[str, list[Rule]] = {}
    for rule in _rules():
        rules.setdefault(rule[0][0], []).append(rule)
    return rules


def _starting(fields: list[tuple[int, str]]) -> list[Rule]:
    """The rules of the tables whose words begin the command of *fields*."""
    named = _by_first_word().get(fields[0][1].lower(), []) if fields else []
    return [rule for rule in named
            if tuple(text.lower() for _start, text in fields[:len(rule[0])]) == rule[0]]


def _cut(line: str) -> tuple[int, tuple[str, ...]] | None:
    """Where the first password in the command *line* starts, and what of the cut is held against
    the other fields of its run besides all of it: the rest of the field it starts in, and each
    piece the key of a hub command may be (see ``_key_pieces``). None for a line with none.

    A value joined to a flag by an equals sign is a field of its own only for a flag that a rule
    beginning the line reads: ``join -a 0 -p=x`` is cut at ``x``, and ``apcred -x=Guest`` is a
    network named ``-x=Guest`` with no password, as the firmware reads it."""
    fields = _fields(line, frozenset())
    flags = frozenset(flag for _head, flag, _offset in _starting(fields) if flag)
    if flags:
        fields = _fields(line, flags)
    starts = list(_table_starts(fields, (0,)))
    for index, (start, text) in enumerate(fields):
        name, equals, value = text.partition("=")
        if not _names_a_secret(name):
            continue
        if equals and value:
            starts.append(start + len(name) + 1)
        elif index + 1 < len(fields):
            starts.append(fields[index + 1][0])
    keys = set(_key_starts(line))
    if not starts and not keys:
        return None
    at = min([*starts, *keys])
    field = next((text[at - start:] for start, text in fields
                  if start <= at < start + len(text)), "")
    return at, (field, *(_key_pieces(line, min(keys)) if keys else ()))


def _compared(field: str) -> str:
    """*field* as it is held against a password taken out: its case folded (``ß`` is ``ss``),
    and the quotes and white space of any kind at its ends, a tab or a no-break space too, left
    aside."""
    start = _EDGE.match(field).end()
    end = len(field) - _EDGE.match(field[::-1]).end()
    return field[start:end].casefold()


def _values(*taken: str) -> set[str]:
    """What a cut took out, as it is held against the other fields of its run: each of *taken*
    whole and each of its words."""
    return {_compared(value) for text in taken for value in (text, *text.split())} - {""}


class _Kept(NamedTuple):
    """What is kept of a line, the fields of that held against the run's passwords, and whether
    its end went."""

    text: str
    fields: list[tuple[int, str]]
    ended: bool


class Run:
    """The lines of one run of commands, masked as one: what was taken out of each line it met,
    held against every line it meets after, for the run's life and no longer.

    Each line is a command of its own and is cut at its own password. A line that ends where its
    password is due, after a flag or a name that says one follows, has it in the first word of
    the next line: that line goes whole, as the rest of a line does after a password in it.

    A whole field of a line that is the same as a password taken out, as ``_compared`` holds them,
    goes too: a network name typed as its own password, or the password again in a later line.
    What a cut took is held whole and word by word, and so is the field the cut falls in, from
    the cut to that field's end: the second word of a password with a space and a second password
    after the first go wherever they stand. What the cut of a hub command took is held piece by
    piece too (``_key_pieces``). A line that went whole is what was taken of it. A
    part of a field is kept, and so are the words a table's entry begins with at the start of a
    line: ``join`` of ``join -a 0 -p join``.
    """

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._before = ""

    def without_secrets(self, line: str) -> tuple[str, bool]:
        """*line*, the next of the run, as it may be recorded, and whether it lost anything: its
        end, or a word that is the same as a password of this line or of one met before. A line
        met before is not met again."""
        return self._shown(self._met(line))

    def _met(self, line: str) -> _Kept:
        """What is kept of *line*, the next of the run. What its cut took is held from now on."""
        before, self._before = self._before, line
        first = line.split(maxsplit=1)[:1]
        # Where the word put after the line begins: after the space, or straight after the
        # comma an AT command ends in.
        due = _cut(f"{before} {first[0]}") if first else None
        if due is not None and len(before) <= due[0] <= len(before) + 1:
            # The field it falls in is read with the line whole: an AT argument may hold a space.
            self._values |= _values(line, *_cut(f"{before} {line}")[1])
            return _Kept("", [], True)
        every = _fields(line)
        # The words a table knows the command by stay: every such command has them.
        fields = every[max((len(head) for head, _flag, _offset in _starting(every)), default=0):]
        cut = _cut(line)
        if cut is None:
            return _Kept(line, fields, False)
        at, held = cut
        self._values |= _values(line[at:], *held)
        return _Kept(line[:at], [(start, text) for start, text in fields
                                 if start + len(text) <= at], True)

    def _shown(self, kept: _Kept) -> tuple[str, bool]:
        """*kept* as it may be recorded, every field the same as a password held now taken out,
        and whether it lost anything."""
        pieces, after = [], 0
        for start, field in kept.fields:
            if _compared(field) in self._values:
                pieces += [kept.text[after:start], REMOVED]
                after = start + len(field)
        shown = "".join([*pieces, kept.text[after:], REMOVED if kept.ended else ""])
        return shown, kept.ended or bool(pieces)


def without_secrets(command: str) -> tuple[str, bool]:
    """*command* as it may be recorded, and whether a password was taken out of it."""
    (recorded,), removed = lines_without_secrets([command])
    return recorded, removed


def lines_without_secrets(lines: Sequence[str]) -> tuple[list[str], bool]:
    """The lines of a run as they may be recorded, and whether a password was taken out of one.

    The lines are masked as one ``Run`` that meets all of them first, so that a password of a
    later line is taken out of an earlier one too.
    """
    run = Run()
    shown = [run._shown(kept) for kept in [run._met(line) for line in lines]]
    return [text for text, _lost in shown], any(lost for _text, lost in shown)
