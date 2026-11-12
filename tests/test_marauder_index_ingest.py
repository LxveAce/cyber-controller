"""What the shared target list keeps from a Marauder board's lines: a station with its access
point, numbers only while the board's list backs them, and no access point or capture from a
line that is neither. The real parser, ingestor and pool.
"""
from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import get_protocol
from tests.marauder_lines import SCANALL_START

PORT = "COM_A"
AP_A = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04"
AP_B = "-50 Ch: 6 02:00:00:aa:bb:0b ESSID: B 31 04"
STATION = "1: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01"
PROBE = "-66 Ch: 6 Client: 02:00:00:cc:dd:03 Requesting: HomeNet"
DEAUTH = "-71 Ch: 11 02:00:00:aa:bb:01 -> 02:00:00:cc:dd:01"
EAPOL = "Received EAPOL: 02:00:00:aa:bb:0a"


class Conn:
    def __init__(self, port=PORT):
        self.port = port
        self.is_connected = True
        self._cbs = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def feed(self, *lines):
        for line in lines:
            for cb in list(self._cbs):
                cb(line)


class Captures:
    def __init__(self):
        self.added = []

    def add(self, record):
        self.added.append(record)


def wire():
    pool = TargetPool(EventBus())
    captures = Captures()
    ingest = TargetIngestor(pool, captures=captures)
    conn = Conn()
    ingest.attach(conn, get_protocol("marauder"))
    return ingest, conn, pool, captures


def scanall(ingest, conn):
    """The host sends scanall and the board starts its list."""
    ingest.note_command_sent(PORT, "scanall")
    conn.feed("#scanall", SCANALL_START)


def numbers(pool):
    return {target.mac: target.extra.get("index") for target in pool.all()}


def test_a_station_is_a_client_that_keeps_its_access_point():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)

    conn.feed(AP_A, STATION, "2: sta: 02:00:00:cc:dd:02 -> ap: 02:00:00:AA:BB:99")

    clients = {t.mac: t for t in pool.all() if t.target_type is TargetType.CLIENT}
    assert set(clients) == {"02:00:00:cc:dd:01", "02:00:00:cc:dd:02"}
    assert clients["02:00:00:cc:dd:01"].extra == {"index": 0, "ap_mac": "02:00:00:aa:bb:0a"}
    # Its access point was never listed, so it has the relation and no number.
    assert clients["02:00:00:cc:dd:02"].extra == {"ap_mac": "02:00:00:aa:bb:99"}


def test_a_multicast_receiver_is_not_added_as_a_client():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)

    conn.feed(AP_A, "1: ap: 02:00:00:aa:bb:0a -> sta: 01:00:5e:00:00:fb",
              "2: ap: 02:00:00:aa:bb:0a -> sta: 33:33:00:00:00:01")

    assert [t.target_type for t in pool.all()] == [TargetType.AP]


def test_a_probe_a_deauth_frame_and_an_eapol_frame_add_no_access_point_and_no_capture():
    ingest, conn, pool, captures = wire()
    scanall(ingest, conn)

    conn.feed(PROBE, DEAUTH, EAPOL, "> " + PROBE)

    assert pool.all() == []
    assert captures.added == []


def test_the_host_command_reaches_the_parser_through_the_ingestor():
    ingest, conn, pool, _captures = wire()

    conn.feed("#scanall", SCANALL_START, AP_A)       # nothing was sent: these lines prove nothing
    assert numbers(pool) == {"02:00:00:aa:bb:0a": None}

    scanall(ingest, conn)
    conn.feed(AP_A)
    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0}


def test_a_list_that_starts_again_takes_the_numbers_off_what_was_listed_before():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(AP_A, AP_B, STATION)
    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0, "02:00:00:aa:bb:0b": 1,
                             "02:00:00:cc:dd:01": 0}

    scanall(ingest, conn)
    assert set(numbers(pool).values()) == {None}

    conn.feed(AP_B)
    assert numbers(pool) == {"02:00:00:aa:bb:0a": None, "02:00:00:aa:bb:0b": 0,
                             "02:00:00:cc:dd:01": None}


def test_a_scanall_the_board_ignored_leaves_the_numbers():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(AP_A)

    ingest.note_command_sent(PORT, "scanall")
    conn.feed("#scanall", AP_B)          # a scan was running: the echo, and no start line

    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0, "02:00:00:aa:bb:0b": 1}


def test_a_recon_mission_takes_the_numbers_off_and_gives_none():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(AP_A)

    ingest.note_command_sent(PORT, "recon wifi")
    conn.feed("#recon wifi", "active", AP_A, AP_B)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": None, "02:00:00:aa:bb:0b": None}


def test_clearing_the_list_takes_the_numbers_off():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(AP_A, STATION)

    ingest.note_command_sent(PORT, "clearlist -a")
    conn.feed("#clearlist -a", AP_B)

    assert set(numbers(pool).values()) == {None}


def test_a_new_connection_on_the_port_knows_no_numbers():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(AP_A, STATION)
    assert numbers(pool)["02:00:00:aa:bb:0a"] == 0

    again = Conn()
    ingest.attach(again, get_protocol("marauder"))

    assert set(numbers(pool).values()) == {None}
    again.feed(AP_A)
    assert numbers(pool)["02:00:00:aa:bb:0a"] is None, "the new connection saw no list start"


def test_another_port_keeps_its_numbers():
    ingest, conn, pool, _captures = wire()
    other = Conn("COM_B")
    ingest.attach(other, get_protocol("marauder"))
    ingest.note_command_sent("COM_B", "scanall")
    other.feed("#scanall", SCANALL_START, AP_B)
    scanall(ingest, conn)
    conn.feed(AP_A)

    scanall(ingest, conn)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": None, "02:00:00:aa:bb:0b": 0}
