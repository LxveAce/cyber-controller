"""Capture events belong in the shared store even when they produce no target. Match scan
metadata by BSSID and keep routing other events to the pool. No Qt or hardware.
"""

from __future__ import annotations

from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import Target, TargetType
from src.protocols.base import ParsedEvent


class _Proto:
    """A stand-in protocol: parse_line looks the line up in a canned {line: ParsedEvent} map."""

    def __init__(self, events: dict[str, ParsedEvent]) -> None:
        self._events = events

    def parse_line(self, line: str) -> ParsedEvent | None:
        return self._events.get(line)


class _Conn:
    """A stand-in SerialConnection: records on_line callbacks and lets a test feed lines through."""

    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in self._cbs:
            cb(line)


def test_handshake_event_registers_capture_with_pool_join():
    pool = TargetPool(EventBus())
    # The AP was seen in a scan first, so the capture can join its SSID / channel / RSSI.
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP,
                    ssid="HomeNet", channel=6, rssi=-42))
    store = CaptureStore(pool.bus)
    ing = TargetIngestor(pool, captures=store)
    ev = ParsedEvent(event_type="handshake_captured", data={"bssid": "AA:BB:CC:DD:EE:FF"}, raw="HS")
    conn = _Conn("COM7")
    ing.attach(conn, _Proto({"L": ev}))
    conn.feed("L")

    caps = store.all()
    assert len(caps) == 1
    c = caps[0]
    assert c.capture_type == "eapol" and c.bssid == "AA:BB:CC:DD:EE:FF"
    assert c.ssid == "HomeNet" and c.channel == 6 and c.rssi == -42
    assert c.device_source == "COM7" and c.raw == "HS"


def test_pmkid_event_registers_with_inline_hash():
    pool = TargetPool(EventBus())
    store = CaptureStore()
    ing = TargetIngestor(pool, captures=store)
    ev = ParsedEvent(event_type="pmkid_captured",
                     data={"bssid": "11:22:33:44:55:66", "pmkid": "cafebabedeadbeef"}, raw="PMKID")
    conn = _Conn("COM8")
    ing.attach(conn, _Proto({"L": ev}))
    conn.feed("L")

    c = store.get("pmkid:11:22:33:44:55:66")
    assert c is not None and c.capture_type == "pmkid" and c.pmkid == "cafebabedeadbeef"


def test_pcap_saved_attaches_to_recent_capture():
    pool = TargetPool(EventBus())
    store = CaptureStore()
    ing = TargetIngestor(pool, captures=store)
    hs = ParsedEvent(event_type="handshake_captured", data={"bssid": "AA:BB:CC:DD:EE:FF"}, raw="HS")
    pcap = ParsedEvent(event_type="pcap_saved", data={"path": "/sd/hs_01.pcapng"}, raw="PCAP")
    conn = _Conn("COM7")
    ing.attach(conn, _Proto({"HS": hs, "PCAP": pcap}))
    conn.feed("HS")
    conn.feed("PCAP")

    assert store.count == 1
    c = store.get("eapol:aa:bb:cc:dd:ee:ff")
    assert c is not None and c.pcap_path == "/sd/hs_01.pcapng"


def test_non_capture_line_still_feeds_pool_and_logs_no_capture():
    pool = TargetPool(EventBus())
    store = CaptureStore()
    ing = TargetIngestor(pool, captures=store)
    ap = ParsedEvent(event_type="ap_found",
                     data={"bssid": "AA:BB:CC:DD:EE:FF", "ssid": "Net", "channel": 6}, raw="AP")
    conn = _Conn("COM7")
    ing.attach(conn, _Proto({"AP": ap}))
    conn.feed("AP")

    assert store.count == 0
    assert pool.get("ap:AA:BB:CC:DD:EE:FF") is not None


def test_ghostesp_credential_capture_is_not_logged_as_handshake():
    # GhostESP uses capture for portal credentials. Keep those out of the handshake log.
    pool = TargetPool(EventBus())
    store = CaptureStore()
    ing = TargetIngestor(pool, captures=store)
    cred = ParsedEvent(event_type="capture", data={"type": "pw", "value": "hunter2"}, raw="CRED")
    conn = _Conn("COM7")
    ing.attach(conn, _Proto({"C": cred}))
    conn.feed("C")
    assert store.count == 0


def test_ingestor_without_captures_is_backward_compatible():
    # The Devices tab can construct the ingestor without a store.
    pool = TargetPool(EventBus())
    ing = TargetIngestor(pool)
    hs = ParsedEvent(event_type="handshake_captured", data={"bssid": "AA:BB:CC:DD:EE:FF"}, raw="HS")
    conn = _Conn("COM7")
    ing.attach(conn, _Proto({"HS": hs}))
    conn.feed("HS")


def test_hub_exposes_and_wires_capture_store():
    from src.core.cross_comm_hub import CrossCommHub
    from src.core.device_manager import DeviceManager

    hub = CrossCommHub(DeviceManager())
    assert isinstance(hub.captures, CaptureStore)
    assert hub.ingestor._captures is hub.captures
