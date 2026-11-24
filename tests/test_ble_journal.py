"""Inert tests for the BLE journal M1 core/store (src/core/ble_journal.py). No device I/O, no HTTP/UI, no
hub/ingestor edits. Uses fixture-owned temporary stores only."""
from __future__ import annotations

import json
import os
import threading

import pytest

from src.core import ble_journal as bj


def _fact(**over):
    f = {
        "kind": "ble_found",
        "source": {"port": "COM4", "firmware": "marauder", "connection_id": "c1"},
        "address": "aa:bb:cc:dd:ee:ff",
        "address_type": "public",
        "label": "device",
        "rssi": -60,
        "report_meta": {},
        "meta": {"vendor": "Espressif"},
    }
    f.update(over)
    return f


def _drain(j, timeout=5.0):
    r = j.flush(timeout)
    return r


# ── build_row: allowlist / bounds / identity ──────────────────────────────────────────────────────────

def test_build_row_valid_and_shape():
    built = bj.build_row("run", 1, "2026-09-06T00:00:00+00:00", _fact(), bj.JournalLimits())
    assert built is not None
    row, line = built
    assert row["schema_version"] == 1 and row["run_id"] == "run" and row["seq"] == 1
    assert row["kind"] == "ble_found" and row["addressable"] is True
    assert row["source"] == {"port": "COM4", "firmware": "marauder", "connection_id": "c1"}
    assert json.loads(line) == row


@pytest.mark.parametrize("bad", [
    {"kind": "wifi_found"},                       # not a BLE kind
    {"kind": None},
    {"source": "COM4"},                           # source must be a mapping
    {"source": {"port": "x" * 9000, "firmware": "f", "connection_id": "c"}},   # oversized subfield
    {"address_type": "bogus"},
    {"label": "x" * 9000},                        # oversized label
    {"rssi": 999},                                # out of range
    {"rssi": True},                               # bool is not an rssi int
    {"meta": {"k": [1, 2, 3]}},                   # non-primitive nested value
    {"meta": {"k": object()}},
])
def test_build_row_rejects_invalid(bad):
    assert bj.build_row("run", 1, "t", _fact(**bad), bj.JournalLimits()) is None


def test_build_row_oversized_row_rejected():
    tiny = bj.JournalLimits(max_row_bytes=64)     # a full valid row is larger than 64 bytes
    assert bj.build_row("run", 1, "2026-09-06T00:00:00+00:00", _fact(), tiny) is None


def test_null_rssi_distinct_from_zero():
    r0 = bj.build_row("r", 1, "t", _fact(rssi=0), bj.JournalLimits())[0]
    rn = bj.build_row("r", 2, "t", _fact(rssi=None), bj.JournalLimits())[0]
    assert r0["rssi"] == 0 and rn["rssi"] is None


def test_addressless_report_has_no_address():
    row = bj.build_row("r", 1, "t", _fact(kind="ble_observation", address=None, address_type=None,
                                          report_meta={"format": "list", "index": 3}), bj.JournalLimits())[0]
    assert row["kind"] == "ble_observation" and row["address"] is None and row["addressable"] is False
    assert row["report_meta"] == {"format": "list", "index": 3}


# ── memory mode: no filesystem activity, bounded history ───────────────────────────────────────────────

def test_memory_mode_does_no_filesystem_activity(tmp_path):
    sub = tmp_path / "empty"
    j = bj.BleJournal(persist_path=None)
    j.start()
    assert j.submit(_fact()) == "queued"
    assert j.submit(_fact(kind="ble_observation", address=None, address_type=None)) == "queued"
    page = j.read()
    assert len(page.rows) == 2 and page.rows[0]["seq"] == 1
    j.close()
    assert not sub.exists()                       # nothing was created anywhere by memory mode


def test_memory_history_refuses_past_its_limit_and_keeps_its_first_row():
    j = bj.BleJournal(persist_path=None, limits=bj.JournalLimits(max_mem_rows=3))
    with j:
        receipts = [j.submit(_fact(label=f"r{i}")) for i in range(4)]
        assert receipts == ["queued", "queued", "queued", "rejected:full"]
        page = j.read(max_rows=256)
        assert [r["label"] for r in page.rows] == ["r0", "r1", "r2"]
        assert [r["seq"] for r in page.rows] == [1, 2, 3]
        c = j.counters()
        assert c["full_rejected"] == 1 and c["admitted"] == 3
        assert j.submit(_fact(label="r4")) == "rejected:full"
        assert j.counters()["full_rejected"] == 2
        first = j.read(cursor=bj.Cursor(0, c["run_id"], 0), max_rows=1)
        assert [r["label"] for r in first.rows] == ["r0"]
        assert [r["label"] for r in j.read(cursor=first.next_cursor).rows] == ["r1", "r2"]


def test_seq_starts_at_one_and_is_monotonic():
    j = bj.BleJournal(persist_path=None)
    with j:
        j.submit(_fact()); j.submit(_fact()); j.submit(_fact())
        seqs = [r["seq"] for r in j.read().rows]
        assert seqs == [1, 2, 3]


# ── persist mode: durability, identity, read-back ──────────────────────────────────────────────────────

def test_persist_start_creates_lock_and_segment(tmp_path):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    try:
        names = os.listdir(d)
        assert "ble-journal.lock" in names
        assert any(n.startswith("ble-") and n.endswith(".jsonl") for n in names)
    finally:
        j.close()


def test_submit_flush_confirms_and_reads_back(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        assert j.submit(_fact(label="one")) == "queued"
        assert j.submit(_fact(label="two")) == "queued"
        res = _drain(j)
        assert res.undrained == 0 and res.confirmed_seq == 2 and not res.degraded
        rows = j.read().rows
        assert [r["label"] for r in rows] == ["one", "two"]
        assert j.counters()["confirmed"] == 2


def test_two_source_interleave_distinct_provenance(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact(source={"port": "COM4", "firmware": "marauder", "connection_id": "a"}))
        j.submit(_fact(source={"port": "COM4", "firmware": "marauder", "connection_id": "b"}))  # same port, reconnect
        _drain(j)
        rows = j.read().rows
        conns = {r["source"]["connection_id"] for r in rows}
        assert conns == {"a", "b"}                 # a same-port reconnect is distinguished by connection id


def test_memory_is_not_persistence_confirmed_only_after_flush(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact())
        # Before flush, the row may still be queued/uncertain — confirmed only advances on a durable fsync.
        res = _drain(j)
        assert res.confirmed_seq == 1


# ── overflow / oversized counters ─────────────────────────────────────────────────────────────────────

def test_oversized_fact_rejected_and_counted(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        assert j.submit(_fact(label="x" * 9000)) == "rejected:invalid"
        assert j.counters()["invalid"] == 1


def test_queue_overflow_drops_and_counts(tmp_path, monkeypatch):
    # The writer is held inside os.write, so the bounded queue fills: excess submits are dropped
    # and counted (drop-incoming-and-count), never retaining the payload.
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_queue_rows=2))
    j.start()
    held = _HeldWrite(monkeypatch)
    try:
        results = [j.submit(_fact())]
        assert held.inside.wait(HANG)                # the writer holds the first row
        results += [j.submit(_fact()) for _ in range(7)]
        assert results == ["queued"] * 3 + ["rejected:queue_full"] * 5
        assert j.counters()["queue_full"] == 5
    finally:
        held.release.set()
        held.put_back()
        j.close(timeout=HANG)


