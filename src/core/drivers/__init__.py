"""``DeviceManager.send_text`` uses ``driver_for(dev)`` to select a stateless driver by
``Device.driver_type``. The default text CLI applies the firmware line ending and uses
``SerialConnection.write``, which rejects embedded control characters.

Stream devices discard text, which can also desynchronize protobuf framing. Control-map
devices have no serial command channel. Both drivers log and skip text writes. An
unregistered driver kind must never inherit plaintext writes by accident.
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
        """Return True for a text write. Log and return False if the live connection's
        driver has no text channel.
        """
        ...

    def deliver_interrupt(self, conn, dev, presses: int) -> bool:
        """Press Ctrl+C *presses* times on the node on *conn*. Returns True if the presses were
        written. A key goes where a line goes, so a driver with no text command channel refuses it
        as it refuses a line, logs the same and returns False."""
        return self.deliver_text(conn, dev, "\x03" * presses)


class TextCliDriver(Driver):
    """Default line-based ASCII shell."""

    driver_type = "text-cli"

    def deliver_text(self, conn, dev, command: str) -> bool:
        # A routed command needs the destination's line ending even when another tab has focus.
        # Flipper expects CR.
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
    """Framed binary stream such as Meshtastic protobuf, with no text channel."""

    driver_type = "stream"

    def deliver_text(self, conn, dev, command: str) -> bool:
        # Plain text can desynchronize the stream even if the firmware discards it.
        log.warning(
            "stream driver: %r has no text command channel (protobuf/stream); refusing text command",
            getattr(dev, "firmware", ""),
        )
        return False

    def deliver_raw(self, conn, payload: bytes) -> bool:
        """Frame the Meshtastic protobuf payload with ``StreamFramer`` and send the
        exact bytes via ``SerialConnection.write_bytes``. Raise if the connection lacks
        that method. The text writer would corrupt the frame by adding a terminator and
        rejecting control bytes to guard against command injection.

        Live TX against real radios stays bench-gated.
        """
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
        # No serial CLI. See the hardware-validated map in bluejammer_control.py.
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


_DRIVERS: "dict[str, Driver]" = {d.driver_type: d for d in (TextCliDriver(), StreamDriver(), ControlMapDriver())}
_UNSUPPORTED_DRIVER = UnsupportedDriver()


def driver_for(dev) -> Driver:
    """Select the declared driver. With a confirmed live connection but no device,
    default to text CLI. The protocol registry also defaults unknown firmware to text
    CLI. Reject explicit unregistered driver kinds to keep plaintext off binary or
    control transports.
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
