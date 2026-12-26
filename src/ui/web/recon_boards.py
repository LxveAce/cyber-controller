"""What Recon's radio jobs get from the running app: the boards that run Marauder, the app's
one gated send, and the parsed lines of a port.

A radio job reaches a board through this and through nothing else. It adds no way to write to a
board: every command goes through the same send as a command typed in the Console, with the
Dead Man's Switch gate, the danger label and the confirmation that send applies.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any, Callable

from flask import current_app, has_app_context

from src.core.recon.radio import SEND_NOT_KNOWN, BoardInfo, RadioRefused, SendNotKnown
from src.core.recon.radio_net import NetScan
from src.core.serial_handler import WriteDisposition
from src.protocols import resolve_protocol_name
from src.ui.web.field_wiring import Stopped

_VERSION = re.compile(r"\bv\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
_MARAUDER = "marauder"
log = logging.getLogger(__name__)
#: What a survey says of a command the send held back before the port with no words of its own.
NOT_SENT = "{command} was not sent to the board on {port}."


class AppBoards:
    """*send* is the app's gated send for one command, returning its status and body. *hub*
    gives the running hub, or None before it is there and after it is gone."""

    def __init__(self, device_manager: Any, send: Callable[..., tuple[int, dict]],
                 hub: Callable[[], Any], *,
                 record_line: Callable[[str, str], None] | None = None) -> None:
        self._devices = device_manager
        self._send = send
        self._hub = hub
        self._record_line = record_line
        self._consent: tuple[str, NetScan] | None = None
        self._stopped: Stopped | None = None

    def for_job(self, scan_id: str, lines: Iterator[int], *,
                consent: tuple[str, NetScan] | None = None,
                stopped: Stopped | None = None) -> AppBoards:
        # Bind the recorder and any approval to this job before leaving the request context.
        record = current_app.extensions.get("cc_activity_record") if has_app_context() else None

        def record_line(port: str, disposition: str) -> None:
            try:
                record("recon_board_line", {"scan": scan_id, "line": next(lines),
                                            "port": port, "disposition": disposition})
            except Exception:
                log.warning("Could not record the board write in the activity log")

        job = AppBoards(self._devices, self._send, self._hub,
                        record_line=record_line if record is not None else None)
        job._consent = consent
        job._stopped = stopped
        return job

    def _take_consent(self, port: str, command: str) -> bool:
        """One acknowledgement covers only this job's network action on the reviewed board."""
        if self._consent is None or port != self._consent[0]:
            return False
        plan = self._consent[1]
        if plan.kind == "ports":
            # The job resolves the approved address to a board list index after it starts.
            if not re.fullmatch(r"portscan -a -t [0-9]+", command):
                return False
        elif command != plan.command:
            return False
        self._consent = None
        return True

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
        went = None
        try:
            check = {"stopped": self._stopped} if self._stopped is not None else {}
            status, body = self._send(port, command, self._take_consent(port, command), **check)
            answer = body if isinstance(body, dict) else {}
            went, said = answer.get("disposition"), answer.get("error")
            if went is WriteDisposition.HOST_WRITE_COMPLETE and (status != 200 or "error" in answer):
                went = None
        finally:
            if self._record_line is not None:
                self._record_line(port, went.name if isinstance(went, WriteDisposition) else "UNKNOWN")
        if went is WriteDisposition.HOST_WRITE_COMPLETE:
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
