"""Quartermaster radio node: a scanner board that reports the Wi-Fi networks and Bluetooth
devices it hears as checksummed lines, alone on a serial port or as the hub of other boards.

The line grammar is :mod:`src.core.qmnode.wire`. This parser hands each marked line on as one
event. A network or a device heard is ``ap_found`` or ``ble_found``, so it reaches the Hunt tables
like any other board's. Every other report is ``qm_record``. A marked line whose checksum is wrong
or whose fields cannot be used is ``qm_damaged``. The link reads the original line separately
to count each board's reports, including sightings that could not be displayed.

A command is ``#NAME,argument,...``. The board takes it with or without the ``*HH`` checksum;
:func:`command_line` writes it with one.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated

from src.core.hearing import Hears
from src.core.qmnode import wire
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import ApSeen, BleSeen, Event, Length, Mac, channel_of, record

NAME = "quartermaster-node"

#: The question only this firmware answers: an acknowledgment, then its identity.
HELLO = "#HELLO"

PROBES_NOTE = "An active sweep sends probe requests."
HUB_NOTE = "Boards in a hub talk to each other by encrypted radio."

# The board prints a name as hex digits, so no name can end a line or begin one of the board's
# own. No word of the board's makes the app less careful either, so it is asked nothing.
HEARS = Hears(questions={}, stops={}, from_air=frozenset(), starts={}, at_connect="",
              quiet_s=0, wait_s=0, air_writes=False)

# The board reports the Wi-Fi driver's own number for how a network is secured. These are that
# driver's names for 0 to 16, in order. 17 and anything later mean it could not tell.
_AUTH_NAMES = (
    "OPEN", "WEP", "WPA_PSK", "WPA2_PSK", "WPA_WPA2_PSK", "WPA2_ENTERPRISE", "WPA3_PSK",
    "WPA2_WPA3_PSK", "WAPI_PSK", "OWE", "WPA3_ENT_192", "WPA3_EXT_PSK",
    "WPA3_EXT_PSK_MIXED_MODE", "DPP", "WPA3_ENTERPRISE", "WPA2_WPA3_ENTERPRISE",
    "WPA_ENTERPRISE",
)
_ADDRESS_TYPES = ("public", "random")
# What a Bluetooth controller reports when it has no signal strength for an advertisement.
_NO_RSSI = 127

_NODE, _HUB = "node", "hub"


def command_line(command: str, *args: str) -> str:
    """The checksummed line for *command* (``"IDENT"``, ``"#IDENT"``) and its arguments, without
    a line end: the port adds its own.

    Raises:
        ValueError: The name or an argument cannot be put on the board's line.
    """
    return wire.encode(command.removeprefix("#"), *args).removesuffix("\n")


def record_of(line: str) -> wire.WireRecord | None:
    """The record of a whole, checksummed line of the board's, or None for anything else."""
    frame = wire.parse(line)
    if frame is None:
        return None
    try:
        return wire.decode(frame)
    except ValueError:
        return None


def is_hello(line: str) -> bool:
    """Whether *line* is the board's identity, whole: what :data:`HELLO` is answered with."""
    return isinstance(record_of(line), wire.Hello)


class NodeLine(Enum):
    HELLO = "H"
    NETWORK = "W"
    DEVICE = "B"
    STATUS = "S"
    ACK = "A"
    NOTE = "L"
    CLUSTER = "C"
    MEMBER = "N"
    CANDIDATE = "J"


_Origin = Annotated[str, Length(12, 12)] | None


@record
class NodeSaid(Event):
    OLD = "qm_record"
    OLD_KEYS = {}
    what: NodeLine
    origin: _Origin


@record
class NodeDamaged(Event):
    OLD = "qm_damaged"
    OLD_KEYS = {}
    origin: _Origin


def _network(seen: wire.WifiSeen) -> ApSeen | None:
    return ApSeen.of(
        "quartermaster_node", address=Mac.of(seen.bssid), name="" if seen.hidden else seen.ssid,
        rssi=seen.rssi, channel=channel_of(seen.channel), band="", run=None, number=None,
        auth=_AUTH_NAMES[seen.auth] if seen.auth < len(_AUTH_NAMES) else "",
    )


