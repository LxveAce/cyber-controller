"""The live store keeps one bounded table for each kind of sighting. It says which boards heard a
row, keeps an unknown reading unknown and counts everything it lets go.
"""
from __future__ import annotations

import dataclasses
import sys
import threading
import tracemalloc

import pytest

from src.core import ble_analyzer, cross_comm, target_ingest
from src.core.observe.feed import AtClose, EventFeed, Heard, Link
from src.core.observe.store import (
    Caps,
    Kind,
    ObservationStore,
    ReportId,
    SeenBy,
    Series,
)
from src.protocols.events import (
    ApSeen,
    BleReport,
    BleSeen,
    ClientSeen,
    LineKind,
    Mac,
    ReportForm,
    TextLine,
)

#: Longer than anything here takes unless it is broken. Nothing waits this long when it works.
PATIENCE = 30.0
ADDRESSED = (Kind.AP, Kind.CLIENT, Kind.BLE)
ONE = Mac("02:00:00:00:00:01")


def mac(number: int) -> Mac:
    text = f"{number:012X}"
    return Mac(":".join(text[at:at + 2] for at in range(0, 12, 2)))


def heard(seq: int = 1, *, port: str = "PORT_A", session: int = 1, wall: float | None = None,
          firmware: str = "marauder") -> Heard:
    return Heard(session=session, seq=seq, port=port, firmware=firmware, link=Link.WIRED,
                 at=float(seq), wall=1000.0 + seq if wall is None else wall)


def ap(address: Mac = ONE, **more) -> ApSeen:
    return ApSeen(**{**dict(address=address, name=None, channel=None, rssi=None, auth="", band="",
                            run=None, number=None), **more})


def client(address: Mac = ONE, **more) -> ClientSeen:
    return ClientSeen(**{**dict(address=address, ap=None, channel=None, rssi=None, run=None,
                                number=None), **more})


def ble(address: Mac = ONE, **more) -> BleSeen:
    return BleSeen(**{**dict(address=address, address_type="", name=None, name_hex=None, label="",
                             rssi=None, company=None, appearance=None, seen_as=""), **more})


def report(**more) -> BleReport:
    return BleReport(**{**dict(label="Watch", rssi=-60, form=ReportForm.LIVE, run=None,
                               number=None, label_truncated=False), **more})


MAKE = {Kind.AP: ap, Kind.CLIENT: client, Kind.BLE: ble}


@pytest.mark.parametrize("kind", ADDRESSED)
def test_a_full_table_lets_the_row_seen_longest_ago_go_and_counts_it(kind):
    store = ObservationStore(Caps(aps=3, clients=3, ble=3))
    for seq, number in enumerate((1, 2, 3, 1, 4, 5), start=1):
        store.take(MAKE[kind](mac(number), rssi=-40), heard(seq))

    table = store.table(kind)

    # The first row was heard again before the table filled, so the second and third went.
    assert [row.address for row in table.rows] == [mac(5), mac(4), mac(1)]
    assert (table.held, table.cap, table.dropped, table.removed) == (3, 3, 2, 0)
    assert store.row(kind, mac(2)) is None and store.signal(kind, mac(2)) == Series()


def test_a_clock_set_back_does_not_change_which_row_was_seen_longest_ago():
    store = ObservationStore(Caps(aps=2))
    for seq, (number, wall) in enumerate(((1, 900.0), (2, 500.0), (3, 700.0)), start=1):
        store.take(ap(mac(number)), heard(seq, wall=wall))

    assert [row.address for row in store.table(Kind.AP).rows] == [mac(3), mac(2)]


