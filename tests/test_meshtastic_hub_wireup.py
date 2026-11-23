"""CrossCommHub wires a MeshtasticBackend onto a stream device's raw byte path (Wave 8).

A stream device (Meshtastic) gets the protobuf backend instead of the text line ingestor: raw mode on, the
handshake sent, and decoded node/channel/text state fanned onto the bus under ``mesh.*`` topics. A text-CLI
device (Marauder) is untouched.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.models.device import Device
from tests.ports import identified
from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer


class _FakeConn:
    def __init__(self, port: str = "COM-TEST") -> None:
        self.port = port
        self.raw = False
        self.is_connected = True
        self._byte_cbs: list = []
        self._line_cbs: list = []
        self._state_cbs: list = []
        self.written: list[bytes] = []

    def on_bytes(self, cb):
        self._byte_cbs.append(cb)

    def remove_byte_callback(self, cb):
        if cb in self._byte_cbs:
            self._byte_cbs.remove(cb)

    def on_line(self, cb):
        self._line_cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._line_cbs:
            self._line_cbs.remove(cb)

    def on_state_change(self, cb):
        self._state_cbs.append(cb)

    def remove_state_callback(self, cb):
        if cb in self._state_cbs:
            self._state_cbs.remove(cb)

    def fire_state(self, state):  # test helper: simulate a connection state transition
        for cb in list(self._state_cbs):
            cb(state)

    def write_bytes(self, data):
        self.written.append(bytes(data))

    def disconnect(self):
        self.is_connected = False

    def feed(self, data):  # test helper: drive the byte callbacks like the reader thread would
        for cb in list(self._byte_cbs):
            cb(data)


def _hub_with_fw(firmware, request):
    dm = DeviceManager()
    hub = CrossCommHub(dm)
    request.addfinalizer(hub.close)
    conn = _FakeConn()
    # A stream backend writes as soon as it starts, so it starts only on an identified port.
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware=firmware), conn, owner="inert-test")
    return hub, conn


def test_meshtastic_device_gets_stream_backend(request):
    hub, conn = _hub_with_fw("meshtastic", request)
    hub._attach_ingestor("COM-TEST", conn)
    assert conn.raw is True
    backend = hub.mesh_backend("COM-TEST")
    assert backend is not None
    assert len(conn.written) == 1  # want_config sent on attach
    payload = StreamFramer().feed(conn.written[0])[0]
    assert 3 in mp.parse(payload)  # ToRadio.want_config_id


def test_text_cli_device_gets_no_stream_backend(request):
    hub, conn = _hub_with_fw("marauder", request)
    hub._attach_ingestor("COM-TEST", conn)
    assert conn.raw is False
    assert hub.mesh_backend("COM-TEST") is None
    assert conn.written == []


def test_decoded_node_events_publish_on_bus(request):
    hub, conn = _hub_with_fw("meshtastic", request)
    got: list[dict] = []
    hub.bus.subscribe("mesh.node", lambda _t, d: got.append(d))
    hub._attach_ingestor("COM-TEST", conn)
    # Complete the actual inert handshake before testing normal incremental node publication.
    requested_id = mp.parse(StreamFramer().feed(conn.written[-1])[0])[3][0]
    conn.feed(StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, 100)))
              + StreamFramer.frame(mp.field_varint(7, requested_id)))

    user = mp.field_bytes(1, b"!deadbeef") + mp.field_bytes(2, b"Node") + mp.field_varint(5, 43)
    node_info = mp.field_varint(1, 0xDEADBEEF) + mp.field_bytes(2, user)
    conn.feed(StreamFramer.frame(mp.field_bytes(4, node_info)))

    assert len(got) == 1
    assert got[0]["port"] == "COM-TEST"
    assert got[0]["node_id"] == "!deadbeef"
    assert got[0]["hw_model_name"] == "HELTEC_V3"


def test_incoming_text_publishes_on_bus(request):
    hub, conn = _hub_with_fw("meshtastic", request)
    got: list[dict] = []
    hub.bus.subscribe("mesh.text", lambda _t, d: got.append(d))
    hub._attach_ingestor("COM-TEST", conn)

    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, b"ping")
    packet = mp.field_fixed32(1, 0x1BA746AC) + mp.field_bytes(4, data)
    conn.feed(StreamFramer.frame(mp.field_bytes(2, packet)))

    assert len(got) == 1
    assert got[0]["text"] == "ping"
    assert got[0]["port"] == "COM-TEST"


def test_reattach_same_conn_is_idempotent(request):
    hub, conn = _hub_with_fw("meshtastic", request)
    hub._attach_ingestor("COM-TEST", conn)
    first = hub.mesh_backend("COM-TEST")
    hub._attach_ingestor("COM-TEST", conn)  # same live conn again
    assert hub.mesh_backend("COM-TEST") is first  # not replaced
    assert len(conn._byte_cbs) == 1  # not double-wired -> no double-feed


def test_stream_backend_attaches_on_firmware_change(request):
    # First Connect resolves firmware AFTER open (the Devices tab persists it post-open, or auto-detect
    # finds it later). The hub must attach the backend when the firmware becomes a stream device, not only
    # at open time — otherwise the panel is inert on first Connect.
    hub, conn = _hub_with_fw("marauder", request)
    dev = hub.dm.get_device(conn.port)

    hub._attach_ingestor("COM-TEST", conn)  # opened as a text-CLI device
    assert hub.mesh_backend("COM-TEST") is None
    assert conn.raw is False

    dev.firmware = "meshtastic"  # firmware resolves after connect
    hub._on_device_changed(dev)
    assert conn.raw is True
    assert hub.mesh_backend("COM-TEST") is not None


def test_stream_backend_detaches_on_disconnect(request):
    from src.core.serial_handler import ConnectionState

    hub, conn = _hub_with_fw("meshtastic", request)
    hub._attach_ingestor("COM-TEST", conn)
    backend = hub.mesh_backend("COM-TEST")
    assert backend is not None and conn.raw is True

    conn.fire_state(ConnectionState.DISCONNECTED)  # the connection drops
    assert hub.mesh_backend("COM-TEST") is None  # backend removed from tracking
    assert conn.raw is False  # line mode restored for the next firmware
    assert getattr(conn, "mesh_backend", None) is None
    assert conn._byte_cbs == []  # byte callback unhooked (no leak / double-feed on reconnect)


def test_config_transaction_uses_existing_managed_callback_and_request(request):
    # C33 adapts the preserved managed-read witness to an actual complete inert handshake.
    # This clean-start control does not certify same-connection replacement/drain handover.
    hub, conn = _hub_with_fw("meshtastic", request)
    backend = hub.mesh_backend(conn.port)
    events = []
    hub.bus.subscribe("mesh.config_complete", lambda topic, data: events.append(data))
    assert conn.raw and len(conn._byte_cbs) == len(conn.written) == 1
    requested_id = mp.parse(StreamFramer().feed(conn.written[-1])[0])[3][0]
    conn.feed(StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, 100)))
              + StreamFramer.frame(mp.field_bytes(4, mp.field_varint(1, 100))))
    assert backend.node_list() == [] and not backend.config_complete
    conn.feed(StreamFramer.frame(mp.field_varint(7, requested_id)))
    assert backend.node_list()[0].num == 100 and backend.config_complete
    assert len(events) == 1 and events[0]["session_id"] == backend.session_id
    hub._attach_ingestor(conn.port, conn)
    assert hub.mesh_backend(conn.port) is backend and len(conn._byte_cbs) == len(conn.written) == 1


# ── which ports have a live Meshtastic node ──────────────────────────────────────────────────────


def _plug(hub, port, firmware="meshtastic", *, identify=True):
    """A board on *port*, connected and, unless told otherwise, identified."""
    conn = _FakeConn(port)
    if identify:
        identified(hub.dm, port, conn)
    hub.dm.attach_connection(Device(port, firmware=firmware), conn, owner="inert-test")
    return conn


def _bare_hub(request):
    hub = CrossCommHub(DeviceManager())
    request.addfinalizer(hub.close)
    return hub


def test_mesh_ports_none_one_and_two_boards_sorted(request):
    hub = _bare_hub(request)
    assert hub.mesh_ports() == []
    _plug(hub, "COM-B")
    assert hub.mesh_ports() == ["COM-B"]
    _plug(hub, "COM-A")
    assert hub.mesh_ports() == ["COM-A", "COM-B"]


def test_mesh_ports_leave_out_a_board_that_is_not_a_live_meshtastic_node(request):
    from src.core.serial_handler import ConnectionState

    hub = _bare_hub(request)
    _plug(hub, "COM-LIVE")
    _plug(hub, "COM-NOT-IDENTIFIED", identify=False)
    _plug(hub, "COM-MARAUDER", firmware="marauder")
    pulled = _plug(hub, "COM-PULLED")
    changed = _plug(hub, "COM-CHANGED")
    dropped = _plug(hub, "COM-DROPPED")
    assert hub.mesh_ports() == ["COM-CHANGED", "COM-DROPPED", "COM-LIVE", "COM-PULLED"]

    pulled.is_connected = False                            # unplugged, not yet told
    hub.dm.get_device(changed.port).firmware = "marauder"  # changed away, not yet told
    dropped.fire_state(ConnectionState.DISCONNECTED)
    assert hub.mesh_ports() == ["COM-LIVE"]


def test_mesh_ports_leave_out_a_port_whose_device_or_connection_is_not_the_backends(request):
    hub = _bare_hub(request)
    for port in ("COM-LIVE", "COM-NEW-RECORD", "COM-NEW-CONN", "COM-OTHER-BACKEND"):
        _plug(hub, port)
    # A new record for the port, added without a new connection: the backend was made for
    # the device that was there.
    hub.dm.add_device(Device("COM-NEW-RECORD", firmware="meshtastic"))
    # Another connection on the port, put there without the hub being told.
    with hub.dm._lock:
        hub.dm._connections["COM-NEW-CONN"] = _FakeConn("COM-NEW-CONN")
    # The connection carries a backend that is not the hub's.
    hub.dm.get_connection("COM-OTHER-BACKEND").mesh_backend = object()
    assert hub.mesh_ports() == ["COM-LIVE"]
    for port in ("COM-NEW-RECORD", "COM-NEW-CONN", "COM-OTHER-BACKEND"):
        assert hub.mesh_snapshot(port) is None, port


def test_mesh_ports_are_empty_once_the_hub_is_fenced(request):
    hub = _bare_hub(request)
    _plug(hub, "COM-LIVE")
    hub.fence()
    assert hub.mesh_ports() == []


# ── a port's snapshot with what the hub knows of the connection ─────────────────────────────────


def _answer_the_config_request(conn, *, my_num=100):
    """The node's shortest whole answer: its own number, then the end of the config."""
    requested_id = mp.parse(StreamFramer().feed(conn.written[-1])[0])[3][0]
    conn.feed(StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, my_num)))
              + StreamFramer.frame(mp.field_varint(7, requested_id)))


