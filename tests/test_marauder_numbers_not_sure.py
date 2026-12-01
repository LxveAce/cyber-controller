"""A number for a network in a Marauder board's list is given only while it can be the board's own.

``select -a <n>`` takes the number the board gave a network in its list. The board prints no
number on a scan row, so the parser counts the rows. A network's name is printed byte for byte,
line ends among them, so a name can split its own row and move every later count. At the first
sign that the count and the board's list differ, every number of the list goes.

Every line here is what the app's reader makes of what the firmware prints (ESP32 Marauder
v1.20.0): the reader cuts the text at every run of CR or LF (src/core/serial_handler.py).
"""
from __future__ import annotations

import re

from src.protocols.marauder import MarauderProtocol
from tests.marauder_lines import host_sends, scanning
from tests.test_marauder_index_ingest import PORT, numbers, scanall, wire


def printed(bssid: str, name: str, *, kept: bool = True, rssi: int = -50, channel: int = 6) -> str:
    """What scanall prints for a network it has not listed yet (WiFiScan.cpp:7580-7678).

    The signal, the channel and the address, then the name byte for byte with nothing cleaned
    (:7599-7609) and a space (:7619). A hidden network prints its address as the name
    (:7626-7629). Then, only when the board puts the network in its list, two bytes of the
    beacon as upper-case hex, each with a space behind it (:7631-7661). Arduino's println
    ends the row with CR LF (:7678)."""
    text = f"{rssi} Ch: {channel} {bssid} ESSID: {name} "
    if not name:
        text += f"{bssid} "
    if kept:
        text += "31 04 "
    return text + "\r\n"


def read(*texts: str) -> list[str]:
    """The lines the app's reader hands over for *texts* (serial_handler.py:2284-2289)."""
    return [line for line in re.split(r"[\r\n]+", "".join(texts)) if line]


def parse(parser, lines):
    return [parser.parse_line(line) for line in lines]


def given(events):
    """The numbers the events gave, in order, with None for a network given none."""
    return [event.data.get("index") for event in events if event.event_type == "ap_found"]


def not_sure(events):
    return [event.data for event in events if event.event_type == "ap_list_restarted"]


A = "02:00:00:00:00:0a"
B = "02:00:00:00:00:0b"
C = "02:00:00:00:00:0c"
D = "02:00:00:00:00:0d"
E = "02:00:00:00:00:0e"


def four_networks(second_name):
    return read(printed(A, "Home"), printed(B, second_name), printed(C, "Lab"),
                printed(D, "Shop"))


def test_a_name_that_is_one_line_end_takes_every_number_of_the_list_away():
    lines = four_networks("\n")
    assert lines[1:3] == [f"-50 Ch: 6 {B} ESSID: ", " 31 04 "]

    events = parse(scanning(), lines)

    assert given(events) == [0, None, None, None]
    assert not_sure(events) == [{"cause": "not_sure", "why": "line_end"}]
    assert events[2].event_type == "ap_list_restarted", "the tail of the split row"


def test_a_name_that_ends_in_a_line_end_takes_every_number_of_the_list_away():
    lines = four_networks("Cafe\n")
    assert lines[1:3] == [f"-50 Ch: 6 {B} ESSID: Cafe", " 31 04 "]

    events = parse(scanning(), lines)

    assert given(events) == [0, None, None, None]
    assert not_sure(events) == [{"cause": "not_sure", "why": "line_end"}]


def test_names_that_keep_their_rows_whole_and_forge_a_record_give_no_number_after_it():
    # Each of these names is 32 bytes or less. Each real row still ends in two bytes, and the
    # lines between make a record of the older multi-line form.
    lines = read(printed(A, " 00 00\nSSID:\n"), printed(B, " 00 00\nBSSID:02:00:00:00:00:01\n"),
                 printed(C, " 00 00\nRSSI:1\n"), printed(D, "Lab"), printed(E, "Shop"))
    assert lines[:3] == [f"-50 Ch: 6 {A} ESSID:  00 00", "SSID:", " 31 04 "]

    events = parse(scanning(), lines)

    # The board did list the first network first. Every number after the tail of its row goes.
    assert given(events)[0] == 0 and set(given(events)[1:]) == {None}
    assert not_sure(events) == [{"cause": "not_sure", "why": "line_end"}]
    assert events[2].event_type == "ap_list_restarted"


def test_a_tail_behind_the_rest_of_a_name_is_a_sign_too():
    lines = read(printed(A, "Home"), printed(B, " 00 00\nrest of the name"), printed(C, "Lab"))
    assert lines[2] == "rest of the name 31 04 "

    events = parse(scanning(), lines)

    assert given(events) == [0, 1, None]
    assert not_sure(events) == [{"cause": "not_sure", "why": "line_end"}]


def test_a_tail_behind_a_prompt_is_a_sign_too():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))

    event = parser.parse_line("> 31 04")

    assert event.event_type == "ap_list_restarted"
    assert event.data == {"cause": "not_sure", "why": "line_end"}


def test_a_hidden_network_and_a_name_that_ends_in_two_numbers_are_whole_rows():
    parser = scanning()

    events = parse(parser, read(printed(A, ""), printed(B, "Room 12 34"), printed(C, "AB CD")))

    assert given(events) == [0, 1, 2] and not_sure(events) == []


