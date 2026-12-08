"""What Recon's radio jobs get from the running app: the boards that run Marauder, the app's
one gated send, and the parsed lines of a port.

A radio job reaches a board through this and through nothing else. It adds no way to write to a
board: every command goes through the same send as a command typed in the Console, with the
Dead Man's Switch gate, the danger label and the confirmation that send applies.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from src.core.recon.radio import SEND_NOT_KNOWN, BoardInfo, RadioRefused, SendNotKnown
from src.protocols import resolve_protocol_name

_VERSION = re.compile(r"\bv\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
_MARAUDER = "marauder"


class AppBoards:
    """*send* is the app's gated send for one command, returning its status and body. *hub*
    gives the running hub, or None before it is there and after it is gone."""

    def __init__(self, device_manager: Any, send: Callable[[str, str], tuple[int, dict]],
                 hub: Callable[[], Any]) -> None:
        self._devices = device_manager
        self._send = send
        self._hub = hub

    def _ingestor(self):
        hub = self._hub()
        return getattr(hub, "ingestor", None)

    def list(self) -> list[BoardInfo]:
        """The connected boards that are known to run Marauder and whose lines the Marauder
        parser reads right now. That parser makes the events a radio job waits for.

        A board of unknown firmware is not among them, although the hub reads it with the
        Marauder parser until it knows better: a guess is no reason to send a board a command.
        """
        ingestor = self._ingestor()
        if ingestor is None:
            return []
        found = []
        for device in self._devices.list_devices():
            parser = ingestor.parser_for(device.port)
            if (resolve_protocol_name(device.firmware) != _MARAUDER
                    or getattr(parser, "protocol_name", "") != _MARAUDER
                    or not self.connected(device.port)):
                continue
            said = _VERSION.search(device.fw_banner or "")
            found.append(BoardInfo(device.port, said.group(0) if said else ""))
        return found

    def send(self, port: str, command: str) -> None:
        """The send's answer is read by its status and fields. ``status: unknown`` says that
        the write began and may have reached the board. 4xx is a refusal before the port, and
        500 a write whose receipt proves that no byte went: both with the send's words. Any
        other answer is none the send gives, and the board may have taken the command."""
        status, body = self._send(port, command)
        if status == 200:
            return
        said = body.get("error") if isinstance(body, dict) else None
        if isinstance(body, dict) and body.get("status") == "unknown":
            raise SendNotKnown(str(said or SEND_NOT_KNOWN.format(command=command, port=port)))
        if said and 400 <= status <= 500:
            raise RadioRefused(str(said))
        raise SendNotKnown(SEND_NOT_KNOWN.format(command=command, port=port))

    def watch(self, port: str, heard: Callable[[str, dict, str], None]) -> Callable[[], None]:
        ingestor = self._ingestor()
        if ingestor is None:
            raise RadioRefused("Cyber Controller is not reading any board right now.")

        def on_event(event: Any, from_port: str) -> None:
            if from_port == port:
                heard(event.event_type, event.data, event.raw)

        ingestor.add_event_observer(on_event)
        return lambda: ingestor.remove_event_observer(on_event)

    def connected(self, port: str) -> bool:
        connection = self._devices.get_connection(port)
        return bool(connection is not None and connection.is_connected)
