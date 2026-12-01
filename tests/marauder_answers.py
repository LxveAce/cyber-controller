"""What a Marauder board prints for the question the app asks before an action by number.

The app writes ``info -a <n>``. The board echoes ``#`` and the line (CommandLine.cpp:270) behind
the prompt ``> `` it printed with no line end after its last command (:86-87), then RunAPInfo
prints the network its list holds at n, nine lines, each with println (WiFiScan.cpp:4880-4910
at v1.20.0, 4902-4932 at v1.21.0): the name as it came from the air, the address in upper case
(macToString), the channel, the signal, the frames, the stations, the brand, whether a whole
EAPOL was seen and the security. The lines here are what the app's reader hands over: cut at
every run of CR and LF, the leading spaces kept.

``info -a`` checks no range (CommandLine.cpp:1768-1774). For a number its list does not hold
the board reads an empty entry (LinkedList.h:338-342): no name, an address of zeros, channel 0.
"""
from __future__ import annotations

import re

from src.core import safety
from src.protocols.marauder import NUMBER_NOTE

#: The address an empty entry of the board's list holds.
ZEROS = "00:00:00:00:00:00"


def asked_words(lines: str, index: int = 3, name: str = "Lab", answered: str = "") -> str:
    """The words the app asks with before a Marauder attack by number whose lines, joined as a
    person is shown them, are *lines*, on the network named *name* at *index*: the board's
    note, the warning and what the list read at the row, then the sentence about the board's
    answer when it gave one."""
    return "\n\n".join(filter(None, (
        NUMBER_NOTE.format(index=index), safety.lab_only_warning_text(lines, "lab-only"),
        f"The board's list read at row {index}: {name}", answered)))


def answer(number: int, bssid: str, name: str = "Lab", *, channel: int = 6) -> list[str]:
    """The echo of ``info -a <number>`` and the board's answer about the network *bssid* named
    *name*, as the reader hands them over."""
    return [f"> #info -a {number}", f"   ESSID: {name}", f"   BSSID: {bssid.upper()}",
            f" Channel: {channel}", "    RSSI: -50", "  Frames: 0", "Stations: 0", "   Brand: ",
            "Complete EAPOL: FALSE", "Security: WPA2"]


def printed_for(text: str, listed: dict[int, str]) -> list[str]:
    """What a board whose list holds *listed* (number to address) prints for the line *text*
    written to it: its answer for ``info -a <n>``, the empty entry's for a number past its list,
    and nothing for any other line."""
    asked = re.fullmatch(r"info -a ([0-9]+)", text.rstrip("\r\n"))
    if asked is None:
        return []
    number = int(asked.group(1))
    if number not in listed:
        return answer(number, ZEROS, "", channel=0)
    return answer(number, listed[number])