@pytest.fixture
def app_clock(monkeypatch):
    """The hub's wall clock, set by the test. Its monotonic clock stays the real one."""
    from src.core import cross_comm_hub

    clock = SimpleNamespace(now=1_700_000_000.9)
    monkeypatch.setattr(cross_comm_hub, "time", SimpleNamespace(
        time=lambda: clock.now, monotonic=time.monotonic))
    return clock


def test_mesh_snapshot_is_none_for_a_port_without_a_live_node(request):
    from src.core.serial_handler import ConnectionState

    hub = _bare_hub(request)
    _plug(hub, "COM-NOT-IDENTIFIED", identify=False)
    _plug(hub, "COM-MARAUDER", firmware="marauder")
    pulled = _plug(hub, "COM-PULLED")
    changed = _plug(hub, "COM-CHANGED")
    dropped = _plug(hub, "COM-DROPPED")
    pulled.is_connected = False
    hub.dm.get_device(changed.port).firmware = "marauder"
    dropped.fire_state(ConnectionState.DISCONNECTED)
    for port in ("COM-NOWHERE", "COM-NOT-IDENTIFIED", "COM-MARAUDER", "COM-PULLED",
                 "COM-CHANGED", "COM-DROPPED"):
        assert hub.mesh_snapshot(port) is None, port