def test_a_full_report_table_keeps_the_newest_and_never_merges_two():
    store = ObservationStore(Caps(ble_reports=3))
    listed = report(form=ReportForm.LIST, run=4, number=0, label_truncated=True)
    for seq in range(1, 5):
        store.take(report(), heard(seq))
    store.take(listed, heard(1, session=2, port="PORT_B", wall=2000.0))

    table = store.table(Kind.BLE_REPORT)

    assert [row.id for row in table.rows] == [ReportId(2, 1), ReportId(1, 4), ReportId(1, 3)]
    assert (table.held, table.cap, table.dropped) == (3, 3, 2)
    row = store.row(Kind.BLE_REPORT, ReportId(2, 1))
    assert (row.label, row.rssi, row.form, row.run, row.number, row.label_truncated) == (
        "Watch", -60, ReportForm.LIST, 4, 0, True)
    assert (row.port, row.firmware, row.at) == ("PORT_B", "marauder", 2000.0)
    assert store.signal(Kind.BLE_REPORT, row.id) == Series()


def test_the_bounds_are_those_of_the_lists_that_hold_these_rows_today():
    caps = Caps()
    assert caps.ble == ble_analyzer._MAX_DEVICES
    assert caps.samples_ble == ble_analyzer._MAX_SAMPLES
    assert caps.ble_reports == target_ingest.BLE_REPORTS_KEPT
    assert caps.aps == cross_comm._MAX_TARGETS
    store = ObservationStore()
    assert [store.table(kind).cap for kind in Kind] == [5000, 8192, 4096, 200]


@pytest.mark.parametrize("kind", ADDRESSED)
def test_one_device_two_boards_hear_is_one_row_that_names_both(kind):
    store, make = ObservationStore(), MAKE[kind]
    store.take(make(rssi=-40), heard(1))
    store.take(make(rssi=-70), heard(1, port="PORT_B", session=2, firmware="ghostesp", wall=1005.0))
    store.take(make(rssi=-42), heard(2, wall=1009.0))

    row, = store.table(kind).rows

    assert (row.first, row.last, row.count, row.rssi) == (1001.0, 1009.0, 3, -42)
    assert row.seen_by == (
        SeenBy(port="PORT_A", firmware="marauder", session=1, last=1009.0, count=2, rssi=-42),
        SeenBy(port="PORT_B", firmware="ghostesp", session=2, last=1005.0, count=1, rssi=-70))
    assert row.boards_gone == 0


def test_a_new_session_on_a_port_takes_the_place_of_its_last():
    store = ObservationStore()
    store.take(ap(rssi=-40), heard(1))
    store.take(ap(rssi=-41), heard(2))
    store.take(ap(), heard(1, session=7, wall=2000.0))

    row = store.row(Kind.AP, ONE)

    # The new session has heard no signal yet, and the old one's is not given as its own.
    assert row.seen_by == (SeenBy(port="PORT_A", firmware="marauder", session=7, last=2000.0,
                                  count=1, rssi=None),)
    assert (row.count, row.rssi, row.boards_gone) == (3, -41, 0)


def test_a_ninth_board_lets_the_one_heard_longest_ago_go():
    store = ObservationStore()
    for number in (*range(1, 9), 1, 9):
        store.take(ap(rssi=-number), heard(number, port=f"PORT_{number}", session=number))

    row = store.row(Kind.AP, ONE)

    assert [each.port for each in row.seen_by] == [
        "PORT_9", "PORT_1", "PORT_8", "PORT_7", "PORT_6", "PORT_5", "PORT_4", "PORT_3"]
    assert (row.boards_gone, row.count) == (1, 10)
    # The samples it gave keep its name.
    assert "PORT_2" in store.signal(Kind.AP, ONE).port


def test_a_reading_a_board_did_not_give_is_none_and_leaves_a_held_one_alone():
    store = ObservationStore()
    store.take(ap(), heard(1))
    store.take(client(), heard(2))
    store.take(ble(), heard(3))
    row = store.row(Kind.AP, ONE)
    assert (row.name, row.channel, row.rssi, row.auth, row.band) == (None, None, None, "", "")
    row = store.row(Kind.CLIENT, ONE)
    assert (row.ap, row.channel, row.rssi) == (None, None, None)
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_hex, row.label, row.company, row.appearance, row.rssi) == (None,) * 6

    held = {
        Kind.AP: dict(name="Lab", channel=6, rssi=0, auth="WPA2", band="5", rogue=True),
        Kind.CLIENT: dict(ap=mac(9), channel=6, rssi=0),
        Kind.BLE: dict(address_type="random", name="Watch", name_hex="5761746368", label="Tag",
                       rssi=0, company=0, appearance=0, seen_as="airtag", tracker=True),
    }
    for kind, given in held.items():
        store.take(MAKE[kind](**given), heard(4))
        store.take(MAKE[kind](), heard(5))
        row = store.row(kind, ONE)
        assert {name: getattr(row, name) for name in given} == given
        assert row.count == 3 and row.seen_by[0].rssi == 0


