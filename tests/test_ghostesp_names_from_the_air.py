"""GhostESP's print of several names it heard makes no row.

While `pineap` runs, GhostESP v2.2.2 keeps up to five names each transmitter sent
(RECENT_SSID_COUNT, main/core/callbacks.c:112), each up to 32 bytes and raw but for trailing
spaces, tabs and line ends (callbacks.c:3322-3343, 3369-3375). It joins them with ", "
(build_recent_ssids_string, callbacks.c:3196-3228) and prints, once with esp_rom_printf and
once with glog (log_pineap_details, callbacks.c:3234-3255):

    \\n<heading>\\nBSSID: <mac>\\n
    Channel: <c>\\n
    RSSI: <r>\\n
    SSIDs (<n>): <name>, <name>, ...\\n

A name may hold line ends, and each ", " gives the line before it the comma a row's line ends
in, so five short names can write the four lines of an access point. From the `SSIDs (n):` line
on, no line is read as the board's own until more bytes have passed than the n names and the
bytes that join them can hold.
"""

from __future__ import annotations

import re

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

# Five names of 32 bytes or less that write a whole access point row.
FORGED = ["\n[0] SSID: a", "\nBSSID: aa:bb:cc:dd:ee:ff", "\nRSSI: -1", "\nChannel: 1", "\nx"]

# Five names of 32 bytes or less: the first writes a `SSIDs (1):` line of its own inside the
# print, one that asks for less than is left, and the others a row for a real network's address.
HEAD_WRITTEN = ["\nSSIDs (1): " + "A" * 20, "B" * 10 + "\n[0] SSID: Home",
                "\nBSSID: B4:BF:E9:11:19:AD", "\nRSSI: -1,\nChannel: 1", "\nSecurity: OPEN"]


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def pineapple(names: list[str], heading: str = "Pineapple detected!",
              mac: str = "de:ad:be:ef:00:01") -> str:
    """One call of log_pineap_details as one of its two printers writes it."""
    return (f"\n{heading}\nBSSID: {mac}\n" + "Channel: 6\n" + "RSSI: -50\n"
            + f"SSIDs ({len(names)}): {', '.join(names)}\n")


def scan_row(n: int = 0, ssid: str = "Home", bssid: str = "B4:BF:E9:11:19:AD") -> str:
    return f"[{n}] SSID: {ssid},\n     BSSID: {bssid},\n     RSSI: -40,\n     Channel: 6,\n"


def events(lines, proto=None):
    proto = proto or GhostESPProtocol()
    return [ev for line in lines if (ev := proto.parse_line(line)) is not None]


def aps(lines, proto=None):
    return [ev for ev in events(lines, proto) if ev.event_type == "ap_found"]


def test_the_names_write_whole_lines_of_a_row() -> None:
    # The lines the reader makes of the print hold the four lines of a row, each whole.
    lines = board(pineapple(FORGED))
    assert [line.strip() for line in lines[-6:]] == [
        "SSIDs (5):", "[0] SSID: a,", "BSSID: aa:bb:cc:dd:ee:ff,", "RSSI: -1,", "Channel: 1,", "x"]
    assert all(len(name) <= 32 for name in FORGED)


def test_five_names_of_one_print_make_no_access_point() -> None:
    assert aps(board(pineapple(FORGED))) == []


def test_the_same_names_printed_twice_as_the_board_does_make_none() -> None:
    once = pineapple(FORGED)
    assert aps(board(once + once)) == []


def test_each_line_inside_the_print_is_said_to_hold_names_from_the_air() -> None:
    proto = GhostESPProtocol()
    lines = board(pineapple(FORGED))
    head = lines.index("SSIDs (5): ")
    inside = events(lines[head:], proto)
    assert len(inside) == 6
    assert {ev.event_type for ev in inside} == {"info"}
    assert all(ev.data == {"message": line.strip(), "names_from_the_air": True}
               for ev, line in zip(inside, lines[head:]))


def test_the_print_behind_the_prompt_is_read_as_the_print() -> None:
    # The first line the board prints after a command arrives behind its prompt.
    lines = board(pineapple(FORGED))
    head = lines.index("SSIDs (5): ")
    lines[head] = "ghost> " + lines[head]
    assert aps(lines) == []


def test_rows_that_begin_one_byte_past_the_names_are_read() -> None:
    # Five names of 32 bytes and the four ", " that join them: 168 bytes, then the line end.
    names = [chr(ord("a") + i) * 32 for i in range(5)]
    found = aps(board(f"SSIDs (5): {', '.join(names)}\n" + scan_row(0)))
    assert [ev.data["index"] for ev in found] == [0]


