"""Unit controls for the memory-only BLE-history runtime adapter (transport-agnostic).

Real in-memory BleJournal + accepted policy + real projected facts. No disk, settings loader,
device,
network, or Flask. Covers status per mode, paging + cursor-advance, expiry/future/malformed cursors,
detached rows, start-failure ownership, close resolution, and a no-ambient-filesystem proof.
"""
from __future__ import annotations

import builtins
import os
import threading

import pytest

from src.core.ble_fact_projection import project_addressed
from src.core.ble_history_policy import decide_ble_history_policy
from src.core.ble_journal import JournalLimits
from src.ui.web import ble_history_runtime as hr
from src.ui.web.ble_history_runtime import BleHistoryRuntime

_SRC = {"port": "COM1", "firmware": "fw", "connection_id": "1"}

_MEMORY = {"ble_history": {"mode": "memory"}}
_PERSISTENT = {"ble_history": {"mode": "persistent", "plaintext_ack": True},
               "security": {"secure_container": False}}


def _runtime(settings):
    return BleHistoryRuntime(decide_ble_history_policy(settings))


def _submit(rt, n):
    """Submit *n* valid addressed facts into the started adapter's journal; returns the sink."""
    sink = rt.sink
    for i in range(n):
        fact = project_addressed(
            {"mac": f"aa:bb:cc:dd:ee:{i:02x}", "name": f"n{i}", "rssi": -50, "type": "public"},
            _SRC)
        assert fact is not None
        assert sink.submit(fact) == "queued"
    return sink


def _submit_many(sink, n):
    """Submit *n* valid addressed facts, varying the MAC across two octets so counts past 255 stay
    well-formed. Used to fill the history to its row limit, past which it refuses new rows."""
    for i in range(n):
        mac = f"aa:bb:cc:dd:{(i >> 8) & 0xff:02x}:{i & 0xff:02x}"
        fact = project_addressed(
            {"mac": mac, "name": f"n{i}", "rssi": -50, "type": "public"}, _SRC)
        assert fact is not None
        assert sink.submit(fact) == "queued"


def _ready(n=0):
    """A started memory adapter carrying *n* submitted rows."""
    rt = _runtime(_MEMORY)
    rt.start()
    if n:
        _submit(rt, n)
    return rt


def _seqs(result):
    return [row["seq"] for row in result.body["rows"]]


# ── status per mode / no journal for non-memory ─────────────────────────────

def test_disabled_creates_no_journal_and_reads_empty():
    rt = _runtime({})
    rt.start()
    assert rt.sink is None and rt._journal is None
    st = rt.status()
    assert st["effective_mode"] == "disabled" and st["available"] is False
    res = rt.read_page()
    assert res.outcome == hr.OUTCOME_DISABLED
    assert res.body["rows"] == [] and res.body["has_more"] is False


def test_persistent_is_unavailable_no_fallback_no_journal():
    rt = _runtime(_PERSISTENT)
    rt.start()
    assert rt.sink is None and rt._journal is None
    assert rt.status()["reason"] == "persistent_not_implemented"
    assert rt.read_page().outcome == hr.OUTCOME_UNAVAILABLE


def test_malformed_policy_is_unavailable():
    rt = _runtime({"ble_history": {"mode": 123}})
    rt.start()
    assert rt.sink is None
    assert rt.read_page().outcome == hr.OUTCOME_UNAVAILABLE


def test_memory_start_exposes_sink_and_available_status():
    rt = _ready()
    assert rt.sink is not None
    st = rt.status()
    assert st["effective_mode"] == "memory" and st["storage"] == "memory"
    assert st["available"] is True and st["durable"] is False
    assert st["policy_lifetime"] == "restart" and st["run_id"]
    assert st["counters"]["admitted"] == 0


# ── paging + cursor advance ──────────────────────────────────────────────────

def test_paging_advances_only_through_returned_rows_and_reports_has_more():
    rt = _ready(5)
    p1 = rt.read_page(limit="2")
    assert p1.outcome == hr.OUTCOME_OK and _seqs(p1) == [1, 2]
    assert p1.body["has_more"] is True and p1.body["cursor"].endswith(":2:0")
    p2 = rt.read_page(cursor=p1.body["cursor"], limit="2")
    assert _seqs(p2) == [3, 4] and p2.body["has_more"] is True
    p3 = rt.read_page(cursor=p2.body["cursor"], limit="2")
    assert _seqs(p3) == [5] and p3.body["has_more"] is False