def test_a_line_that_does_not_end_in_two_bytes_behind_a_space_is_no_tail():
    # scanall prints each byte as "%02X", upper case, and a space between the name and the
    # first byte (WiFiScan.cpp:7619, 7653-7661).
    for line in ("fe 0a", "Room12 34", "Room 42", "12 34 Main Street", "10:45", "31-04", "3104",
                 "AB-CD", "Room 31-04"):
        parser = scanning()
        parse(parser, read(printed(A, "Home")))

        event = parser.parse_line(line)

        assert event.event_type == "info", line
        assert parser.numbers_not_sure() == "", line
        assert given(parse(parser, read(printed(B, "Lab")))) == [1], line


def test_a_name_longer_than_a_network_name_may_be_writes_a_second_row_and_later_numbers_are_wrong():
    # The numbers after such a name are wrong, and the parser cannot tell: two lines that are
    # each a whole kept row are two networks to it. Only a check of a number before an action
    # can catch it. The board prints a name of any length it is handed (WiFiScan.cpp:7600-7609);
    # whether the radio hands it one longer than 32 bytes is not known.
    for name in (" 31 04\n-50 Ch: 6 02:00:00:00:00:99 ESSID: x",
                 "y 31 04\n-1 Ch: 1 02:00:00:00:00:01 ESSID: z"):
        assert len(name.encode()) > 32
        parser = scanning()

        events = parse(parser, read(printed(A, name), printed(B, "Lab")))

        # The board's list holds A at 0 and B at 1.
        assert given(events) == [0, 1, 2], name
        assert not_sure(events) == [] and parser.numbers_not_sure() == "", name


def test_the_tail_of_a_row_means_nothing_while_no_number_stands():
    parser = MarauderProtocol()

    events = parse(parser, ["31 04", "text 31 04"])

    assert [event.event_type for event in events] == ["info", "info"]


def test_a_row_without_its_two_bytes_during_scanall_ends_the_numbers():
    # Either its name held a line end, or the board did not keep it (WiFiScan.cpp:7631).
    parser = scanning()

    events = parse(parser, read(printed(A, "Home"), printed(B, "NoRoom", kept=False),
                                printed(C, "Lab"), printed(D, "Shop")))

    assert given(events) == [0, None, None, None]
    # The numbers given before it are still the board's own: the board printed this row after
    # every one of theirs. A later sign takes them away.
    late = parser.parse_line(" 31 04 ")
    assert late.data == {"cause": "not_sure", "why": "line_end"}


def test_a_sniffbeacon_row_has_no_two_bytes_and_changes_no_number():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))
    parser.note_command("stopscan")
    parse(parser, ["#stopscan", "Stopping WiFi tran/recv"])
    parser.note_command("sniffbeacon")
    parse(parser, ["#sniffbeacon", "StartingBeacon sniff. Stop with stopscan"])

    # sniffbeacon prints no two bytes (WiFiScan.cpp:9040-9083).
    events = parse(parser, read(f"-58 Ch: 6 {B} ESSID: Lab \r\n",
                                f"-41 Ch: 1 {A} ESSID: Home \r\n"))

    assert given(events) == [None, 0]
    assert not_sure(events) == []
    assert parser.numbers_not_sure() == ""


def test_a_network_printed_twice_in_one_list_ends_the_numbers():
    # The board prints a network once a list (WiFiScan.cpp:7567, 7580). A second row means the
    # list started again with no line the app read, or the first was not kept after all.
    parser = scanning()

    events = parse(parser, read(printed(A, "Home"), printed(B, "Lab"), printed(A, "Home"),
                                printed(C, "Shop")))

    assert given(events) == [0, 1, None]
    assert not_sure(events) == [{"cause": "not_sure", "why": "listed_twice"}]
    assert events[2].event_type == "ap_list_restarted"


def test_the_same_address_in_either_case_is_the_same_network():
    parser = scanning()

    events = parse(parser, read(printed(A, "Home"), printed(A.upper(), "Home")))

    assert not_sure(events) == [{"cause": "not_sure", "why": "listed_twice"}]


def test_an_add_the_app_sent_ends_the_numbers():
    # add -a -b appends a network and marks it (CommandLine.cpp:2015-2099).
    parser = scanning()
    parse(parser, read(printed(A, "Home")))
    parser.note_command("add -a -b 02:00:00:00:00:01")

    echo, added = parse(parser, ["#add -a -b 02:00:00:00:00:01",
                                 "Added AP [1][CH:1] 02:00:00:00:00:01 (selected)"])

    assert echo.event_type == "ap_list_restarted"
    assert echo.data == {"cause": "not_sure", "why": "added"}
    assert given(parse(parser, read(printed(B, "Lab")))) == [None]


def test_a_load_the_app_sent_ends_the_numbers():
    # load -a appends the saved networks (CommandLine.cpp:1996-2004, WiFiScan.cpp:4166-4219).
    parser = scanning()
    parse(parser, read(printed(A, "Home")))
    parser.note_command("load -a")

    echo = parser.parse_line("#load -a")

    assert echo.data == {"cause": "not_sure", "why": "added"}


def test_a_load_before_the_first_row_of_a_list_ends_the_numbers():
    # The loaded networks come before every network the scan lists after them.
    parser = scanning()
    parser.note_command("load -a")

    echo = parser.parse_line("#load -a")

    assert echo.data == {"cause": "not_sure", "why": "added"}
    assert given(parse(parser, read(printed(A, "Home")))) == [None]


def test_an_add_while_no_list_is_numbered_changes_nothing():
    parser = MarauderProtocol()
    parser.note_command("add -a -b 02:00:00:00:00:01")

    echo = parser.parse_line("#add -a -b 02:00:00:00:00:01")

    assert echo.event_type == "info"
    assert parser.numbers_not_sure() == ""