def test_a_row_that_may_still_be_a_name_is_not_read() -> None:
    # 167 bytes of names: the next line begins at the 168th byte, which the names could fill.
    names = [chr(ord("a") + i) * 32 for i in range(4)] + ["e" * 31]
    assert aps(board(f"SSIDs (5): {', '.join(names)}\n" + scan_row(0))) == []


def test_a_print_of_one_name_holds_rows_back_for_32_bytes() -> None:
    proto = GhostESPProtocol()
    assert aps(board("SSIDs (1): " + "a" * 32 + "\n" + scan_row(0)), proto) != []
    assert aps(board("SSIDs (1): " + "a" * 31 + "\n" + scan_row(1)), proto) == []


def test_a_row_the_board_prints_after_the_print_is_read() -> None:
    proto = GhostESPProtocol()
    assert aps(board(pineapple(FORGED) * 2), proto) == []
    filler = "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for " + "y" * 32
    found = aps(board("\n".join([filler] * 3) + "\n" + scan_row(3)), proto)
    assert [ev.data["index"] for ev in found] == [3]


def test_the_print_ends_a_record_the_board_had_begun() -> None:
    lines = board(scan_row(0))
    lines[2:2] = board("SSIDs (1): " + "a" * 32 + "\n")
    assert aps(lines) == []


def test_a_line_shaped_like_the_print_with_more_names_than_the_board_keeps_is_read() -> None:
    proto = GhostESPProtocol()
    ev = proto.parse_line("SSIDs (6): a")
    assert ev is not None and ev.data == {"message": "SSIDs (6): a"}
    assert aps(board(scan_row(0)), proto) != []


def test_a_second_print_starts_the_count_again() -> None:
    # The second print begins before the first one's count has run out, and its row lies past
    # that count: only a count begun again at the second print holds the row back.
    names = ["y" * 20 + "\n[0] SSID: a", *FORGED[1:]]
    assert len(names[0]) == 32
    once = pineapple(names)
    assert aps(board(once + once)) == []


def test_a_name_that_writes_the_first_line_of_a_print_does_not_end_the_count() -> None:
    assert all(len(name) <= 32 for name in HEAD_WRITTEN)
    lines = board(pineapple(HEAD_WRITTEN))
    head = lines.index("SSIDs (5): ")
    assert lines[head + 1] == "SSIDs (1): " + "A" * 20 + ", " + "B" * 10
    once = pineapple(HEAD_WRITTEN)
    assert aps(board(once)) == []
    assert aps(board(once + once)) == []


@pytest.mark.parametrize("prints", [1, 2])
def test_a_name_that_writes_the_first_line_of_a_print_leaves_a_real_target_as_it_was(
        prints: int) -> None:
    pool = TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    proto = GhostESPProtocol()
    row = scan_row(4) + "     Band: 2.4GHz,\n     Security: WPA2\n"
    for ev in events(board(row + pineapple(HEAD_WRITTEN) * prints), proto):
        ingestor._route(ev, "COM4")
    [target] = pool.all()
    assert (target.mac, target.ssid) == ("B4:BF:E9:11:19:AD", "Home")
    assert target.extra["index"] == 4
    assert target.encryption == "WPA2"


def test_a_name_of_sixteen_short_lines_holds_rows_back_no_longer_than_its_bytes() -> None:
    # Each line of one byte and its line end are two bytes of the 32 the name can hold.
    found = aps(board("SSIDs (1): " + "\na" * 16 + "\n" + scan_row(0)))
    assert [ev.data["index"] for ev in found] == [0]


def test_a_prompt_inside_the_print_is_not_counted_as_bytes_of_it() -> None:
    # A command written while the board prints lands its prompt inside the print.
    proto = GhostESPProtocol()
    lines = ["SSIDs (1):", "ghost> " + "q" * 26, "w"]
    last = events(lines, proto)[-1]
    assert last.data == {"message": "w", "names_from_the_air": True}


def test_a_name_that_holds_the_first_line_of_a_print_opens_nothing() -> None:
    proto = GhostESPProtocol()
    probe = "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for SSIDs (5): x"
    assert proto.parse_line(probe).data == {"message": probe}
    assert [ev.data["index"] for ev in aps(board(scan_row(2)), proto)] == [2]


def test_the_print_adds_no_target_and_leaves_a_real_ones_number() -> None:
    pool = TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    proto = GhostESPProtocol()
    names = list(FORGED)
    names[1] = "\nBSSID: B4:BF:E9:11:19:AD"
    for ev in events(board(scan_row(4) + pineapple(names) * 2), proto):
        ingestor._route(ev, "COM4")
    [target] = pool.all()
    assert target.mac == "B4:BF:E9:11:19:AD"
    assert target.extra["index"] == 4
    assert target.ssid == "Home"
