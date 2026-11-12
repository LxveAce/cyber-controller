from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import sys
from pathlib import PureWindowsPath

_CREATE_NO_WINDOW = 0x08000000


def _windows(text: str):
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[2].lower() in ("dynamic", "static"):
            yield fields[0], fields[1]


def _linux(text: str):
    for line in text.splitlines():
        fields = line.split()
        if "lladdr" in fields and not {"FAILED", "INCOMPLETE"}.intersection(fields):
            index = fields.index("lladdr")
            if index + 1 < len(fields):
                yield fields[0], fields[index + 1]


def _macos(text: str):
    for address, mac in re.findall(r"\(([^)]+)\) at ([0-9a-fA-F:]+)\b", text):
        yield address, mac


def read_neighbours(run=subprocess.run, platform=sys.platform) -> dict[str, str]:
    if platform == "win32":
        program = PureWindowsPath(os.environ.get("SystemRoot", "C:/Windows")) / "System32/arp.exe"
        command, parse = [str(program), "-a"], _windows
    elif platform.startswith("linux"):
        command, parse = ["ip", "neigh"], _linux
    elif platform == "darwin":
        command, parse = ["arp", "-an"], _macos
    else:
        return {}
    try:
        result = run(
            command,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=_CREATE_NO_WINDOW if platform == "win32" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode:
        return {}
    neighbours = {}
    for address, raw_mac in parse(result.stdout):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        pieces = raw_mac.replace("-", ":").split(":")
        if len(pieces) != 6 or any(not re.fullmatch(r"[0-9a-fA-F]{1,2}", p) for p in pieces):
            continue
        octets = tuple(int(piece, 16) for piece in pieces)
        if ip.is_multicast or ip.is_unspecified or int(ip) == 0xFFFFFFFF:
            continue
        if not any(octets) or octets[0] & 1:
            continue
        neighbours[str(ip)] = ":".join(f"{octet:02x}" for octet in octets)
    return neighbours