def test_caught_up_resume_then_new_arrival_is_not_skipped():
    rt = _ready(2)
    sink = rt.sink
    p = rt.read_page()
    assert _seqs(p) == [1, 2] and p.body["has_more"] is False
    resume = p.body["cursor"]
    empty = rt.read_page(cursor=resume)
    assert empty.body["rows"] == [] and empty.body["cursor"] == resume
    late = project_addressed(
        {"mac": "aa:bb:cc:dd:ee:ff", "name": "late", "rssi": -40, "type": "public"}, _SRC)
    sink.submit(late)
    after = rt.read_page(cursor=resume)
    assert _seqs(after) == [3]


def test_fresh_empty_run_returns_seq_zero_cursor():
    rt = _ready()
    p = rt.read_page()
    assert p.outcome == hr.OUTCOME_OK and p.body["rows"] == []
    assert p.body["cursor"] == f"0:{rt._run_id}:0:0" and p.body["has_more"] is False


# ── cursor / limit validation (before touching the journal) ──────────────────

@pytest.mark.parametrize("bad", [
    "nope", "1:x:2:0", "0:abc:2:0", "0:0123456789abcdef:x:0",
    "0:0123456789abcdef:2:1", "0:0123456789abcdef:2", "x" * 130,
])
def test_malformed_cursor_is_bad_request(bad):
    rt = _ready(1)
    assert rt.read_page(cursor=bad).outcome == hr.OUTCOME_BAD_REQUEST


@pytest.mark.parametrize("bad", ["0", "257", "-1", "9x", "1000"])
def test_malformed_or_out_of_range_limit_is_bad_request(bad):
    rt = _ready()
    assert rt.read_page(limit=bad).outcome == hr.OUTCOME_BAD_REQUEST


def test_future_offset_is_bad_request():
    rt = _ready(2)   # confirmed_seq == 2
    assert rt.read_page(cursor=f"0:{rt._run_id}:9:0").outcome == hr.OUTCOME_BAD_REQUEST


def test_foreign_run_cursor_is_expired_not_rebased():
    rt = _ready(2)
    res = rt.read_page(cursor="0:ffffffffffffffff:1:0")
    assert res.outcome == hr.OUTCOME_EXPIRED and res.body["reason"] == "cursor_expired"
    assert "rows" not in res.body and res.body["earliest_seq"] is None


#: How long a test waits for a clear it started to end. It ends as soon as the read lets go.
ENDS_WITHIN = 60.0

#: Where inside read_page another thread asks for a clear, by the journal call it comes before
#: or after.
INSIDE_THE_READ = {"before the counters": ("counters", True),
                   "after the counters": ("counters", False),
                   "after the rows": ("read", False)}


def _a_clear_asked_for_inside_the_read(rt, at: str):
    """Make another thread ask for a clear inside read_page, at *at*, and note whether the read
    held the history then. Gives the thread, to be joined once the read is done, and the notes."""
    journal = rt._journal
    name, before = INSIDE_THE_READ[at]
    clearing, held = threading.Thread(target=rt.clear, daemon=True), []

    def ask():
        held.append(rt._hold.locked())
        clearing.start()

    def step(*args, **how):
        delattr(journal, name)
        if before:
            ask()
        done = getattr(journal, name)(*args, **how)
        if not before:
            ask()
        return done

    setattr(journal, name, step)
    return clearing, held


