"""The target list keeps what a later sighting says of a target it holds.

A GhostESP C5 or C6 prints an access point's four lines in one call and then, each in a call of
its own, its Band, its Security (with PMF when it is required) and its Vendor
(main/scans/wifi/ap_scan.c:147-158, 203-213). The parser gives the access point on its Channel
line and again with each later line, so the encryption arrives on a second sighting of an
address the list already holds.
"""

from __future__ import annotations

import re

import pytest

from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import Target, TargetType
from src.protocols.ghost_esp import GhostESPProtocol

BSSID = "B4:BF:E9:11:19:AD"


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


class _Conn:
    """A connection that hands the ingestor the lines a test feeds it."""

    def __init__(self, port: str) -> None:
        self.port = port
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in self._callbacks:
            callback(line)


def ap(**fields) -> Target:
    return Target(mac=BSSID, target_type=TargetType.AP, **fields)


def test_the_encryption_a_c5_prints_reaches_the_target_list_and_the_router_fires_once() -> None:
    pool = TargetPool(EventBus())
    seen: list[str] = []
    for topic in ("target.added", "target.updated"):
        pool.bus.subscribe(topic, lambda topic, _payload: seen.append(topic))
    sent: list[tuple[str, str]] = []
    router = AutoRouter(pool.bus, lambda port, command: sent.append((port, command)))
    router.add_rule(RoutingRule(name="each", device_port="COM9", command_template="scansta",
                                cooldown=0.0))
    conn = _Conn("COM4")
    TargetIngestor(pool).attach(conn, GhostESPProtocol())
    for line in board(f"[0] SSID: Home,\n     BSSID: {BSSID},\n     RSSI: -40,\n"
                      "     Channel: 36,\n"
                      "     Band: 5GHz,\n"
                      "     Security: WPA2/WPA3\n     PMF: Required\n"
                      "     Vendor: Espressif Inc.\n"):
        conn.feed(line)
    [target] = pool.all()
    assert (target.mac, target.ssid, target.channel) == (BSSID, "Home", 36)
    assert target.encryption == "WPA2/WPA3"
    assert target.extra["index"] == 0
    assert seen == ["target.added"] + ["target.updated"] * 4
    assert sent == [("COM9", "scansta")]


def test_a_later_sighting_fills_the_encryption_a_row_lacks() -> None:
    pool = TargetPool(EventBus())
    updated: list[dict] = []
    pool.bus.subscribe("target.updated", lambda _topic, payload: updated.append(payload))
    pool.add(ap(ssid="Home"))
    assert pool.add(ap(encryption="WPA2")) is False
    assert pool.get(f"ap:{BSSID}").encryption == "WPA2"
    assert [payload["encryption"] for payload in updated] == ["WPA2"]


def test_a_sighting_with_no_encryption_or_vendor_leaves_what_the_row_has() -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(encryption="WPA3", vendor="Espressif Inc."))
    pool.add(ap(rssi=-30))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor, target.rssi) == ("WPA3", "Espressif Inc.", -30)


def test_a_c5_that_prints_security_unknown_leaves_the_security_another_board_gave() -> None:
    # Any authmode outside the board's list prints `Security: Unknown` (ap_scan.c:160, 197-198).
    pool = TargetPool(EventBus())
    pool.add(ap(ssid="Home", encryption="OWE", device_source="COM7"))
    conn = _Conn("COM4")
    TargetIngestor(pool).attach(conn, GhostESPProtocol())
    for line in board(f"[0] SSID: Home,\n     BSSID: {BSSID},\n     RSSI: -40,\n"
                      "     Channel: 6,\n     Band: 2.4GHz,\n     Security: Unknown\n"):
        conn.feed(line)
    [target] = pool.all()
    assert target.encryption == "OWE"
    assert target.extra["index"] == 0


# The board's word for a security or a vendor it does not know: `Unknown` (ap_scan.c:160,
# 197-198, 938, 976; station_scan.c:182, 252; wifi_manager.c:4646).
@pytest.mark.parametrize("word", ["Unknown", "unknown", "UNKNOWN"])
def test_a_later_word_for_not_knowing_leaves_what_the_row_has(word: str) -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(encryption="WPA2", vendor="Espressif Inc."))
    pool.add(ap(encryption=word, vendor=word))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor) == ("WPA2", "Espressif Inc.")


@pytest.mark.parametrize("word", ["Unknown", "unknown"])
def test_a_later_word_for_not_knowing_fills_a_field_that_is_empty(word: str) -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(ssid="Home"))
    pool.add(ap(encryption=word, vendor=word))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor) == (word, word)


def test_a_later_value_replaces_a_word_for_not_knowing() -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(encryption="Unknown", vendor="Unknown"))
    pool.add(ap(encryption="WPA3", vendor="Espressif Inc."))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor) == ("WPA3", "Espressif Inc.")


def test_a_value_that_holds_the_word_inside_it_still_replaces() -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(encryption="WPA2", vendor="Old"))
    pool.add(ap(encryption="Unknown-PSK", vendor="Unknown Devices Ltd"))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor) == ("Unknown-PSK", "Unknown Devices Ltd")


def test_a_sighting_that_says_otherwise_replaces_the_encryption_and_the_vendor() -> None:
    pool = TargetPool(EventBus())
    pool.add(ap(encryption="WPA2", vendor="Old"))
    pool.add(ap(encryption="WPA3", vendor="New"))
    target = pool.get(f"ap:{BSSID}")
    assert (target.encryption, target.vendor) == ("WPA3", "New")