def _device(seen: wire.BleSeen) -> BleSeen | None:
    return BleSeen.of(
        "quartermaster_node", address=Mac.of(seen.address), name=seen.name, name_hex=None,
        address_type=_ADDRESS_TYPES[seen.address_type],
        rssi=None if seen.rssi == _NO_RSSI else seen.rssi,
        label="", company=None, appearance=None, seen_as="",
    )


class QuartermasterNodeProtocol(BaseProtocol):
    """Parser and command table for a Quartermaster node."""

    capabilities = frozenset({"wifi", "ble"})
    # The port is opened with DTR low: on these boards a held DTR pulls GPIO0 low.
    holds_dtr = False
    HEARS = HEARS

    @property
    def protocol_name(self) -> str:
        return NAME

    def parse_line(self, line: str) -> Event | None:
        frame = wire.parse(line)
        if frame is None:
            return None
        try:
            report = wire.decode(frame)
        except ValueError:
            return NodeDamaged.of("quartermaster_node", origin=frame.relay_origin)
        relayed = isinstance(report, wire.Relayed)
        seen = report.record if relayed else report
        sighting = None
        if isinstance(seen, wire.WifiSeen):
            sighting = _network(seen)
        elif isinstance(seen, wire.BleSeen):
            sighting = _device(seen)
        if sighting is not None:
            return sighting
        marker = frame.fields[1].removeprefix("@") if relayed else frame.type
        return NodeSaid.of("quartermaster_node", what=NodeLine(marker), origin=frame.relay_origin)

    def get_commands(self) -> list[CommandInfo]:
        return [
            CommandInfo(HELLO, _NODE, "Ask the board for its identity and state"),
            CommandInfo(
                "#PLAN", _NODE,
                f"Give the board the channels and timing of its sweep. {PROBES_NOTE}",
                args=",<version>,<country>,<mask24>,<mask5>,<active_min_ms>,<active_max_ms>,"
                     "<passive_ms>,<ble>"),
            CommandInfo("#START", _NODE, f"Start sweeping with the plan it has. {PROBES_NOTE}"),
            CommandInfo("#STOP", _NODE, "End the sweep"),
            CommandInfo("#IDENT", _NODE, "Blink the board's light so it can be found",
                        args="[,<seconds>]"),
            CommandInfo("#LED", _NODE,
                        "Tell the board which pin its light is on, or that it has none",
                        args=",none | ,<kind>,<gpio>[,<active_low>]"),
            CommandInfo("#REBOOT", _NODE, "Restart the board", changes="restart"),
            # The key's placeholder is in the name: the activity log reads names to learn where
            # a command carries a secret, and cuts the key from a hub line there.
            CommandInfo("#HUB,<channel>,<psk>", _HUB,
                        f"Make this board the hub of a group. {HUB_NOTE}"),
            CommandInfo("#PAIR", _HUB, f"Let boards ask to join the hub for a while. {HUB_NOTE}",
                        args="[,<seconds>]"),
            CommandInfo("#ADMIT", _HUB, f"Take a board that asked into the hub. {HUB_NOTE}",
                        args=",<id>"),
            CommandInfo("#FORGET", _HUB, f"Take a board out of the hub. {HUB_NOTE}",
                        args=",<id>"),
            CommandInfo("#UNPAIR", _HUB, f"Make this board leave the hub it joined. {HUB_NOTE}"),
            CommandInfo("#TO", _HUB, f"Pass a command on to a board of the hub. {HUB_NOTE}",
                        args=",<id>,<command>[,<argument>...]"),
            CommandInfo("#AIR", _HUB, f"Have this board look for a hub to report to. {HUB_NOTE}"),
            CommandInfo("#USB", _HUB,
                        f"Return this board to reporting over its cable alone. {HUB_NOTE}"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        name, *given = cmd.strip().split(",")
        return command_line(name, *given, *(str(value) for value in (args or {}).values()))

    def identify(self, line: str) -> bool:
        return record_of(line) is not None


from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {BroadcastVerb.STOP_ALL: ((), "#STOP")}
