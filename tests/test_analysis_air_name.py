"""A board's printed name can contain complete lines of another output format.

Marauder prints a name as it came, so one with line ends writes whole lines. Such a line is
told from the board's own by the row it stands behind. A build that prints its rows in the
formats on record (tests/fixtures/marauder/v1_20_0_lines.json, and a Bluetooth device as one
label at v1.15.1) prints none of the older forms the parser still reads for other builds.
GhostESP v2.2.2 prints a name inside a row of its own (callbacks.c:4268,
station_scan.c:267-279).
"""

import types

import pytest

from src.core.action_resolver import ActionResolver
from src.core.cross_comm import EventBus, TargetPool
from src.core.lifecycle import CallbackScope
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols.ghost_esp import GhostESPProtocol
from src.protocols.marauder import MarauderProtocol
from src.ui.web.analysis_api import AnalyzerState
from tests.marauder_lines import SCANALL_START
from tests.test_marauder_index_ingest import Conn
from tests.test_recon_a_name_through_the_reader import PORT, Board, row

AP_LINE = "AP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40"
CLIENT_LINE = "Client: 00:00:00:00:00:03 AP: 00:00:00:00:00:02"
# The older network of several lines. Only its first line is unlike other output.
RECORD = ["ESSID: Forged", "BSSID: 00:00:00:00:00:04", "RSSI: -40"]
BLE_LINE = "BLE: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45"
# Every older form that names a device, as the lines of one Bluetooth name.
BLUETOOTH_NAME = "\n".join(["Tracker", AP_LINE, CLIENT_LINE, *RECORD, BLE_LINE, "Tail"]).encode()
# A network name that writes the address envelope. The board prints two bytes behind the name.
NETWORK_NAME = f"Real\n{BLE_LINE}\nTail".encode()
HOME, LAB = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
SENDERS = ["00:00:00:00:00:01", "00:00:00:00:00:03", "00:00:00:00:00:05"]
FROM_THE_AIR = {"names_from_the_air": True}


@pytest.mark.parametrize("name", [
    b"\nAP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40\nTracker",
    b"Tracker\nAP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40\nTail",
    b"Tracker\nAP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40\n",
])
def test_ble_name_cannot_add_wifi_row_through_real_reader(monkeypatch, name):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        board.prints(row(name))
        assert state.wifi.ap_count == 0
    finally:
        scope.close()
        board.ingestor.close()


def test_markup_in_real_ble_name_stays_observation_text(monkeypatch):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        board.prints(row(b"<img src=x onerror=alert(1)>"))
        assert state.ble.device_count == 0
        assert state.wifi.ap_count == 0
    finally:
        scope.close()
        board.ingestor.close()


def test_ble_name_cannot_create_target_identity(monkeypatch):
    board = Board(monkeypatch)
    try:
        name = b"Tracker\nAP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40\n"
        board.prints(row(name))
        assert board.ingestor._pool.all() == []
    finally:
        board.ingestor.close()


@pytest.mark.parametrize("name", [
    b"\nBLE: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45\nReal",
    b"Real\nBLE: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45\nTail",
    b"Real\nBLE: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45\n",
])
def test_wifi_name_cannot_add_ble_row_through_real_reader(monkeypatch, name):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        board.prints(b"-50 Ch: 6 00:00:00:00:00:01 ESSID: " + name + b" 31 04\r\n")
        assert state.ble.device_count == 0
    finally:
        scope.close()
        board.ingestor.close()


@pytest.fixture
def heard(monkeypatch):
    """A Marauder board behind the app's reader, with the analyzers and every event it gave."""
    board = Board(monkeypatch)
    scope = CallbackScope()
    board.state = AnalyzerState(now=lambda: 100.0)
    board.state.attach(board.ingestor, scope)
    board.events = []
    board.ingestor.add_event_observer(lambda event, _port: board.events.append(event))
    yield board
    scope.close()
    board.ingestor.close()


def network(bssid: str, name: bytes) -> bytes:
    """A scanall row of a network the board put in its list (WiFiScan.cpp:7580-7678)."""
    return b"-50 Ch: 6 " + bssid.encode() + b" ESSID: " + name + b" 31 04\r\n"