def test_a_sighting_with_no_signal_adds_no_sample():
    store = ObservationStore()
    store.take(ap(rssi=-40), heard(1))
    store.take(ap(), heard(2))
    store.take(ap(rssi=0), heard(3))

    assert store.signal(Kind.AP, ONE) == Series(
        at=(1001.0, 1003.0), rssi=(-40, 0), port=("PORT_A", "PORT_A"), gone=0)


@pytest.mark.parametrize("kind, field", [(Kind.AP, "name"), (Kind.BLE, "name"),
                                         (Kind.BLE, "label")])
def test_the_start_of_a_name_is_never_given_as_the_name(kind, field):
    store, make, flag = ObservationStore(), MAKE[kind], f"{field}_incomplete"

    def after(seq: int, **given):
        store.take(make(**given), heard(seq))
        row = store.row(kind, ONE)
        return getattr(row, field), getattr(row, flag)

    assert after(1, **{field: "The sta", flag: True}) == (None, True)
    assert after(2) == (None, True)
    assert after(3, **{field: "The start and the rest"}) == ("The start and the rest", False)
    assert after(4, **{field: "The sta", flag: True}) == ("The start and the rest", False)
    assert after(5, **{field: "Another"}) == ("Another", False)


def test_a_hidden_network_is_told_from_one_whose_name_no_board_gave():
    store = ObservationStore()
    store.take(ap(), heard(1))
    store.take(ap(name=""), heard(2))
    assert store.row(Kind.AP, ONE).name == ""
    store.take(ap(name="Lab"), heard(3))
    store.take(ap(name=""), heard(4))
    assert store.row(Kind.AP, ONE).name == "Lab"


@pytest.mark.parametrize("kind", [Kind.AP, Kind.BLE])
def test_the_start_of_a_name_does_not_replace_a_whole_name_that_is_empty(kind):
    store, make = ObservationStore(), MAKE[kind]
    store.take(make(name=""), heard(1))
    store.take(make(name="The sta", name_incomplete=True), heard(2))
    row = store.row(kind, ONE)
    assert (row.name, row.name_incomplete) == ("", False)
    store.take(make(name="The start and the rest"), heard(3))
    assert store.row(kind, ONE).name == "The start and the rest"


def test_an_empty_name_keeps_its_own_bytes_and_takes_no_others():
    store = ObservationStore()
    store.take(ble(name="", name_hex="00"), heard(1))
    store.take(ble(name="Wat", name_hex="576174", name_incomplete=True), heard(2))
    store.take(ble(name_hex="50686f6e65"), heard(3))
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_hex) == ("", "00")


def test_the_bytes_of_a_name_are_never_kept_beside_another_name():
    store = ObservationStore()
    store.take(ble(name="Watch", name_hex="5761746368"), heard(1))
    store.take(ble(name="Wat", name_hex="576174", name_incomplete=True), heard(2))
    assert store.row(Kind.BLE, ONE).name_hex == "5761746368"
    store.take(ble(name="Phone"), heard(3))
    assert store.row(Kind.BLE, ONE).name_hex is None


@pytest.mark.parametrize("unnamed", [None, ""])
def test_bytes_that_come_with_no_name_are_not_taken_for_the_name_held(unnamed):
    store = ObservationStore()
    store.take(ble(name="Watch"), heard(1))
    store.take(ble(name=unnamed, name_hex="50686f6e65"), heard(2))
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_hex) == ("Watch", None)

    store.take(ble(name="Watch", name_hex="5761746368"), heard(3))
    store.take(ble(name=unnamed, name_hex="50686f6e65"), heard(4))
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_hex) == ("Watch", "5761746368")


