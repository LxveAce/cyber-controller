"""Connect the DeviceManager registry to the shared event bus, target pool and routing
rules. The hub owns the subscriptions and handles routed serial writes, including each
device's line ending, without Qt.
"""

from __future__ import annotations

import logging
import time

from src.core.capture_correlate import CaptureCorrelator
from src.core.capture_store import CaptureStore
from src.core.cross_comm import AutoRouter, EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.drivers import driver_for
from src.core.sensing_model import SensingModel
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
        captures_persist_path: str | None = None,
    ) -> None:
        self.dm = device_manager
        self.bus = bus or EventBus()
        self.pool = pool if pool is not None else TargetPool(self.bus)

        self.captures = CaptureStore(self.bus, persist_path=captures_persist_path)

        # The correlator only observes bus events. The window timer calls sweep() to report
        # timeouts.
        self.correlator = CaptureCorrelator(self.bus)

        self.ingestor = TargetIngestor(self.pool, captures=self.captures, devices=self.dm)

        # CSI readings describe room occupancy. They are receive-only and must never create
        # targets.
        self.sensing = SensingModel()
        self.ingestor.add_event_observer(self._on_parsed_event)

        # Per-port Meshtastic StreamAPI backends. A stream device has no text line channel, so instead of
        # the line ingestor it gets a MeshtasticBackend on the raw byte path (protobuf decode + typed send).
        # Decoded node/channel/text state fans onto the bus under ``mesh.*`` topics; the UI reads it via
        # :meth:`mesh_backend`. Keyed by port; the parallel ``_mesh_conns`` map makes re-attach idempotent.
        self.mesh_backends: dict = {}
        self._mesh_conns: dict = {}

        # Attach the ingestor to EVERY connection the DeviceManager opens — Devices-tab Connect, Wardrive,
        # Broadcast, or an injected NodeLink — so a scan on ANY opened device feeds the pool, not only a
        # Devices-tab Connect (which was the sole attach site before, leaving the Targets tab empty during
        # wardriving/broadcasting). Re-attach is idempotent (TargetIngestor dedups per port).
        self.dm.on_connection_opened(self._attach_ingestor)

        # Identification can finish after the port opens. Attach or detach the stream backend
        # when the firmware changes.
        self.dm.on_device_changed(self._on_device_changed)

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

    def _on_parsed_event(self, ev, port: str) -> None:
        """Fold a CSI ``sensing_verdict`` into the sensing model (RX-only). Fires on the serial
        reader thread for every parsed event; a cheap event-type gate keeps other firmware clear."""
        if getattr(ev, "event_type", "") == "sensing_verdict":
            self.sensing.observe(getattr(ev, "data", None), time.monotonic())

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

        # Meshtastic sends protobuf on the raw stream. The line ingestor never sees those
        # frames.
        try:
            from src.protocols import driver_type_for

            if driver_type_for(fw) == "stream":
                self._attach_stream_backend(port, conn)
        except Exception:
            log.exception("cross-comm: stream backend attach failed for %s", port)

    def _attach_stream_backend(self, port: str, conn) -> None:
        """Attach a :class:`MeshtasticBackend` to a stream device's raw byte path (idempotent per conn).

        Flips the connection into raw mode, wires the protobuf decoder to ``on_bytes``, fans decoded state
        onto the bus under ``mesh.*`` topics + debug lines under ``mesh.log``, and kicks off the want_config
        handshake so the node streams its nodes/channels/config. Re-attaching to the SAME live connection is
        a no-op (guarded by ``_mesh_conns``); a fresh reconnect builds a new backend."""
        if self._mesh_conns.get(port) is conn:
            return  # already wired to this exact connection
        from src.protocols.meshtastic_stream import MeshtasticBackend

        def _on_event(event_type: str, data: dict, _port: str = port) -> None:
            # "mesh_node" -> bus topic "mesh.node"; carry the source port so a multi-node UI can key on it.
            topic = "mesh." + (event_type[5:] if event_type.startswith("mesh_") else event_type)
            self.bus.publish(topic, {"port": _port, **data})

        def _on_text(line: str, _port: str = port) -> None:
            self.bus.publish("mesh.log", {"port": _port, "line": line})

        conn.raw = True
        backend = MeshtasticBackend(conn.write_bytes, on_event=_on_event, on_text=_on_text)
        conn.on_bytes(backend.feed_bytes)
        self.mesh_backends[port] = backend
        self._mesh_conns[port] = conn
        # The Meshtastic panel has a connection but no hub reference.
        conn.mesh_backend = backend

        # Without a connection-closed hook, disconnect must clear the backend and its port
        # entries here.
        def _on_conn_state(state, _port=port, _conn=conn):
            from src.core.serial_handler import ConnectionState
            if state in (ConnectionState.DISCONNECTED, ConnectionState.ERROR):
                if self._mesh_conns.get(_port) is _conn:
                    self._detach_stream_backend(_port)

        conn.on_state_change(_on_conn_state)
        backend.start()  # read-only config request
        log.info("cross-comm: Meshtastic stream backend attached on %s", port)

    def _detach_stream_backend(self, port: str) -> None:
        """Drop the stream backend for *port*: remove it from tracking, unhook its byte callback, restore the
        connection to line mode, and clear ``conn.mesh_backend``. Safe if none is attached."""
        backend = self.mesh_backends.pop(port, None)
        conn = self._mesh_conns.pop(port, None)
        if conn is not None:
            conn.raw = False  # restore text-line mode for the next (text-CLI) firmware on this port
            if backend is not None:
                try:
                    conn.remove_byte_callback(backend.feed_bytes)
                except Exception:  # noqa: BLE001
                    pass
            if getattr(conn, "mesh_backend", None) is backend:
                conn.mesh_backend = None

    def _on_device_changed(self, dev) -> None:
        """A device's firmware changed: attach the stream backend if it is now a stream device with a live
        connection, or detach it if it changed away from one. Covers the first-Connect timing (firmware set
        after open) and a mid-session firmware switch / auto-detect result."""
        port = getattr(dev, "port", "") or ""
        if not port:
            return
        conn = self.dm.get_connection(port)
        if conn is None or not getattr(conn, "is_connected", False):
            return  # a backend only matters for a live connection
        from src.protocols import driver_type_for

        fw = getattr(dev, "firmware", "") or ""
        try:
            if driver_type_for(fw) == "stream":
                self._attach_stream_backend(port, conn)  # idempotent per conn
            elif self._mesh_conns.get(port) is conn:
                self._detach_stream_backend(port)  # firmware changed off a stream device
        except Exception:
            log.exception("cross-comm: stream backend (re)attach on device-change failed for %s", port)

    def mesh_backend(self, port: str):
        """The :class:`MeshtasticBackend` for a connected stream device on *port*, or ``None``. The UI's
        Meshtastic panel reads node/channel state and drives ``send_text`` through this."""
        return self.mesh_backends.get(port)

    def send_to_port(self, port: str, command: str) -> bool:
        """Deliver a command to a connected device (the AutoRouter / Network-tab send sink).

        Pure core. The *how* is delegated to the node's :class:`~src.core.drivers.Driver` (selected by its
        ``driver_type``): a text-CLI node gets the firmware terminator stamped + a serial write; a stream
        (Meshtastic protobuf) or control-map (BlueJammer web-UI) node has no text command channel, so the
        command is an honest logged refusal rather than useless bytes on the wire. Returns whether the
        driver accepted the delivery. Refuses with a warning when the port has no live connection.
        """
        conn = self.dm.get_connection(port)
        if not (conn and conn.is_connected):
            log.warning("send_to_port: no active connection on %s for routed command", port)
            return False
        dev = self.dm.get_device(port)
        try:
            delivered = driver_for(dev).deliver_text(conn, dev, command)
        except Exception:
            log.exception("send_to_port %s failed", port)
            return False
        if not delivered:
            log.warning("send_to_port: driver refused text delivery on %s", port)
            return False
        # A device list-clear/reboot through THIS sink flushes the port's parser scan
        # ordinals so a later `select -a {index}` binds right. The reset lives on the
        # ingestor (which owns the per-port parser) so the Devices-tab terminal Send
        # shares the exact same path — see TargetIngestor.note_command_sent. NOT fired
        # on a UI `target.cleared` pool wipe (the on-device list stays populated there).
        try:
            self.ingestor.note_command_sent(port, command)
        except Exception:
            # Delivery already happened. Accounting failure must not report an unsent
            # command and invite a caller to retry a potentially non-idempotent action.
            log.exception("send_to_port: post-delivery accounting failed on %s", port)
        return True