def from_the_air(events) -> list[str]:
    return [event.data["message"] for event in events if event.data.get("names_from_the_air")]


def offered(pool, firmware: str) -> dict[str, list[str]]:
    """The lines of every action the board on PORT offers, by the address of its target."""
    device = types.SimpleNamespace(port=PORT, firmware=firmware, name=firmware)
    resolver = ActionResolver(types.SimpleNamespace(list_connected=lambda: [device]))
    return {target.mac: [line for action in resolver.resolve(target).get(PORT, [])
                         for line in (*action.pre_commands, action.command_template)]
            for target in pool.all()}


def test_bluetooth_names_first_between_and_after_real_rows_add_nothing(heard):
    heard.prints(row(BLUETOOTH_NAME) + row(b"Watch") + row(BLUETOOTH_NAME) + row(b"Phone")
                 + row(BLUETOOTH_NAME))

    assert heard.ingestor._pool.all() == []
    assert (heard.state.wifi.ap_count, heard.state.ble.device_count) == (0, 0)
    # Each sender's row is the board's own, under the name as far as its first line end.
    assert [report["label"] for report in heard.ingestor.ble_observations()] == [
        "Tracker", "Watch", "Tracker", "Phone", "Tracker"]
    assert from_the_air(heard.events) == [AP_LINE, CLIENT_LINE, RECORD[0], BLE_LINE] * 3
    assert offered(heard.ingestor._pool, "marauder") == {}


def test_network_names_first_between_and_after_real_rows_add_no_bluetooth_device(heard):
    heard.console("scanall", b"#scanall\r\n" + SCANALL_START.encode() + b"\r\n")
    first, between, after = (network(sender, NETWORK_NAME) for sender in SENDERS)

    heard.prints(first + network(HOME, b"Home") + between + network(LAB, b"Lab") + after)

    targets = {target.mac: target for target in heard.ingestor._pool.all()}
    assert set(targets) == {HOME, LAB, *SENDERS}
    assert {target.target_type for target in targets.values()} == {TargetType.AP}
    assert (targets[HOME].ssid, targets[LAB].ssid) == ("Home", "Lab")
    # The board printed each sender's address in front of its name. The cut name is not kept.
    assert [targets[sender].ssid for sender in SENDERS] == ["", "", ""]
    assert (heard.state.wifi.ap_count, heard.state.ble.device_count) == (5, 0)
    assert heard.ingestor.ble_observations() == []
    assert from_the_air(heard.events) == [BLE_LINE] * 3
    lines = offered(heard.ingestor._pool, "marauder")
    assert set(lines) == set(targets)
    assert not any("Forged" in line or "aa:bb" in line for each in lines.values() for line in each)


@pytest.mark.parametrize("line", [AP_LINE, CLIENT_LINE, RECORD[0], BLE_LINE])
@pytest.mark.parametrize("bluetooth_row", [
    "-60 Device: Tracker", "> -60 Device: Tracker", "-60 Device:", "[0][RSSI:-60] Tracker"])
def test_an_older_form_behind_a_bluetooth_row_is_text_from_the_air(bluetooth_row, line):
    parser = MarauderProtocol()
    parser.parse_line(bluetooth_row)

    event = parser.parse_line(line)

    assert (event.event_type, event.data) == ("info", {"message": line, **FROM_THE_AIR})


def test_a_bluetooth_row_ends_an_older_record_and_none_begins_behind_it():
    parser = MarauderProtocol()
    lines = ["ESSID: Begun", "-60 Device: Tracker", *RECORD[1:], *RECORD]

    kinds = [parser.parse_line(line).event_type for line in lines]

    assert kinds == ["info", "ble_observation", "info", "info", "info", "info", "info"]


