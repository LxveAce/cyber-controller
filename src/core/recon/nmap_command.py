from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import NamedTuple

from src.core.command_secrets import REMOVED


@dataclass(frozen=True)
class NmapCommand:
    args: tuple[str, ...]
    level: str
    reasons: tuple[str, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    args: tuple[str, ...]
    description: str


class NmapCommandError(ValueError):
    pass


PROFILES = (
    Profile("discovery", "Find hosts", ("-sn",),
            "Check which targets respond without a port scan."),
    Profile("quick", "Common ports", ("-F",), "Check Nmap's smaller set of common ports."),
    Profile("versions", "Service versions", ("-sV",), "Ask open services for identifying details."),
    Profile("os-services", "OS and services", ("-A",),
            "Collect OS guesses, service details, default script results and routes."),
    Profile("all-tcp", "All TCP ports", ("-sT", "-p-"), "Try a connection to every TCP port."),
    Profile("common-udp", "Common UDP ports", ("-sU", "--top-ports", "20"),
            "Check twenty commonly used UDP ports."),
    Profile("default-scripts", "Default scripts", ("-sC",), "Run Nmap's default script set."),
    Profile("routes", "Trace routes", ("--traceroute",), "Record the route to responding hosts."),
)

_INTRUSIVE_CATEGORIES = {"intrusive", "brute", "exploit", "vuln", "fuzzer"}
# A script named directly is labelled from the parts of its name, the pieces between hyphens:
# http-vuln-cve2017-5638 has the part "vuln", http-vulnerability does not.
_INTRUSIVE_NAME_PARTS = {"brute", "exploit", "vuln", "fuzz", "fuzzer"}
_DISRUPTIVE_NAME_PARTS = {"dos", "flood"}
SCRIPT_NAMES_NOTE = ("Scripts named directly are labelled from their names. "
                     "Cyber Controller does not read Nmap's script database.")
_INTRUSIVE_OPTIONS = {
    "--spoof-mac", "--mtu", "--data", "--data-string", "--data-length", "--proxies",
    "--source-port", "--badsum",
}


def _long_name(token: str) -> str:
    name = token.partition("=")[0]
    return "-" + name if name.startswith("-") and not name.startswith("--") else name


def _short_options(token: str):
    if not token.startswith("-") or token.startswith("--"):
        return
    for index, option in enumerate(token[1:], 1):
        if option in "bDegiMmopSTdOPsv":
            yield option, token[index + 1:]
            return
        yield option, ""


#: The format options other than the app's own -oX and -oA. Each writes the file named by the
#: next word, or prints its format into Nmap's own output when that word is -.
_FORMAT_OPTION = re.compile(r"--?o[NGSMH]")
OWN_OUTPUT_FILE = (
    "Nmap may read {token} as an option that writes an output file of its own, so it is "
    "refused. Cyber Controller keeps the scan's result: Output shows what Nmap printed, and "
    "Export gives XML, JSON or CSV. To see another of Nmap's formats in Output, give - as its "
    "file, as in -oG -. Write a long option with two hyphens, such as --open.")


def _writes_output_file(args: list[str], index: int) -> bool:
    """Whether Nmap may read the word at *index* as an option that writes an output file.

    Nmap reads -oNfile as the old one-letter -o with a file named Nfile. So a format option
    writes nothing only when - is the next word, or its value after two hyphens (--oG=-). The
    app keeps no list of Nmap's long names, so a one-hyphen word whose letters reach o or m
    before a letter that takes a value is taken for -o or -m: -open is refused."""
    token = args[index]
    if _FORMAT_OPTION.match(token):
        following = args[index + 1] if index + 1 < len(args) else ""
        printed = (_FORMAT_OPTION.fullmatch(token) and following == "-"
                   or re.fullmatch(r"--o[NGSMH]=-", token))
        return not printed
    return any(option in {"o", "m"} for option, _value in _short_options(token))


def classify(args: tuple[str, ...], *, public_targets: bool = False) -> NmapCommand:
    level = "routine"
    reasons = []
    notes = []
    scripts = []
    script_option = False
    for index, token in enumerate(args):
        if token == "--":
            break
        name, separator, value = token.partition("=")
        long_name = _long_name(token)
        if long_name == "--script":
            script_option = True
            scripts.append(value if separator else args[index + 1] if index + 1 < len(args) else "")
        if token == "-sC":
            scripts.append("default")
        short_trigger = any(option in {"S", "D", "g", "f"}
                            or (option == "s" and "I" in value)
                            for option, value in _short_options(token))
        long_matches = [option for option in _INTRUSIVE_OPTIONS if option.startswith(long_name)]
        long_trigger = long_name in _INTRUSIVE_OPTIONS or (
            long_name.startswith("--") and len(long_name) > 3 and len(long_matches) == 1
        )
        if short_trigger or long_trigger:
            level = "intrusive"
            reasons.append(f"Option {name} changes source identity, routing or packet contents.")
    for expression in scripts:
        words = set(re.findall(r"[A-Za-z0-9_-]+", expression.lower()))
        if "dos" in words:
            level = "disruptive"
            reasons.append("The --script expression includes dos, which can take a service down.")
        for word in sorted(words):
            parts = set(word.split("-"))
            if len(parts) < 2:
                continue        # a single word is a category, handled above and below
            if parts & _DISRUPTIVE_NAME_PARTS:
                level = "disruptive"
                reasons.append(f"The script {word} is named as one that can take a service down.")
            elif parts & _INTRUSIVE_NAME_PARTS:
                if level == "routine":
                    level = "intrusive"
                reasons.append(f"The script {word} is named as an intrusive one.")
        for category in sorted(words & _INTRUSIVE_CATEGORIES):
            if level == "routine":
                level = "intrusive"
            reasons.append(f"The --script expression includes the {category} category.")
        if re.search(r"[/\\]|\.nse\b", expression, re.IGNORECASE):
            if level == "routine":
                level = "intrusive"
            reasons.append("Option --script runs a script file from this computer.")
        if "external" in words:
            notes.append("The external script category sends information about your targets "
                         "to third-party services.")
    if script_option:
        notes.append(SCRIPT_NAMES_NOTE)
    if public_targets:
        notes.append("These addresses are on the public internet. "
                     "Scan only what you are authorized to test.")
    return NmapCommand(tuple(args), level, tuple(dict.fromkeys(reasons)),
                       tuple(dict.fromkeys(notes)))


def parse_command(text: str) -> NmapCommand:
    try:
        args = shlex.split(text, posix=True)
    except ValueError as error:
        raise NmapCommandError("The command has an invalid quote or escape.") from error
    if args and args[0].lower() in {"nmap", "nmap.exe"}:
        args.pop(0)
    for index, token in enumerate(args):
        if token == "--":
            break
        name = _long_name(token)
        # With anything attached to one hyphen, -oXscan.xml is the old -o and its own file.
        whole = token.startswith("--") or token in {"-oX", "-oA"}
        if whole and name == "--oX":
            raise NmapCommandError(
                f"Option {_refused(args, index)} is reserved for CC's XML output; use Export.")
        if whole and name == "--oA":
            raise NmapCommandError(
                f"Option {_refused(args, index)} would replace CC's scan output; use Export.")
        if _writes_output_file(args, index):
            raise NmapCommandError(OWN_OUTPUT_FILE.format(token=_refused(args, index)))
        if len(name) >= 5 and "--resume".startswith(name):
            raise NmapCommandError(
                f"Option {_refused(args, index)} resumes another scan; start a new scan instead.")
    return classify(tuple(args))


def _refused(args: list[str], index: int) -> str:
    """The word at *index* as a refusal names it: as the record keeps it, and only its leading
    hyphens and letters when that still holds an @, where a password may stand that the record
    cannot tell from the rest."""
    word = kept_words(args)[index]
    return re.match(r"[-A-Za-z]*", word).group() if "@" in word else word


#: Where an address begins in a word: at its start, or after the comma of a list or the = of an
#: option, as in --proxies=http://...
_ADDRESS = re.compile(r"(?:^|(?<=[,=]))[A-Za-z][A-Za-z0-9+.-]*://")
#: What follows <scheme>:// in an address with a password: <name>:<password>@<rest>.
_PASSWORD = re.compile(r"([^/:]*):(.*)@", re.DOTALL)
#: A port and what may follow it in an address. The @ of http://user@host:8080/a@b is in its path.
_PORT = re.compile(r"\d{1,5}(?:/|\Z)")
#: The name or host an address begins with, up to its colon. An IPv6 host has colons of its own.
_NAME = re.compile(r"(?:\[[0-9A-Fa-f:.%]*\]|(?!\[[0-9A-Fa-f:.%]*\])[^/:]*):")
_OPTION_START = r"(?:--?[A-Za-z-]+=|-iL|-p)?"
#: A Windows path, whose folders may hold an @.
_DRIVE = re.compile(_OPTION_START + r"[A-Za-z]:[\\/]")
#: An IPv6 or MAC address, or an entry of a list that has no colon.
_ENTRY = r"(?:[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:%\w+)?(?:/\d+)?|[^:,]*)"
#: A word whose colons are those of IPv6 or MAC addresses, alone or in a list joined by commas,
#: or of a port list such as T:80,U:53.
_COLONS = re.compile(_OPTION_START + rf"(?:{_ENTRY}(?:,{_ENTRY})*|[TUSP]:[-\d,TUSP:*\[\]]+)")


class _Cut(NamedTuple):
    """A stretch of a word that the record takes out. *pairs* marks a value of --script-args,
    whose name=value pairs each hold a value of their own."""
    start: int
    end: int
    pairs: bool = False


def _passwords(word: str) -> tuple[_Cut, ...]:
    """Each password written inside an address in *word*, alone or in a list joined by commas.
    A password may hold an @ of its own, so it runs to the last @ before the next address.
    What stands before the first <scheme>:// is read as <name>:<password>@<rest>, unless it is
    a Windows path."""
    found = list(_ADDRESS.finditer(word))
    bare = found[0].start() if found else len(word)
    colon, last = word.find(":", 0, bare), word.rfind("@", 0, bare)
    cuts = [_Cut(colon + 1, last)] if 0 <= colon < last and not _DRIVE.match(word) else []
    for address, following in zip(found, [*found[1:], None]):
        password = _PASSWORD.match(word, address.end(),
                                   following.start() if following else len(word))
        if password and not ("@" in password[1] and _PORT.match(word, password.start(2))):
            cuts.append(_Cut(*password.span(2)))
    return tuple(cuts)


def _opened(word: str, port: bool) -> int:
    """Where a password begins in *word* that has no @ after it there, or -1. With *port*, a
    number that may be the port of an address begins none."""
    address = None
    for address in _ADDRESS.finditer(word):
        pass
    if address:
        name = _NAME.match(word, address.end())
        start = name.end() if name else 0
    else:
        start = 0 if _DRIVE.match(word) or _COLONS.fullmatch(word) else word.find(":") + 1
    if not start or word.find("@", start) >= 0 or port and _PORT.match(word, start):
        return -1
    return start


def _join_split(words: list[str] | tuple[str, ...], masks: list[tuple[_Cut, ...]],
                bounces: set[int], imported: bool) -> None:
    """Add to *masks* each password that a blank with no quotes around it cut into several
    words: from where it begins in one word to the last @ of the next word that holds one.

    A password that seems to end in its own word, at an @ or with the value of --script-args,
    may go on in the same way, but not past an option or into an address with a scheme."""
    ends = [index for index, word in enumerate(words) if "@" in word]
    done = 0
    for end in ends:
        apart = end if _ADDRESS.search(words[end]) else max(
            (at for at in range(done + 1, end + 1) if words[at].startswith("-")), default=done)
        for index in range(done, end):
            word, cuts = words[index], masks[index]
            start = _opened(word, port=not imported and (index in bounces or "://" in word))
            if start >= 0 and not (cuts and cuts[-1].end > start):
                masks[index] = (*cuts, _Cut(start, len(word)))
            elif cuts and index >= apart and (cuts[-1].pairs or cuts[-1].end == word.rfind("@")):
                masks[index] = (*cuts[:-1], cuts[-1]._replace(end=len(word)))
            else:
                continue
            for at in range(index + 1, end + 1):
                stop = words[at].rfind("@") if at == end else len(words[at])
                masks[at] = (_Cut(0, max([stop, *(cut.end for cut in masks[at])]),
                                  any(cut.pairs for cut in masks[at])),)
            break
        done = end


def _bounce(value: str, start: int, whole: bool) -> tuple[_Cut, ...]:
    """The password in the value of -b, which begins at *start* of its word. Nmap's form is
    <username>:<password>@<server>:<port>, and <username>:<password>@ may be left out. With an
    @ and no colon before it, the parts cannot be told, and the whole value goes. With no @,
    it goes only when *whole* is asked for."""
    last = value.rfind("@")
    if last < 0:
        return (_Cut(start, start + len(value)),) if whole else ()
    colon = value.find(":", 0, last)
    if colon < 0:
        return (_Cut(start, start + len(value)),)
    return (_Cut(start + colon + 1, start + last),)


def _masks(words: list[str] | tuple[str, ...], *, imported: bool = False,
           joined: bool = True) -> list[tuple[_Cut, ...]]:
    """For each word, the stretches of it the record takes out, none when it keeps it whole.
    With *imported*, for a line whose quoting is not trusted, a value of -b with no password is
    taken out too, and the port of an address when a later word holds an @. Without *joined*,
    each word is read alone, and a password that a blank cut in two is not looked for.

    The value of --script-args goes: a script's password is given there, and where it ends
    inside the value cannot be told without Nmap's own syntax for script arguments, so the
    whole value goes. Nmap reads the next word as the value when none follows =, also when
    that word is a target. After -- the app reads no option, but a person who wrote a password
    there wrote a password, so the record reads those words the same. So it does a password
    inside an address, with or without <scheme>:// before its name, wherever it stands, and the
    password of -b, attached to it, in a group such as -Fb, or the next word."""
    masks = [_passwords(word) for word in words]
    bounces = set()
    for index, word in enumerate(words):
        bounce = next((value for letter, value in _short_options(word) if letter == "b"), None)
        if bounce:
            masks[index] = _bounce(bounce, len(word) - len(bounce), imported)
            bounces.add(index)
        elif bounce is not None and index + 1 < len(words):
            masks[index + 1] = _bounce(words[index + 1], 0, imported)
            bounces.add(index + 1)
    # Read after -b, so that a value of --script-args that reads like -b still goes whole.
    for index, word in enumerate(words):
        name, equals, _value = word.partition("=")
        option = _long_name(name)
        if len(option) > len("--script") and "--script-args".startswith(option):
            if equals:
                masks[index] = (_Cut(len(name) + 1, len(word), pairs=True),)
            elif index + 1 < len(words):
                masks[index + 1] = (_Cut(0, len(words[index + 1]), pairs=True),)
    if joined:
        _join_split(words, masks, bounces, imported)
    return masks


def _kept(word: str, cuts: tuple[_Cut, ...]) -> tuple[str, ...]:
    """The parts of *word* the record keeps around *cuts*."""
    edges = [0, *(edge for cut in cuts for edge in (cut.start, cut.end)), len(word)]
    return tuple(word[start:end] for start, end in zip(edges[::2], edges[1::2]))


def _masked(kept: tuple[str, ...]) -> str:
    return REMOVED.join(shlex.quote(part) if part else "" for part in kept)


def kept_words(args: list[str] | tuple[str, ...]) -> list[str]:
    """Each word of *args* as the record keeps it, not quoted."""
    return [REMOVED.join(_kept(word, cuts)) for word, cuts in zip(args, _masks(args))]


#: The shortest value taken out of what Nmap prints. A shorter one, such as a script argument
#: of yes or 1, would take out pieces of words all through its lines.
SHORTEST_TAKEN = 4


def _pair_values(value: str):
    """The value of each name=value pair of a --script-args value, and that value without one
    pair of quotes around it. Nmap's syntax there is name=value pairs joined by commas."""
    for piece in value.split(","):
        _name, equals, pair = piece.partition("=")
        if equals:
            yield pair
            if len(pair) >= 2 and pair[0] == pair[-1] and pair[0] in "\"'":
                yield pair[1:-1]


def taken(args: tuple[str, ...]) -> tuple[str, ...]:
    """What the record takes out of *args*, and each value of a --script-args pair, of
    ``SHORTEST_TAKEN`` characters or more: what is taken out of the lines Nmap prints. A
    password is there as its word alone gives it too, since Nmap may print no more than that."""
    values = []
    for word, cuts in zip((*args, *args), (*_masks(args), *_masks(args, joined=False))):
        for cut in cuts:
            value = word[cut.start:cut.end]
            values += [value, *(_pair_values(value) if cut.pairs else ())]
    return tuple(dict.fromkeys(value for value in values if len(value) >= SHORTEST_TAKEN))


def without_taken(text: str, values: tuple[str, ...]) -> str:
    """*text* with each of *values* written as [removed], the longest first, so that a value
    that is part of a longer one does not leave the rest of it."""
    if not values:
        return text
    longest_first = sorted(values, key=len, reverse=True)
    return re.sub("|".join(re.escape(value) for value in longest_first), REMOVED, text)


def recorded(args: tuple[str, ...]) -> str:
    """The command as a scan keeps it: ``nmap`` and each word of *args* as ``shlex.join``
    quotes it, with a secret written as [removed]."""
    return " ".join(("nmap", *(_masked(_kept(word, cuts)) if cuts else shlex.quote(word)
                               for word, cuts in zip(args, _masks(args)))))


#: A word of the command line Nmap writes into the root of its XML: it ends at whitespace
#: outside double quotes, and a backslash takes the next character as it is. A quote that is
#: never closed runs to the end of the line.
_LINE_WORD = re.compile(r'(?:\\(?:.|\Z)|"(?:\\(?:.|\Z)|[^"\\])*"?|[^ \t\n\r\f\v"\\])+',
                        re.DOTALL)
_LINE_QUOTING = re.compile(r'\\(.)|"', re.DOTALL)


def recorded_line(line: str) -> str:
    """The command line of an Nmap XML file as a scan keeps it: *line* as it is up to its
    first secret, then [removed], and nothing after it.

    Where a word of the line ends is only as good as the file's quoting, and a file need not
    be Nmap's: a value with a blank that was not quoted runs on into the words after it. So
    nothing after a secret is kept, and a value of -b goes also when it holds no password.
    So does the port of an address when a later word holds an @, since it may be the first
    part of a password that a blank cut in two."""
    found = list(_LINE_WORD.finditer(line))
    words = [_LINE_QUOTING.sub(lambda quoting: quoting.group(1) or "", match.group())
             for match in found]
    for match, word, cuts in zip(found, words, _masks(words, imported=True)):
        if cuts:
            return line[:match.start()] + _masked((word[:cuts[0].start], ""))
    return line


def build_argv(command: NmapCommand, binary: str, xml_path: str) -> list[str]:
    args = list(command.args)
    option_args = args[:args.index("--")] if "--" in args else args
    owned = ["-oX", xml_path]
    if not any(len(_long_name(arg)) >= 5
               and "--stats-every".startswith(_long_name(arg)) for arg in option_args):
        owned.extend(("--stats-every", "2s"))
    return [binary, *owned, *args]