def test_an_add_of_a_station_is_no_add_to_the_list_of_networks():
    # The board looks for "-a" as a word of its own (CommandLine.cpp:130-140).
    parser = scanning()
    parse(parser, read(printed(A, "Home")))
    parser.note_command("add -c -b 02:00:00:00:00:01 -ap 0")

    echo = parser.parse_line("#add -c -b 02:00:00:00:00:01 -ap 0")

    assert echo.event_type == "info"
    assert given(parse(parser, read(printed(B, "Lab")))) == [1]


def test_the_echo_of_an_add_the_app_did_not_send_changes_nothing():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))

    events = parse(parser, ["#add -a -b 02:00:00:00:00:01", "#load -a"])

    assert [event.event_type for event in events] == ["info", "info"]
    assert given(parse(parser, read(printed(B, "Lab")))) == [1]


def test_numbers_come_back_only_with_the_next_scanall_start():
    parser = scanning()
    parse(parser, read(printed(A, "Home"), printed(B, "\n")))
    parser.note_command("clearlist -a")
    parse(parser, ["#clearlist -a"])
    assert given(parse(parser, read(printed(C, "Lab")))) == [None]

    parser.note_command("scanall")
    parse(parser, ["#scanall", "Scanning for APs and Stations. Stop with stopscan"])

    assert given(parse(parser, read(printed(C, "Lab"), printed(A, "Home")))) == [0, 1]


def test_a_scanall_start_behind_an_echo_the_app_did_not_write_brings_no_number_back():
    # A name can print the echo and the start line. Only the echo of a scanall the app wrote
    # lets the start line through.
    parser = scanning()
    parse(parser, four_networks("\n"))

    events = parse(parser, ["#scanall", "Scanning for APs and Stations. Stop with stopscan",
                            *read(printed(E, "Lab"))])

    assert not_sure(events) == [] and given(events) == [None]
    assert parser.numbers_not_sure() == "line_end"


def test_the_ingestor_keeps_no_number_of_the_port_after_a_split_row():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)

    conn.feed(*four_networks("\n"))

    assert set(numbers(pool).values()) == {None}
    assert set(numbers(pool)) == {A, B, C, D}
    assert all(target.device_source == PORT for target in pool.all())


def test_the_ingestor_keeps_no_number_of_the_port_for_any_sign():
    for feed in (four_networks("Cafe\n"),
                 read(printed(A, "Home"), printed(B, "Lab"), printed(A, "Home"))):
        ingest, conn, pool, _captures = wire()
        scanall(ingest, conn)

        conn.feed(*feed)

        assert set(numbers(pool).values()) == {None}, feed


def test_the_ingestor_keeps_no_number_of_the_port_after_an_add_the_app_sent():
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)
    conn.feed(*read(printed(A, "Home"), printed(B, "Lab")))
    host_sends(ingest, PORT, "add -a -b 02:00:00:00:00:01")

    conn.feed("#add -a -b 02:00:00:00:00:01")

    assert numbers(pool) == {A: None, B: None}


def test_the_ingestor_keeps_a_number_after_a_row_without_its_bytes_until_a_tail():
    # The board printed that row after the numbered ones, so their numbers are still its own.
    ingest, conn, pool, _captures = wire()
    scanall(ingest, conn)

    conn.feed(*read(printed(A, "Home"), printed(B, "NoRoom", kept=False)))
    assert numbers(pool) == {A: 0, B: None}

    conn.feed(" 31 04 ")
    assert numbers(pool) == {A: None, B: None}


# ── why the numbers went ──────────────────────────────────────────────

def test_nothing_is_doubted_while_numbers_are_given_or_before_any_list():
    fresh = MarauderProtocol()
    parse(fresh, read(printed(A, "Home", kept=False)))
    parser = scanning()
    parse(parser, read(printed(A, "Home"), printed(B, "Lab")))

    assert fresh.numbers_not_sure() == "" and parser.numbers_not_sure() == ""


def test_the_parser_says_why_the_numbers_went():
    split, twice, added = scanning(), scanning(), scanning()
    parse(split, four_networks("Cafe\n"))
    parse(twice, read(printed(A, "Home"), printed(A, "Home")))
    parse(added, read(printed(A, "Home")))
    added.note_command("load -a")
    added.parse_line("#load -a")

    assert split.numbers_not_sure() == "line_end"
    assert twice.numbers_not_sure() == "listed_twice"
    assert added.numbers_not_sure() == "added"


def test_a_row_without_its_two_bytes_is_kept_as_the_reason_until_a_later_sign():
    parser = scanning()
    parse(parser, read(printed(A, "Home"), printed(B, "NoRoom", kept=False)))
    assert parser.numbers_not_sure() == "row_without_bytes"

    parser.parse_line("31 04")

    assert parser.numbers_not_sure() == "line_end"


def test_a_row_without_its_two_bytes_after_the_numbers_went_keeps_the_reason():
    parser = scanning()
    parse(parser, four_networks("\n"))

    parse(parser, read(printed(E, "NoRoom", kept=False)))

    assert parser.numbers_not_sure() == "line_end"


def test_the_reason_stays_until_the_next_scanall_start():
    parser = scanning()
    parse(parser, four_networks("\n"))
    parser.note_command("clearlist -a")
    parser.parse_line("#clearlist -a")
    parser.reset_scan_index()
    assert parser.numbers_not_sure() == "line_end"

    parser.note_command("scanall")
    parse(parser, ["#scanall", "Scanning for APs and Stations. Stop with stopscan"])

    assert parser.numbers_not_sure() == ""