# ── restart / recovery: new segment, fresh seq, prior rows readable ────────────────────────────────────

def test_restart_creates_new_segment_and_resets_seq(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact(label="first")); _drain(j)
    seg_names_1 = sorted(n for n in os.listdir(d) if n.startswith("ble-") and n.endswith(".jsonl"))
    with bj.BleJournal(persist_path=d) as j2:
        assert j2.submit(_fact(label="second"))  # seq starts at 1 again for the new run
        _drain(j2)
        rows = j2.read().rows
        labels = [r["label"] for r in rows]
        assert labels == ["first", "second"]        # prior segment is immutable input, read in order
        assert [r["seq"] for r in rows] == [1, 1]    # each run's seq restarts at 1
    seg_names_2 = sorted(n for n in os.listdir(d) if n.startswith("ble-") and n.endswith(".jsonl"))
    assert len(seg_names_2) > len(seg_names_1)       # a NEW segment (new ordering+id) was created


def test_cursor_identity_and_expiry(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        for i in range(3):
            j.submit(_fact(label=f"r{i}"))
        _drain(j)
        page = j.read(max_rows=2)
        assert len(page.rows) == 2 and page.next_cursor is not None
        # A cursor whose segment no longer exists reports explicit expiry.
        stale = bj.Cursor(ordering=999999, seg_id="deadbeef", offset=0)
        assert j.read(cursor=stale).expired is True


# ── rotation into a full folder ───────────────────────────────────────────────────────────────────

def _segment_names(d):
    return sorted(n for n in os.listdir(d) if n.startswith("ble-") and n.endswith(".jsonl"))


def _forbid_remove(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the journal removed a file")

    monkeypatch.setattr(os, "remove", refuse)
    monkeypatch.setattr(os, "unlink", refuse)


def test_rotation_never_removes_a_segment(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    _forbid_remove(monkeypatch)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        first_segment = _segment_names(d)[0]
        for i in range(40):
            j.submit(_fact(label=f"row-{i:03d}"))
        _drain(j)
        segs = _segment_names(d)
        assert len(segs) == 3 and segs[0] == first_segment
        assert j.read(max_rows=256).rows[0]["label"] == "row-000"
        assert j.counters()["worker_failed"] is False


def test_a_rotation_into_a_full_folder_stops_admitting_and_counts_what_it_did_not_write(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    _forbid_remove(monkeypatch)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        receipts = [j.submit(_fact(label=f"row-{i:03d}")) for i in range(40)]
        flushed = _drain(j)
        c = j.counters()
        admitted = receipts.count("queued")
        assert c["admitted"] == admitted and set(receipts) <= {"queued", "rejected:full"}
        assert c["full_unwritten"] >= 1 and c["full"] is True
        assert c["confirmed"] + c["full_unwritten"] == admitted
        assert c["full_rejected"] == receipts.count("rejected:full")
        assert flushed.undrained == 0 and flushed.degraded is False
        assert c["degraded"] is False and c["worker_failed"] is False
        assert j.submit(_fact(label="later")) == "rejected:full"
        assert j.counters()["full_rejected"] == c["full_rejected"] + 1
        rows = j.read(max_rows=256).rows
        assert [r["label"] for r in rows] == [f"row-{i:03d}" for i in range(c["confirmed"])]
        assert len(_segment_names(d)) == 3


class _HeldWrite:
    """os.write, or the call of os named, that holds every call until the test lets go.
    ``inside`` is set when the writer is in one, so the test goes on only once the writer is
    held, and the rows it then submits wait. ``put_back`` gives os its own call again, and
    nothing else that was changed for the test."""

    def __init__(self, monkeypatch, name="write"):
        self.inside, self.release = threading.Event(), threading.Event()
        real = getattr(os, name)

        def held(*args):
            self.inside.set()
            self.release.wait()
            return real(*args)

        monkeypatch.setattr(os, name, held)
        self.put_back = lambda: monkeypatch.setattr(os, name, real)


#: How long a call may take before the test is taken for one that hangs. No answer depends on it.
#: Half of what a run of the tests is given, so a close that never returns fails the run first.
HANG = 60


def _close_or_fail(journal, timeout):
    """``close(timeout)`` from a thread of its own, so that a close which never returns fails the
    test with words and does not hang it."""
    answer = []
    closing = threading.Thread(target=lambda: answer.append(journal.close(timeout=timeout)),
                               daemon=True)
    closing.start()
    closing.join(HANG)
    assert answer, "close did not return while the writer was held"
    return answer[0]


def test_a_full_folder_counts_the_rows_that_wait_behind_the_one_that_found_it_full(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=1)
    held = _HeldWrite(monkeypatch)
    try:
        with bj.BleJournal(persist_path=d, limits=lim) as j:
            receipts = [j.submit(_fact(label="row-0"))]
            assert held.inside.wait(30)             # the writer holds the first row
            receipts += [j.submit(_fact(label=f"row-{i}")) for i in range(1, 30)]
            held.release.set()
            _drain(j)
            c = j.counters()
    finally:
        held.release.set()
    assert receipts.count("queued") == 30
    assert c["confirmed"] + c["full_unwritten"] == 30
    assert c["full_unwritten"] >= 20


def test_the_rows_that_were_waiting_when_the_folder_was_found_full_do_not_count_against_the_queue(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    probe = bj.JournalLimits()

    def clock():                                     # a row's size must not vary with the time
        return 1_700_000_000.123456

    row_bytes = len(bj.build_row("0" * 16, 1, bj.BleJournal(clock=clock)._now_iso(),
                                 _fact(label="r01"), probe)[1].encode("utf-8")) + 1
    # One row fits a segment, a second does not. The queue holds the row the writer has and seven
    # more, and refuses the next.
    lim = bj.JournalLimits(max_row_bytes=row_bytes + 16, max_segment_bytes=row_bytes * 3 // 2,
                           max_data_segments=2, max_queue_bytes=row_bytes * 8 + 100)

    def fill(journal, first):
        receipts = []
        while True:
            receipts.append(journal.submit(_fact(label=f"r{first + len(receipts):02d}")))
            if receipts[-1] != "queued":
                return receipts

    held = _HeldWrite(monkeypatch)
    try:
        with bj.BleJournal(persist_path=d, limits=lim, clock=clock) as j:
            assert j.submit(_fact(label="r01")) == "queued"
            assert held.inside.wait(30)
            assert fill(j, 2) == ["queued"] * 7 + ["rejected:queue_full"]
            held.release.set()
            _drain(j)
            assert j.counters()["full"] is True and j.counters()["full_unwritten"] == 6
            held.put_back()
            with monkeypatch.context() as watched:
                _seen, over = _watch_the_writer_make_room(watched)
                assert j.delete_segment(_segment_names(d)[0]) is True
                assert over.wait(30)
            assert j.counters()["full"] is False
            held = _HeldWrite(monkeypatch)
            assert j.submit(_fact(label="r20")) == "queued"
            assert held.inside.wait(30)
            assert fill(j, 21) == ["queued"] * 7 + ["rejected:queue_full"]
            held.release.set()
    finally:
        held.release.set()


# ── a start in a full folder ──────────────────────────────────────────────────────────────────────

def _four_segments(d):
    os.makedirs(d)
    contents = {}
    for ordering in range(1, 5):
        name = f"ble-{ordering:09d}-aaaaaa{ordering:06d}.jsonl"
        data = (json.dumps({"seq": 1, "label": f"run-{ordering}"}) + "\n").encode("utf-8")
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data)
        contents[name] = data
    return contents


def test_a_start_with_every_segment_there_raises_journal_full_and_changes_nothing(tmp_path):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    with pytest.raises(bj.JournalFull) as caught:
        bj.BleJournal(persist_path=d).start()
    assert isinstance(caught.value, bj.JournalUnavailable)
    assert str(caught.value) == ("The BLE history folder is full: it keeps 4 segments and holds 4. "
                                 "Delete 1 to record again.")
    assert sorted(before) == _segment_names(d)
    for name, data in before.items():
        with open(os.path.join(d, name), "rb") as fh:
            assert fh.read() == data


def test_the_full_folder_message_names_one_segment_in_the_singular(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    open(os.path.join(d, "ble-000000001-aaaaaaaaaaaa.jsonl"), "wb").close()
    with pytest.raises(bj.JournalFull) as caught:
        bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_data_segments=1)).start()
    assert "it keeps 1 segment and holds 1. " in str(caught.value)


def test_a_folder_with_more_segments_than_the_limit_says_how_many_have_to_go(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    names = [f"ble-{ordering:09d}-aaaaaa{ordering:06d}.jsonl" for ordering in range(1, 6)]
    for name in names:
        open(os.path.join(d, name), "wb").close()
    limits = bj.JournalLimits(max_data_segments=4)
    with pytest.raises(bj.JournalFull) as caught:
        bj.BleJournal(persist_path=d, limits=limits).start()
    assert str(caught.value) == ("The BLE history folder is full: it keeps 4 segments and holds 5. "
                                 "Delete 2 to record again.")
    assert bj.BleJournal(persist_path=d, limits=limits).delete_segment(names[0]) is True
    with pytest.raises(bj.JournalFull) as caught:
        bj.BleJournal(persist_path=d, limits=limits).start()
    assert str(caught.value) == ("The BLE history folder is full: it keeps 4 segments and holds 4. "
                                 "Delete 1 to record again.")
    assert bj.BleJournal(persist_path=d, limits=limits).delete_segment(names[1]) is True
    with bj.BleJournal(persist_path=d, limits=limits) as j:
        assert j.submit(_fact()) == "queued"


def test_a_start_in_a_full_folder_gives_up_the_store_lock(tmp_path):
    d = str(tmp_path / "store")
    _four_segments(d)
    with pytest.raises(bj.JournalFull):
        bj.BleJournal(persist_path=d).start()
    other = bj._StoreLock(os.path.join(d, "ble-journal.lock"))
    other.acquire()
    assert other.release() is True


# ── deleting one segment by its name ──────────────────────────────────────────────────────────────

def test_delete_segment_removes_one_by_its_name_and_the_next_start_records_again(tmp_path):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    oldest = sorted(before)[0]
    keeper = bj.BleJournal(persist_path=d)
    assert keeper.delete_segment(oldest) is True
    assert keeper.counters()["segments_deleted"] == 1
    assert _segment_names(d) == sorted(before)[1:]
    with bj.BleJournal(persist_path=d) as j:
        assert j.submit(_fact(label="again")) == "queued"
        _drain(j)
        assert [r["label"] for r in j.read(max_rows=256).rows][-1] == "again"
    assert sorted(before)[1:] == [n for n in _segment_names(d) if n in before]


def test_delete_segment_of_a_store_owned_by_another_is_refused(tmp_path):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    with bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_data_segments=5)) as owner:
        with pytest.raises(bj.JournalUnavailable):
            bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0])
        assert owner.delete_segment(sorted(before)[0]) is True
        try:
            # The writer deals with its wake-up before it takes any row, so a row that has been
            # written says it is done with it.
            assert owner.submit(_fact()) == "queued"
            assert _drain(owner).undrained == 0
            assert len(_segment_names(d)) == 4      # four were there, one was made, one was deleted
        finally:
            owner._retry_rotation = False           # a writer that kept it must not spin on


