"""A Marauder parser in a known state, for tests about what comes after a scan has started.

The parser gives an access point its number in the board's list only once it has seen the
board start that list: the host sends ``scanall``, the board echoes it and prints its start
line (CommandLine.cpp:270 and 985-986 at v1.20.0). A test about numbering, or about anything
that uses a number, starts from here.
"""
from __future__ import annotations

from src.protocols.marauder import MarauderProtocol

SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"


def start_scanall(parser):
    """The host sends scanall on *parser*'s connection and the board starts its list again."""
    parser.note_command("scanall")
    parser.parse_line("#scanall")
    parser.parse_line(SCANALL_START)
    return parser


def host_sends(ingest, port: str, command: str) -> None:
    """What the device manager does around one write of *command* to *port*: the port's parser
    is told before the write, and the list state follows once it returned."""
    ingest.note_command_writing(port, command)
    ingest.note_command_sent(port, command)


def scanning() -> MarauderProtocol:
    """A new parser that has seen the board start a scanall."""
    return start_scanall(MarauderProtocol())
