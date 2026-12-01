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
    that lines of other text cut in two once, and ``not_looked_for`` the values handed in that
    were not looked for, by kind. ``ports`` are the port names in the order of their marks, to
    go on with in the next call. ``key_lines`` counts the lines that went under the marks of
    private keys, each line a mark stands in once."""

    text: str
    removed: dict[str, int]
    not_looked_for: dict[str, int]
    ports: tuple[str, ...]
    key_lines: int


#: A place in a text that a rule takes out: where it starts and ends, the mark put in its place,
#: and the kind the mark is counted under, or None where it goes on with the mark before it.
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
#: line, since a password may hold spaces and signs and where it ends cannot be told.
_SECRET_VALUE = re.compile(r"\"(?P<a>(?:[^\"\\\n]|\\.)+)|'(?P<b>[^'\n]+)|(?P<c>[^\r\n]+)")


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
#: A date and a time of day written with dashes, as a file is named after the moment it was made
#: (``capture-2026-11-24-10-20-30.pcap``), at the end of what the rule for a MAC found: its pairs
#: start inside the year.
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
#: and with its commas or spaces as a URL may encode them.
_BOX = re.compile(r"(?<![A-Za-z0-9])bbox=(?P<v>(?:[-0-9.,]|%2[Cc]|%20)+)", re.IGNORECASE)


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


#: The slashes between folders, either way, doubled, or as a URL escapes them (``%5C`` and
#: ``%2F``): a pattern read with case ignored.
_SLASHES = r"(?:[\\/]|%5C|%2F)+"


def _written(folder: str) -> str:
    """A pattern for *folder* written with either slash, or a doubled backslash, and its colon
    and its slashes also as a URL escapes them, to be read with case ignored. A folder from the
    root is read from the first of the slashes before it, and nowhere else in them."""
    way = _SLASHES.join(re.escape(part).replace(":", "(?::|%3A)") for part in _parts(folder))
    return rf"(?<![\\/])(?<!%5C)(?<!%2F){_SLASHES}{way}" if folder[0] in "\\/" else way


#: Where a path starts: on a drive, under a folder of a person or of a drive that was put in, or
#: on a share. A share is written with two backslashes, or any even number of them as a text
#: escaped once or more writes them, also in the long form ``\\?\UNC\``, or with two forward
#: slashes where no scheme stands before them, or as a ``file:`` or ``smb:`` address with a host.
#: A colon, a slash and a question mark may be written as a URL escapes them.
_PATH = re.compile(r"(?:(?<!\w)[A-Za-z](?::|%3A)(?:[\\/]|%5C|%2F)"
                   r"|(?<![\w\\])(?<!%5C)(?:\\\\|%5C%5C)+"
                   r"(?:(?:\?|%3F)(?:\\|%5C)+UNC(?:\\|%5C)+)?\w"
                   r"|(?<![\w:/])(?<!%3A)(?<!%2F)(?://|%2F%2F)\w"
                   r"|(?<!\w)(?:file|smb)(?::|%3A)(?://|%2F%2F)(?:(?:/|%2F){2,})?\w"
                   r"|(?<![\w.])(?:/|%2F)(?:home|Users|media|mnt|run(?:/|%2F)media|Volumes)"
                   r"(?:/|%2F))", re.IGNORECASE)
#: A path to its last separator.
_TO_THE_LAST_SLASH = re.compile(r"(?s:.*)(?:[\\/]|%5C|%2F)", re.IGNORECASE)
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


#: The BEGIN line of a private key, to the end of its line. An armored key's ends in ``BLOCK``.
#: One that lost its closing dashes is a BEGIN line only where the key's data follows it. An
#: SSH2 key of ssh.com's is written between lines of four dashes and a blank.
_KEY_BEGIN = re.compile(r"(?P<head>(?:-----|---- )BEGIN [A-Z0-9 ]*PRIVATE KEY(?P<armored> BLOCK)?"
                        r"(?P<dashes>-----| ----)?)[^\r\n]*")
_KEY_END = re.compile(r"(?:-----|---- )END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?(?:-----| ----)")
#: The lines of a key, each with the line end before it: CRLF, CR or LF (RFC 7468, section 3).
#: A header is ``Name: value`` and goes on over the lines after it that start with a blank (RFC
#: 1421, section 4.6).
_EOL = r"(?:\r\n|\r|\n)"
_KEY_HEADER = re.compile(rf"{_EOL}(?P<name>[A-Za-z][A-Za-z0-9-]*):[^\r\n]*")
_KEY_FOLDED = re.compile(rf"{_EOL}[ \t]+\S[^\r\n]*")
_KEY_LINE = re.compile(rf"{_EOL}(?P<line>[^\r\n]*)")
_LINE_END = re.compile(_EOL)
#: An escape a string in code writes in a line of a key, as ``"MIIE...\n"``: no letter of it.
_ESCAPE = re.compile(r"\\[nrt]")
#: A run of sixteen or more of base64's letters, which a line of prose does not hold.
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=]{16,}")
#: The last run of base64's letters in a line, with nothing after it but signs and blanks.
_LAST_RUN = re.compile(r"(?<![A-Za-z0-9+/=])(?P<run>[A-Za-z0-9+/=]+)[^\w+/=]*\Z")
#: Signs and blanks: what a line holds besides a key's letters, and no letter or digit.
_SIGNS = re.compile(r"[^\w+/=]*")
#: The name of a header at the start of what a line holds inside the key's dress.
_HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*:")
_DIGITS = re.compile(r"[0-9]+")
_BLANKS = re.compile(r"[ \t]+")
#: What the lines of a key wear around their data: what stands before the run of its letters
#: and what stands behind it, each in the form ``_shape`` gives.
Dress = tuple[str, str]


def _private_keys(text: str) -> Iterator[Found]:
    """Each private key, from its BEGIN line. A key that steps over lines of other text is a
    mark on each side of them, counted once."""
    at = 0
    while begin := _KEY_BEGIN.search(text, at):
        places = _key(text, begin)
        for number, (start, stop) in enumerate(places):
            yield start, stop, "<private-key>", None if number else "private-key"
        at = places[-1][1] if places else begin.end()


#: The ``Private-Lines`` header of a PuTTY key at the start of a line, with the number of lines
#: of base64 after it that hold the private key (PuTTY's documentation, appendix C).
_PUTTY_PRIVATE = re.compile(r"(?<![^\r\n])Private-Lines:[ \t]*(?P<count>[0-9]{1,4})[ \t]*"
                            r"(?=[\r\n]|\Z)")
#: A line of base64's letters alone, with the line end before it.
_BASE64_LINE = re.compile(rf"{_EOL}[A-Za-z0-9+/=]+(?=[\r\n]|\Z)")


def _putty_keys(text: str) -> Iterator[Found]:
    """The private lines of each PuTTY key, with the header that counts them: as many lines of
    base64 alone as it says, up to the first line of another sort."""
    for found in _PUTTY_PRIVATE.finditer(text):
        at = found.end()
        for _ in range(int(found["count"])):
            if not (line := _BASE64_LINE.match(text, at)):
                break
            at = line.end()
        if at > found.end():
            yield found.start(), at, "<private-key>", "private-key"


def _counting_lines(rule: Rule, lines: list[int]) -> Rule:
    """*rule*, adding to *lines* the lines each of its marks takes."""

    def counted(text: str) -> Iterator[Found]:
        for found in rule(text):
            lines.append(1 + len(_LINE_END.findall(text, found[0], found[1])))
            yield found
    return counted


def _key(text: str, begin: re.Match[str]) -> list[tuple[int, int]]:
    """The places of the private key that *begin* starts, or none where it starts none: after
    its BEGIN line, the headers of an armored or an encrypted key (whose first is ``Proc-Type``,
    RFC 1421 4.6.1.1), and every line that holds its data in whatever dress, with the blank
    lines and the headers between them (RFC 4880 6.2, RFC 7468 3). A line holds the key's data
    with sixteen of base64's letters in a row; with one run of them and only signs around it, as
    a short last line in quotes; or with a last run that starts where the line before it had its
    own, as the short last line of a key logged one record a line.

    A data line shows the dress the key's lines wear, and a line that is only that dress, or a
    header in it, is a blank line or a header of the key. Before the first data line the dress
    is the BEGIN line's, and a line it does not explain is held against the first data line's.
    Up to two other lines are stepped over where data in the dress follows them, and stay. The
    key ends before any other line, and before a line that holds another BEGIN, so the prose
    after it stays. The places are the BEGIN line's to the last data line before lines stepped
    over, then each stretch after them.

    An END line closes the key only where every line before it is the key's data, a header, a
    blank line, or another BEGIN line after data: two BEGIN lines before one END line are one
    key. Otherwise the key ends before the END line, which stays. A BEGIN line that lost its
    closing dashes starts a key only where the key's data follows it at once, in its own line or
    the next, so two names from the air, one that reads as a BEGIN line and one as an END line,
    take out nothing between them."""
    if end := _KEY_END.search(text, begin.end("head"), begin.end()):
        return [(begin.start(), end.end())]
    data = bool(_LONG_RUN.search(text, begin.end("head"), begin.end()))
    at = begin.end()
    header = _KEY_HEADER.match(text, at)
    if begin["dashes"] and header and (begin["armored"] or header["name"] == "Proc-Type"):
        while line := _KEY_HEADER.match(text, at) or _KEY_FOLDED.match(text, at):
            at = line.end()
    places: list[tuple[int, int]] = []
    start, read, column = begin.start(), at, None
    line_start = max(text.rfind("\n", 0, start), text.rfind("\r", 0, start)) + 1
    dress = (_shape(text[line_start:start]), _shape(text[begin.end("head"):begin.end()]))
    unsure: list[str] = []
    stepped, resume, folded = 0, None, False
    while line := _KEY_LINE.match(text, read):
        if end := _KEY_END.search(line["line"]):
            if not (places or stepped or unsure) and (data or begin["dashes"]):
                return [(start, line.start("line") + end.end())]
            break
        another = _KEY_BEGIN.search(line["line"])
        if another and (stepped or not data):
            break
        read = line.end()
        if stepped and resume is None:
            resume = line.start("line")
        dressed = _ESCAPE.sub("  ", line["line"])
        shape = _shape(dressed)
        if folded or (data or begin["dashes"]) and (another or _of_the_key(shape, dress)):
            # A header of an SSH2 key goes on in the line after one that ends in a backslash.
            folded = shape.endswith("\\")
            continue
        folded = False
        long, last = _LONG_RUN.search(dressed), _LAST_RUN.search(dressed)
        if long or last and (_SIGNS.fullmatch(dressed, 0, last.start()) or last.start() == column):
            run = long or last
            now = (_shape(dressed[:run.start()]), _shape(dressed[run.end(0 if long else "run"):]))
            if not all(_of_the_key(unseen, now) for unseen in unsure):
                break
            if stepped:
                if now[0] != dress[0] or not (now[1].startswith(dress[1])
                                              or dress[1].startswith(now[1])):
                    break
                places.append((start, at))
                start = resume
            at, column, dress, data, stepped = read, last.start() if last else None, now, True, 0
            unsure.clear()
        elif not (data or begin["dashes"]):
            break
        elif not data:
            unsure.append(shape)
        elif stepped < 2:
            stepped, resume = stepped + 1, None
        else:
            break
    return [*places, (start, at)] if data or begin["dashes"] else []


def _shape(text: str) -> str:
    """*text* as a dress is held against another: each run of digits one ``0`` and each run of
    blanks one blank, so that the time and the number of a log record do not count, and no
    blank at either end."""
    return _BLANKS.sub(" ", _DIGITS.sub("0", text)).strip(" ")


def _of_the_key(shape: str, dress: Dress) -> bool:
    """Whether a line of *shape* is a blank line of a key in *dress*, or a header in it."""
    before, after = dress
    if not shape:
        return True
    if (len(shape) < len(before) + len(after) or not shape.startswith(before)
            or not shape.endswith(after)):
        return False
    inside = shape[len(before):len(shape) - len(after)].strip(" ")
    return not inside or bool(_HEADER_NAME.match(inside))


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
#: its query at ``%3F``. Nothing after the start can fail, so a text is read once.
_QUERY = re.compile(r"(?:\?|%3[Ff])[^\s\"'>]*")
#: The rest of a query that goes on after a line end, with the ampersand of its next field.
_QUERY_GOES_ON = re.compile(r"(?:\r\n|\r|\n)&[^\s\"'>]*")
#: The fields of a query that sign a link: ``sig`` and ``jwt``, as a GitHub release download is
#: redirected with, ``signature``, S3's ``X-Amz-Signature`` and ``X-Amz-Credential``, and Google
#: Cloud Storage's ``X-Goog-Signature`` and ``X-Goog-Credential``. The ampersand before one may
#: be written as HTML, JSON or a URL escapes it, the question mark and the equals sign as a URL
#: escapes them, in either case.
_SIGNED = re.compile(r"(?:[?&]|&amp;|\\u0026|%26|%3F)(?:sig|signature|jwt|x-amz-signature"
                     r"|x-amz-credential|x-goog-signature|x-goog-credential)(?:=|%3D)",
                     re.IGNORECASE)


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
    key_lines: list[int] = []
    # A signed query is read first: a secret handed in that stood in it would cut it in two. A
    # port is read before the names: a serial number in its name would cut it in two.
    rules = (_signed_queries, _by_value(secrets, any_case, SECRET_LEAST),
             _counting_lines(_private_keys, key_lines), _counting_lines(_putty_keys, key_lines),
             *_BEFORE_NAMES, _home(known.homes),
             _ports(known.ports, table),
             _by_value({}, names, NAME_LEAST), _paths, *_AFTER_NAMES)
    removed: dict[str, int] = {}
    pieces = [(text, False)]
    for rule in rules:
        pieces = _apply(rule, pieces, removed)
    return Redacted("".join(piece for piece, _ in pieces), removed, not_looked_for, tuple(table),
                    sum(key_lines))


def _values(known: Known) -> tuple[dict[str, str], dict[str, str], dict[str, str],
                                   dict[str, int]]:
    """The secrets as they are, the secrets of hex digits alone folded, and the names folded,
    each with its kind, and how many of each kind are not looked for, as ``_placing`` gives them
    their places. A value handed in under several kinds, or twice, is looked for or counted
    once, under the first."""
    looked_for: dict[str, dict[str, str]] = {"secret": {}, "any-case": {}, "name": {}}
    not_looked_for: dict[str, int] = {}
    handed = [(kind, value) for values, kind in (
        (known.secrets, "secret"), (known.user_names, "user"), (known.computer_names, "computer"),
        (known.network_names, "network-name"), (known.device_names, "device-name"))
        for value in values if value]
    for kind, _value, (where, key), fate in _placing(handed):
        if fate == "looked-for":
            looked_for[where][key] = kind
        elif fate != "repeat":
            not_looked_for[kind] = not_looked_for.get(kind, 0) + 1
    return looked_for["secret"], looked_for["any-case"], looked_for["name"], not_looked_for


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


def _by_value(exact: dict[str, str], folded: dict[str, str], least: int) -> Rule:
    """A rule that takes out each of *exact* as it is written and each of *folded* with case
    ignored, the longest first wherever two of them overlap. A name is not taken inside a longer
    word, and a secret is.

    A place in the text is tried only where the values have a start like it, and there once for
    each length those values have, so a text is read once however many values there are."""
    sizes: dict[str, set[int]] = {}
    for value in [*exact, *folded]:
        sizes.setdefault(_fold(value[:least]), set()).add(len(value))
    longest_first = {start: sorted(found, reverse=True) for start, found in sizes.items()}

    def rule(text: str) -> Iterator[Found]:
        seen = _fold(text)
        at = 0
        while at <= len(text) - least:
            for size in longest_first.get(seen[at:at + least], ()):
                end = at + size
                kind = exact.get(text[at:end]) or folded.get(seen[at:end])
                if kind and not (kind != "secret" and _in_a_word(text, at, end)):
                    yield at, end, f"<{kind}>", kind
                    at = end
                    break
            else:
                at += 1
    return rule


def _fold(text: str) -> str:
    """*text* in small letters, each letter in the place it had. A letter that is longer in
    small letters is left as it is."""
    return "".join(letter.lower() if len(letter.lower()) == 1 else letter for letter in text)


#: A character as a URL escapes it.
_ESCAPE_OF_A_URL = re.compile("%[0-9A-Fa-f]{2}")


def _in_a_word(text: str, start: int, end: int) -> bool:
    """Whether the letters from *start* to *end* go on, on either side, into a longer word. The
    two hex digits of a percent escape before them, as in ``%5CJane``, are no letters of it."""
    return (_word(text, start) and _word(text, start - 1)
            and not (start >= 3 and _ESCAPE_OF_A_URL.fullmatch(text, start - 3, start))) or (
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
            if kind:
                removed[kind] = removed.get(kind, 0) + 1
            at = end
        out.append((piece[at:], False))
    return out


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