def test_the_bytes_of_a_cut_name_go_with_it():
    store = ObservationStore()
    store.take(ble(name="Wat", name_hex="576174", name_incomplete=True), heard(1))
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_incomplete, row.name_hex) == (None, True, None)
    store.take(ble(name_hex="50686f6e65"), heard(2))
    assert store.row(Kind.BLE, ONE).name_hex is None


def test_bytes_no_board_could_read_as_a_name_are_kept_until_a_name_comes():
    store = ObservationStore()
    store.take(ble(name_hex="fffe"), heard(1))
    store.take(ble(), heard(2))
    row = store.row(Kind.BLE, ONE)
    assert (row.name, row.name_hex) == (None, "fffe")
    store.take(ble(name="Wat", name_hex="576174", name_incomplete=True), heard(3))
    assert store.row(Kind.BLE, ONE).name_hex is None


def test_a_security_word_that_says_less_does_not_replace_one_that_says_more():
    store = ObservationStore()
    for seq, word in enumerate(("WPA2", "no such word", ""), start=1):
        store.take(ap(auth=word), heard(seq))
    assert store.row(Kind.AP, ONE).auth == "WPA2"
    store.take(ap(auth="WPA3"), heard(4))
    assert store.row(Kind.AP, ONE).auth == "WPA3"


@pytest.mark.parametrize("kind", [Kind.AP, Kind.BLE])
def test_a_full_series_keeps_the_newest_samples_and_counts_the_rest(kind):
    store = ObservationStore(Caps(samples=3, samples_ble=3))
    for number in range(1, 7):
        store.take(MAKE[kind](rssi=-number),
                   heard(number, port=f"PORT_{number}", session=number))

    assert store.signal(kind, ONE) == Series(
        at=(1004.0, 1005.0, 1006.0), rssi=(-4, -5, -6), port=("PORT_4", "PORT_5", "PORT_6"),
        gone=3)


def test_ports_that_come_and_go_do_not_add_up_beside_a_series():
    store = ObservationStore(Caps(samples=3))
    for number in range(1, 101):
        # One port stays among those that pass, so its place must not be given away.
        port = "STAYS" if number % 2 else f"PORT_{number}"
        store.take(ap(rssi=-40), heard(number, port=port))

    assert store.signal(Kind.AP, ONE).port == ("PORT_98", "STAYS", "PORT_100")
    # No reader is told of the list the samples point into, so its length is read where it is.
    assert len(store._tables[Kind.AP].signal[ONE].ports) <= 4


def test_a_client_has_no_series():
    store = ObservationStore()
    store.take(client(rssi=-40), heard(1))
    assert store.signal(Kind.CLIENT, ONE) == Series()


