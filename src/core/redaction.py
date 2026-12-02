"""What a report takes out of a text before a person may post it.

``redact`` is pure: it takes out what it is handed in a ``Known`` and what its rules recognise,
puts a mark of its kind in each place, and says how many of each kind it took out.
``Known.here`` is the one function that reads the host: the home folder, the user name and the
computer's name.
"""

from __future__ import annotations

import contextlib
import getpass
import ipaddress
import os
import platform
import re
import socket
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from src.core.command_secrets import SECRET_WORDS, password_start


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
        homes |= _short_forms(homes)
        users = {_login(), os.environ.get("USERNAME", ""), os.environ.get("USER", ""),
                 *(_parts(home)[-1] for home in homes)}
        host = {platform.node(), socket.gethostname()}
        computers = host | {name.split(".")[0] for name in host}
        return cls(user_names=_given(users), computer_names=_given(computers),
                   homes=_given(homes))


@dataclass(frozen=True)
class Redacted:
    """A text with what it held taken out. ``removed`` counts the marks put in, by kind, a key
    once however many marks it is, and ``not_looked_for`` the values handed in that
    were not looked for, by kind. ``ports`` are the port names in the order of their marks, to
    go on with in the next call. ``key_lines`` counts the lines that lost something to a private
    key, each line once, and ``key_runs`` the marks put in after a key that did not end plainly,
    or went on after its END, in the place of text that could be a part of it."""

    text: str
    removed: dict[str, int]
    not_looked_for: dict[str, int]
    ports: tuple[str, ...]
    key_lines: int
    key_runs: int


#: A place in a text that a rule takes out: where it starts and ends, the mark put in its place,
#: and the kind the mark is counted under, or None where it goes on with the key before it.
Found = tuple[int, int, str, str | None]
Rule = Callable[[str], Iterator[Found]]


def _marking(kind: str, pattern: re.Pattern[str]) -> Rule:
    """A rule that puts ``<kind>`` in the place of each match of *pattern*, or of its group
    ``v`` where it has one."""
    part = "v" if "v" in pattern.groupindex else 0

    def rule(text: str) -> Iterator[Found]:
        for found in pattern.finditer(text):
            yield found.start(part), found.end(part), f"<{kind}>", kind
    return rule


#: A name, in quotes or not, or a flag, and what joins it to its value: ``=`` or ``:``, or, after
#: a flag, a space.
_SECRET_NAME = re.compile(r"(?<![\w-])(?P<q>[\"']?)(?P<flag>-{0,2})(?P<name>\w[\w-]*)(?P=q)"
                          r"(?P<joint>[ \t]*[=:][ \t]*|[ \t]+)")