def test_mesh_snapshot_carries_the_backend_and_a_bound_connection(request, app_clock):
    hub = _bare_hub(request)
    conn = _plug(hub, "COM-LIVE")
    snap = hub.mesh_snapshot("COM-LIVE")
    backend = hub.mesh_backend("COM-LIVE")
    assert snap["session_id"] == backend.session_id and snap["retired"] is False
    assert snap["nodes"] == [] and snap["config_complete"] is False
    assert snap["transport_status"] == {
        "bound": True, "retired": False, "cleanup_pending": False, "input_lost": False}
    # The config request is the app's own, so nothing has been heard from the node yet.
    assert snap["last_word_epoch"] is None

    _answer_the_config_request(conn)
    snap = hub.mesh_snapshot("COM-LIVE")
    assert snap["config_complete"] is True and snap["my_node_num"] == 100
    assert snap["last_word_epoch"] == 1_700_000_000   # whole seconds of the app's clock


def test_mesh_snapshot_last_word_follows_the_latest_event_of_the_node(request, app_clock):
    hub = _bare_hub(request)
    conn = _plug(hub, "COM-LIVE")
    _answer_the_config_request(conn)
    app_clock.now = 1_700_000_042.2
    user = mp.field_bytes(1, b"!deadbeef") + mp.field_bytes(2, b"Node")
    conn.feed(StreamFramer.frame(mp.field_bytes(4, mp.field_varint(1, 0xDEADBEEF)
                                                + mp.field_bytes(2, user))))
    assert hub.mesh_snapshot("COM-LIVE")["last_word_epoch"] == 1_700_000_042