def _the_store_lock_is_free(d):
    other = bj._StoreLock(os.path.join(d, "ble-journal.lock"))
    other.acquire()
    return other.release()


def test_delete_segment_gives_the_store_lock_back(tmp_path):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    assert bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0]) is True
    assert _the_store_lock_is_free(d) is True


def test_delete_segment_of_no_segment_gives_the_store_lock_back(tmp_path):
    d = str(tmp_path / "store")
    _four_segments(d)
    assert bj.BleJournal(persist_path=d).delete_segment("ble-000000009-bbbbbbbbbbbb.jsonl") is False
    assert _the_store_lock_is_free(d) is True


def test_a_delete_that_the_system_refused_gives_the_store_lock_back(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    before = _four_segments(d)

    def refuse(path):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(os, "remove", refuse)
    with pytest.raises(bj.JournalUnavailable):
        bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0])
    assert _the_store_lock_is_free(d) is True


def test_delete_segment_never_removes_the_segment_of_a_journal_that_is_closing(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    gate, entered = threading.Event(), threading.Event()
    real_write = os.write

    def held_write(fd, data):
        entered.set()
        gate.wait()
        return real_write(fd, data)

    j = bj.BleJournal(persist_path=d)
    j.start()
    try:
        active = _segment_names(d)[0]
        monkeypatch.setattr(os, "write", held_write)
        j.submit(_fact())
        assert entered.wait(30)                     # the writer is inside the held write
        assert _close_or_fail(j, 0.01).lock_released is False and j._state == "closing"
        with pytest.raises(bj.JournalStateError) as caught:
            j.delete_segment(active)
        assert str(caught.value) == "The segment being written cannot be deleted."
        assert _segment_names(d) == [active] and j.counters()["segments_deleted"] == 0
    finally:
        gate.set()
        monkeypatch.setattr(os, "write", real_write)
        j.close(timeout=30)


def test_delete_segment_never_removes_the_active_segment(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        active = _segment_names(d)[0]
        with pytest.raises(bj.JournalStateError) as caught:
            j.delete_segment(active)
        assert str(caught.value) == "The segment being written cannot be deleted."
        assert _segment_names(d) == [active]
        assert j.counters()["segments_deleted"] == 0


@pytest.mark.parametrize("name", [
    "sub/ble-000000001-aaaaaaaaaaaa.jsonl",
    "sub" + os.sep + "ble-000000001-aaaaaaaaaaaa.jsonl",
    "../ble-000000001-aaaaaaaaaaaa.jsonl",
    "sub/",
])
def test_delete_segment_refuses_a_name_with_a_folder_in_it(tmp_path, name):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    with pytest.raises(ValueError) as caught:
        bj.BleJournal(persist_path=d).delete_segment(name)
    assert str(caught.value) == "A segment is named by its file name, with no folder in it."
    assert _segment_names(d) == sorted(before)


@pytest.mark.parametrize("name", [
    "ble-000000009-bbbbbbbbbbbb.jsonl",     # a segment's name that is not there
    "ble-journal.lock",                     # a file of the folder that is no segment
    "notes.txt",
    "",
    "..",
    ".",
])
def test_delete_segment_of_no_segment_is_false(tmp_path, name):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    j = bj.BleJournal(persist_path=d)
    assert j.delete_segment(name) is False
    assert j.counters()["segments_deleted"] == 0
    assert _segment_names(d) == sorted(before)


def test_delete_segment_of_a_memory_history_or_a_missing_folder_is_false(tmp_path):
    name = "ble-000000001-aaaaaaaaaaaa.jsonl"
    assert bj.BleJournal(persist_path=None).delete_segment(name) is False
    gone = str(tmp_path / "never-made")
    assert bj.BleJournal(persist_path=gone).delete_segment(name) is False
    assert not os.path.exists(gone)


def test_the_systems_refusal_is_raised_with_its_reason_and_no_path(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    name = sorted(before)[0]

    def refuse(path):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(os, "remove", refuse)
    j = bj.BleJournal(persist_path=d)
    with pytest.raises(bj.JournalUnavailable) as caught:
        j.delete_segment(name)
    assert str(caught.value) == "The segment could not be deleted: Access is denied."
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert j.counters()["segments_deleted"] == 0
    assert _segment_names(d) == sorted(before)


def _watch_the_writer_make_room(monkeypatch):
    """What a writer woken by a delete does: the list holds, for each attempt to make room, the
    wake-up flag as the writer found it, and the event is set when the attempt is over."""
    seen, over = [], threading.Event()
    real = bj.BleJournal._make_room_after_full

    def watching(self):
        seen.append(self._retry_rotation)
        self._retry_rotation = False             # a writer that left it set must not spin on
        real(self)
        over.set()

    monkeypatch.setattr(bj.BleJournal, "_make_room_after_full", watching)
    return seen, over


def test_a_writer_that_cannot_make_its_next_segment_after_a_delete_degrades(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        for i in range(40):
            j.submit(_fact(label=f"row-{i:03d}"))
        _drain(j)
        assert j.counters()["full"] is True

        def refuse(self, ordering):
            raise OSError("no room on the disk")

        monkeypatch.setattr(bj.BleJournal, "_open_new_segment", refuse)
        _seen, over = _watch_the_writer_make_room(monkeypatch)
        assert j.delete_segment(_segment_names(d)[0]) is True
        assert over.wait(30)
        assert j.counters()["degraded"] is True
        assert j.submit(_fact()) == "rejected:degraded"


def test_a_refusal_with_no_reason_of_its_own_says_the_system_refused(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    before = _four_segments(d)

    def refuse(path):
        raise OSError("busy")

    monkeypatch.setattr(os, "remove", refuse)
    with pytest.raises(bj.JournalUnavailable) as caught:
        bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0])
    assert str(caught.value) == "The segment could not be deleted: the system refused."


def _says_why_and_names_no_folder(caught, folder):
    assert folder not in str(caught.value) and os.path.basename(folder) not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True


def test_a_delete_in_a_store_that_another_run_owns_says_so_and_names_no_path(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as owner:
        active = _segment_names(d)[0]
        with pytest.raises(bj.JournalUnavailable) as caught:
            bj.BleJournal(persist_path=d).delete_segment(active)
        assert str(caught.value) == "The BLE history is in use by another run of the app."
        _says_why_and_names_no_folder(caught, d)
        assert _segment_names(d) == [active] and owner.counters()["segments_deleted"] == 0


def test_a_delete_in_a_folder_that_cannot_be_opened_says_why_and_names_no_path(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    before = _four_segments(d)
    real_open = os.open

    def open_but_not_the_lock(path, *args, **kwargs):
        if str(path).endswith("ble-journal.lock"):
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_but_not_the_lock)
    with pytest.raises(bj.JournalUnavailable) as caught:
        bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0])
    assert str(caught.value) == ("The BLE history folder could not be read. "
                                 "The system said: Access is denied.")
    _says_why_and_names_no_folder(caught, d)
    assert _segment_names(d) == sorted(before)


def test_a_delete_in_a_folder_that_cannot_be_listed_says_why_gives_the_lock_back_and_names_no_path(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    before = _four_segments(d)

    def refuse(path):
        raise PermissionError(13, "Access is denied", str(path))

    with monkeypatch.context() as refused:
        refused.setattr(os, "scandir", refuse)
        with pytest.raises(bj.JournalUnavailable) as caught:
            bj.BleJournal(persist_path=d).delete_segment(sorted(before)[0])
    assert str(caught.value) == ("The BLE history folder could not be read. "
                                 "The system said: Access is denied.")
    _says_why_and_names_no_folder(caught, d)
    assert _segment_names(d) == sorted(before)
    assert _the_store_lock_is_free(d) is True


def test_a_journal_that_has_stopped_may_delete_the_last_segment_it_wrote(tmp_path):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    last = _segment_names(d)[0]
    assert j.close().resolved is True
    assert j.delete_segment(last) is True
    assert _segment_names(d) == []


def test_a_running_journal_that_found_its_folder_full_admits_again_after_a_delete(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        for i in range(40):
            j.submit(_fact(label=f"row-{i:03d}"))
        _drain(j)
        assert j.counters()["full"] is True and j.submit(_fact(label="x")) == "rejected:full"
        seen, over = _watch_the_writer_make_room(monkeypatch)
        oldest = _segment_names(d)[0]
        assert j.delete_segment(oldest) is True
        assert over.wait(30)
        assert seen == [False]
        assert j.counters()["full"] is False
        assert j.submit(_fact(label="after")) == "queued"
        _drain(j)
        labels = [r["label"] for r in j.read(max_rows=256).rows]
        assert labels[-1] == "after" and "row-000" not in labels
        assert j.counters()["worker_failed"] is False and j.counters()["degraded"] is False


def test_one_delete_gives_the_writer_one_attempt_and_it_waits_again(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        for i in range(40):
            j.submit(_fact(label=f"row-{i:03d}"))
        _drain(j)
        seen, over = _watch_the_writer_make_room(monkeypatch)
        assert j.delete_segment(_segment_names(d)[0]) is True
        assert over.wait(30)
        assert seen == [False]                      # the wake-up was used up before the attempt
        assert j.submit(_fact(label="next")) == "queued"
        assert _drain(j).undrained == 0 and seen == [False]
        assert len(_segment_names(d)) == 3


def test_a_delete_that_leaves_the_folder_full_keeps_a_running_journal_refusing(
        tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    lim = bj.JournalLimits(max_row_bytes=500, max_segment_bytes=1100, max_data_segments=3)
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        for i in range(40):
            j.submit(_fact(label=f"row-{i:03d}"))
        _drain(j)
        extra = os.path.join(d, "ble-000000900-cccccccccccc.jsonl")
        open(extra, "wb").close()
        assert len(_segment_names(d)) == 4
        seen, over = _watch_the_writer_make_room(monkeypatch)
        assert j.delete_segment(_segment_names(d)[0]) is True      # 3 left of a limit of 3
        assert over.wait(30)
        assert seen == [False] and len(_segment_names(d)) == 3
        assert j.counters()["full"] is True and j.submit(_fact()) == "rejected:full"


_REMOVERS = {"remove", "unlink", "rmtree", "rmdir", "removedirs", "rename", "renames", "replace",
             "truncate"}


def _removals(source):
    """Each call, import or lookup by name of something that removes, moves or cuts a file, with the
    function it stands in. The thing it is called on does not matter: a Path, an alias of os, a name
    imported from os, and a getattr all count."""
    import ast

    found = []

    def name_of(node):
        if isinstance(node, ast.Attribute):
            return node.attr
        return node.id if isinstance(node, ast.Name) else None

    def walk(node, inside):
        for child in ast.iter_child_nodes(node):
            where = child.name if isinstance(child, ast.FunctionDef) else inside
            if isinstance(child, ast.Call):
                name = name_of(child.func)
                if name in _REMOVERS:
                    found.append((name, inside))
                if (name == "getattr" and len(child.args) > 1
                        and isinstance(child.args[1], ast.Constant)
                        and child.args[1].value in _REMOVERS):
                    found.append((child.args[1].value, inside))
            if isinstance(child, ast.ImportFrom):
                found.extend((alias.name, inside) for alias in child.names
                             if alias.name in _REMOVERS)
            walk(child, where)

    walk(ast.parse(source), None)
    return found


def test_ble_journal_removes_a_file_only_in_delete_segment():
    import inspect

    assert _removals(inspect.getsource(bj)) == [("remove", "delete_segment")]


@pytest.mark.parametrize("code", [
    "def f(p):\n    os.remove(p)\n",
    "def f(p):\n    Path(p).unlink()\n",
    "def f(p):\n    pathlib.Path(p).rename(p + 'x')\n",
    "import os as o\ndef f(p):\n    o.replace(p, p)\n",
    "from os import remove\ndef f(p):\n    pass\n",
    "from shutil import rmtree as gone\n",
    "def f(p):\n    getattr(os, 'unlink')(p)\n",
    "def f(p):\n    os.truncate(p, 0)\n",
])
def test_the_scan_for_removals_sees_a_removal_however_it_is_made(code):
    assert _removals(code)


def test_the_scan_for_removals_leaves_the_calls_that_are_no_removal():
    assert _removals("def f(p):\n    os.open(p, 0)\n    os.fsync(1)\n    p.strip()\n") == []


def test_the_counters_name_what_the_journal_does_and_nothing_it_no_longer_does():
    with bj.BleJournal(persist_path=None) as j:
        c = j.counters()
    assert {k: c[k] for k in ("full_rejected", "full_unwritten", "segments_deleted")} == {
        "full_rejected": 0, "full_unwritten": 0, "segments_deleted": 0}
    assert not [k for k in c if k.startswith("retention")]
    assert set(c) == {
        "admitted", "invalid", "queue_full", "confirmed", "uncertain", "degraded_rejected",
        "closing_rejected", "undrained_at_close", "recovery_skipped", "full_rejected",
        "full_unwritten", "segments_deleted", "undrained", "degraded", "unresolved",
        "worker_failed", "worker_exc",
        "confirmed_seq", "run_id", "full", "mem_rows"}


# ── emptying a full history in memory ─────────────────────────────────────────────────────────────

def test_clear_empties_a_full_memory_history_and_begins_a_new_run():
    j = bj.BleJournal(persist_path=None, limits=bj.JournalLimits(max_mem_rows=3))
    with j:
        for i in range(4):
            j.submit(_fact(label=f"r{i}"))
        old_run = j.counters()["run_id"]
        before = j.read(max_rows=1)
        assert j.counters()["full_rejected"] == 1
        assert j.clear() == 3
        c = j.counters()
        assert j.read().rows == [] and c["full"] is False and c["mem_rows"] == 0
        assert c["full_rejected"] == 0 and c["run_id"] != old_run and c["confirmed_seq"] == -1
        stale = j.read(cursor=before.next_cursor)    # a cursor from before
        assert stale.expired is True and stale.earliest_seq == 1
        assert j.submit(_fact(label="new")) == "queued"
        rows = j.read().rows
        assert [(r["seq"], r["label"], r["run_id"]) for r in rows] == [(1, "new", c["run_id"])]
        assert j.clear() == 1 and j.clear() == 0


def test_clear_of_a_history_on_disk_raises_and_changes_no_file(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact())
        _drain(j)
        names = sorted(os.listdir(d))
        sizes = {n: os.path.getsize(os.path.join(d, n)) for n in names}
        with pytest.raises(ValueError) as caught:
            j.clear()
        assert str(caught.value) == (
            "A BLE history on disk is not cleared. Delete a segment by its name.")
        assert sorted(os.listdir(d)) == names
        assert {n: os.path.getsize(os.path.join(d, n)) for n in names} == sizes
        assert len(j.read().rows) == 1


_CONTAINERS = {"dict", "list", "set", "frozenset", "deque", "OrderedDict", "defaultdict", "Event"}


def _clears_of_what_is_not_a_container(source):
    """Each ``.clear()`` of the module whose receiver is not a name that the module only ever makes
    from a container, and each ``getattr(x, "clear")``. A journal called j, or kept in an attribute
    under any name, is such a receiver."""
    import ast

    def last(node):
        if isinstance(node, ast.Attribute):
            return node.attr
        return node.id if isinstance(node, ast.Name) else None

    def is_container(value, annotation=None):
        if isinstance(value, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp,
                              ast.SetComp)):
            return True
        if isinstance(value, ast.Call) and last(value.func) in _CONTAINERS | {"field"}:
            return True
        if isinstance(annotation, ast.Subscript):
            annotation = annotation.value
        return (last(annotation) or "").lower() in {name.lower() for name in _CONTAINERS}

    tree = ast.parse(source)
    made_from = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                made_from.setdefault(last(target), []).append(is_container(node.value))
        elif isinstance(node, ast.AnnAssign):
            made_from.setdefault(last(node.target), []).append(
                is_container(node.value, node.annotation))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr == "clear":
            kinds = made_from.get(last(node.func.value))
            if not (kinds and all(kinds)):
                found.append(ast.unparse(node.func.value))
        elif (last(node.func) == "getattr" and len(node.args) > 1
              and isinstance(node.args[1], ast.Constant) and node.args[1].value == "clear"):
            found.append("getattr")
    return found


def test_nothing_under_src_core_clears_a_history():
    import pathlib

    calls = []
    for path in sorted(pathlib.Path(bj.__file__).parent.rglob("*.py")):
        calls += [(path.name, receiver) for receiver in
                  _clears_of_what_is_not_a_container(path.read_text(encoding="utf-8"))]
    assert calls == []


@pytest.mark.parametrize("code", [
    "def f():\n    j = BleJournal()\n    j.clear()\n",
    "def f(j):\n    j.clear()\n",
    "class A:\n    def f(self, j2):\n        self._mem2 = j2\n        self._mem2.clear()\n",
    "class A:\n    def f(self):\n        self._store.clear()\n",
    "def f(j):\n    getattr(j, 'clear')()\n",
    "class A:\n    def f(self):\n        self._x = []\n        self._x = Journal()\n"
    "        self._x.clear()\n",
])
def test_the_scan_for_clears_sees_a_clear_of_a_journal_however_it_is_named(code):
    assert _clears_of_what_is_not_a_container(code)


@pytest.mark.parametrize("code", [
    "class A:\n    def f(self):\n        self._rows = []\n        self._rows.clear()\n",
    "def f():\n    seen = set()\n    seen.clear()\n",
    "class A:\n    pending: list = field(default_factory=list)\n    def f(self, o):\n"
    "        o.pending.clear()\n",
])
def test_the_scan_for_clears_leaves_the_clear_of_a_container(code):
    assert _clears_of_what_is_not_a_container(code) == []


# ── competing owner ────────────────────────────────────────────────────────────────────────────────────

def test_competing_owner_is_rejected(tmp_path):
    d = str(tmp_path / "store")
    j1 = bj.BleJournal(persist_path=d)
    j1.start()
    try:
        j2 = bj.BleJournal(persist_path=d)
        with pytest.raises(bj.JournalUnavailable):
            j2.start()
    finally:
        j1.close()
    # After the owner releases, a fresh owner can acquire.
    with bj.BleJournal(persist_path=d) as j3:
        assert j3.submit(_fact()) == "queued"


# ── recovery: torn tail + malformed line ───────────────────────────────────────────────────────────────

def _write_lines(path, lines):
    with open(path, "wb") as fh:
        fh.write(b"".join(lines))


def test_recovery_skips_malformed_and_stops_at_torn_tail(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    good = json.dumps({"schema_version": 1, "seq": 1, "label": "ok"}).encode() + b"\n"
    malformed = b"{not json but complete}\n"
    good2 = json.dumps({"schema_version": 1, "seq": 2, "label": "ok2"}).encode() + b"\n"
    torn = b'{"schema_version":1,"seq":3,"label":"torn-no-newline"}'   # no trailing newline
    _write_lines(os.path.join(d, "ble-000001-aaaaaa.jsonl"), [good, malformed, good2, torn])
    with bj.BleJournal(persist_path=d) as j:
        page = j.read(max_rows=256)
        labels = [r.get("label") for r in page.rows]
        assert "ok" in labels and "ok2" in labels        # valid records survive a malformed complete line
        assert "torn-no-newline" not in labels           # an uncommitted newline-less tail is not a record
        assert j.counters()["recovery_skipped"] >= 1


# ── degraded state on write failure ────────────────────────────────────────────────────────────────────

def test_write_failure_degrades_and_marks_uncertain(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    try:
        real_write = os.write

        def boom(fd, data):
            raise OSError("disk full")

        monkeypatch.setattr(os, "write", boom)
        j.submit(_fact())
        res = _drain(j, timeout=2.0)
        assert res.degraded is True
        c = j.counters()
        assert c["uncertain"] == 1 and c["confirmed"] == 0   # never counted confirmed or proven-lost
        monkeypatch.setattr(os, "write", real_write)
    finally:
        j.close()


# ── close reports undrained honestly ───────────────────────────────────────────────────────────────────

def test_close_releases_lock_and_reports(tmp_path):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    j.submit(_fact()); _drain(j)
    res = j.close()
    assert res.lock_released is True and res.undrained == 0
    # closing fences admission
    with pytest.raises(bj.JournalStateError):
        j.submit(_fact())


def test_close_with_blocked_writer_reports_unresolved_handle(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    held = _HeldWrite(monkeypatch)
    try:
        j.submit(_fact())
        assert held.inside.wait(30)                   # the writer holds the row
        res = _close_or_fail(j, 0.2)
        assert res.lock_released is False             # a timed-out live writer retains ownership
        assert res.undrained >= 1                     # reported honestly, not asserted drained
    finally:
        held.release.set()
        held.put_back()
        if j._writer:
            j._writer.join(30)
        if j._lock:
            j._lock.release()
    assert os.environ["CC_CAPTURES_DIR"] == str(tmp_path / "captures"), (
        "the test put back more than it changed")


def test_restart_after_torn_tail_appends_to_new_segment(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    torn_path = os.path.join(d, "ble-000005-aaaaaa.jsonl")
    with open(torn_path, "wb") as fh:
        fh.write(b'{"schema_version":1,"seq":9,"label":"torn"}')   # no trailing newline
    before = os.path.getsize(torn_path)
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact(label="fresh"))
        _drain(j)
        assert os.path.getsize(torn_path) == before   # the torn prior segment is never appended behind
        segs = [n for n in os.listdir(d) if n.startswith("ble-") and n.endswith(".jsonl")]
        orderings = [bj._parse_segment_name(n)[0] for n in segs]
        assert 6 in orderings                          # a new, higher-ordering segment (prior max 5 -> 6)
        assert any(r.get("label") == "fresh" for r in j.read().rows)


def test_recovery_advances_past_a_too_long_line(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    huge = b'{"x":"' + b"A" * 5000 + b'"}\n'                       # a single complete but over-long line
    good = json.dumps({"schema_version": 1, "seq": 1, "label": "after"}).encode() + b"\n"
    _write_lines(os.path.join(d, "ble-000001-aaaaaa.jsonl"), [huge, good])
    with bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_row_bytes=200)) as j:
        rows = j.read(max_rows=256).rows
        assert any(r.get("label") == "after" for r in rows)       # advanced past the corrupt long line
        assert j.counters()["recovery_skipped"] >= 1


def test_read_returns_plain_data_and_no_target_authority():
    j = bj.BleJournal(persist_path=None)
    with j:
        j.submit(_fact())
        page = j.read()
        assert page.rows and all(isinstance(r, dict) for r in page.rows)   # plain data, never a Target
    assert not any(hasattr(j, name) for name in ("add", "pool", "target", "route", "attack"))


def _raise_oserror(*a):
    raise OSError("boom")


def test_bjm01_short_write_is_not_acknowledged(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    real_write = os.write
    j = bj.BleJournal(persist_path=d)
    j.start()
    try:
        monkeypatch.setattr(os, "write", lambda fd, data: 0)   # a zero write cannot complete
        j.submit(_fact())
        res = j.flush(2.0)
        assert res.degraded is True and res.confirmed_seq == -1     # never a false durable ack
        c = j.counters()
        assert c["confirmed"] == 0 and c["uncertain"] == 1
        monkeypatch.setattr(os, "write", lambda *a: (_ for _ in ()).throw(AssertionError))  # no more writes
    finally:
        monkeypatch.setattr(os, "write", real_write)
        j.close()


def test_bjm02_degraded_rejects_new_work_and_keeps_counts(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    real_write = os.write
    j = bj.BleJournal(persist_path=d)
    j.start()
    try:
        monkeypatch.setattr(os, "write", _raise_oserror)
        assert j.submit(_fact()) == "queued"       # admitted; the first write fails -> degrade
        j.flush(2.0)
        assert j.submit(_fact()) == "rejected:degraded"    # new work rejected until reopen, not silently lost
        c = j.counters()
        assert c["degraded_rejected"] == 1 and c["uncertain"] == 1 and c["confirmed"] == 0
        # every admitted row is accounted (the uncertain row is counted in `uncertain`, not lost):
        assert c["admitted"] == c["confirmed"] + c["uncertain"] + c["undrained"]
    finally:
        monkeypatch.setattr(os, "write", real_write)
        j.close()


def test_bjm04_timed_out_close_is_retryable(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    held = _HeldWrite(monkeypatch)
    try:
        j.submit(_fact())
        assert held.inside.wait(30)                  # the writer holds the row
        r1 = _close_or_fail(j, 0.2)
        assert r1.resolved is False and r1.lock_released is False and r1.undrained >= 1
        r2 = _close_or_fail(j, 0.2)                  # retry while still blocked: still unresolved
        assert r2.resolved is False and r2.undrained >= 1
        held.release.set()
        held.put_back()
        r3 = j.close(timeout=30)                     # worker exits -> resolves and releases
        assert r3.resolved is True and r3.lock_released is True
    finally:
        held.release.set()
        held.put_back()
        if j._lock:
            j._lock.release()


def test_bjm06_incomplete_catalog_fails_visibly(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    for o in (10, 20):
        open(os.path.join(d, f"ble-{o:09d}-aaaaaa.jsonl"), "wb").close()
    j = bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_dir_entries=1))
    with pytest.raises(bj.JournalUnavailable):
        j.start()


def test_bjm07_read_does_not_cross_unconfirmed_boundary(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    j.start()
    held = _HeldWrite(monkeypatch, "fsync")
    try:
        j.submit(_fact(label="pending"))
        assert held.inside.wait(30)                 # bytes written, writer held before fsync ack
        with open(os.path.join(d, _segment_names(d)[0]), "rb") as segment:
            assert b"pending" in segment.read(), "the row is on disk and not yet confirmed"
        page = j.read()
        assert all(r.get("label") != "pending" for r in page.rows)
        assert j.counters()["confirmed_seq"] == -1
        held.release.set()
        assert j.flush(HANG).confirmed_seq == 1
        assert [r["label"] for r in j.read().rows] == ["pending"], "a read that gives no row"
    finally:
        held.release.set()
        held.put_back()
        j.close(timeout=30)


def test_bjm08_read_respects_byte_budget_even_first_row(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact()); _drain(j)
        page = j.read(max_bytes=1)
        assert page.rows == [] and page.budget_too_small is True
    with bj.BleJournal(persist_path=None) as jm:
        jm.submit(_fact())
        page = jm.read(max_bytes=1)
        assert page.rows == [] and page.budget_too_small is True


def test_bjm09_corrupt_long_line_suffix_never_becomes_record(tmp_path):
    d = str(tmp_path / "store")
    os.makedirs(d)
    lim = bj.JournalLimits(max_row_bytes=100)
    corrupt = b"X" * 202 + b'{"schema_version":1,"label":"forged-fragment"}' + b"\n"
    good = json.dumps({"schema_version": 1, "label": "real"}).encode() + b"\n"
    _write_lines(os.path.join(d, "ble-000001-aaaaaa.jsonl"), [corrupt, good])
    with bj.BleJournal(persist_path=d, limits=lim) as j:
        rows = []
        cursor = None
        for _ in range(6):
            page = j.read(cursor=cursor, max_rows=10)
            rows.extend(page.rows)
            cursor = page.next_cursor
            if cursor is None:
                break
        labels = [r.get("label") for r in rows]
        assert "forged-fragment" not in labels     # the corrupt line's suffix is never promoted to a record
        assert "real" in labels                     # the valid record after the newline stays readable


def test_bjm10_memory_read_detached_and_cursor_stable():
    j = bj.BleJournal(persist_path=None, limits=bj.JournalLimits(max_mem_rows=100))
    with j:
        j.submit(_fact(label="a")); j.submit(_fact(label="b"))
        page = j.read(max_rows=1)
        assert [r["label"] for r in page.rows] == ["a"]
        page.rows[0]["source"]["connection_id"] = "HACKED"    # must not corrupt retained state
        j.submit(_fact(label="c"))
        page2 = j.read(cursor=page.next_cursor)
        assert [r["label"] for r in page2.rows] == ["b", "c"]  # stable seq cursor didn't skip retained 'b'
        assert all(r["source"]["connection_id"] != "HACKED" for r in page2.rows)


def test_memory_cursor_expires_only_with_its_run():
    j = bj.BleJournal(persist_path=None, limits=bj.JournalLimits(max_mem_rows=2))
    with j:
        j.submit(_fact()); j.submit(_fact())
        page = j.read(max_rows=1)                    # names seq 1
        assert j.submit(_fact()) == "rejected:full"  # a full history drops nothing
        p2 = j.read(cursor=page.next_cursor)
        assert p2.expired is False and [r["seq"] for r in p2.rows] == [2]
        assert j.read(cursor=bj.Cursor(0, "0" * 16, 1)).expired is True    # a cursor of another run


def test_audit_str_subclass_and_unicode_boundary():
    class Sneaky(str):
        pass
    assert bj.build_row("r", 1, "t", _fact(label=Sneaky("x")), bj.JournalLimits()) is None   # no str subclass
    # a genuine Unicode label round-trips and its byte length is bounded, not its char length
    built = bj.build_row("r", 1, "t", _fact(label="café-❤"), bj.JournalLimits())
    assert built is not None and json.loads(built[1])["label"] == "café-❤"


def test_audit_canonical_path_aliases_share_one_owner(tmp_path):
    base = str(tmp_path / "store")
    j1 = bj.BleJournal(persist_path=base)
    j1.start()
    try:
        j2 = bj.BleJournal(persist_path=base + os.sep)     # a path alias must resolve to the SAME lock
        with pytest.raises(bj.JournalUnavailable):
            j2.start()
    finally:
        j1.close()


def test_audit_arbitrary_cursor_is_safe(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact()); _drain(j)
        # a cursor for a non-existent segment expires; an out-of-range offset simply yields no rows, no crash
        assert j.read(cursor=bj.Cursor(7, "nope", 0)).expired is True
        page = j.read(cursor=bj.Cursor(j._active_ordering, j._active_seg_id, 10 ** 9))
        assert page.rows == [] and page.expired is False
    with pytest.raises(bj.JournalError):
        bj.Cursor.parse("not-a-valid-token")


def test_bjs01_read_excludes_a_segment_newer_than_the_active_generation(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        j.submit(_fact(label="confirmed")); _drain(j)
        active = j._active_ordering
        # a segment with a higher ordering than the captured active identity is a raced/future generation and
        # must not be read as unlimited history (its bytes could be unacknowledged).
        future = os.path.join(d, f"ble-{active + 1:09d}-ffffff.jsonl")
        with open(future, "wb") as fh:
            fh.write(json.dumps({"schema_version": 1, "label": "future-unconfirmed"}).encode() + b"\n")
        labels = [r.get("label") for r in j.read(max_rows=256).rows]
        assert "confirmed" in labels and "future-unconfirmed" not in labels


def test_bjs02_memory_cursor_from_another_lifetime_expires():
    with bj.BleJournal(persist_path=None) as j:
        j.submit(_fact()); j.submit(_fact())
        foreign = bj.Cursor(0, "some-other-run-id", 1)      # a cursor bound to a different lifetime
        assert j.read(cursor=foreign).expired is True


def test_bjs03_non_utf8_string_is_rejected_not_fatal(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d) as j:
        assert j.submit(_fact(label="lone\udc80surrogate")) == "rejected:invalid"
        assert j.submit(_fact(meta={"k\udc80": "v"})) == "rejected:invalid"
        assert j.submit(_fact(meta={"k": "v\udc80"})) == "rejected:invalid"
        c = j.counters()
        assert c["invalid"] == 3 and c["admitted"] == 0     # no seq allocated, next valid fact still works
        assert j.submit(_fact(label="ok")) == "queued"


def test_bjs04_too_small_scan_budget_is_explicit_non_progress(tmp_path):
    d = str(tmp_path / "store")
    with bj.BleJournal(persist_path=d, limits=bj.JournalLimits(max_scan_bytes=16)) as j:
        j.submit(_fact()); _drain(j)
        page = j.read()
        assert page.rows == [] and page.budget_too_small is True and page.next_cursor is None
        assert page.scanned_bytes <= 16
        # a second read of the same yields the same explicit outcome, never a silently stuck advancing cursor
        assert j.read().budget_too_small is True


def test_bjs05_thread_start_failure_retains_ownership(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    real_start = threading.Thread.start

    def boom(self):
        raise RuntimeError("start reported an error")

    monkeypatch.setattr(threading.Thread, "start", boom)
    j = bj.BleJournal(persist_path=d)
    with pytest.raises(RuntimeError):
        j.start()                                            # post-launch uncertainty -> lock retained
    monkeypatch.setattr(threading.Thread, "start", real_start)
    try:
        j2 = bj.BleJournal(persist_path=d)
        with pytest.raises(bj.JournalUnavailable):
            j2.start()                                       # a second owner stays excluded
        res = j.close(0.2)
        assert res.resolved is False and res.lock_released is False   # honest unresolved handle
    finally:
        if j._lock:
            j._lock.release()


def test_bjt01_failed_prelaunch_release_is_retried_by_close(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    primary = OSError("fixture open failure")

    def fail_open(ordering):
        raise primary

    with monkeypatch.context() as p:
        p.setattr(j, "_open_new_segment", fail_open)
        p.setattr(bj._StoreLock, "release", lambda lock: False)   # release fails during rollback
        with pytest.raises(OSError):
            j.start()
    retained = j._lock
    assert retained is not None and retained.held()               # handle retained (not lost) after failure
    res = j.close(0)                                               # release works now -> retry succeeds (BJT-01)
    assert res.resolved and res.lock_released and not retained.held()


def test_bjt02_cleanup_exception_preserves_primary(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    primary = OSError("fixture primary failure")

    def fail_open(ordering):
        raise primary

    def raise_release(lock):
        raise RuntimeError("fixture cleanup failure")

    with monkeypatch.context() as p:
        p.setattr(j, "_open_new_segment", fail_open)
        p.setattr(bj._StoreLock, "release", raise_release)
        with pytest.raises(OSError) as caught:
            j.start()
    assert caught.value is primary                                # secondary cleanup error did not replace it
    if j._lock:
        j._lock.release()


def test_bjt03_unexpected_worker_exit_fences_admission(tmp_path, monkeypatch):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    exited = threading.Event()

    def fail_write(item):
        raise RuntimeError("fixture unexpected writer failure")

    real_hook = threading.excepthook
    monkeypatch.setattr(j, "_write_one", fail_write)
    monkeypatch.setattr(threading, "excepthook", lambda args: exited.set())
    j.start()
    try:
        assert j.submit(_fact()) == "queued"
        assert exited.wait(3)                                     # the primary reached threading.excepthook
        j._writer.join(3)
        assert not j._writer.is_alive()
        c = j.counters()
        assert c["worker_failed"] is True and c["degraded"] is True
        assert j.submit(_fact()) in ("rejected:degraded", "rejected:closing")   # no worker -> new work rejected
    finally:
        monkeypatch.setattr(threading, "excepthook", real_hook)
        j.close(1)


@pytest.mark.parametrize("control", [KeyboardInterrupt, SystemExit])
def test_bju01_control_exception_during_rollback_preserves_primary(tmp_path, monkeypatch, control):
    d = str(tmp_path / "store")
    j = bj.BleJournal(persist_path=d)
    primary = OSError("fixture primary failure")

    def fail_open(ordering):
        raise primary

    def raise_control(lock):
        raise control("fixture cleanup control")

    with monkeypatch.context() as p:
        p.setattr(j, "_open_new_segment", fail_open)
        p.setattr(bj._StoreLock, "release", raise_control)
        with pytest.raises(OSError) as caught:
            j.start()                                    # a control raised by release must not replace primary
    assert caught.value is primary
    if j._lock:
        j._lock.release()


def test_bju02_bad_repr_worker_exception_preserves_primary(tmp_path, monkeypatch):
    d = str(tmp_path / "store")

    class BadRepr(RuntimeError):
        def __repr__(self):
            raise ValueError("repr must not be called on the worker path")

    j = bj.BleJournal(persist_path=d)
    primary = BadRepr("boom")
    captured = []
    exited = threading.Event()

    def fail_write(item):
        raise primary

    def hook(args):
        captured.append(args.exc_value)
        exited.set()

    real_hook = threading.excepthook
    monkeypatch.setattr(j, "_write_one", fail_write)
    monkeypatch.setattr(threading, "excepthook", hook)
    j.start()
    try:
        j.submit(_fact())
        assert exited.wait(3)
        assert captured == [primary]                     # the exact primary reached the hook (repr not called)
        assert j.counters()["worker_failed"] is True and j.counters()["worker_exc"] == "unexpected_worker_failure"
    finally:
        monkeypatch.setattr(threading, "excepthook", real_hook)
        j.close(1)


def test_limits_reject_nonpositive():
    with pytest.raises(ValueError):
        bj.JournalLimits(max_row_bytes=0)
    with pytest.raises(ValueError):
        bj.JournalLimits(max_queue_rows=-1)