#: Where a name is cut into its parts: at ``_`` and ``-``, and where camelCase starts a word, as
#: in ``accessToken`` and ``SSIDPassword``.
_NAME_PARTS = re.compile(r"[_-]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
#: The value after a secret's name: in quotes to the closing quote, or else to the end of the
#: LF or CRLF; a lone CR can split a value, so its following text goes with the value.
_SECRET_VALUE = re.compile(r"\"(?P<a>(?:[^\"\\\n]|\\.)+)|'(?P<b>[^'\n]+)|"
                           r"(?P<c>(?:[^\r\n]|\r(?!\n))*[^\r\n])")


def _secret_words(text: str) -> Iterator[Found]:
    at = 0
    while found := _SECRET_NAME.search(text, at):
        at = found.end()
        parts = {part.lower() for part in _NAME_PARTS.split(found["name"])}
        if SECRET_WORDS.isdisjoint(parts) or not (found["flag"] or found["joint"].strip()):
            continue
        if value := _SECRET_VALUE.match(text, at):
            yield value.start(value.lastgroup), value.end(value.lastgroup), "<secret>", "secret"
            at = value.end()


_LINE = re.compile(r"[^\r\n]+")


def _commands(text: str) -> Iterator[Found]:
    """The password of each command that the firmware tables say carries one, to the end of its
    line, as the activity log cuts it."""
    for line in _LINE.finditer(text):
        if (at := password_start(line.group())) is not None:
            yield line.start() + at, line.end(), "<secret>", "secret"


_V4 = r"(?<![0-9])(?<![0-9]\.)[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?![0-9]|\.[0-9])"
#: A run that may hold an IPv6 address starts with a group or with ``::``, also after a colon or a
#: dot, as in ``from:fe80::1`` and ``gw.fe80::1``. A lone colon before it is no part of it. The
#: letters, digits and underscores of a word written right before it, as in ``ip_2001:db8::1``,
#: go with it, so it is tried only from the start of a word. It goes on over every hex digit,
#: colon and dot, and a zone. Nothing after its first colon can fail, so the runs of a text are
#: found in one pass over it.
_RUN = r"(?<!\w)\w*?(?P<run>(?:[0-9A-Fa-f]{1,4}:|::)[0-9A-Fa-f:.]*(?:%[\w.-]+)?)"
#: An IPv4 address written right after a word that holds a letter, as in ``id7192.168.1.5``, with
#: the word, and with a port written after it with a dot, as tcpdump writes one
#: (``src_192.168.1.5.443``). Where the word's digits end and the address's start cannot be told,
#: so ``digits`` holds both. Tried only from the start of a word, also after a dot as in
#: ``gw.ip7192.168.1.5``, and the word's last letter is found once.
_GLUED_V4 = (r"(?<!\w)\w*[^\W\d](?P<digits>[0-9]+)"
             r"(?P<rest>\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})(?:\.[0-9]{1,5})?(?![0-9]|\.[0-9])")
_ADDRESS = re.compile(f"(?P<v4>{_V4})|{_GLUED_V4}|{_RUN}")
#: The zeros a part of an address starts with, which ipaddress refuses in an IPv4 address.
_LEADING_ZEROS = re.compile("(?<![0-9A-Fa-f])0+(?=[0-9])")
_GROUP = re.compile("[0-9A-Fa-f]{1,4}")
_IPV4 = re.compile(_V4)


def _addresses(text: str) -> Iterator[Found]:
    """Each run of the pattern that holds an address that is not loopback or unspecified, whole,
    with everything written together with the address: the word before it, a port, a second
    address. A colon or a dot that no group follows is no part of a run, as in
    ``2001:db8::7: timed out`` and ``fe80::1.``, but a double colon is, as in ``2001:db8::``.
    An IPv4 address glued to a word goes when the last one, two or three digits before its
    first dot start an address that goes."""
    for found in _ADDRESS.finditer(text):
        if found["digits"]:
            if any(_goes(found["digits"][-size:] + found["rest"]) for size in (1, 2, 3)):
                yield found.start(), found.end(), "<address>", "address"
            continue
        part = "v4" if found["v4"] else "run"
        if part == "run" and _a_scope(text, found):
            continue
        kept = found[part].rstrip(":.")
        run = kept + "::" if found[part].startswith("::", len(kept)) else kept
        if _goes(run):
            yield found.start(), found.start(part) + len(run), "<address>", "address"


_WORD = re.compile(r"\w*")
_HEX_DIGITS = "0123456789ABCDEFabcdef"


def _a_scope(text: str, found: re.Match[str]) -> bool:
    """Whether the double colon of a run stands between two names, as in ``std::bad_alloc`` and
    ``BLEDevice::init``: a scope of C++, and no address. A name holds a letter that is no hex
    digit, so ``ip_fe80::1`` and ``dead::beef`` are addresses."""
    at = found["run"].find("::")
    if at < 0:
        return False
    at += found.start("run")
    before = re.split("[:.]", text[found.start():at])[-1]
    after = _WORD.match(text, at + 2).group()
    return bool(before.strip(_HEX_DIGITS) and after.strip(_HEX_DIGITS))


def _goes(run: str) -> bool:
    """Whether *run* is an address that is not loopback or unspecified, read with any leading
    zeros of its parts dropped, or, where it is no address whole, holds one. A run made only of
    pairs of hex digits is left to the rule for a MAC."""
    if _PAIRS.fullmatch(run):
        return False
    try:
        address = ipaddress.ip_address(_LEADING_ZEROS.sub("", run))
    except ValueError:
        return _holds_an_address(run.partition("%")[0])
    return not (address.is_loopback or address.is_unspecified)


def _holds_an_address(body: str) -> bool:
    """Whether a part of *body*, from the start of a group to the end of one, reads as an
    address: eight groups in a row, a group beside a double colon, or an IPv4 address after a
    colon. A body with no digit but 0 holds only the unspecified address."""
    shape = "".join("e" if not field else "g" if _GROUP.fullmatch(field)
                    else "v" if _IPV4.fullmatch(field) else "x" for field in body.split(":"))
    return ("g" * 8 in shape or "ge" in shape or "eg" in shape or "v" in shape[1:]) and not (
        set(body) <= set("0.:"))


_HEX = "[0-9A-Fa-f]"
#: Six pairs or more joined by ``:`` or ``-``, whatever follows them, or Cisco's three fours
#: joined by dots, each with the letters, digits and underscores of a word written right before
#: it, as in ``ch10a:1b:2c:3d:4e:5f``. A longer run goes whole, so a word that ends in two hex
#: letters before a MAC cannot leave its last pair behind. Twelve hex digits alone are not a MAC
#: here: a hash and a flash address look the same.
_MAC = re.compile(
    rf"(?<!\w)\w*?(?:{_HEX}{_HEX}[:-]){{5,}}{_HEX}{_HEX}"
    rf"|(?<![\w.])\w*?(?:{_HEX}{_HEX}{_HEX}{_HEX}\.){{2}}{_HEX}{_HEX}{_HEX}{_HEX}"
    rf"(?!{_HEX}|\.{_HEX})")
_PAIRS = re.compile(rf"(?:{_HEX}{_HEX}:)*{_HEX}{_HEX}")
#: A timestamp at the end of a capture filename can look like a MAC starting halfway through
#: the year.
_DATE_TIME = re.compile(r"(?<![0-9])[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])"
                        r"-(?:[01][0-9]|2[0-3])-[0-5][0-9]-[0-5][0-9](?:-[0-9][0-9])*\Z")


def _macs(text: str) -> Iterator[Found]:
    """Each MAC that is no date and time of day."""
    for found in _MAC.finditer(text):
        if not _DATE_TIME.search(found.group()):
            yield found.start(), found.end(), "<mac>", "mac"


_NUMBER = r"-?[0-9]{1,3}\.[0-9]{3,}"
#: Two numbers with three or more decimals each, joined by a comma or a space, or a number after
#: a word that names a latitude or a longitude.
_PLACE = re.compile(
    rf"(?<![0-9.])(?P<a>{_NUMBER})(?:,[ \t]*|[ \t]+)(?P<b>{_NUMBER})"
    r"|(?<![A-Za-z0-9])(?:latitude|longitude|lat|lon|lng)[\"']?[ \t]*[=:][ \t]*[\"']?"
    r"(?P<v>-?[0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)


#: The three numbers of a map tile the page asks for, ``/api/map-tiles/<provider>/<z>/<x>/<y>``:
#: near the ground they name a few hundred metres.
_MAP_TILE = re.compile(r"/api/map-tiles/[^/\s?#\"']+/(?P<v>[0-9]+/[0-9]+/[0-9]+)")
#: The box of coordinates the page asks cameras for, ``bbox=S,W,N,E``, whatever their decimals,
#: and with its commas or spaces as a URL may encode them, once or more: a percent sign escaped
#: again is written ``%25``, so ``%2C`` is also ``%252C`` and on.
_BOX = re.compile(r"(?<![A-Za-z0-9])bbox=(?P<v>(?:[-0-9.,]|%(?:25)*2[Cc]|%(?:25)*20)+)",
                  re.IGNORECASE)


def _places(text: str) -> Iterator[Found]:
    """Each place. A pair of numbers that cannot be a latitude and a longitude, in either order,
    is no place, and its second number is read again as the first of a pair."""
    at = 0
    while found := _PLACE.search(text, at):
        if found["v"]:
            yield found.start("v"), found.end("v"), "<place>", "place"
        elif not _on_earth(float(found["a"]), float(found["b"])):
            at = found.start("b")
            continue
        else:
            yield found.start(), found.end(), "<place>", "place"
        at = found.end()


def _on_earth(first: float, second: float) -> bool:
    return (abs(first) <= 90 and abs(second) <= 180) or (abs(first) <= 180 and abs(second) <= 90)


def _home(homes: tuple[str, ...]) -> Rule:
    """A rule that puts ``~`` in the place of each home folder, in either slash and any case,
    the longer first. The home ends at a separator, which goes into the mark so that what is
    below the home folder is not read again as a path of its own, or where its name ends: before
    anything but a letter, a digit, an underscore, or a dot or a dash with one of those after
    it. So a folder whose name only goes on from the home's, as ``Jane.old``, ``Jane-old`` or
    ``Jane2`` beside ``Jane``, is left to the rule for a path, and a home before a blank, a
    comma, a bracket or a dot that ends a sentence is the home. A home that is a drive, a root
    or nothing is not looked for. A home written URL-encoded is read with its colon and its
    slashes as they are escaped."""
    homes = tuple(filter(_below_a_root, homes))
    ways = sorted(map(_written, homes), key=len, reverse=True)
    pattern = re.compile(rf"(?:{'|'.join(ways)})(?:(?P<sep>{_SLASHES})|(?!\w|[.-]\w))",
                         re.IGNORECASE)

    def rule(text: str) -> Iterator[Found]:
        for found in pattern.finditer(text) if homes else ():
            yield found.start(), found.end(), "~" + (found["sep"] or ""), "home"
    return rule


def from_home(text: str, homes: tuple[str, ...]) -> str:
    """*text* with each of *homes* in it written as ``~``, as a report writes it."""
    return "".join(piece for piece, _ in _apply(_home(homes), [(text, False)], {}))


#: The slashes between folders, either way, doubled, or as a URL escapes them once or more
#: (``%5C``, ``%255C`` and ``%2F``, ``%252F``): a pattern read with case ignored.
_SLASHES = r"(?:[\\/]|%(?:25)*5C|%(?:25)*2F)+"


def _written(folder: str) -> str:
    """A pattern for *folder* written with either slash, or a doubled backslash, and its colon
    and its slashes also as a URL escapes them, once or more, to be read with case ignored. A
    folder from the root is read from the first of the slashes before it, and nowhere else in
    them."""
    way = _SLASHES.join(re.escape(part).replace(":", "(?::|%(?:25)*3A)")
                        for part in _parts(folder))
    first = r"(?<![\\/])(?<!%5C)(?<!%2F)(?<!255C)(?<!252F)"
    return f"{first}{_SLASHES}{way}" if folder[0] in "\\/" else way


#: Where a path starts: on a drive, under a folder of a person or of a drive that was put in, or
#: on a share. A share is written with two backslashes, or any even number of them as a text
#: escaped once or more writes them, also in the long form ``\\?\UNC\``, or with two forward
#: slashes where no scheme stands before them, or as a ``file:`` or ``smb:`` address with a host.
#: A colon, a slash and a question mark may be written as a URL escapes them, once or more.
_PATH = re.compile(r"(?:(?<!\w)[A-Za-z](?::|%(?:25)*3A)(?:[\\/]|%(?:25)*5C|%(?:25)*2F)"
                   r"|(?<![\w\\])(?:\\\\|%(?:25)*5C%(?:25)*5C)+"
                   r"(?:(?:\?|%(?:25)*3F)(?:\\|%(?:25)*5C)+UNC(?:\\|%(?:25)*5C)+)?\w"
                   r"|(?<![\w:/])(?://|%(?:25)*2F%(?:25)*2F)\w"
                   r"|(?<!\w)(?:file|smb)(?::|%(?:25)*3A)(?://|%(?:25)*2F%(?:25)*2F)"
                   r"(?:(?:/|%(?:25)*2F){2,})?\w"
                   r"|(?<![\w.])(?:/|%(?:25)*2F)"
                   r"(?:home|Users|media|mnt|run(?:/|%(?:25)*2F)media|Volumes)"
                   r"(?:/|%(?:25)*2F))", re.IGNORECASE)
#: A path to its last separator.
_TO_THE_LAST_SLASH = re.compile(r"(?s:.*)(?:[\\/]|%(?:25)*5C|%(?:25)*2F)", re.IGNORECASE)
#: Where a path out of quotes stops looking for more folders: a quote or the end of the line.
_OPEN_END = re.compile(r"[\"'\r\n]")
#: Where a quoted path ends: its closing quote, or the end of the line.
_CLOSING = {'"': re.compile(r"[\"\r\n]"), "'": re.compile(r"['\r\n]")}
#: The last part of a path out of quotes, up to a space, a quote or a sign that no path holds.
_LAST_PART = re.compile(r"[^\s\"'<>|*?,;:)\]}]*")
#: The endings of the files the app deals in. Only these are kept after ``<path>``: the end of
#: a folder's name, as in ``jane.doe``, is a part of the name.
FILE_ENDINGS = frozenset({"bin", "uf2", "hex", "zip", "json", "log", "txt", "pcap", "pcapng",
                          "csv", "py"})


def _paths(text: str) -> Iterator[Found]:
    """Each path, as ``<path>`` with its file's ending when the app deals in such files.

    A quoted path goes to its closing quote. A path out of quotes goes on, across spaces and
    signs, to the last separator before a quote or the end of its line, and then to the end of
    that last part: a folder may have a space or a comma in its name."""
    at = 0
    while found := _PATH.search(text, at):
        start = found.start()
        quoted = start > 0 and text[start - 1] in "\"'"
        stop = (_CLOSING[text[start - 1]] if quoted else _OPEN_END).search(text, found.end())
        limit = stop.start() if stop else len(text)
        last = _TO_THE_LAST_SLASH.match(text, start, limit).end()
        at = limit if quoted else _LAST_PART.match(text, last).end()
        _name, dot, ending = text[last:at].rpartition(".")
        keep = dot and ending.lower() in FILE_ENDINGS
        yield start, at, "<path>" + (dot + ending if keep else ""), "path"


#: What is named as a serial port: ``COM`` and a number, and the names of a port on macOS and
#: Linux, which can carry the adapter's serial number.
_PORT_NAME = re.compile(r"(?<!\w)COM[0-9]+|/dev/(?:tty|cu\.)[\w.-]*"
                        r"|/dev/serial/by-(?:id|path)/[^\s\"'<>|,;]+")


def _ports(handed: tuple[str, ...], table: dict[str, int]) -> Rule:
    """A rule that puts ``<port-N>`` in the place of each port handed in and each name that
    looks like a port. N is the number of the name in *table*, which gives each name the next
    number when it is first seen."""
    names = [_alone(name) for name in sorted(filter(None, handed), key=len, reverse=True)]
    pattern = re.compile("|".join([*names, _PORT_NAME.pattern]))

    def rule(text: str) -> Iterator[Found]:
        for found in pattern.finditer(text):
            number = table.setdefault(found.group(), len(table) + 1)
            yield found.start(), found.end(), f"<port-{number}>", "port"
    return rule


def _alone(name: str) -> str:
    """A pattern for *name* where it does not go on into a longer word."""
    return ((r"(?<!\w)" if _word(name, 0) else "") + re.escape(name)
            + (r"(?!\w)" if _word(name, len(name) - 1) else ""))


#: The BEGIN line of a private key, to the end of its line, also one that lost its closing
#: dashes. An armored key's ends in ``BLOCK``. An SSH2 key of ssh.com's is written between
#: lines of four dashes and a blank.
_KEY_BEGIN = re.compile(r"(?P<head>(?:-----|---- )BEGIN [A-Z0-9 ]*PRIVATE KEY(?P<armored> BLOCK)?"
                        r"(?:-----| ----)?)[^\r\n]*")
_KEY_END = re.compile(r"(?:-----|---- )END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?(?:-----| ----)")
#: The lines of a key, each with the line end before it: CRLF, CR or LF (RFC 7468, section 3).
_EOL = r"(?:\r\n|\r|\n)"
_KEY_LINE = re.compile(rf"{_EOL}(?P<line>[^\r\n]*)")
_LINE_END = re.compile(_EOL)
#: An escape a string in code writes in a line of a key, as ``"MIIE...\n"``: no letter of it.
_ESCAPE = re.compile(r"\\[nrt]")
#: A run of sixteen or more of base64's letters, which a line of prose does not hold.
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=]{16,}")
#: The last run of base64's letters in a line, with nothing after it but signs and blanks.
_LAST_RUN = re.compile(r"(?<![A-Za-z0-9+/=])(?P<run>[A-Za-z0-9+/=]+)[^\w+/=]*\Z")
#: What parts the lines of a key written on one line: blanks, and the escapes of a string that
#: writes its line ends.
_PARTING = re.compile(r"(?:[ \t]|\\[nrt])+")
#: A line of a key's data, inside the dress of its BEGIN line.
_KEY_DATA = re.compile(r"[A-Za-z0-9+/=]+")
#: A line of a key's data after an END line: base64's letters with its padding at the end only,
#: as a decoder of base64 takes them, and not ``password=hunter2``.
_DATA_LINE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_SHORT_DATA_RUN = re.compile(r"(?<![A-Za-z0-9+/=])(?P<run>[A-Za-z0-9+/]{4,15}={0,2})"
                             r"(?![A-Za-z0-9+/=])")
_KEY_TAIL_LABEL = re.compile(r"(?:note|key(?: bytes| data)?|bytes|data|pem):[ \t]*",
                             re.IGNORECASE)


def _data_run(run: str) -> bool:
    """Whether a base64-letter run puts at most two padding signs at its end."""
    body = run.rstrip("=")
    return bool(body) and "=" not in body and len(run) - len(body) <= 2


#: The name of a header at the start of what a line holds inside the key's dress.
_HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*:")
_DIGITS = re.compile(r"[0-9]+")
_BLANKS = re.compile(r"[ \t]+")
#: How many lines in a row without a run of sixteen letters end a key with no END yet.
KEY_REACH = 32


def _private_keys(text: str) -> Iterator[Found]:
    """Each private key, from its BEGIN line. The search for the next one starts after the last
    line this one read."""
    at = 0
    while begin := _KEY_BEGIN.search(text, at):
        marks, at = _key(text, begin, at)
        yield from marks


def _line_start(text: str, at: int, since: int) -> int:
    """Where the line that holds *at* starts, after a CR or an LF, and not before *since*, where
    the reading before it ended: a line is never looked back over twice."""
    return max(text.rfind("\n", since, at), text.rfind("\r", since, at), since - 1) + 1


#: The ``Private-Lines`` header of a PuTTY key, with the number of lines of base64 after it that
#: hold the private key (PuTTY's documentation, appendix C), and nothing but signs and blanks
#: after the number.
_PUTTY_PRIVATE = re.compile(r"Private-Lines:[ \t]*(?P<count>[0-9]{1,4})[^\w\r\n]*(?=[\r\n]|\Z)")


def _putty_keys(text: str) -> Iterator[Found]:
    """The private lines of each PuTTY key, with the header that counts them: as many lines as
    it says that hold base64's letters alone in what the header's line wears before it, with
    only signs and blanks after them, up to the first line of another sort."""
    since = 0
    for found in _PUTTY_PRIVATE.finditer(text):
        start = found.start()
        dress, read, at = _shape(text[_line_start(text, start, since):start]), found.end(), None
        for _ in range(int(found["count"])):
            line = _KEY_LINE.match(text, read)
            run = line and _LAST_RUN.search(line["line"])
            if not run or _shape(line["line"][:run.start("run")]) != dress:
                break
            read, at = line.end(), line.start("line") + run.end("run")
        if at:
            yield start, at, "<private-key>", "private-key"
        since = read


def _key(text: str, begin: re.Match[str], since: int) -> tuple[list[Found], int]:
    """The marks of the private key that *begin* starts, and where the next key is looked for.
    The text before *since* was read for the key before it.

    A key written whole and plainly is one mark from its BEGIN to its END: on one line, with
    only its data between them, its lines parted by blanks or by the escapes of a string, or
    with nothing between its BEGIN line and its END line but the key's own lines, each in the
    dress its BEGIN line wears before and behind the key, and the END after what the BEGIN line
    wears before it. The key's own lines are a blank line, its data, and before the data the
    headers of an armored key, of an SSH2 key, or of an encrypted one, whose first header is
    ``Proc-Type`` (RFC 1421 4.6.1.1, RFC 4880 6.2, RFC 4716 3.3).

    Any other key goes by its letters: its BEGIN as one mark, and from it on every run of
    sixteen letters or more in every line, whatever else the line holds, each run a mark that
    goes on with the key, and the letters of a line that holds nothing else, after a line that
    held a run, in what that line wears before its first run. Nothing else of those lines goes.
    Before an END, the key goes on until ``KEY_REACH`` lines in a row have held no run. An END
    read from device text is provisional: its dress can hold more data through the report's end.

    A name from the air can write an END line between the lines of a key written plainly. So
    such a key goes on by its letters from its END on where more of it follows: on one line, a
    BEGIN or a line of data alone in the rest of the line; else, through the report's end, a
    line of data in the BEGIN line's dress, or a BEGIN in another dress, before any BEGIN in
    the key's own dress, which starts a key of its own. A line of data is base64, including a
    short final line, with its padding at its end only."""
    head, line_end = begin.end("head"), begin.end()
    line_start = _line_start(text, begin.start(), since)
    has_dress = bool(_shape(_ESCAPE.sub("  ", text[line_start:begin.start()])))
    marks: list[Found] = [(begin.start(), head, "<private-key>", "private-key")]
    plain, read_from = True, head
    closed: list[Found] | None = None
    after_end = broad_after_end = False
    if (end := _KEY_END.search(text, head, line_end)) and _plain_on_one_line(
            text[head:end.start()]):
        marks = [(begin.start(), end.end(), "<private-key>", "private-key")]
        rest = text[end.end():line_end]
        later_end = _KEY_END.search(rest)
        tail = later_end and _DATA_LINE.fullmatch(rest[:later_end.start()].strip())
        if not has_dress and (not rest.strip() or (not _DATA_LINE.fullmatch(rest.strip())
                and not tail
                and not _KEY_BEGIN.search(rest) and not any(
                _LONG_RUN.fullmatch(piece) and _DATA_LINE.fullmatch(piece)
                for piece in _PARTING.split(rest)))):
            return marks, line_end
        closed, after_end = marks, True
        marks = []
        plain, read_from = False, end.end()
    after = _ESCAPE.sub("  ", text[read_from:line_end])
    if after_end and _KEY_BEGIN.search(after):
        broad_after_end = True
    dress = (_shape(_ESCAPE.sub("  ", text[line_start:begin.start()])), _shape(after))
    tail_dress = (dress[0], "") if after_end else dress
    marks += [(read_from + run.start(), read_from + run.end(), "<private-key>", None)
              for run in _LONG_RUN.finditer(after)]
    if closed and broad_after_end:
        marks, closed = [*closed, *marks], None
    if closed and any(_LONG_RUN.fullmatch(piece) and _DATA_LINE.fullmatch(piece)
                      for piece in _PARTING.split(after)):
        marks, closed = [*closed, *marks], None
    if closed:
        until_end = after[:next_end.start()] if (next_end := _KEY_END.search(after)) else after
        token = until_end.strip(" \t")
        if _DATA_LINE.fullmatch(token):
            at = read_from + until_end.index(token)
            marks, closed = [*closed, (at, at + len(token), "<private-key>", None)], None
    data, short = 0, 0
    headers = bool(begin["armored"]) or begin["head"].startswith("---- ")
    read, quiet, before = line_end, 0, None
    foreign_dresses: set[tuple[str, str]] = set()
    next_line: re.Match[str] | None = None
    # The mark of the key its END line closed while later lines are looked at.
    while after_end or quiet < KEY_REACH:
        line = next_line if next_line is not None else _KEY_LINE.match(text, read)
        next_line = None
        if line is None:
            break
        first, read, start = read == line_end, line.end(), line.start("line")
        body = _ESCAPE.sub("  ", line["line"])
        long = list(_LONG_RUN.finditer(body))
        end = _KEY_END.search(body)
        if plain and end and _shape(body[:end.start()]) == dress[0]:
            closed = [(begin.start(), start + end.end(), "<private-key>", "private-key")]
            after_end = True
            if _KEY_BEGIN.search(body, end.end()):
                return closed, start + end.end()
            marks = [(start + run.start(), start + run.end(), "<private-key>", None)
                     for run in long if run.start() >= end.end()]
            plain, quiet, before = False, 0, None
            continue
        if end:
            after_end = True
        key_long = [run for run in long if _data_run(run[0])] if after_end else []
        opens = _KEY_BEGIN.search(body) if after_end or not long or closed else None
        if after_end and opens and _shape(body[:opens.start()]) == dress[0]:
            return closed or marks, start
        shape = _shape(body)
        inside = _inside(shape, dress)
        tail_inside = inside
        data_after_end = after_end and inside is not None and bool(_DATA_LINE.fullmatch(inside))
        if after_end and not data_after_end and tail_dress != dress:
            tail_inside = _inside(shape, tail_dress)
            data_after_end = tail_inside is not None and bool(_DATA_LINE.fullmatch(tail_inside))
        same_dress = inside is not None or tail_inside is not None
        tail = _LAST_RUN.search(body) if after_end and (same_dress or foreign_dresses) else None
        labeled_tail = bool(_KEY_TAIL_LABEL.search(body))
        mixed_tail = bool(dress[0] and same_dress and labeled_tail and not data_after_end and tail
                          and 4 <= len(tail["run"]) < 16
                          and _DATA_LINE.fullmatch(tail["run"])
                          and (":" in (tail_inside or "") or tail["run"].endswith("=")))
        mixed_runs: list[re.Match[str]] = []
        if after_end and dress[0] and same_dress and labeled_tail and not opens and not end \
                and not data_after_end \
                and not mixed_tail:
            label = -1
            for _ in range(dress[0].count(":") + 1):
                label = body.find(":", label + 1)
                if label < 0:
                    break
            for run in _SHORT_DATA_RUN.finditer(body):
                token = run["run"]
                if run.start() < len(dress[0]) or len(token) >= 16:
                    continue
                if (token.endswith("=") or (label >= 0 and run.start() > label
                        and (any(char.isdigit() or char in "+/" for char in token)
                             or sum(char.isupper() for char in token) >= 2))):
                    mixed_runs.append(run)
        foreign_tail = bool(tail and not data_after_end and len(tail["run"]) < 16
                            and foreign_dresses
                            and (_shape(body[:tail.start("run")]),
                                 _shape(body[tail.end("run"):])) in foreign_dresses
                            and _DATA_LINE.fullmatch(tail["run"]))
        continuation = data_after_end or (after_end and same_dress
                                          and (bool(dress[0] and key_long) or mixed_tail
                                               or bool(mixed_runs)))
        if closed and (opens or continuation):
            marks, closed = [*closed, *marks], None
            broad_after_end = bool(opens)
        elif after_end and opens:
            broad_after_end = True
        elif plain and (inside := _inside(_shape(body), dress)) and _KEY_DATA.fullmatch(inside):
            data, short, plain = _plainly(data, short, bool(long))
        elif plain and inside:
            headers = headers or (first and inside.startswith("Proc-Type:"))
            plain = headers and not data and bool(_HEADER_NAME.match(inside))
        elif plain:
            plain = inside == ""
        if after_end and opens:
            prefix = _shape(body[:opens.start()])
            next_line = _KEY_LINE.match(text, read)
            next_body = _ESCAPE.sub("  ", next_line["line"]) if next_line else ""
            next_data = _inside(_shape(next_body), (prefix, ""))
            if next_data and _LONG_RUN.search(next_data):
                foreign_dresses.add((prefix, ""))
                foreign_dresses.add((prefix, _shape(body[opens.end("head"):])))
                foreign_end = _KEY_END.search(body, opens.end("head"))
                marks.append((start + opens.start(), start + (foreign_end.end() if foreign_end
                              else opens.end("head")), "<private-key>", "private-key"))
        marked_long = long if not after_end or opens or broad_after_end else (
            key_long if same_dress and dress[0] else [])
        marks += [(start + run.start(), start + run.end(), "<private-key>", None)
                  for run in marked_long]
        marks += [(start + run.start("run"), start + run.end("run"), "<private-key>", None)
                  for run in mixed_runs]
        if (data_after_end or mixed_tail or foreign_tail) and tail:
            marks.append((start + tail.start("run"), start + tail.end("run"),
                          "<private-key>", None))
        if not after_end:
            last = None if long or before is None else _LAST_RUN.search(body)
            if last and _shape(body[:last.start("run")]) == before:
                marks.append((start + last.start("run"), start + last.end("run"), "<private-key>",
                              None))
            before = _shape(body[:long[0].start()]) if long else None
        quiet = 0 if long or opens else quiet + 1
    return closed or marks, read


def _plain_on_one_line(between: str) -> bool:
    """Whether *between*, what a line holds between a key's BEGIN and its END, is the key's
    data alone, its lines parted by blanks or escapes."""
    data = short = 0
    for line in filter(None, _PARTING.split(between)):
        if not _KEY_DATA.fullmatch(line):
            return False
        data, short, plain = _plainly(data, short, len(line) >= 16)
        if not plain:
            return False
    return True


def _plainly(data: int, short: int, long: bool) -> tuple[int, int, bool]:
    """A key's lines of data and the short ones among them, after one more line, long (sixteen
    letters or more) or not, and whether they are still written as a key's are: long lines,
    then at most two short ones, its last line and the checksum of an armored key."""
    plain = not short if long else data > short and short < 2
    return data + 1, short + (not long), plain


def _shape(text: str) -> str:
    """*text* as a dress is held against another: each run of digits one ``0`` and each run of
    blanks one blank, so that the time and the number of a log record do not count, and no
    blank at either end."""
    return _BLANKS.sub(" ", _DIGITS.sub("0", text)).strip(" ")


def _inside(shape: str, dress: tuple[str, str]) -> str | None:
    """What a line of *shape* holds inside *dress*, what stands before a key's BEGIN and behind
    it in its line, or None where the line does not wear the dress whole."""
    before, after = dress
    if (len(shape) < len(before) + len(after) or not shape.startswith(before)
            or not shape.endswith(after)):
        return None
    return shape[len(before):len(shape) - len(after)].strip(" ")


_GITHUB_TOKEN = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")
_AUTHORIZATION = re.compile(r"(?<![\w-])(?:Basic|Bearer)[ \t]+[A-Za-z0-9._~+/=-]+",
                            re.IGNORECASE)
_URL_USER = re.compile(r"://(?P<v>[^\s/?#@]+)@")
_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
#: A key a crack found, as the app writes it (``KEY RECOVERED for <ssid>: <key>``,
#: ``RECOVERED -> <ssid>: <key>``, ``KEY FOUND for <ssid>: <key>``) and as aircrack-ng prints it
#: (``KEY FOUND! [ <key> ]``): from the first ``:`` or ``[`` to the end of the line, since a key
#: may hold either.
_CRACKED = re.compile(r"(?<!\w)(?:RECOVERED|KEY FOUND)(?!\w)[^\r\n:\[]{0,100}[:\[][ \t]*"
                      r"(?P<v>\S[^\r\n]*)")
#: A query, from its ``?`` to the end of its address: a space, a quote, ``>`` or the end of the
#: line. It needs no scheme before it: urllib3 names only the path and the query in "Max retries
#: exceeded with url: /...?...". A link written URL-encoded, as another link's parameter, starts
#: its query at ``%3F``, and one encoded again at ``%253F`` and on. Nothing after the start can
#: fail, so a text is read once.
_QUERY = re.compile(r"(?:\?|%(?:25)*3[Ff])[^\s\"'>]*")
#: The rest of a query that goes on after a line end, with the ampersand of its next field.
_QUERY_GOES_ON = re.compile(r"(?:\r\n|\r|\n)&[^\s\"'>]*")
#: The fields of a query that sign a link: ``sig`` and ``jwt``, as a GitHub release download is
#: redirected with, ``signature``, S3's ``X-Amz-Signature`` and ``X-Amz-Credential``, and Google
#: Cloud Storage's ``X-Goog-Signature`` and ``X-Goog-Credential``. The ampersand before one may
#: be written as HTML, JSON or a URL escapes it, the question mark and the equals sign as a URL
#: escapes them, once or more, in either case.
_SIGNED = re.compile(r"(?:[?&]|&amp;|\\u0026|%(?:25)*26|%(?:25)*3F)"
                     r"(?:sig|signature|jwt|x-amz-signature|x-amz-credential|x-goog-signature"
                     r"|x-goog-credential)(?:=|%(?:25)*3D)", re.IGNORECASE)


def _signed_queries(text: str) -> Iterator[Found]:
    """The whole query of each signed link, also over the lines it goes on to. Its host and its
    path stay."""
    at = 0
    while found := _QUERY.search(text, at):
        at = found.end()
        while more := _QUERY_GOES_ON.match(text, at):
            at = more.end()
        if _SIGNED.search(text, found.start(), at):
            yield found.start(), at, "<secret>", "secret"


#: A WPA hash line, in any case and wherever it starts, to the end of its line.
_HASH_LINE = re.compile(r"WPA\*0[12]\*[^\r\n]*", re.IGNORECASE)
#: A PMKID as a board prints it: the rest of the line after ``[PMKID]`` (ESP32-DIV's
#: ``[PMKID] <bssid> <pmkid>``), and the value after ``pmkid`` as a name with ``=`` or ``:``
#: (``PMKID bssid=<bssid> pmkid=<hex>``), to the end of the line. ``pmkid start`` has no value.
_PMKID = re.compile(r"(?:\[pmkid\]|(?<![A-Za-z0-9])[\"']?pmkid[\"']?[ \t]*[=:])[ \t]*"
                    r"(?P<v>\S[^\r\n]*)", re.IGNORECASE)

_BEFORE_NAMES: tuple[Rule, ...] = (
    # Before every rule that could take a part of their line, so that each is one mark.
    _marking("hash-line", _HASH_LINE),
    _marking("hash-line", _PMKID),
    _marking("github-token", _GITHUB_TOKEN),
    _marking("secret", _AUTHORIZATION),
    _marking("secret", _URL_USER),
    _marking("secret", _CRACKED),
    _commands,
    _secret_words,
    _marking("email", _EMAIL),
)
_AFTER_NAMES: tuple[Rule, ...] = (
    _marking("place", _MAP_TILE),
    _marking("place", _BOX),
    _addresses,
    _macs,
    _places,
)

#: A secret shorter than this is not looked for, nor a name shorter than the other: either would
#: take out every word it is part of.
SECRET_LEAST, NAME_LEAST = 4, 3
#: A secret made only of this many hex digits or more is looked for in any case of its
#: letters: a PMKID or a key is written large or small, and is the same.
_ANY_CASE = re.compile("[0-9A-Fa-f]{16,}")
#: The most values one call looks for. The rest are counted as not looked for.
MOST_VALUES = 5000


def redact(text: str, known: Known, *, ports: tuple[str, ...] = ()) -> Redacted:
    """*text* with everything *known* holds and every rule finds taken out."""
    secrets, any_case, names, not_looked_for = _values(known)
    table = {name: number for number, name in enumerate(ports, 1)}
    # A signed query is read first: a secret handed in that stood in it would cut it in two. A
    # port is read before the names: a serial number in its name would cut it in two.
    rules = (_signed_queries, _by_value(secrets, any_case, SECRET_LEAST), *_BEFORE_NAMES,
             _home(known.homes),
             _ports(known.ports, table),
             _by_value({}, names, NAME_LEAST), _paths, *_AFTER_NAMES)
    removed: dict[str, int] = {}
    pieces: Pieces = [(text, None)]
    for rule in rules:
        pieces = _apply(rule, pieces, removed)
    done, key_lines, key_runs = _with_keys(text, pieces, removed)
    return Redacted(done, removed, not_looked_for, tuple(table), key_lines, key_runs)


def _values(known: Known) -> tuple[dict[str, str], dict[str, str], dict[str, str],
                                   dict[str, int]]:
    """The secrets as they are, the secrets of hex digits alone folded, and the names folded,
    each with its kind, and how many of each kind are not looked for, as ``_placing`` gives them
    their places. A value handed in under several kinds, or twice, is looked for or counted
    once, under the first."""
    looked_for: dict[str, dict[str, str]] = {"secret": {}, "any-case": {}, "name": {}}
    not_looked_for: dict[str, int] = {}
    for kind, _value, (where, key), fate in _placing(_handed(known)):
        if fate == "looked-for":
            looked_for[where][key] = kind
        elif fate != "repeat":
            not_looked_for[kind] = not_looked_for.get(kind, 0) + 1
    return looked_for["secret"], looked_for["any-case"], looked_for["name"], not_looked_for


def _handed(known: Known) -> list[tuple[str, str]]:
    """Each kind and value *known* holds, in the order they are given their places: the secrets,
    then the user, computer, network and device names. An empty value is no value."""
    return [(kind, value) for values, kind in (
        (known.secrets, "secret"), (known.user_names, "user"), (known.computer_names, "computer"),
        (known.network_names, "network-name"), (known.device_names, "device-name"))
        for value in values if value]


#: Where a value handed in is looked for, and as what: among the secrets as it is (``secret``),
#: among the secrets of hex digits alone folded (``any-case``), or among the names folded
#: (``name``).
Place = tuple[str, str]


def _placing(handed: Iterable[tuple[str, str]]) -> Iterator[tuple[str, str, Place, str]]:
    """Each kind and value of *handed*, in its order, with its place and what becomes of it:
    ``looked-for``; ``repeat`` where a value of the same place came before it, whatever became
    of that one; ``short`` under ``SECRET_LEAST`` letters for a secret and ``NAME_LEAST`` for a
    name; or ``past`` once ``MOST_VALUES`` values are looked for."""
    seen: set[Place] = set()
    looked_for = 0
    for kind, value in handed:
        if kind != "secret":
            place = ("name", _fold(value))
        else:
            place = ("any-case", _fold(value)) if _ANY_CASE.fullmatch(value) else (kind, value)
        if place in seen:
            fate = "repeat"
        elif len(value) < (SECRET_LEAST if kind == "secret" else NAME_LEAST):
            fate = "short"
        elif looked_for >= MOST_VALUES:
            fate = "past"
        else:
            fate, looked_for = "looked-for", looked_for + 1
        seen.add(place)
        yield kind, value, place, fate


def fitting(known: Known, more: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], list[str]]:
    """What of *more*, pairs of a kind of ``Known`` and a value in the order they are offered,
    the redactor looks for beside all that *known* holds, and the kind of each value it would
    not look for as past ``MOST_VALUES``. Each value of *more* is placed by ``_placing`` after
    all that *known* holds, as the redactor places it. A value too short, or a repeat of one
    that is looked for or too short, is given all the same, for the redactor to count or pass
    over. A value left out is named once, however often it is offered."""
    own = _handed(known)
    given: list[tuple[str, str]] = []
    left: list[str] = []
    past: set[Place] = set()
    for number, (kind, value, place, fate) in enumerate(_placing([*own, *more])):
        if fate == "past":
            past.add(place)
            if number >= len(own):
                left.append(kind)
        elif number >= len(own) and place not in past:
            given.append((kind, value))
    return given, left


