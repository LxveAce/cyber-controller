"""Driver seam — dispatch a node's outbound command by its transport kind (comms rework, S3-a).

`Device.driver_type` (S1) is a *label*; this package turns it into *dispatch*. A `Driver` is a stateless
strategy that knows HOW to deliver an intent to a node given its live connection, so the send path stops
assuming every firmware speaks a line-based text CLI:

- **TextCliDriver** (`text-cli`, the declared/default firmware protocol): today's behavior — stamp the
  firmware's line terminator, then
  `SerialConnection.write` (which rejects embedded control chars). Every line-shell firmware uses this.
- **StreamDriver** (`stream`, e.g. Meshtastic): a binary/framed link, NOT a text CLI. Writing plain text to it
  is discarded by the firmware and can desync the protobuf framing, so a routed text command is an honest
  no-op here (logged). The real framed-byte path (`deliver_raw`) lands in S3-b.
- **ControlMapDriver** (`controlmap`, e.g. BlueJammer): no serial command channel at all — control is the
  device's web UI / a hardware-validated ControlMap (see `bluejammer_control.py`). A routed serial text
  command can't drive it, so it too is an honest no-op.
- **UnsupportedDriver**: a fail-closed sink for an unregistered driver kind. It never inherits
  text-CLI behavior, so a typo or future binary transport cannot receive plaintext by accident.

`DeviceManager.send_text` dispatches through `driver_for(dev)`. Selection reuses the
`Device.driver_type` accessor so there's a single source of truth for "what kind of node is this."
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod

log = logging.getLogger(__name__)


class Driver(ABC):
    """Stateless strategy for delivering a command to a node over its connection."""

    driver_type: str = ""

    @abstractmethod
    def deliver_text(self, conn, dev, command: str) -> bool:
        """Deliver a text *command* to the node on *conn* (a live SerialConnection). Returns True if the
        command was actually sent, False if this driver has no text command channel (a logged no-op)."""
        ...

    def deliver_interrupt(self, conn, dev, presses: int) -> bool:
        """Press Ctrl+C *presses* times on the node on *conn*. Returns True if the presses were
        written. A key goes where a line goes, so a driver with no text command channel refuses it
        as it refuses a line, logs the same and returns False."""
        return self.deliver_text(conn, dev, "\x03" * presses)


class TextCliDriver(Driver):
    """Line-based ASCII command shell — the default. Exactly the original send path."""

    driver_type = "text-cli"

    def deliver_text(self, conn, dev, command: str) -> bool:
        # Stamp the target device's firmware terminator (Flipper CR vs LF) before writing, so a routed
        # command isn't dropped just because that device isn't the focused UI tab.
        if dev is not None:
            from src.protocols import line_ending_for
            conn.line_ending = line_ending_for(getattr(dev, "firmware", "") or getattr(dev, "name", ""))
        conn.write(command)  # SerialConnection.write rejects embedded control chars
        return True

    def deliver_interrupt(self, conn, dev, presses: int) -> bool:
        """Press Ctrl+C *presses* times: the bytes 0x03 alone in one write, with no line end."""
        conn.write_bytes(b"\x03" * presses)
        return True


class StreamDriver(Driver):
    """Binary/framed stream (e.g. Meshtastic protobuf StreamAPI) — no text command channel by design
    (the firmware speaks protobuf, not a text CLI)."""

    driver_type = "stream"

    def deliver_text(self, conn, dev, command: str) -> bool:
        # Plain text is discarded by the firmware and could desync the framing — don't write it.
        log.warning(
            "stream driver: %r has no text command channel (protobuf/stream); refusing text command",
            getattr(dev, "firmware", ""),
        )
        return False

    def deliver_raw(self, conn, payload: bytes) -> bool:
        """Wrap a protobuf *payload* in a Meshtastic Stream-API frame and put it on the wire.

        The framing is real + tested (`StreamFramer`) and the binary transport is wired:
        :meth:`SerialConnection.write_bytes` puts the exact frame bytes on the wire verbatim.
        `SerialConnection.write` is text-only — it appends a line terminator and rejects control bytes
        (a command-injection guard) which would corrupt a protobuf frame — so a stream frame must NOT go
        through it. If the connection exposes no raw `write_bytes` (a bare test double or a non-serial
        transport), this raises rather than silently dropping the frame. Live TX against real radios stays
        bench-gated."""
        from src.protocols.stream_framer import StreamFramer
        framed = StreamFramer.frame(payload)
        writer = getattr(conn, "write_bytes", None)
        if writer is None:
            raise NotImplementedError(
                "stream raw serial transport unavailable — this connection exposes no binary `write_bytes` "
                "path (SerialConnection provides one; a bare/non-serial transport does not)."
            )
        writer(framed)
        return True


class ControlMapDriver(Driver):
    """No serial command channel (e.g. BlueJammer) — control is a web UI / validated ControlMap elsewhere."""

    driver_type = "controlmap"

    def deliver_text(self, conn, dev, command: str) -> bool:
        # There is no serial CLI to write to — see bluejammer_control.py (web-UI / hardware-validated map).
        log.warning(
            "controlmap driver: %r has no serial command channel (web-UI/controlmap); refusing text command",
            getattr(dev, "firmware", ""),
        )
        return False


class UnsupportedDriver(Driver):
    """Fail-closed sink for an unregistered transport/driver kind."""

    driver_type = "unsupported"

    def deliver_text(self, conn, dev, command: str) -> bool:
        log.error(
            "unsupported driver type %r for %r; refusing text command",
            getattr(dev, "driver_type", None),
            getattr(dev, "firmware", ""),
        )
        return False


# One stateless instance per kind (strategies hold no per-node state).
_DRIVERS: "dict[str, Driver]" = {d.driver_type: d for d in (TextCliDriver(), StreamDriver(), ControlMapDriver())}
_UNSUPPORTED_DRIVER = UnsupportedDriver()


def driver_for(dev) -> Driver:
    """Select a device's declared driver without guessing across transport kinds.

    A missing device retains the historical text-CLI default; callers only reach it after separately
    confirming a live connection. Unknown firmware also resolves to ``text-cli`` in the protocol
    registry. An explicit but unregistered driver kind is different: it fails closed so future
    binary/control transports never inherit plaintext writes accidentally.
    """
    dt = getattr(dev, "driver_type", "text-cli") if dev is not None else "text-cli"
    return _DRIVERS.get(dt, _UNSUPPORTED_DRIVER)


__all__ = [
    "ControlMapDriver",
    "Driver",
    "StreamDriver",
    "TextCliDriver",
    "UnsupportedDriver",
    "driver_for",
]