@pytest.mark.parametrize("kept", [5, 0], ids=["rows", "empty"])
@pytest.mark.parametrize("from_the_start", [True, False], ids=["from the start", "a cursor"])
@pytest.mark.parametrize("at", INSIDE_THE_READ)
def test_a_clear_asked_for_while_a_page_is_read_falls_wholly_after_it(at, from_the_start, kept):
    rt = _ready(kept)
    old_run = rt._run_id
    cursor = None if from_the_start else rt.read_page(limit="2").body["cursor"]
    clearing, held = _a_clear_asked_for_inside_the_read(rt, at)

    answer = rt.read_page(cursor=cursor, limit="2")
    clearing.join(ENDS_WITHIN)

    assert not clearing.is_alive() and held == [True]
    assert answer.outcome == hr.OUTCOME_OK and rt._run_id != old_run
    body = answer.body
    first = 0 if from_the_start else min(2, kept)
    assert _seqs(answer) == list(range(first + 1, min(first + 2, kept) + 1))
    assert {row["run_id"] for row in body["rows"]} <= {old_run}
    assert body["cursor"].split(":")[1] == old_run
    assert body["status"]["run_id"] == old_run and body["status"]["kept"] == kept
    _submit(rt, 5)
    after = rt.read_page(cursor=body["cursor"])
    assert after.outcome == hr.OUTCOME_EXPIRED and after.body["reason"] == "cursor_expired"
    assert "rows" not in after.body
    assert _seqs(rt.read_page()) == [1, 2, 3, 4, 5]


def test_a_clear_holds_the_history_as_a_read_does_until_it_follows_the_new_run():
    rt = _ready(3)
    journal, held = rt._journal, []

    def clear():
        held.append(("clear", rt._hold.locked()))
        return type(journal).clear(journal)

    def counters():
        held.append(("run", rt._hold.locked()))
        return type(journal).counters(journal)

    journal.clear, journal.counters = clear, counters

    assert rt.clear() == 3 and held == [("clear", True), ("run", True)]
    assert not rt._hold.locked()


@pytest.fixture(scope="module")
def full_runtime():
    """A started memory adapter that holds as many rows as its limit allows. Shared read-only by
    the tests of a full history."""
    rt = _ready()
    _submit_many(rt.sink, JournalLimits().max_mem_rows)
    yield rt
    rt.close()


def test_full_history_refuses_the_next_row_and_keeps_the_first(full_runtime):
    fact = project_addressed({"mac": "aa:bb:cc:dd:ee:ff", "rssi": -50, "type": "public"}, _SRC)
    assert full_runtime.sink.submit(fact) == "rejected:full"
    page = full_runtime.read_page(limit="5").body
    assert [row["seq"] for row in page["rows"]] == [1, 2, 3, 4, 5]
    assert page["earliest_seq"] == 1


def test_cursor_of_this_run_reads_when_the_history_is_full(full_runtime):
    run = full_runtime._run_id
    for seq in (0, 1, 2):
        res = full_runtime.read_page(cursor=f"0:{run}:{seq}:0", limit="5")
        assert res.outcome == hr.OUTCOME_OK
        assert [row["seq"] for row in res.body["rows"]] == list(range(seq + 1, seq + 6))


def test_status_of_a_history_with_room_says_what_it_keeps():
    st = _ready(2).status()
    assert st["full"] is False and st["kept"] == 2 and st["limit"] == 4096
    assert st["reason"] is None and st["counters"]["full_rejected"] == 0


def test_status_of_a_full_history_gives_its_reason(full_runtime):
    full_runtime.sink.submit(project_addressed({"mac": "aa:bb:cc:dd:ee:ff", "rssi": -50}, _SRC))
    st = full_runtime.status()
    assert st["full"] is True and st["kept"] == 4096 and st["limit"] == 4096
    assert st["reason"] == ("The BLE history is full: it keeps 4,096 reports this run. "
                            "Later reports are not kept.")
    assert st["counters"]["full_rejected"] >= 1
    assert full_runtime.read_page(limit="1").body["status"] == st


def test_clear_empties_a_full_history_and_the_runtime_follows_the_new_run():
    rt = _ready()
    _submit_many(rt.sink, JournalLimits().max_mem_rows)
    old_run = rt._run_id
    old_cursor = rt.read_page(limit="2").body["cursor"]
    assert rt.clear() == 4096
    st = rt.status()
    assert st["full"] is False and st["kept"] == 0 and st["reason"] is None
    assert st["run_id"] == rt._run_id != old_run
    assert rt.read_page().body["rows"] == []
    assert rt.read_page(cursor=old_cursor).outcome == hr.OUTCOME_EXPIRED
    _submit(rt, 2)
    page = rt.read_page()
    assert _seqs(page) == [1, 2]
    assert rt.read_page(cursor=page.body["cursor"]).outcome == hr.OUTCOME_OK