def test_mesh_snapshot_of_a_new_connection_has_heard_nothing_yet(request, app_clock):
    from src.core.serial_handler import ConnectionState

    hub = _bare_hub(request)
    first = _plug(hub, "COM-LIVE")
    _answer_the_config_request(first)
    first.fire_state(ConnectionState.DISCONNECTED)
    _plug(hub, "COM-LIVE")
    assert hub.mesh_snapshot("COM-LIVE")["last_word_epoch"] is None


def test_a_port_disconnected_keeps_no_last_word(request, app_clock):
    from src.core.serial_handler import ConnectionState

    hub = _bare_hub(request)
    conn = _plug(hub, "COM-LIVE")
    _answer_the_config_request(conn)
    assert "COM-LIVE" in hub._mesh_heard
    conn.fire_state(ConnectionState.DISCONNECTED)
    assert "COM-LIVE" not in hub._mesh_heard


def test_a_late_event_of_a_replaced_backend_does_not_move_the_last_word(request, app_clock):
    from src.core.serial_handler import ConnectionState

    hub = _bare_hub(request)
    first = _plug(hub, "COM-LIVE")
    old = hub.mesh_backend("COM-LIVE")
    first.fire_state(ConnectionState.DISCONNECTED)
    _answer_the_config_request(_plug(hub, "COM-LIVE"))
    app_clock.now = 1_700_000_090.0
    old._on_event("mesh_node", {"num": 0xDEADBEEF})   # an event that was on its way
    assert hub.mesh_snapshot("COM-LIVE")["last_word_epoch"] == 1_700_000_000


def test_mesh_snapshot_says_when_the_port_is_no_longer_identified(request):
    hub = _bare_hub(request)
    _plug(hub, "COM-LIVE")
    hub.dm._wires["COM-LIVE"].proven_at = None   # what a new gate or a change of link leaves
    assert hub.mesh_snapshot("COM-LIVE")["transport_status"]["bound"] is False


def test_mesh_snapshot_says_when_the_backend_has_retired(request):
    hub = _bare_hub(request)
    _plug(hub, "COM-LIVE")
    hub.mesh_backend("COM-LIVE").retire()
    snap = hub.mesh_snapshot("COM-LIVE")
    assert snap["retired"] is True and snap["transport_status"]["retired"] is True