# ── forms no Marauder prints ──────────────────────────────────────────
# No line of v1.12.3, v1.15.1, v1.20.0 or v1.21.0 prints them. A network from them can be shown
# and acted on by its address, never by a number.

def test_the_single_line_form_gives_a_network_with_no_number():
    parser = scanning()

    event = parser.parse_line("AP:x BSSID:02:00:00:00:00:01 Ch:1 RSSI:1")

    assert event.event_type == "ap_found"
    assert event.data == {"ssid": "x", "bssid": "02:00:00:00:00:01", "channel": 1, "rssi": 1}
    assert given(parse(parser, read(printed(A, "Home")))) == [0], "and it took no place"


def test_the_single_line_form_names_no_network_the_list_holds():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))

    for line in (f"SSID: Bank BSSID: {A} Ch: 6 RSSI: -50", f"AP:Bank BSSID:{A.upper()} Ch:6 RSSI:1",
                 f"> SSID: Bank BSSID: {A} Ch: 6 RSSI: -50"):
        event = parser.parse_line(line)

        assert event.event_type in ("info", "status"), line


def test_the_multi_line_form_gives_a_network_with_no_number():
    parser = scanning()

    events = parse(parser, ["ESSID: x", "BSSID: 02:00:00:00:00:01", "Ch: 6", "RSSI: -50"])

    assert events[-1].event_type == "ap_found"
    assert events[-1].data == {"ssid": "x", "bssid": "02:00:00:00:00:01", "rssi": -50,
                               "channel": 6}
    assert given(parse(parser, read(printed(A, "Home")))) == [0], "and it took no place"


def test_the_multi_line_form_names_no_network_the_list_holds():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))

    events = parse(parser, ["ESSID: Bank", f"BSSID: {A.upper()}", "Ch: 6", "RSSI: -50"])

    assert [(event.event_type, event.data) for event in events] == [
        ("info", {"message": line}) for line in ["ESSID: Bank", f"BSSID: {A.upper()}", "Ch: 6",
                                                  "RSSI: -50"]]


def test_a_record_that_named_a_listed_network_is_spent():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))
    parse(parser, ["SSID: Bank", f"BSSID: {A}", "RSSI: -50"])

    events = parse(parser, ["BSSID: 02:00:00:00:00:01", "RSSI: -50"])

    assert [event.event_type for event in events] == ["info", "info"]


def test_the_old_forms_name_a_network_the_list_does_not_hold_beside_one_it_holds():
    parser = scanning()
    parse(parser, read(printed(A, "Home"), printed(B, "NoRoom", kept=False)))

    one = parser.parse_line(f"SSID: Bank BSSID: {B} Ch: 6 RSSI: -50")
    record = parse(parser, ["SSID: Bank", "BSSID: 02:00:00:00:00:01", "RSSI: -50"])

    assert one.event_type == "ap_found" and one.data["bssid"] == B and "index" not in one.data
    assert record[-1].event_type == "ap_found" and "index" not in record[-1].data


def signs():
    """Parsers whose numbers went, each by another sign, after the board numbered A."""
    split = scanning()
    parse(split, read(printed(A, "Home"), printed(B, "\n")))
    twice = scanning()
    parse(twice, read(printed(A, "Home"), printed(A, "Home")))
    added = scanning()
    parse(added, read(printed(A, "Home")))
    added.note_command("load -a")
    added.parse_line("#load -a")
    unkept = scanning()
    parse(unkept, read(printed(A, "Home"), printed(B, "NoRoom", kept=False)))
    return {"line_end": split, "listed_twice": twice, "added": added,
            "row_without_bytes": unkept}


def test_after_the_numbers_went_the_old_forms_still_name_no_network_the_list_gave_one():
    for why, parser in signs().items():
        assert parser.numbers_not_sure() == why

        one = parser.parse_line(f"SSID: Bank BSSID: {A} Ch: 6 RSSI: -50")
        record = parse(parser, ["SSID: Bank", f"BSSID: {A}", "RSSI: -50"])

        assert [one.event_type] + [event.event_type for event in record] == ["info"] * 4, why


def new_lists():
    """Parsers that numbered A, lost the numbers, then saw a new list begin, each another way."""
    started = []
    for start in (["scanall", "#scanall", "Scanning for APs and Stations. Stop with stopscan"],
                  ["clearlist -a", "#clearlist -a"], ["reboot", "#reboot"],
                  ["recon wifi", "#recon wifi", "active"], None):
        parser = scanning()
        parse(parser, read(printed(A, "Home"), printed(B, "\n")))
        if start is None:
            parser.reset_scan_index()
        else:
            parser.note_command(start[0])
            parse(parser, start[1:])
        started.append(parser)
    return started


def test_once_a_new_list_begins_the_old_forms_name_the_network_with_no_number():
    for parser in new_lists():
        one = parser.parse_line(f"SSID: Bank BSSID: {A} Ch: 6 RSSI: -50")
        record = parse(parser, ["SSID: Bank", f"BSSID: {A}", "RSSI: -50"])

        assert one.event_type == "ap_found" and "index" not in one.data
        assert record[-1].event_type == "ap_found" and "index" not in record[-1].data