@pytest.mark.parametrize("command, printed", [
    ("", ["-50 Ch: 6 00:00:00:00:00:01 ESSID: Real"]),
    ("", ["-50 Ch: 6 00:00:00:00:00:01 ESSID: Real 31 04"]),
    ("", ["-66 Ch: 6 Client: 02:00:00:cc:dd:03 Requesting: Real"]),
    ("", ["[0][CH:6] Real"]),
    ("", ["[0] Real"]),
    ("list -c", ["#list -c", "[0] Real -50:"]),
    ("info -a 3", ["#info -a 3", "ESSID: Real"]),
    ("", ["-60 Device: Real"]),
], ids=["scanall, its name cut at a line end", "scanall, its name writes the two bytes too",
        "sniffprobe", "list -a", "list -s", "list -c", "info -a", "sniffbt"])
def test_the_address_envelope_behind_a_row_with_a_name_is_text_from_the_air(command, printed):
    parser = MarauderProtocol()
    if command:
        parser.note_command(command)
    for line in printed:
        parser.parse_line(line)

    event = parser.parse_line(BLE_LINE)

    assert (event.event_type, event.data) == ("info", {"message": BLE_LINE, **FROM_THE_AIR})


def test_text_from_the_air_behind_a_prompt_is_still_said_to_be():
    parser = MarauderProtocol()
    parser.parse_line("-60 Device: Tracker")

    event = parser.parse_line("> " + AP_LINE)

    assert (event.event_type, event.data) == ("status", {"message": AP_LINE, **FROM_THE_AIR})


PROBE = "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for "
GHOST_BLE = "BLE Device: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45"
# Text of the older one-line forms the GhostESP parser looks for anywhere in a line.
GHOST_FORMS = [GHOST_BLE, "Deauth frame aa:bb:cc:dd:ee:ff", "Probe from aa:bb:cc:dd:ee:ff for 'x'",
               "Captured password: x", "GPS: Lat=1 Lon=2"]


@pytest.mark.parametrize("text", GHOST_FORMS)
@pytest.mark.parametrize("around", [PROBE + "{}", "Associated AP: {},", "Name: {},"],
                         ids=["a probe request", "a station's access point", "a Flipper"])
def test_ghostesp_name_in_a_row_of_the_board_s_is_no_other_record(around, text):
    line = around.format(text)

    event = GhostESPProtocol().parse_line(line)

    assert (event.event_type, event.data) == ("info", {"message": line})


@pytest.mark.parametrize("name", [*GHOST_FORMS[1:], "Watch RSSI: -1"])
def test_ghostesp_one_line_bluetooth_record_keeps_its_name_and_its_last_signal(name):
    event = GhostESPProtocol().parse_line(f"BLE Device: aa:bb:cc:dd:ee:ff Name: {name} RSSI: -45")

    assert (event.event_type, event.data["mac"], event.data["name"], event.data["rssi"]) == (
        "ble_found", "AA:BB:CC:DD:EE:FF", name, -45)


@pytest.mark.parametrize("line", [GHOST_BLE + " x", "x " + GHOST_BLE])
def test_ghostesp_bluetooth_form_inside_a_longer_line_names_no_device(line):
    event = GhostESPProtocol().parse_line(line)

    assert (event.event_type, event.data) == ("info", {"message": line})


def ghost_network(number: int, name: str, bssid: str) -> list[str]:
    """An access point of scanap as v2.2.2 prints it (ap_scan.c:147-151)."""
    return [f"[{number}] SSID: {name},", f"     BSSID: {bssid.upper()},", "     RSSI: -40,",
            "     Channel: 6,"]


def test_ghostesp_names_first_between_and_after_real_rows_add_nothing():
    pool = TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    conn = Conn(PORT)
    ingestor.attach(conn, GhostESPProtocol())
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(ingestor, scope)
    misleading = [PROBE + GHOST_BLE, f"Associated AP: {GHOST_BLE},"]
    try:
        conn.feed(*misleading, *ghost_network(0, "Home", HOME), *misleading,
                  *ghost_network(1, "Lab", LAB), *misleading)

        assert {target.mac.lower(): (target.target_type, target.ssid, target.extra["index"])
                for target in pool.all()} == {HOME: (TargetType.AP, "Home", 0),
                                              LAB: (TargetType.AP, "Lab", 1)}
        assert (state.wifi.ap_count, state.ble.device_count) == (2, 0)
        assert {mac.lower() for mac in offered(pool, "ghost-esp")} == {HOME, LAB}
    finally:
        scope.close()
        ingestor.close()