def test_a_table_is_read_in_parts_and_what_was_read_never_changes():
    store = ObservationStore()
    for number in range(1, 6):
        store.take(ap(mac(number)), heard(number))
    part = store.table(Kind.AP, offset=1, limit=2)
    assert [row.address for row in part.rows] == [mac(4), mac(3)] and part.held == 5
    assert store.table(Kind.AP, offset=5).rows == ()

    store.take(ap(mac(4), name="Lab"), heard(6))
    assert (part.rows[0].name, part.rows[0].count) == (None, 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        part.rows[0].name = "Lab"


def test_rows_waiting_as_their_session_closes_are_late_and_never_in_a_table():
    store, feed = ObservationStore(), EventFeed()
    inside, go = threading.Event(), threading.Event()

    def held(event, where):
        inside.set()
        assert go.wait(PATIENCE), "the test never let the store go"
        store.take(event, where)

    listening = feed.on(held, *ObservationStore.TAKES, name="live store", queue=4096,
                        at_close=AtClose.DROP)
    try:
        feed.open(1)
        feed.open(2)
        feed.publish(ap(mac(1), rssi=-40), heard(1), "a line")
        assert inside.wait(PATIENCE)
        for seq, event in enumerate((ap(mac(2)), client(mac(2)), ble(mac(2)), report()), start=1):
            feed.publish(event, heard(seq, session=2, port="PORT_B"), "a line")
        feed.close(2)
        go.set()
        assert feed.idle(PATIENCE)

        assert [store.table(kind).held for kind in Kind] == [1, 0, 0, 0]
        assert store.row(Kind.AP, mac(1)) is not None
        assert listening.state().late == 4
    finally:
        go.set()
        feed.shutdown(0)


def test_nothing_of_a_boards_line_is_kept():
    store, feed = ObservationStore(), EventFeed()
    feed.on(store.take, *ObservationStore.TAKES, name="live store", queue=4096,
            at_close=AtClose.DROP)
    try:
        feed.open(1)
        for seq, event in enumerate((ap(rssi=-40), client(rssi=-40), ble(rssi=-40), report()),
                                    start=1):
            feed.publish(event, heard(seq), "MARKER of the line")
        assert feed.idle(PATIENCE)
    finally:
        feed.shutdown(0)

    kept = [store]
    for kind in Kind:
        table = store.table(kind)
        assert table.held == 1
        kept += [table, *(store.signal(kind, getattr(row, "address", None) or row.id)
                          for row in table.rows)]
    assert "MARKER" not in repr(kept)


def test_forgetting_counts_a_row_and_emptying_a_table_starts_its_counts_again():
    store = ObservationStore(Caps(aps=3))
    for number in range(1, 5):
        store.take(ap(mac(number), rssi=-40), heard(number))
    store.take(ble(rssi=-40), heard(5))

    assert store.forget(Kind.AP, mac(3)) == 1
    assert store.forget(Kind.AP, mac(3)) == 0
    table = store.table(Kind.AP)
    assert (table.held, table.dropped, table.removed) == (2, 1, 1)
    assert store.row(Kind.AP, mac(3)) is None and store.signal(Kind.AP, mac(3)) == Series()

    assert store.forget(Kind.AP) == 2
    table = store.table(Kind.AP)
    assert (table.rows, table.held, table.dropped, table.removed) == ((), 0, 0, 0)
    assert store.signal(Kind.AP, mac(4)) == Series()
    assert store.table(Kind.BLE).held == 1

    store.take(ap(mac(4)), heard(6))
    assert store.row(Kind.AP, mac(4)).count == 1


def test_a_record_of_another_class_is_refused():
    with pytest.raises(TypeError, match="TextLine"):
        ObservationStore().take(TextLine(text="words", kind=LineKind.INFO), heard())


@pytest.fixture
def threads_change_often():
    """Two threads change places far more often than they would, so that a read outside the
    lock meets a sighting half stored."""
    usual = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(usual)


def test_tables_can_be_read_while_sightings_arrive(threads_change_often):
    caps = Caps(aps=50, clients=50, ble=50, ble_reports=50, samples=5, samples_ble=5)
    store, failed, done = ObservationStore(caps), [], threading.Event()

    def fill():
        try:
            for seq in range(20_000):
                address, where = mac(seq % 70), heard(seq, port=f"PORT_{seq % 11}")
                store.take((ap(address, rssi=-40), client(address), ble(address, rssi=-40),
                            report())[seq % 4], where)
        except BaseException as error:  # noqa: BLE001 - a thread's error is the test's to raise
            failed.append(error)
        finally:
            done.set()

    writer = threading.Thread(target=fill, daemon=True)
    writer.start()
    reads = 0
    while not done.is_set():
        for kind in Kind:
            table = store.table(kind)
            assert len(table.rows) == table.held <= table.cap == 50
            for row in table.rows[:3]:
                key = row.id if kind is Kind.BLE_REPORT else row.address
                series = store.signal(kind, key)
                assert len(series.at) == len(series.rssi) == len(series.port) <= 5
        reads += 1
    writer.join(PATIENCE)
    assert not failed and reads and store.table(Kind.BLE_REPORT).dropped == 5000 - 50


def test_every_method_reaches_the_tables_with_the_lock_held():
    store = ObservationStore()

    class Guarded(dict):
        def __getitem__(self, kind):
            assert store._lock.locked(), "a table was reached outside the lock"
            return super().__getitem__(kind)

    store._tables = Guarded(store._tables)
    for event in (ap(rssi=-40), client(), ble(rssi=-40), report()):
        store.take(event, heard())
    for kind, key in ((Kind.AP, ONE), (Kind.CLIENT, ONE), (Kind.BLE, ONE),
                      (Kind.BLE_REPORT, ReportId(1, 1))):
        assert store.table(kind).held == 1
        assert store.row(kind, key) is not None
        store.signal(kind, key)
        assert store.forget(kind, key) == 1
        assert store.forget(kind) == 0
    assert not store._lock.locked()


def test_a_series_read_while_its_row_is_heard_is_whole(threads_change_often):
    store, failed, done = ObservationStore(Caps(samples=20)), [], threading.Event()

    def fill():
        try:
            for seq in range(20_000):
                store.take(ap(rssi=-(seq % 100)), heard(seq, port=f"PORT_{seq % 3}"))
        except BaseException as error:  # noqa: BLE001 - a thread's error is the test's to raise
            failed.append(error)
        finally:
            done.set()

    writer = threading.Thread(target=fill, daemon=True)
    writer.start()
    while not done.is_set():
        series = store.signal(Kind.AP, ONE)
        seqs = [int(at - 1000) for at in series.at]
        assert series.rssi == tuple(-(seq % 100) for seq in seqs)
        assert series.port == tuple(f"PORT_{seq % 3}" for seq in seqs)
        assert not seqs or series.gone == seqs[0]
    writer.join(PATIENCE)
    assert not failed and store.signal(Kind.AP, ONE).gone == 19_980


def full_store_bytes(caps: Caps) -> int:
    """What a store holds with every table, every list of boards and every series full, each
    text as long as its record takes and no value shared between rows that a board would send
    apart."""
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        store = ObservationStore(caps)
        for kind, rows, samples in ((Kind.AP, caps.aps, caps.samples),
                                    (Kind.CLIENT, caps.clients, 0),
                                    (Kind.BLE, caps.ble, caps.samples_ble)):
            boards = caps.boards_per_row
            early = [heard(at, port=f"PORT_{at}", session=at) for at in range(boards)]
            for number in range(rows):
                text = f"{number:064d}"
                given = {
                    Kind.AP: lambda: dict(name=text, auth=text * 2, band=text[-32:], channel=1000),
                    Kind.CLIENT: lambda: dict(ap=mac(number + 100_000), channel=1000),
                    Kind.BLE: lambda: dict(name=text, name_hex=text * 2, label=text[::-1],
                                           address_type=text[-32:], seen_as=text[-31:] + "x",
                                           company=1000, appearance=1000),
                }[kind]()
                event = MAKE[kind](mac(number), rssi=-40, **given)
                for at in range(max(0, samples - boards)):
                    store.take(event, early[at % boards])
                for at in range(boards):
                    store.take(event, heard(1000 + number, port=f"PORT_{at}", session=at))
        for seq in range(caps.ble_reports):
            store.take(report(label=f"{seq:0256d}"), heard(seq))
        held = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert [store.table(kind).held for kind in Kind] == [
        caps.aps, caps.clients, caps.ble, caps.ble_reports]
    assert all(len(store.table(kind, limit=1).rows[0].seen_by) == 8 for kind in ADDRESSED)
    assert len(store.signal(Kind.AP, mac(0)).at) == 120
    assert len(store.signal(Kind.BLE, mac(0)).at) == 240
    return held


def test_a_full_store_stays_under_96_mib():
    # A table's memory goes by its rows, and filling whole tables takes minutes under the
    # tracer. An eighth of the rows, each with all its boards and samples, stands for them.
    whole = Caps()
    part = dataclasses.replace(whole, aps=whole.aps // 8, clients=whole.clients // 8,
                               ble=whole.ble // 8, ble_reports=whole.ble_reports // 8)
    held = 8 * full_store_bytes(part)
    assert held < 96 * 1024 * 1024, f"{held:,} bytes"