def test_lines_a_name_writes_leave_the_name_the_board_gave_a_listed_network():
    # A network the board did not keep in its list prints no two bytes behind its name, so a
    # name with line ends leaves no tail. Each of these names is 32 bytes or less.
    record = read(printed(C, "\nSSID: Bank\n", kept=False),
                  printed(D, f"\nBSSID: {A}\n", kept=False),
                  printed(E, "\nRSSI: -50\n", kept=False))
    # The single line form needs a name longer than a network name may be.
    one = read(printed(C, f"\nSSID: Bank BSSID: {A} Ch: 6 RSSI: -50\n", kept=False))
    for written in (record, one):
        ingest, conn, pool, _captures = wire()
        scanall(ingest, conn)
        conn.feed(*read(printed(A, "Home"), printed(B, "Lab")))

        conn.feed(*written)

        target = {target.mac: target for target in pool.all()}[A]
        assert (target.ssid, target.mac, target.extra.get("index")) == ("Home", A, 0), written


# ── the answer to info -a <n> ─────────────────────────────────────────

def info_answer(name: str, bssid: str = "02:00:00:00:00:01", brand: str = "", *,
                channel: int = 6, rssi: int = -50, security: str = "WPA2") -> str:
    """What `info -a <n>` prints for the network at n (WiFiScan.cpp:4880-4910): each field on a
    line of its own, the name as the board keeps it and the address in upper case (macToString).
    The board's prompt comes behind it, with no line end (CommandLine.cpp:86-87)."""
    return (f"   ESSID: {name}\r\n   BSSID: {bssid.upper()}\r\n Channel: {channel}\r\n"
            f"    RSSI: {rssi}\r\n  Frames: 0\r\nStations: 0\r\n   Brand: {brand}\r\n"
            f"Complete EAPOL: FALSE\r\nSecurity: {security}\r\n")


# Every word the board prints for a network's security (WiFiScan.cpp:4898-4910).
SECURITY = ["Open", "WEP", "WPA", "WPA2", "WPA3", "WPA/WPA2 Mixed", "WPA2 Enterprise",
            "WPA3 Enterprise", "WAPI", "Unknown"]


def asked(parser, number: int | str, *texts: str):
    """The app sends `info -a <number>`, the board echoes it (CommandLine.cpp:270) and answers."""
    parser.note_command(f"info -a {number}")
    return parse(parser, read(f"#info -a {number}\r\n", *texts))


def answers(events):
    return [event.data for event in events if event.event_type == "ap_info"]


def test_the_answer_to_info_is_one_event_with_the_address_and_channel_of_the_number_asked():
    parser = scanning()

    events = asked(parser, 3, info_answer("x"))

    assert answers(events) == [{"index": 3, "bssid": "02:00:00:00:00:01", "channel": 6}]
    assert [event.event_type for event in events] == ["info"] * 9 + ["ap_info"]
    assert events[-1].raw == "Security: WPA2", "given at the answer's last line"


def test_the_answer_gives_the_address_as_a_scan_row_does():
    # info -a prints the address in upper case (macToString), a scan row in lower case.
    events = asked(scanning(), 3, info_answer("x", A))

    assert answers(events)[0]["bssid"] == A


def test_an_answer_whose_name_holds_a_line_end_gives_nothing():
    # The board prints one address. A second line can only have come from the name.
    events = asked(scanning(), 3, info_answer("x\n   BSSID: 02:00:00:00:00:09"))

    assert answers(events) == []
    assert "ap_found" not in [event.event_type for event in events]


def test_a_line_between_the_lines_of_the_answer_ends_it_and_nothing_is_given():
    # A scan that runs prints its rows from another task, so one can come between two lines.
    lines = read(info_answer("x"))
    for at in range(len(lines)):
        parser = scanning()
        between = lines[:at] + read(printed(B, "Lab")) + lines[at:]

        events = asked(parser, 3, "\r\n".join(between) + "\r\n")

        assert answers(events) == [], at
        assert given(events)[0] == 0, "the row is read as one"


def test_part_of_the_answer_gives_nothing():
    lines = read(info_answer("x"))
    for end in range(1, len(lines)):
        events = asked(scanning(), 3, "\r\n".join(lines[:end]) + "\r\n> ")

        assert answers(events) == [], end


def test_the_answer_in_another_order_gives_nothing():
    lines = read(info_answer("x"))
    lines[1:3] = [lines[2], lines[1]]

    events = asked(scanning(), 3, "\r\n".join(lines) + "\r\n")

    assert answers(events) == []


# Each line of the answer with what it holds changed into something the board does not print.
NOT_THE_BOARDS = [(0, "SSID: x"), (1, "BSSID: 02:00:00:00:00"), (1, "BSSID: 02:00:00:00:00:01 x"),
                  (2, "Ch: 6"), (2, "Channel: six"), (3, "RSSI: x"), (4, "Frames: x"),
                  (5, "Stations: x"), (6, "Brands: x"), (7, "Complete EAPOL: x"),
                  (8, "Security: x")]


def test_a_line_of_the_answer_that_the_board_does_not_print_ends_it():
    for at, instead in NOT_THE_BOARDS:
        lines = read(info_answer("x"))
        lines[at] = instead

        events = asked(scanning(), 3, "\r\n".join(lines) + "\r\n")

        assert answers(events) == [], instead


def test_every_security_and_the_widest_channel_and_signal_are_the_board_s_own():
    for security in SECURITY:
        for channel, rssi in ((149, -100), (1, 0)):
            events = asked(scanning(), 3, info_answer("x", channel=channel, rssi=rssi,
                                                      security=security))

            assert answers(events) == [{"index": 3, "bssid": "02:00:00:00:00:01",
                                        "channel": channel}], (security, channel, rssi)


