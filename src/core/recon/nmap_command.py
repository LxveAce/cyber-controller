from __future__ import annotations

import re
import shlex
from dataclasses import dataclass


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


def classify(args: tuple[str, ...], *, public_targets: bool = False) -> NmapCommand:
    level = "routine"
    reasons = []
    notes = []
    scripts = []
    for index, token in enumerate(args):
        if token == "--":
            break
        name, separator, value = token.partition("=")
        long_name = _long_name(token)
        if long_name == "--script":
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
    for token in args:
        if token == "--":
            break
        name = _long_name(token)
        if token.startswith("-oX") or name == "--oX":
            raise NmapCommandError(f"Option {token} is reserved for CC's XML output; use Export.")
        if token.startswith("-oA") or name == "--oA":
            raise NmapCommandError(f"Option {token} would replace CC's scan output; use Export.")
        if len(name) >= 5 and "--resume".startswith(name):
            raise NmapCommandError(
                f"Option {token} resumes another scan; start a new scan instead.")
    return classify(tuple(args))


def build_argv(command: NmapCommand, binary: str, xml_path: str) -> list[str]:
    args = list(command.args)
    option_args = args[:args.index("--")] if "--" in args else args
    owned = ["-oX", xml_path]
    if not any(len(_long_name(arg)) >= 5
               and "--stats-every".startswith(_long_name(arg)) for arg in option_args):
        owned.extend(("--stats-every", "2s"))
    return [binary, *owned, *args]
