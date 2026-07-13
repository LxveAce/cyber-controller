"""Connect the DeviceManager registry to the shared event bus, target pool and routing
rules. The hub owns the subscriptions and handles routed serial writes, including each
device's line ending, without Qt.
"""

from __future__ import annotations

import logging

from src.core.capture_correlate import CaptureCorrelator
from src.core.capture_store import CaptureStore
from src.core.cross_comm import AutoRouter, EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.drivers import driver_for
from src.core.target_ingest import TargetIngestor

log = logging.getLogger(__name__)


class CrossCommHub:
    """Share one bus across devices, targets and actions. The ingestor feeds parsed
    serial events to the target pool and capture store. History records target and
    routing events. The correlator links actions to captures. Rules use
    :meth:`send_to_port` and broadcasts use each board's protocol.

    Attributes:
        dm: The DeviceManager node registry (what's connected, what it can do).
        bus: The EventBus every node/target/action change publishes to.
        pool: The shared TargetPool (discovery view over the bus).
        captures: The shared CaptureStore (captured WPA handshakes / PMKIDs, over the bus).
        correlator: CaptureCorrelator — ties a fired deauth to the handshake it produces.
        ingestor: Feeds each device's parsed serial output into the pool (and the capture log).
        router: AutoRouter — routing rules as event subscribers; fires via :meth:`send_to_port`.
        broadcast: BroadcastEngine — one verb fans out to every capable node in its native command.
        action_resolver: Maps a target to firmware-specific actions per node. May be ``None`` if the
            optional action-resolver layer is unavailable (import/creation failure) — callers already guard.
    """

    def __init__(
        self,
        device_manager: DeviceManager,
        bus: EventBus | None = None,
        pool: TargetPool | None = None,
    ) -> None:
        self.dm = device_manager
        self.bus = bus or EventBus()
        self.pool = pool if pool is not None else TargetPool(self.bus)

        self.captures = CaptureStore(self.bus)

        # The correlator only observes bus events. The window timer calls sweep() to report
        # timeouts.
        self.correlator = CaptureCorrelator(self.bus)

        self.ingestor = TargetIngestor(self.pool, captures=self.captures)

        # Attach the ingestor to EVERY connection the DeviceManager opens — Devices-tab Connect, Wardrive,
        # Broadcast, or an injected NodeLink — so a scan on ANY opened device feeds the pool, not only a
        # Devices-tab Connect (which was the sole attach site before, leaving the Targets tab empty during
        # wardriving/broadcasting). Re-attach is idempotent (TargetIngestor dedups per port).
        self.dm.on_connection_opened(self._attach_ingestor)

        self.router = AutoRouter(self.bus, self.send_to_port)

        from src.core.broadcast import BroadcastEngine
        self.broadcast = BroadcastEngine(self.dm, self.bus)

        # A missing resolver disables actions without blocking startup.
        self.action_resolver = None
        try:
            from src.core.action_resolver import ActionResolver
            self.action_resolver = ActionResolver(self.dm)
            log.info("ActionResolver initialized")
        except Exception:  # noqa: BLE001 — optional layer; app runs without it
            log.warning("ActionResolver unavailable — actions disabled", exc_info=True)

    def _attach_ingestor(self, port: str, conn) -> None:
        """Feed *conn* to the shared ingestor with its firmware protocol, defaulting to
        marauder as in the Devices tab.
        """
        from src.protocols import get_protocol

        dev = self.dm.get_device(port)
        fw = (getattr(dev, "firmware", "") if dev else "") or "marauder"
        try:
            self.ingestor.attach(conn, get_protocol(fw))
        except Exception:
            log.exception("cross-comm: ingestor auto-attach failed for %s", port)

    def send_to_port(self, port: str, command: str) -> None:
        """Deliver a command to a connected device (the AutoRouter / Network-tab send sink).

        Pure core. The *how* is delegated to the node's :class:`~src.core.drivers.Driver` (selected by its
        ``driver_type``): a text-CLI node gets the firmware terminator stamped + a serial write; a stream
        (Meshtastic protobuf) or control-map (BlueJammer web-UI) node has no text command channel, so the
        command is an honest logged no-op rather than useless bytes on the wire. No-ops with a warning when
        the port has no live connection.
        """
        conn = self.dm.get_connection(port)
        if not (conn and conn.is_connected):
            log.warning("send_to_port: no active connection on %s for routed command", port)
            return
        dev = self.dm.get_device(port)
        try:
            driver_for(dev).deliver_text(conn, dev, command)
            self._reset_scan_state_on_clear(port, command)
        except Exception:
            log.exception("send_to_port %s failed", port)

    def _reset_scan_state_on_clear(self, port: str, command: str) -> None:
        """When a routed command clears the device's scan list (`clearlist -a`/`-s`) or reboots it,
        flush the parser's scan ordinals so the NEXT scan restarts `select ... {index}` at 0. Wired
        in the COMMAND SINK — NOT on the UI `target.cleared` event: that pool wipe sends no device
        command, so resetting there would desync the parser from the still-populated device list and
        mis-bind a Deauth-AP index to the WRONG AP. Parsers lacking a reset method are skipped."""
        norm = " ".join(command.strip().lower().split())
        is_reboot = norm == "reboot" or norm.startswith("reboot ")
        parser = self.ingestor.parser_for(port)
        if parser is None:
            return
        if is_reboot or norm.startswith("clearlist -a"):
            fn = getattr(parser, "reset_scan_index", None)
            if callable(fn):
                fn()
        if is_reboot or norm.startswith("clearlist -s"):
            fn = getattr(parser, "reset_station_index", None)
            if callable(fn):
                fn()