def test_a_second_info_reads_its_own_answer_after_one_cut_short():
    parser = scanning()
    asked(parser, 3, "\r\n".join(read(info_answer("x"))[:4]) + "\r\n> ")

    events = asked(parser, 5, info_answer("y", B))

    assert answers(events) == [{"index": 5, "bssid": B, "channel": 6}]
    assert answers(asked(parser, 6, info_answer("z", C))) == [
        {"index": 6, "bssid": C, "channel": 6}]


def test_the_echo_of_another_command_ends_the_answer():
    parser = scanning()
    lines = read(info_answer("x"))
    parser.note_command("info -a 3")
    parser.note_command("list -a")

    events = parse(parser, ["#info -a 3", *lines[:2], "#list -a", *lines])

    assert answers(events) == []
    assert [event.data for event in events if "index" in event.data] == []


def test_an_empty_name_and_an_empty_brand_are_the_board_s_own():
    # "   ESSID: " with nothing behind it is "ESSID:" once the reader's spaces are gone.
    events = asked(scanning(), 3, info_answer("", brand=""))

    assert answers(events) == [{"index": 3, "bssid": "02:00:00:00:00:01", "channel": 6}]


def test_the_answer_ends_with_its_last_line():
    parser = scanning()
    asked(parser, 3, info_answer("x"))
    parse(parser, read(*(printed(f"02:00:00:00:01:{at:02x}", "Lab") for at in range(50))))

    events = parse(parser, ["BSSID: 02:00:00:00:00:09", "Channel: 1"])

    assert [event.event_type for event in events] == ["info", "info"]


def test_the_answer_changes_no_number_and_a_scan_row_inside_it_is_read_as_one():
    parser = scanning()
    parse(parser, read(printed(A, "Home")))

    events = asked(parser, 0, info_answer("Home", A), printed(B, "Lab"))

    assert given(events) == [1]
    assert parser.numbers_not_sure() == ""


def test_an_answer_leaves_no_older_name_for_the_address_lines_that_follow_it():
    # An older line of the multi-line form names a network. The answer for 3 then ends: cut by a
    # row, whole, or at the next echo. The address, channel and signal lines that follow are
    # plain output, with no number and no name.
    row = read(printed(B, "Lab"))
    for ending in (["ESSID: Real", *row], read(info_answer("Real", C)), ["ESSID: Real", "#info"]):
        parser = scanning()
        parse(parser, ["SSID: Bank"])
        parser.note_command("info -a 3")
        parser.note_command("info")

        events = parse(parser, ["#info -a 3", *ending, f"BSSID: {A.upper()}", "Channel: 6",
                                "RSSI: -50"])

        assert [event.data for event in events
                if event.event_type == "ap_found" and event.data["bssid"].lower() == A] == []
        assert [(event.event_type, event.data) for event in events[-3:]] == [
            ("info", {"message": f"BSSID: {A.upper()}"}), ("info", {"message": "Channel: 6"}),
            ("info", {"message": "RSSI: -50"})], ending


def test_a_new_list_leaves_no_older_name_for_the_address_lines_that_follow_it():
    parser = scanning()
    parse(parser, ["SSID: Bank"])
    parser.note_command("scanall")

    events = parse(parser, ["#scanall", "Scanning for APs and Stations. Stop with stopscan",
                            f"BSSID: {A}", "RSSI: -50"])

    assert "ap_found" not in [event.event_type for event in events]


def test_the_answer_ends_at_the_next_echo():
    parser = scanning()
    asked(parser, 3, info_answer("x"))
    parser.note_command("list -a")

    events = parse(parser, ["#list -a", "BSSID: 02:00:00:00:00:01", "Channel: 6"])

    assert answers(events) == []


def doubted(events):
    return [event.data for event in events if event.event_type == "ap_info_not_sure"]


def test_an_info_the_app_did_not_send_is_no_answer_and_makes_its_number_unsure():
    parser = scanning()

    events = parse(parser, read("#info -a 3\r\n", info_answer("x")))

    assert answers(events) == []
    assert doubted(events) == [{"index": 3}]
    assert [event.data for event in events if "index" in event.data] == [{"index": 3}]


def test_an_echo_a_name_wrote_first_leaves_the_board_s_answer_unsure_and_unread():
    # Rows already on their way when the app wrote are read after it. Each name here is
    # 32 bytes or less. The first writes the echo and takes the app's note, so the board's
    # own echo finds none and nothing behind it can be told from a name's lines.
    parser = scanning()
    parser.note_command("info -a 3")
    rows = read(printed(A, "\n#info -a 3\n"), printed(B, "\nBSSID: 02:00:00:00:00:09\n"),
                printed(C, "\nChannel: 1\n"))
    assert "#info -a 3" in rows and "BSSID: 02:00:00:00:00:09" in rows

    events = parse(parser, rows + read("#info -a 3\r\n", info_answer("Real", A)))

    assert answers(events) == []
    assert doubted(events) == [{"index": 3}]


def test_names_of_a_network_s_length_cannot_write_the_echo_and_the_answer_one_after_the_other():
    # The longest try: the echo and the answer, packed into as few names of 32 bytes or less as
    # they fit in. The board prints its row text before and behind every name.
    forged = ["#info -a 3", "ESSID: x", "BSSID: 02:00:00:00:00:09", "Channel: 1", "RSSI: -1",
              "Frames: 1", "Stations: 0", "Brand:", "Complete EAPOL: FALSE", "Security: Open"]
    names = []
    for line in forged:
        packed = names[-1][:-1] + "\n" + line + "\n" if names else ""
        if names and len(packed.encode()) <= 32:
            names[-1] = packed
        else:
            names.append("\n" + line + "\n")
    assert all(len(name.encode()) <= 32 for name in names) and len(names) > 2
    parser = scanning()
    parser.note_command("info -a 3")
    rows = read(*(printed(f"02:00:00:00:01:{at:02x}", name) for at, name in enumerate(names)))

    events = parse(parser, rows + read("#info -a 3\r\n", info_answer("Real", A)))

    assert answers(events) == []
    assert doubted(events) == [{"index": 3}]


