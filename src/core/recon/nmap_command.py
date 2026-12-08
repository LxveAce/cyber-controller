from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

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
            raise NmapCommandError(f"Option {token} is reserved for CC's XML output; use Export.")
        if whole and name == "--oA":
            raise NmapCommandError(f"Option {token} would replace CC's scan output; use Export.")
        if _writes_output_file(args, index):
            raise NmapCommandError(OWN_OUTPUT_FILE.format(token=token))
        if len(name) >= 5 and "--resume".startswith(name):
            raise NmapCommandError(
                f"Option {token} resumes another scan; start a new scan instead.")
    return classify(tuple(args))


#: Where an address begins in a word: at its start, or after the comma of a list or the = of an
#: option, as in --proxies=http://...
_ADDRESS = re.compile(r"(?:^|(?<=[,=]))[A-Za-z][A-Za-z0-9+.-]*://")
#: What follows <scheme>:// in an address with a password: <name>:<password>@<rest>.
_PASSWORD = re.compile(r"[^/:@]*:(.*)@", re.DOTALL)


def _passwords(word: str) -> tuple[str, ...] | None:
    """The parts of *word* kept around each password written inside an address, alone or in a
    list joined by commas, or None when it holds none. A password may hold an @ of its own, so
    it runs to the last @ before the next address."""
    found = list(_ADDRESS.finditer(word))
    cuts = []
    for address, following in zip(found, [*found[1:], None]):
        password = _PASSWORD.match(word, address.end(),
                                   following.start() if following else len(word))
        if password:
            cuts += password.span(1)
    if not cuts:
        return None
    edges = [0, *cuts, len(word)]
    return tuple(word[start:end] for start, end in zip(edges[::2], edges[1::2]))


def _masks(words: list[str] | tuple[str, ...]) -> list[tuple[str, ...] | None]:
    """For each word, None when the record keeps it, or the parts it keeps of it, with
    [removed] in place of what lies between them.

    The value of --script-args goes: a script's password is given there, and where it ends
    inside the value cannot be told without Nmap's own syntax for script arguments, so the
    whole value goes. Nmap reads the next word as the value when none follows =, also when
    that word is a target. After -- the app reads no option, but a person who wrote a password
    there wrote a password, so the record reads those words the same. So it does a password
    inside an address, <scheme>://<name>:<password>@<rest>, wherever it stands."""
    masks = [_passwords(word) for word in words]
    for index in range(len(words)):
        name, equals, _value = words[index].partition("=")
        option = _long_name(name)
        if len(option) > len("--script") and "--script-args".startswith(option):
            if equals:
                masks[index] = (f"{name}=", "")
            elif index + 1 < len(words):
                masks[index + 1] = ("", "")
    return masks


def _masked(kept: tuple[str, ...]) -> str:
    return REMOVED.join(shlex.quote(part) if part else "" for part in kept)


def recorded(args: tuple[str, ...]) -> str:
    """The command as a scan keeps it: ``nmap`` and each word of *args* as ``shlex.join``
    quotes it, with a secret written as [removed]."""
    return " ".join(("nmap", *(shlex.quote(word) if kept is None else _masked(kept)
                               for word, kept in zip(args, _masks(args)))))


#: A word of the command line Nmap writes into the root of its XML: it ends at whitespace
#: outside double quotes, and a backslash takes the next character as it is. A quote that is
#: never closed runs to the end of the line.
_LINE_WORD = re.compile(r'(?:\\(?:.|\Z)|"(?:\\(?:.|\Z)|[^"\\])*"?|[^ \t\n\r\f\v"\\])+',
                        re.DOTALL)
_LINE_QUOTING = re.compile(r'\\(.)|"', re.DOTALL)


def recorded_line(line: str) -> str:
    """The command line of an Nmap XML file as a scan keeps it: *line* as it is, with each
    word that holds a secret written again as ``recorded`` writes it."""
    found = list(_LINE_WORD.finditer(line))
    words = [_LINE_QUOTING.sub(lambda quoting: quoting.group(1) or "", match.group())
             for match in found]
    parts, last = [], 0
    for match, kept in zip(found, _masks(words)):
        if kept is not None:
            parts += [line[last:match.start()], _masked(kept)]
            last = match.end()
    return "".join([*parts, line[last:]])


def build_argv(command: NmapCommand, binary: str, xml_path: str) -> list[str]:
    args = list(command.args)
    option_args = args[:args.index("--")] if "--" in args else args
    owned = ["-oX", xml_path]
    if not any(len(_long_name(arg)) >= 5
               and "--stats-every".startswith(_long_name(arg)) for arg in option_args):
        owned.extend(("--stats-every", "2s"))
    return [binary, *owned, *args]