def names_a_secret(name: str) -> bool:
    """Whether *name*, the key a value is given under, says the value is a secret, as the
    redactor reads a secret's name before ``=`` in a text."""
    return next(_secret_words(f"{name}=-"), None) is not None


def _by_value(exact: dict[str, str], folded: dict[str, str], least: int) -> Rule:
    """A rule that takes out each of *exact* as it is written and each of *folded* with case
    ignored, the longest found at each place. Values that overlap go whole as one mark, of the
    kind of the first. A name is not taken inside a longer word, and a secret is.

    A place in the text is tried only where the values have a start like it, and there once for
    each length those values have, so a text is read once however many values there are."""
    sizes: dict[str, set[int]] = {}
    for value in [*exact, *folded]:
        sizes.setdefault(_fold(value[:least]), set()).add(len(value))
    longest_first = {start: sorted(found, reverse=True) for start, found in sizes.items()}
    names = any(kind != "secret" for kind in [*exact.values(), *folded.values()])

    def rule(text: str) -> Iterator[Found]:
        seen = _fold(text)
        escapes = {escape.end() for escape in _ESCAPE_OF_A_URL.finditer(text)} if names else set()
        start = stop = 0
        first = None
        for at in range(len(text) - least + 1):
            for size in longest_first.get(seen[at:at + least], ()):
                end = at + size
                kind = exact.get(text[at:end]) or folded.get(seen[at:end])
                if kind and not (kind != "secret" and _in_a_word(text, at, end, escapes)):
                    break
            else:
                continue
            if first and at < stop:
                stop = max(stop, end)
                continue
            if first:
                yield start, stop, f"<{first}>", first
            start, stop, first = at, end, kind
        if first:
            yield start, stop, f"<{first}>", first
    return rule