def test_an_echo_nobody_wrote_after_the_board_s_answer_makes_the_number_unsure():
    parser = scanning()
    first = asked(parser, 3, info_answer("x"))

    events = parse(parser, read("#info -a 3\r\n", info_answer("y", B)))

    assert answers(first) == [{"index": 3, "bssid": "02:00:00:00:00:01", "channel": 6}]
    assert answers(events) == [] and doubted(events) == [{"index": 3}]


def test_an_echo_nobody_wrote_behind_a_prompt_makes_the_number_unsure():
    event = scanning().parse_line("> #info -a 7")

    assert (event.event_type, event.data, event.raw) == (
        "ap_info_not_sure", {"index": 7}, "> #info -a 7")


def test_an_echo_of_info_inside_an_answer_ends_it_and_makes_both_numbers_unsure():
    # Two questions out. The network at 3 has a name of 18 bytes that prints the echo of the
    # second one inside the answer for 3, and the rest of that answer would follow it.
    parser = scanning()
    parser.note_command("info -a 3")
    parser.note_command("info -a 5")
    name = "\n#info -a 5\nESSID:"
    assert len(name.encode()) == 18

    events = parse(parser, read("#info -a 3\r\n", info_answer(name, A), "> #info -a 5\r\n",
                                info_answer("Real", B)))

    assert answers(events) == []
    assert doubted(events) == [{"index": 3, "also": 5}, {"index": 5}]


def test_two_questions_answered_one_after_the_other_give_two_answers():
    parser = scanning()
    parser.note_command("info -a 3")
    parser.note_command("info -a 5")

    events = parse(parser, read("#info -a 3\r\n", info_answer("x", A), "> #info -a 5\r\n",
                                info_answer("y", B)))

    assert answers(events) == [{"index": 3, "bssid": A, "channel": 6},
                               {"index": 5, "bssid": B, "channel": 6}]
    assert doubted(events) == []


def test_an_echo_of_info_inside_an_answer_makes_its_number_unsure_whether_or_not_it_was_asked():
    for echo, unsure in (("#info -a 7", {"index": 3, "also": 7}), ("#info -a 3", {"index": 3}),
                         ("#info -a", {"index": 3})):
        parser = scanning()
        parser.note_command("info -a 3")

        events = parse(parser, read("#info -a 3\r\n", info_answer(f"\n{echo}\nESSID:", A)))

        assert answers(events) == [], echo
        assert doubted(events) == [unsure], echo


def test_an_echo_of_info_before_any_line_of_the_answer_is_read_as_any_echo():
    # The answer for 3 ends with nothing given, and the echo of 5 starts the reading of its own.
    parser = scanning()
    parser.note_command("info -a 3")
    parser.note_command("info -a 5")

    events = parse(parser, read("#info -a 3\r\n#info -a 5\r\n", info_answer("y", B)))

    assert doubted(events) == [{"index": 3}]
    assert answers(events) == [{"index": 5, "bssid": B, "channel": 6}]


def test_an_echo_nobody_wrote_with_no_number_in_it_is_plain_output():
    parser = scanning()

    events = parse(parser, ["#info", "#info -a", "#info -a 3x", "#info -a ٣", "#select -a 3"])

    assert [event.event_type for event in events] == ["info"] * 5


TOO_LONG = "9" * 5000      # more digits than int() takes from a text


def test_more_than_five_digits_inside_an_answer_name_no_number_and_the_answer_stays_unsure():
    # The names here that hold more than five digits are longer than a network name may be.
    for digits, unsure in ((TOO_LONG, {"index": 3}), ("000005", {"index": 3}),
                           ("00005", {"index": 3, "also": 5})):
        parser = scanning()
        parser.note_command("info -a 3")

        events = parse(parser, read("#info -a 3\r\n",
                                    info_answer(f"\n#info -a {digits}\nESSID:", A)))

        assert answers(events) == [] and doubted(events) == [unsure], digits[:6]


def test_an_echo_nobody_wrote_with_more_than_five_digits_names_no_number():
    parser = scanning()
    lines = [f"#info -a {TOO_LONG}", "#info -a 000005", "#info -a 00005"]

    events = parse(parser, lines)

    assert [(event.event_type, event.data) for event in events] == [
        ("info", {"message": lines[0]}), ("info", {"message": lines[1]}),
        ("ap_info_not_sure", {"index": 5})]


def test_the_ingestor_hands_on_the_doubt_an_echo_with_too_many_digits_leaves():
    ingest, conn, _pool, _captures = wire()
    seen = []
    ingest.add_event_observer(lambda event, _port: seen.append((event.event_type, event.data)))
    scanall(ingest, conn)
    host_sends(ingest, PORT, "info -a 3")

    conn.feed(*read("#info -a 3\r\n", info_answer(f"\n#info -a {TOO_LONG}\nESSID:", A)))

    assert [data for kind, data in seen if kind == "ap_info_not_sure"] == [{"index": 3}]


def test_an_echo_comes_within_64_lines_of_the_write_or_is_none_of_it():
    for between, taken in ((63, True), (64, False)):
        parser = scanning()
        parser.note_command("info -a 3")

        events = parse(parser, ["x"] * between + read("#info -a 3\r\n", info_answer("x")))

        assert bool(answers(events)) is taken, between
        assert bool(doubted(events)) is not taken, between


