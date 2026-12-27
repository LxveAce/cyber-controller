"""Serial ports visible to this computer, without opening a connection."""

from dataclasses import dataclass
from typing import Annotated, Literal

from ..kit.commands import Panel, Shown
from ..kit.listing import _natural
from ..kit.web_context import Service

machine = Panel("preferences", "machine", "This computer")


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Port:
    id: str
    port: str
    name: str


@dataclass(frozen=True)
class Ports:
    state: Annotated[Literal["listed", "empty", "failed"], Shown(hidden=True)]
    message: Annotated[str, Shown(label="")]
    rows: Annotated[list[Port], Shown(label="ports", empty="")]


class Machine:
    def __init__(self, device_manager, named_port):
        self.device_manager = device_manager
        self.named_port = named_port

    def ports(self) -> Ports:
        # A registered board can outlive its connection. Only a fresh scan confirms presence.
        found = {}
        try:
            for device in self.device_manager.scan_ports():
                port = device.port
                if not port or port != self.named_port(port) or port in found:
                    continue
                description = getattr(device, "description", "") or ""
                name = "".join(c if c.isprintable() else " " for c in description[:64]).strip()
                found[port] = Port(port, port, name)
        except Exception:
            return Ports("failed", "The ports could not be read.", [])
        if not found:
            return Ports("empty", "No serial port is plugged in.", [])
        rows = [found[port] for port in sorted(found, key=_natural)]
        message = "1 port found." if len(rows) == 1 else f"{len(rows)} ports found."
        return Ports("listed", message, rows)


MACHINE: Service[Machine] = Service("cc_machine", "port list")


@machine.query("machine.ports", label="Refresh ports", menu=("Tools", "Settings", "This computer"),
               roles=("operator",), context=("document",))
def ports(call, request: Empty) -> Ports:
    return call.services.get(MACHINE).ports()