def _fold(text: str) -> str:
    """*text* in small letters, each letter in the place it had. A letter that is longer in
    small letters is left as it is."""
    return "".join(letter.lower() if len(letter.lower()) == 1 else letter for letter in text)


#: A character as a URL escapes it, once or more: its percent sign escaped again is ``%25``.
_ESCAPE_OF_A_URL = re.compile("%(?:25)*[0-9A-Fa-f]{2}")


def _in_a_word(text: str, start: int, end: int, escapes: set[int]) -> bool:
    """Whether the letters from *start* to *end* go on, on either side, into a longer word. The
    hex digits of a percent escape that ends at *start*, one of *escapes*, as in ``%5CJane`` and
    ``%255CJane``, are no letters of it."""
    return (_word(text, start) and _word(text, start - 1) and start not in escapes) or (
        _word(text, end - 1) and _word(text, end))


def _word(text: str, at: int) -> bool:
    return 0 <= at < len(text) and (text[at].isalnum() or text[at] == "_")


#: A text as the rules have left it: pieces of the text and marks, one after the other, each mark
#: with the place it takes out of the text handed in.
Pieces = list[tuple[str, Found | None]]


def _apply(rule: Rule, pieces: Pieces, removed: dict[str, int]) -> Pieces:
    """*rule* run over the pieces that are not marks, so that no rule matches a mark or reads
    across one. A piece starts in the text where the mark before it ends."""
    out: Pieces = []
    at_text = 0
    for piece, taken in pieces:
        if taken:
            out.append((piece, taken))
            at_text = taken[1]
            continue
        at = 0
        for start, end, mark, kind in rule(piece):
            out += [(piece[at:start], None), (mark, (at_text + start, at_text + end, mark, kind))]
            removed[kind] = removed.get(kind, 0) + 1
            at = end
        out.append((piece[at:], None))
    return out