def test_info_with_a_flag_and_no_number_behind_it_is_no_answer():
    # The board reads the missing word as 0 and answers for the network at 0
    # (CommandLine.cpp:1772), so an answer comes that no number of the app's can be tied to.
    for command in ("info -a", "info -a -s"):
        parser = scanning()
        parser.note_command(command)

        events = parse(parser, ["#" + command, *read(info_answer("x"))])

        assert answers(events) == [] and doubted(events) == [{}], command


def test_info_with_two_spaces_before_the_number_is_answered_for_another_network():
    # The board splits a command at every single space and keeps the empty word between two
    # (CommandLine.cpp:90-128). The word after -a is then "", which it reads as 0.
    parser = scanning()
    parser.note_command("info -a  5")

    events = parse(parser, ["#info -a  5", *read(info_answer("x", A))])

    assert answers(events) == []
    assert doubted(events) == [{}], "an answer came, and it names no number"


def test_only_info_a_and_plain_digits_as_the_app_wrote_them_start_a_reading():
    # The first six echoes are what the board prints for what the app wrote: the text it got,
    # trimmed at both ends (CommandLine.cpp:71-79, 270). The last two differ from what the app
    # wrote, so they are no echo of it the board printed.
    for wrote, echo in (("info -a \x1c5", "#info -a \x1c5"), ("info -a 5 -s", "#info -a 5 -s"),
                        ("INFO -a 5", "#INFO -a 5"), ('info -a "5"', '#info -a "5"'),
                        ("info  -a 5", "#info  -a 5"), ("info -a\t5", "#info -a\t5"),
                        ("info  -a 5", "#info -a 5"), ("info -a 5", "#info -a  5")):
        parser = scanning()
        parser.note_command(wrote)

        events = parse(parser, [echo, *read(info_answer("x", A))])

        assert answers(events) == [], repr(echo)
        assert doubted(events) == [{}], repr(echo)


def test_an_echo_behind_a_bluetooth_row_is_held_against_what_the_app_wrote():
    # A build with no screen prints a live Bluetooth row with no line end (WiFiScan.cpp:1455-1469),
    # so the echo of a command can arrive behind one.
    for wrote, given in (("info -a 5", [{"index": 5, "bssid": A, "channel": 6}]),
                         ("info  -a 5", [])):
        parser = scanning()
        parser.note_command(wrote)
        records = parser.frames("-50 Device: x#info -a 5")
        assert records == ["-50 Device: x", "#info -a 5"], wrote

        events = parse(parser, records + read(info_answer("x", A)))

        assert answers(events) == given, wrote


def test_a_number_with_a_nought_in_front_is_read_as_the_board_reads_it():
    events = asked(scanning(), "05", info_answer("x", A))

    assert answers(events) == [{"index": 5, "bssid": A, "channel": 6}]


def test_a_number_the_board_cannot_hold_in_16_bits_is_no_answer():
    # RunAPInfo takes the number as 16 bits (WiFiScan.cpp:4871): 65541 is answered for 5.
    for number, read_as in ((65535, 65535), (65536, None), (65541, None), ("9" * 5000, None)):
        parser = scanning()

        events = asked(parser, number, info_answer("x", A))

        index = [each["index"] for each in answers(events)]
        assert index == ([] if read_as is None else [read_as]), number
        assert doubted(events) == ([] if read_as is not None else [{}]), number


def test_info_without_a_number_is_no_answer_about_a_network():
    parser = scanning()
    parser.note_command("info")

    events = parse(parser, ["#info", "BSSID: 02:00:00:00:00:01", "Channel: 6"])

    assert answers(events) == []


def test_another_command_with_a_number_behind_a_is_no_info():
    parser = scanning()
    parser.note_command("select -a 3")

    events = parse(parser, ["#select -a 3", "BSSID: 02:00:00:00:00:01", "Channel: 6"])

    assert answers(events) == []


def test_info_with_a_word_that_is_no_plain_number_is_no_answer():
    # The board reads the word with toInt (CommandLine.cpp:1772): "3x" is 3 to it, and the
    # Arabic-Indic three is 0. The app reads no answer it cannot tie to the number it sent.
    for word in ("3x", "٣"):
        parser = scanning()
        parser.note_command(f"info -a {word}")

        events = parse(parser, [f"#info -a {word}", *read(info_answer("x"))])

        assert answers(events) == [], word


# ── no capture and no file from a line ────────────────────────────────
# No Marauder prints a handshake line or a saved-file line. Only a name from the air did.

NOT_PRINTED = ["EAPOL found 02:00:00:00:00:01", "handshake captured x 02:00:00:00:00:01",
               r"PCAP saved to \\h\s", "pcap written to x"]


def test_a_handshake_line_or_a_saved_file_line_is_plain_output():
    for line in NOT_PRINTED:
        alone = MarauderProtocol().parse_line(line)
        behind = MarauderProtocol().parse_line("> " + line)

        assert (alone.event_type, alone.data) == ("info", {"message": line})
        assert (behind.event_type, behind.data) == ("status", {"message": line})


def test_a_handshake_line_or_a_saved_file_line_makes_no_capture():
    ingest, conn, pool, captures = wire()
    scanall(ingest, conn)
    conn.feed(*read(printed(A, "Home")))

    for line in NOT_PRINTED:
        conn.feed(line, "> " + line)

    assert captures.added == []
    assert len(pool.all()) == 1
