"""Connect the DeviceManager registry to the shared event bus, target pool and routing
rules. The hub owns the subscriptions and handles routed serial writes, including each
device's line ending, without Qt.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from src.core import arm_gate
from src.core.capture_correlate import CaptureCorrelator
from src.core.capture_store import CaptureStore
from src.core.cross_comm import AutoRouter, EventBus, EventHistory, RouteUncertain, TargetPool
from src.core.device_manager import DeviceManager, Origin, PortState, SendRefused
from src.core.lifecycle import CallbackScope
from src.core.node_link import NodeLink
from src.core.observe.feed import AtClose, EventFeed
from src.core.observe.store import ObservationStore
from src.core.sensing_model import SensingModel
from src.core.target_ingest import TargetIngestor

log = logging.getLogger(__name__)

NOT_A_RELAY = "{port} is not an LxveNode, so it relays nothing."
NOT_A_FIRMWARE = "{name} is not a firmware the app knows."
NODE_ITSELF = "{name} is the node's own firmware. Name the firmware of the board behind it."


class CrossCommHub:
    """Share one bus across devices, targets and actions. The ingestor feeds parsed
    serial events to the target pool and capture store. History records target and
    routing events. The correlator links actions to captures. Rules use
    :meth:`send_to_port` and broadcasts use each board's protocol.

    ``action_resolver`` maps targets to actions per board and may be None if import or
    construction fails.
    """

    def __init__(
        self,
        device_manager: DeviceManager,
        bus: EventBus | None = None,
        pool: TargetPool | None = None,
        captures_persist_path: str | None = None,
        *,
        defer: bool = False,
        busy: Callable[[str], bool] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.dm = device_manager
        # When a presence reading that was not taken was said, in seconds of the app's wall clock.
        self._clock = clock
        # Whether a flash holds a port, for the broadcast to leave that board out.
        self._busy = busy
        self.bus = bus or EventBus()
        self.pool = pool if pool is not None else TargetPool(self.bus)
        self._callbacks = CallbackScope()
        # What the target list and the rules did, for a page to read.
        self.events = EventHistory(clock)
        self.correlator = self.ingestor = self.router = None
        self.mesh_backends: dict = {}
        self._mesh_conns: dict = {}
        self._mesh_devices: dict = {}
        self._mesh_callbacks: dict = {}
        self._mesh_heard: dict = {}
        self._mesh_attach_lock = threading.RLock()
        self._mesh_state_lock = threading.Lock()
        # A node's far board's parser is bound from what a person named under this. Each choice
        # is followed by its own bind, so the last choice is always the parser.
        self._relay_lock = threading.Lock()
        self._captures_persist_path = captures_persist_path
        self._init_lock = threading.Lock()
        self._initialized = False
        # Deferred initialization waits for a running history sink.
        if not defer:
            try:
                self._initialize(captures_persist_path)
                self._initialized = True
            except BaseException as original:
                try:
                    self.close()
                except BaseException as cleanup_error:
                    raise original from cleanup_error
                raise

    def initialize(self, *, journal=None) -> None:
        """Initialize once with an optional running history sink. Reserve the attempt
        under the state lock, rejecting repeats and fenced or closed hubs. Hold a
        CallbackScope lease during subscription so close fences and waits. On failure
        release the lease and propagate the exception for the owner to close. Never
        retry partial setup.
        """
        with self._init_lock:
            if self._initialized:
                raise RuntimeError("CrossCommHub.initialize() is one-shot")
            if self._callbacks.closed:
                raise RuntimeError("cannot initialize a fenced/closed hub")
            self._initialized = True   # reserve before unlocking; never held across callbacks
        with self._callbacks.activity():
            self._initialize(self._captures_persist_path, journal=journal)

    def _initialize(self, captures_persist_path: str | None, *, journal=None) -> None:
        # Record the target before any rule that reacts to it.
        for topic in EventHistory.TOPICS:
            self._callbacks.register(lambda cb, topic=topic: self.bus.subscribe(topic, cb),
                                     lambda cb, topic=topic: self.bus.unsubscribe(topic, cb),
                                     self.events.record)

        self.captures = CaptureStore(self.bus, persist_path=captures_persist_path)

        # The correlator only observes bus events. The window timer calls sweep() to report
        # timeouts. The bus is in use by now, so an event can reach a service while it still
        # subscribes. The hub holds each one first, or a close asked for from inside that event
        # would not find the service that is in it. Nothing calls the ingestor until the hub
        # registers it below.
        self.correlator = CaptureCorrelator(self.bus, defer=True)
        self.correlator.subscribe()

        self.ingestor = TargetIngestor(
            self.pool, captures=self.captures, devices=self.dm, journal=journal)
        self.store = ObservationStore()
        self.feed.on(self.store.take, *ObservationStore.TAKES, name="live store", queue=4096,
                     at_close=AtClose.DROP)

        # CSI readings describe room occupancy. They are receive-only and must never create
        # targets.
        self.sensing = SensingModel()
        self.ingestor.add_event_observer(self._on_parsed_event)

        # Connections opened outside the Devices tab need the same ingestor. It deduplicates
        # attachments by port.
        self._callbacks.register(
            self.dm.on_connection_opened, self.dm.remove_connection_opened_callback,
            self._attach_ingestor,
        )

        # Identification can finish after the port opens. Attach or detach the stream backend
        # when the firmware changes.
        self._callbacks.register(
            self.dm.on_device_changed, self.dm.remove_device_changed_callback,
            self._on_device_changed,
        )
        self._callbacks.register(
            self.dm.on_command_sent, self.dm.remove_command_sent_callback,
            self._note_command_sent,
        )
        self._callbacks.register(
            self.dm.on_command_writing, self.dm.remove_command_writing_callback,
            self.ingestor.note_command_writing,
        )
        # A gate's watch asks what on its port prints from the air, by what the board showed.
        self._callbacks.register(
            self.dm.set_air_rule, self.dm.remove_air_rule, self.ingestor.prints_from_air,
        )

        self.router = AutoRouter(self.bus, self._route, needs_confirm=self._needs_confirm,
                                 is_dangerous=self._is_dangerous, defer=True)
        self.router.subscribe()

        from src.core.broadcast import BroadcastEngine
        self.broadcast = BroadcastEngine(self.dm, self.bus, busy=self._busy,
                                         prints_from_air=self.ingestor.prints_from_air)

        # A missing resolver disables actions without blocking startup.
        self.action_resolver = None
        try:
            from src.core.action_resolver import ActionResolver
            self.action_resolver = ActionResolver(self.dm)
            log.info("ActionResolver initialized")
        except Exception:  # noqa: BLE001 — optional layer; app runs without it
            log.warning("ActionResolver unavailable — actions disabled", exc_info=True)

    @property
    def feed(self) -> EventFeed:
        """The feed of typed records. It is the ingestor's own, and the hub keeps none."""
        return self.ingestor.feed

    def fence(self) -> None:
        """Stop admitting new callbacks before runtime teardown waits for committed work."""
        self._callbacks.fence()
        for service in self._services():
            service.fence()

    def _services(self) -> tuple:
        """The services with callbacks of their own, in the order they close. A hub that never
        finished starting lacks some."""
        return tuple(service for service in (self.ingestor, self.router, self.correlator)
                     if service is not None)

    def in_callback(self) -> bool:
        """Whether the calling thread is inside a call that a close would wait for, of the hub's
        own or of one of its services."""
        return self._callbacks.in_callback() or any(
            service.in_callback() for service in self._services())

    def close(self, timeout: float | None = 5.0) -> None:
        """Remove this hub's subscriptions without closing shared devices or connections.

        A call the close would wait for cannot ask for it. It is refused with a
        ``RuntimeError`` before anything has changed."""
        # Asked before the fence below, which closes the services' too. A service's own
        # refusal would come after it, with no line read any more and the feed still up.
        if self.in_callback():
            raise RuntimeError("the hub cannot close from inside a callback its close would wait for")
        self.fence()
        self._callbacks.close(timeout)
        for service in self._services():
            service.close(timeout)
        for port in tuple(self._mesh_conns):
            self._detach_stream_backend(port)

    def _on_parsed_event(self, ev, port: str) -> None:
        """Fold a CSI ``sensing_verdict`` into the sensing model (RX-only), and say on the bus
        when a board spoke of its arm gate or of what it runs. Fires on the serial reader thread
        for every parsed event; a cheap event-type gate keeps other firmware clear.

        A verdict is taken only from a NodeLink: it hands a line on only once the node's frame
        unseals, and the node prints nothing it heard from the air. A plain port may carry a
        board that prints names, and a name can hold a verdict line, so its reading is kept as
        not taken and the log says so once for the port."""
        etype = getattr(ev, "event_type", "")
        if etype == "sensing_verdict":
            if isinstance(self.dm.get_connection(port), NodeLink):
                self.sensing.observe(getattr(ev, "data", None), time.monotonic())
            else:
                words = (f"A presence reading came from {port}, which is not a node link. A plain "
                         "port can carry a name heard from the air, so the app does not take it.")
                if self.sensing.not_taken_from(port, self._clock(), words):
                    log.warning(words)
        elif etype in arm_gate.SAID_EVENTS:
            self.bus.publish(arm_gate.SAID, {"port": port})

    def _attach_ingestor(self, port: str, conn) -> None:
        """Feed *conn* to the shared ingestor with its firmware's parser. A board whose firmware
        is not named gets the raw passthrough until it is: reading its lines with one firmware's
        parser would make targets out of whatever it prints."""
        from src.protocols import get_protocol, resolve_protocol_name

        dev = self.dm.get_device(port)
        fw = (getattr(dev, "firmware", "") if dev else "") or ""
        canonical = resolve_protocol_name(fw)

        def is_current() -> bool:
            # Asked on the reader thread too, by a gate's watch as a prompt is read: it waits on
            # no lock of the registry, so nothing delays the port's shutting.
            device, held = self.dm.held_as_it_stands(port)
            return (device is dev and held is conn and getattr(conn, "is_connected", False)
                    and resolve_protocol_name(getattr(dev, "firmware", "") or "")
                    == canonical)

        try:
            if not is_current():
                return
            if self.ingestor.reconcile(conn, get_protocol(canonical or fw), is_current=is_current) is None:
                return
            if canonical == "lxvenode":
                # The far board's parser is the one a person chose, and plain text until then.
                with self._relay_lock:
                    self.ingestor.parser_for(port).set_target_protocol(
                        dev.relayed_firmware or "generic")
        except Exception:
            log.exception("cross-comm: ingestor auto-attach failed for %s", port)
            return

        # Meshtastic sends protobuf on the raw stream. The line ingestor never sees those
        # frames.
        try:
            from src.protocols import driver_type_for

            if not is_current():
                return
            if driver_type_for(fw) == "stream":
                # The backend writes as soon as it starts. A firmware picked by hand or kept from
                # an earlier connection is not proof of what is on the port now, so it waits for
                # an Identify. That fires this again through on_device_changed.
                if self.dm.port_state(port) is PortState.IDENTIFIED:
                    self._attach_stream_backend(port, conn)
            elif self._mesh_conns.get(port) is conn:
                self._detach_stream_backend(port, expected_connection=conn)
        except Exception:
            log.exception("cross-comm: stream backend attach failed for %s", port)

    def _attach_stream_backend(self, port: str, conn) -> None:
        """Attach a :class:`MeshtasticBackend` to a stream device's raw byte path (idempotent per conn).

        Flips the connection into raw mode, wires the protobuf decoder to ``on_bytes``, fans decoded state
        onto the bus under ``mesh.*`` topics + debug lines under ``mesh.log``, and kicks off the want_config
        handshake so the node streams its nodes/channels/config. Re-attaching to the SAME live connection is
        a no-op (guarded by ``_mesh_conns``); a fresh reconnect builds a new backend."""
        with self._mesh_attach_lock:
            self._replace_stream_backend(port, conn)

    def _replace_stream_backend(self, port: str, conn) -> None:
        if (self._mesh_conns.get(port) is conn
                and self._mesh_devices.get(port) is self.dm.get_device(port)):
            return  # already wired to this exact connection
        if port in self._mesh_conns:
            self._detach_stream_backend(port)
        try:
            self._install_stream_backend(port, conn)
        except BaseException:
            self._detach_stream_backend(port, expected_connection=conn)
            raise

    def _mesh_live(self, port: str, conn, backend, device) -> bool:
        """Whether *backend* is still the Meshtastic backend of *port*: the hub is open, the same
        device and connection are the port's, the connection is up and the firmware is
        Meshtastic. An event passes this before it is published."""
        from src.protocols import resolve_protocol_name

        if self._callbacks.closed:
            return False
        with self._mesh_state_lock:
            current = (self._mesh_conns.get(port) is conn
                       and self.mesh_backends.get(port) is backend)
        return (current and self.dm.get_device(port) is device
                and self.dm.get_connection(port) is conn
                and getattr(conn, "mesh_backend", None) is backend
                and getattr(conn, "is_connected", False)
                and resolve_protocol_name(getattr(device, "firmware", "")) == "meshtastic")

    def _install_stream_backend(self, port: str, conn) -> None:
        from src.protocols.meshtastic_stream import MeshtasticBackend

        device = self.dm.get_device(port)

        def _is_current() -> bool:
            return self._mesh_live(port, conn, backend, device)

        def _on_event(event_type: str, data: dict, _port: str = port) -> None:
            if not _is_current():
                return
            # The backend also says its config status when the app asks for the config, before
            # the node has sent anything. That is no word of the node's.
            if event_type != "mesh_config_status":
                heard = (backend, int(time.time()))
                with self._mesh_state_lock:
                    self._mesh_heard[_port] = heard
            # A source may retire after this check. Never relabel its event with a replacement's ID;
            # consumers must match the session token. Publish outside locks that subscribers reenter.
            topic = "mesh." + (event_type[5:] if event_type.startswith("mesh_") else event_type)
            self.bus.publish(topic, {**data, "port": _port, "session_id": backend.session_id})

        def _on_text(line: str, _port: str = port) -> None:
            if not _is_current():
                return
            try:
                view = self.dm.redacted_text_for(_port, conn, line)
            except Exception:
                view = None
            if view is None:
                log.warning("A stream text line was withheld because its mask failed")
            elif _is_current():
                self.bus.publish("mesh.log", {"port": _port, "session_id": backend.session_id,
                                              "line": view})

        def _write(payload: bytes, _port: str = port) -> None:
            # The backend sends on its own (config requests, heartbeats), so its frames are
            # admitted as the app's own: only while this connection is identified.
            self.dm.send_bytes(_port, conn, payload, origin=Origin.AUTOMATIC)

        backend = MeshtasticBackend(_write, on_event=_on_event, on_text=_on_text)

        def _feed_current(data: bytes) -> None:
            if _is_current():
                backend.feed_bytes(data)

        byte_callback = self._callbacks.guard(_feed_current)
        conn.raw = True
        with self._mesh_state_lock:
            self.mesh_backends[port] = backend
            self._mesh_conns[port] = conn
            self._mesh_devices[port] = device
            self._mesh_callbacks[port] = (byte_callback, None)
        # The Meshtastic panel has a connection but no hub reference.
        conn.mesh_backend = backend
        conn.on_bytes(byte_callback)

        # Without a connection-closed hook, disconnect must clear the backend and its port
        # entries here.
        def _on_conn_state(state, _port=port, _conn=conn, _backend=backend):
            from src.core.serial_handler import ConnectionState
            if state in (ConnectionState.DISCONNECTED, ConnectionState.ERROR):
                if self._mesh_conns.get(_port) is _conn:
                    self._detach_stream_backend(
                        _port, expected_connection=_conn, expected_backend=_backend,
                    )

        state_callback = self._callbacks.guard(_on_conn_state)
        with self._mesh_state_lock:
            self._mesh_callbacks[port] = (byte_callback, state_callback)
        conn.on_state_change(state_callback)
        backend.start()  # read-only config request
        log.info("cross-comm: Meshtastic stream backend attached on %s", port)

    def _detach_stream_backend(
        self, port: str, *, expected_connection=None, expected_backend=None,
    ) -> None:
        """Drop the stream backend for *port*: remove it from tracking, unhook its byte callback, restore the
        connection to line mode, and clear ``conn.mesh_backend``. Safe if none is attached."""
        with self._mesh_state_lock:
            backend = self.mesh_backends.get(port)
            conn = self._mesh_conns.get(port)
            callbacks = self._mesh_callbacks.get(port)
            if expected_connection is not None and conn is not expected_connection:
                return
            if expected_backend is not None and backend is not expected_backend:
                return
        if conn is not None:
            if backend is not None:
                retire = getattr(backend, "retire", None)
                if retire is not None:
                    retire()  # local data fence only; shared serial ownership and writes are unchanged
                conn.remove_byte_callback(callbacks[0] if callbacks else backend.feed_bytes)
                if callbacks and callbacks[1] is not None:
                    conn.remove_state_callback(callbacks[1])
            if getattr(conn, "mesh_backend", None) is backend:
                conn.raw = False  # only restore a stream still owned by this hub
                conn.mesh_backend = None
        with self._mesh_state_lock:
            if (self._mesh_conns.get(port) is conn and self.mesh_backends.get(port) is backend
                    and self._mesh_callbacks.get(port) is callbacks):
                self.mesh_backends.pop(port, None)
                self._mesh_conns.pop(port, None)
                self._mesh_devices.pop(port, None)
                self._mesh_callbacks.pop(port, None)
                self._mesh_heard.pop(port, None)

    def _on_device_changed(self, dev) -> None:
        """Reconcile the current text parser or stream backend after firmware identification."""
        port = getattr(dev, "port", "") or ""
        if not port or self.dm.get_device(port) is not dev:
            return
        conn = self.dm.get_connection(port)
        if conn is None or not getattr(conn, "is_connected", False):
            return  # a backend only matters for a live connection
        # Same-protocol notifications preserve the parser and its scan ordinals.
        self._attach_ingestor(port, conn)

    def set_relayed_firmware(self, port: str, name: str) -> str:
        """Take *name* as the firmware of the board the LxveNode on *port* relays, as a person
        chose it, and read that board's lines with its parser from now on. An empty name reads
        them as plain text again. Gives the name as the app keeps it. ``ValueError`` with words
        for a person when *port* is not an LxveNode or *name* is no firmware the app knows or the
        node's own: a node's parser would read the far board's text as the node's own lines."""
        from src.protocols import resolve_protocol_name

        dev = self.dm.get_device(port)
        if dev is None or resolve_protocol_name(dev.firmware) != "lxvenode":
            raise ValueError(NOT_A_RELAY.format(port=port))
        known = resolve_protocol_name(name) if name else ""
        if known is None:
            raise ValueError(NOT_A_FIRMWARE.format(name=name))
        if known == "lxvenode":
            raise ValueError(NODE_ITSELF.format(name=name))
        dev.relayed_firmware = known
        conn = self.dm.get_connection(port)
        if conn is not None:
            self._attach_ingestor(port, conn)
        return known

    def mesh_backend(self, port: str):
        """The :class:`MeshtasticBackend` for a connected stream device on *port*, or ``None``. The UI's
        Meshtastic panel reads node/channel state and drives ``send_text`` through this."""
        return self.mesh_backends.get(port)

    def mesh_ports(self) -> list[str]:
        """The ports, sorted, that have a live Meshtastic node: those whose backend passes the
        rule an event of it passes before it is published."""
        with self._mesh_state_lock:
            attached = [(port, self._mesh_conns.get(port), backend, self._mesh_devices.get(port))
                        for port, backend in self.mesh_backends.items()]
        return sorted(port for port, conn, backend, device in attached
                      if self._mesh_live(port, conn, backend, device))

    def mesh_snapshot(self, port: str) -> dict | None:
        """The snapshot of the live Meshtastic backend of *port*, or ``None`` when it has none.

        Beside what the backend holds it says what the hub knows of the connection.
        ``transport_status`` is ``bound`` while the port is identified (the connection is the
        port's and up, or there would be no snapshot), and ``retired`` is the backend's own
        flag. ``last_word_epoch`` is when the hub last published an event the node caused, in
        whole seconds of the app's clock, or ``None`` before the first."""
        with self._mesh_state_lock:
            conn, backend = self._mesh_conns.get(port), self.mesh_backends.get(port)
            device, heard = self._mesh_devices.get(port), self._mesh_heard.get(port)
        if not self._mesh_live(port, conn, backend, device):
            return None
        snap = backend.snapshot()
        return {**snap,
                "transport_status": {
                    "bound": self.dm.port_state(port) is PortState.IDENTIFIED,
                    "retired": snap["retired"], "cleanup_pending": False, "input_lost": False},
                "last_word_epoch": heard[1] if heard is not None and heard[0] is backend else None}

    def send_to_port(self, port: str, command: str) -> bool:
        """Deliver a routed command through :meth:`DeviceManager.send_text` and say whether it
        was written. See :meth:`_route`."""
        return self._route(port, command) == ""

    def _route(self, port: str, command: str) -> str | RouteUncertain:
        """The AutoRouter's sink. A routed command is the app's own initiative, so it goes only
        to a board identified on this connection.

        Returns ``""`` when the command was written, a reason when it was refused, or
        ``RouteUncertain`` when the write raised and delivery cannot be known. This runs on a
        device's reader thread, so refusals and uncertain writes are logged, not raised.

        A line that still waited for the port when a person asked for a stop there, or for STOP
        ALL, is refused, unless it is a stop itself.
        """
        from src.core import safety

        asked, overtaken = self.dm.stop_order.admit(), ""

        def refuse_write() -> bool:
            nonlocal overtaken
            if not safety.ends_something(command):
                overtaken = asked.refusal(port, "command")
            return bool(overtaken)

        try:
            self.dm.send_text(port, command, origin=Origin.AUTOMATIC, unless=refuse_write)
        except SendRefused as refusal:
            why = overtaken or str(refusal)
            log.warning("send_to_port: %s", why)
            return why
        except Exception:
            log.exception("send_to_port %s raised; delivery is not known", port)
            return RouteUncertain(f"the write to {port} raised and may have reached the board")
        return ""

    def _needs_confirm(self, port: str, text: str) -> bool:
        """Whether a person typing *text* to *port* would have to confirm it first: the same two
        questions every other send path asks. The board is judged by its firmware and, when that
        is not set, by its known name, as a typed send is judged."""
        from src.config.settings import load_settings
        from src.core import safety

        danger = safety.device_danger(text, self.dm.get_device(port))
        return safety.confirmation_required(danger, load_settings())

    def _is_dangerous(self, port: str, text: str) -> bool:
        """Whether *text* is a dangerous command for the board on *port*."""
        from src.core import safety

        return bool(safety.device_danger(text, self.dm.get_device(port)))

    def _note_command_sent(self, port: str, command: str) -> None:
        # Clearing a board's list or rebooting invalidates its scan indices. Clearing the UI
        # pool leaves the board's list intact.
        self.ingestor.note_command_sent(port, command)