def _with_keys(text: str, pieces: Pieces, removed: dict[str, int]) -> tuple[str, int, int]:
    """*text* with the marks of *pieces* and of its private keys, which are found on *text* as
    it was handed in, so that no other rule's mark hides a key's line or its letters. Where
    marks overlap, everything under any of them goes, and each is put in, in the order of its
    start, unless another holds it whole: such a mark is not counted, and a key whose BEGIN
    is held so is counted at its first mark that is put in. With the text, the lines that lost
    something to a key, each once, and the marks put in after a key that did not end plainly."""
    out: list[str] = []
    at = lines = runs = 0
    key_end, uncounted = None, False
    keys = [*_private_keys(text), *_putty_keys(text)]
    for start, end, mark, kind in sorted([*(taken for _, taken in pieces if taken), *keys],
                                         key=lambda found: (found[0], -found[1])):
        key = kind is None or kind == "private-key"
        if end <= at:
            if not key and removed[kind] == 1:
                del removed[kind]
            elif not key:
                removed[kind] -= 1
            uncounted = uncounted or kind == "private-key"
            continue
        out += [text[at:start], mark]
        at = end
        if not key:
            continue
        lines += len(_LINE_END.findall(text, start, end)) + (
            key_end is None or bool(_LINE_END.search(text, key_end, start)))
        if kind or uncounted:
            removed["private-key"] = removed.get("private-key", 0) + 1
        runs, key_end, uncounted = runs + (kind is None), end, False
    return "".join([*out, text[at:]]), lines, runs


def _short_forms(folders: set[str]) -> set[str]:
    """The short form Windows gives each of *folders*, as ``C:\\Users\\JANEQ~1.EXA`` for
    ``C:\\Users\\Jane Q. Example``, read from the system and never made up. Another system has
    no ``_winapi``, and a folder that is not there has none."""
    try:
        from _winapi import GetShortPathName
    except ImportError:
        return set()
    forms = set()
    for folder in folders:
        with contextlib.suppress(OSError):
            forms.add(GetShortPathName(folder))
    return forms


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
