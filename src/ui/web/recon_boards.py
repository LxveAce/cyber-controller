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
from src.core.serial_handler import WriteDisposition
from src.protocols import resolve_protocol_name

_VERSION = re.compile(r"\bv\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
_MARAUDER = "marauder"
#: What a survey says of a command the send held back before the port with no words of its own.
NOT_SENT = "{command} was not sent to the board on {port}."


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
        """The send's answer says under ``disposition`` how much of the line went, and that
        alone decides, never its status or its words. All of it, in a 200 with no error, is a
        command sent. None of it is a refusal. Any other answer, one without the field among
        them, is not known: the board may have taken the command. The send's ``error`` is what
        a person reads only when it is text; else the survey says it in its own words."""
        status, body = self._send(port, command)
        answer = body if isinstance(body, dict) else {}
        went, said = answer.get("disposition"), answer.get("error")
        if went is WriteDisposition.HOST_WRITE_COMPLETE and status == 200 and "error" not in answer:
            return
        words = said if isinstance(said, str) and said.strip() else ""
        if went is WriteDisposition.DEFINITELY_NOT_WRITTEN:
            raise RadioRefused(words or NOT_SENT.format(command=command, port=port))
        if went is WriteDisposition.DELIVERY_UNCERTAIN and words:
            raise SendNotKnown(words)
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

    def heard_at(self, port: str) -> object:
        # The serial reader sets its stamp at the first read that held a byte.
        return getattr(self._devices.get_connection(port), "heard_at", None)