def test_clear_with_no_history_raises():
    rt = _runtime({})
    rt.start()
    with pytest.raises(ValueError) as caught:
        rt.clear()
    assert str(caught.value) == "There is no BLE history to clear."


def test_clear_of_a_history_that_did_not_start_raises(monkeypatch):
    class _Boom(hr.BleJournal):
        def start(self):
            raise RuntimeError("start failed")

    monkeypatch.setattr(hr, "BleJournal", _Boom)
    rt = _runtime(_MEMORY)
    rt.start()
    assert rt._journal is not None
    with pytest.raises(ValueError):
        rt.clear()


def test_detached_rows_cannot_mutate_retained_state():
    rt = _ready(1)
    rt.read_page().body["rows"][0]["label"] = "TAMPERED"
    assert rt.read_page().body["rows"][0].get("label") != "TAMPERED"


# ── start failure / close / no ambient fs ────────────────────────────────────

def test_ordinary_start_failure_is_owned_reported_no_sink(monkeypatch):
    class _Boom(hr.BleJournal):
        def start(self):
            raise RuntimeError("start failed")

    monkeypatch.setattr(hr, "BleJournal", _Boom)
    rt = _runtime(_MEMORY)
    rt.start()
    assert rt.sink is None and rt._journal is not None   # failed journal retained for cleanup
    assert rt.status()["reason"] == "start_failed"
    assert rt.read_page().outcome == hr.OUTCOME_UNAVAILABLE


def test_memory_close_resolves_and_releases():
    rt = _ready(3)
    result = rt.close()
    assert result is not None and result.resolved is True and result.lock_released is True


def test_no_ambient_filesystem_operations(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("forbidden filesystem operation")

    monkeypatch.setattr(builtins, "open", boom)
    monkeypatch.setattr(os, "makedirs", boom)
    monkeypatch.setattr(os, "mkdir", boom)
    rt = _ready(2)
    page = rt.read_page()
    assert _seqs(page) == [1, 2]
    assert rt.close().resolved is True


# ── C2: syntax validation never touches the journal ──────────────────────────

class _CountingJournal:
    """Wraps a real BleJournal and tallies each method-name access, to prove that a read path does
    (or does not) touch the journal. Delegation is transparent."""

    def __init__(self, inner):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "calls", {})

    def __getattr__(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1
        return getattr(self._inner, name)


def test_malformed_and_foreign_queries_never_touch_the_journal():
    rt = _ready(2)
    spy = _CountingJournal(rt._journal)
    rt._journal = spy
    spy.calls.clear()
    for kwargs in (
        {"cursor": "nope"}, {"limit": "abc"}, {"limit": "0"}, {"limit": "257"},
        {"cursor": "0:ffffffffffffffff:1:0"},   # foreign run -> expired before any counters()
    ):
        res = rt.read_page(**kwargs)
        assert res.outcome in (hr.OUTCOME_BAD_REQUEST, hr.OUTCOME_EXPIRED)
    assert spy.calls == {}, spy.calls   # zero journal access for syntax/identity rejections
    ok = rt.read_page(limit="2")        # a valid page DOES read the journal
    assert ok.outcome == hr.OUTCOME_OK and spy.calls.get("read", 0) >= 1


def test_retained_start_failure_status_and_reject_never_touch_the_journal(monkeypatch):
    class _Boom(hr.BleJournal):
        def start(self):
            raise RuntimeError("start failed")

    monkeypatch.setattr(hr, "BleJournal", _Boom)
    rt = _runtime(_MEMORY)
    rt.start()   # start_failed; the failed journal is retained for cleanup
    assert rt._journal is not None and not rt._started
    spy = _CountingJournal(rt._journal)
    rt._journal = spy
    spy.calls.clear()
    assert rt.status()["reason"] == "start_failed"           # metadata only
    assert rt.read_page(limit="abc").outcome == hr.OUTCOME_UNAVAILABLE
    assert rt.read_page().outcome == hr.OUTCOME_UNAVAILABLE
    assert spy.calls == {}, spy.calls   # a retained start-failure state never calls the journal
