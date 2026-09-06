"""Events control a worker thread so tests can place cancellation on either side of the commit
without installing anything.
"""
from __future__ import annotations

import threading
import time

import pytest

from src.core import tool_jobs as tj


def _wait_terminal(reg, job_id, owner, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = reg.get(job_id, owner)
        if snap and not snap["active"]:
            return snap
        time.sleep(0.005)
    raise AssertionError(f"job {job_id} did not reach a terminal state in {timeout}s")


def test_happy_path_reports_progress_and_result():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 0, 2, "starting")
        emit("download", 2, 2, "done")
        begin_commit()
        return {"path": "/tools/aircrack-ng/aircrack-ng.exe"}

    jid = reg.start("aircrack-ng", "/tools/aircrack-ng", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.SUCCEEDED
    assert snap["completed"] == 2 and snap["total"] == 2
    assert "starting" in snap["log"] and "done" in snap["log"]
    assert reg.result(jid, "sess:1") == {"path": "/tools/aircrack-ng/aircrack-ng.exe"}
    assert reg.result(jid, "sess:OTHER") is None


def test_worker_exception_is_a_failed_job_with_error():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        raise RuntimeError("integrity check failed")

    jid = reg.start("aircrack-ng", "/tools/aircrack-ng", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.FAILED
    assert "integrity check failed" in snap["error"]


def test_cancel_after_commit_stays_succeeded():
    reg = tj.JobRegistry()
    committed, release = threading.Event(), threading.Event()

    def worker(emit, should_cancel, begin_commit):
        begin_commit()
        committed.set()
        release.wait(2.0)
        return {"path": "/x"}

    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", worker)
    assert committed.wait(2.0)
    assert reg.cancel(jid, "sess:1") is False
    release.set()
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.SUCCEEDED
    assert reg.result(jid, "sess:1") == {"path": "/x"}


def test_cancel_before_commit_is_cancelled():
    reg = tj.JobRegistry()
    started = threading.Event()

    def worker(emit, should_cancel, begin_commit):
        started.set()
        while not should_cancel():
            time.sleep(0.005)
        begin_commit()
        return "ok"

    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", worker)
    assert started.wait(2.0)
    assert reg.cancel(jid, "sess:1") is True
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.CANCELLED
    assert snap["error"] == ""


def test_cancel_flag_does_not_mask_unrelated_failure():
    reg = tj.JobRegistry()
    started = threading.Event()

    def worker(emit, should_cancel, begin_commit):
        started.set()
        while not should_cancel():
            time.sleep(0.005)
        raise OSError("disk failure, unrelated to cancel")

    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", worker)
    assert started.wait(2.0)
    assert reg.cancel(jid, "sess:1") is True
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.FAILED
    assert "disk failure" in snap["error"]


def test_thread_launch_failure_releases_destination(monkeypatch):
    reg = tj.JobRegistry()

    def boom(self):
        raise RuntimeError("cannot start new thread")

    monkeypatch.setattr(tj.threading.Thread, "start", boom)
    with pytest.raises(tj.JobLaunchError):
        reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: "ok")
    monkeypatch.undo()
    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: "ok")
    assert _wait_terminal(reg, jid, "sess:1")["state"] == tj.SUCCEEDED


def test_log_line_is_capped():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("", None, None, "x" * 5000)
        return "ok"

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert len(snap["log"][0]) <= tj.MAX_LINE_CHARS + 16


def test_terminal_jobs_are_pruned():
    reg = tj.JobRegistry(max_terminal=2)
    ids = []
    for i in range(5):
        jid = reg.start("t", f"/tools/x{i}", "sess:1", lambda e, s, b: "ok")
        _wait_terminal(reg, jid, "sess:1")
        ids.append(jid)
    present = [j for j in ids if reg.get(j, "sess:1") is not None]
    assert present == ids[-2:]


def test_progress_after_terminal_is_ignored():
    reg = tj.JobRegistry()
    late = threading.Event()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, "mid")

        def helper():
            late.wait(2.0)
            emit("still downloading", 99, 100, "late line")

        threading.Thread(target=helper, daemon=True).start()
        return "ok"

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    _wait_terminal(reg, jid, "sess:1")
    late.set()
    time.sleep(0.05)
    snap2 = reg.get(jid, "sess:1")
    assert snap2["state"] == tj.SUCCEEDED
    assert snap2["phase"] == "download" and snap2["completed"] == 5
    assert "late line" not in snap2["log"]


def test_new_phase_resets_progress_counters():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, None)
        emit("verify", None, None, None)  # Only a phase change clears both counters.
        return "ok"

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == "verify" and snap["completed"] is None and snap["total"] is None


def test_one_writer_per_destination_conflicts():
    reg = tj.JobRegistry()
    hold = threading.Event()
    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: hold.wait(2.0))
    try:
        with pytest.raises(tj.JobConflict):
            reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: "ok")
    finally:
        hold.set()
    _wait_terminal(reg, jid, "sess:1")
    jid2 = reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: "ok")
    assert _wait_terminal(reg, jid2, "sess:1")["state"] == tj.SUCCEEDED


def test_owner_binding_blocks_cross_session_read_and_cancel():
    reg = tj.JobRegistry()
    hold = threading.Event()
    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: hold.wait(2.0))
    try:
        assert reg.get(jid, "sess:OTHER") is None
        assert reg.cancel(jid, "sess:OTHER") is None
        assert reg.get(jid, "sess:1") is not None
    finally:
        hold.set()
    _wait_terminal(reg, jid, "sess:1")


def test_cancel_after_terminal_is_too_late():
    reg = tj.JobRegistry()
    jid = reg.start("aircrack-ng", "/tools/x", "sess:1", lambda e, s, b: "ok")
    _wait_terminal(reg, jid, "sess:1")
    assert reg.cancel(jid, "sess:1") is False


def test_launch_failures_are_pruned_to_the_terminal_cap(monkeypatch):
    reg = tj.JobRegistry(max_terminal=2)

    def boom(self):
        raise RuntimeError("cannot start new thread")

    monkeypatch.setattr(tj.threading.Thread, "start", boom)
    for i in range(12):
        with pytest.raises(tj.JobLaunchError):
            reg.start("t", f"/tools/x{i}", "sess:1", lambda e, s, b: "ok")
    # Failed launches count toward the retention limit too. Repeated failures would otherwise
    # accumulate indefinitely.
    assert len(reg._jobs) == 2
    monkeypatch.undo()
    jid = reg.start("t", "/tools/x0", "sess:1", lambda e, s, b: "ok")
    assert _wait_terminal(reg, jid, "sess:1")["state"] == tj.SUCCEEDED


_INVALID_ENVELOPE = {"result_dropped": "worker result was not a valid tool-result envelope"}


def test_non_dict_result_is_rejected_as_a_non_envelope():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: "just a string")
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE     # only None or a flat dict is a valid envelope


def test_nested_container_result_is_rejected():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"path": "/x", "nested": {"k": 1}})
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE     # a nested dict value is not a bounded primitive


def test_non_serializable_result_is_dropped_not_retained():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"handle": object()})
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE


def test_over_length_string_value_is_dropped():
    reg = tj.JobRegistry()
    big = "x" * (tj.MAX_RESULT_VALUE_CHARS + 1)
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"path": big})
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE


def test_result_over_byte_cap_is_dropped():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        # each value is within the per-value cap, but the whole envelope serializes past MAX_RESULT_BYTES
        return {f"k{i}": "v" * 2000 for i in range(6)}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == {
        "result_dropped": f"worker result exceeded {tj.MAX_RESULT_BYTES} bytes"
    }


# JSON doesn't support NaN or infinity.
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_result_value_is_dropped(bad):
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"value": bad})
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE


def test_valid_flat_envelope_round_trips_as_an_independent_copy():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1",
                    lambda e, s, b: {"path": "/tools/x/bin", "version": "1.0", "verified": True})
    _wait_terminal(reg, jid, "sess:1")
    first = reg.result(jid, "sess:1")
    first["path"] = "TAMPERED"
    assert reg.result(jid, "sess:1") == {"path": "/tools/x/bin", "version": "1.0", "verified": True}


# Even a result that can't be serialized must release the destination.
def test_result_serializer_fault_keeps_destination_reusable(monkeypatch):
    reg = tj.JobRegistry()
    real_dumps = tj.json.dumps

    def boom(*a, **k):
        raise MemoryError("simulated serializer resource failure")   # no real memory exhaustion

    monkeypatch.setattr(tj.json, "dumps", boom)
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"path": "/tools/x/bin"})
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.SUCCEEDED
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE
    monkeypatch.setattr(tj.json, "dumps", real_dumps)
    jid2 = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"ok": True})
    assert _wait_terminal(reg, jid2, "sess:1")["state"] == tj.SUCCEEDED


def test_progress_counters_reject_mutable_and_invalid_values():
    reg = tj.JobRegistry()
    big_dict = {"x": "y" * 2_097_152}

    def worker(emit, should_cancel, begin_commit):
        emit("download", big_dict, ["a"] * 100000, None)
        emit("download", True, -5, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["completed"] is None and snap["total"] is None


def test_over_bound_and_subclass_counters_are_rejected():
    reg = tj.JobRegistry()

    class EvilInt(int):
        pass

    def worker(emit, should_cancel, begin_commit):
        emit("download", 1 << 16384, None, None)  # Exceeds the JSON digit limit.
        big = EvilInt(3)
        setattr(big, "payload", {"x": "y" * 2_097_152})  # An int subclass can carry mutable state.
        emit("download", big, None, None)
        emit("download", 2 ** 53, None, None)  # Beyond JavaScript's safe integer range.
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["completed"] is None


def test_str_subclass_phase_is_rejected():
    reg = tj.JobRegistry()

    class EvilStr(str):
        pass

    def worker(emit, should_cancel, begin_commit):
        p = EvilStr("download")
        setattr(p, "payload", {"x": "y" * 2_097_152})   # short label, but a mutable attribute rides along
        emit(p, 1, 2, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == ""


def test_valid_counters_store_and_snapshot_is_isolated():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 3, 10, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["completed"] == 3 and snap["total"] == 10
    snap["completed"] = 999
    assert reg.get(jid, "sess:1")["completed"] == 3


# Truncating phase names could merge two distinct phases and mix their counters.
def test_overlong_phases_sharing_a_prefix_do_not_alias():
    reg = tj.JobRegistry()
    prefix = "p" * tj.MAX_PHASE_CHARS

    def worker(emit, should_cancel, begin_commit):
        emit(prefix + "A", 5, 10, None)
        emit(prefix + "B", None, None, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == ""
    assert not snap["phase"].startswith(prefix)


def test_valid_new_phase_resets_counters_but_rejected_phase_does_not_change_them():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, None)
        emit("p" * 5000, None, None, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == "download" and snap["completed"] == 5 and snap["total"] == 10


def test_rejected_nonempty_phase_discards_its_counters():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, None)
        emit("p" * (tj.MAX_PHASE_CHARS + 1), 99, 100, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == "download" and snap["completed"] == 5 and snap["total"] == 10


def test_empty_phase_sentinel_still_applies_counters():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        emit("download", 1, 10, None)
        emit("", 5, 10, None)  # An empty phase updates only the counters.
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == "download" and snap["completed"] == 5 and snap["total"] == 10


def test_result_with_too_many_fields_is_rejected_without_serializing(monkeypatch):
    reg = tj.JobRegistry()
    # Count calls because the implementation catches serializer errors. A raising mock can't
    # distinguish a skipped call from a caught error.
    calls = []
    real_dumps = tj.json.dumps

    def counting_dumps(*a, **k):
        calls.append(1)
        return real_dumps(*a, **k)

    monkeypatch.setattr(tj.json, "dumps", counting_dumps)
    over = {f"k{i}": i for i in range(tj.MAX_RESULT_FIELDS + 1)}
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: over)
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE
    assert calls == []


def test_result_js_unsafe_int_is_rejected():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"n": 2 ** 53 + 1})
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE


def test_result_dict_subclass_is_rejected():
    reg = tj.JobRegistry()

    class EvilDict(dict):
        pass

    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: EvilDict(path="/x"))
    _wait_terminal(reg, jid, "sess:1")
    assert reg.result(jid, "sess:1") == _INVALID_ENVELOPE


def test_unrenderable_worker_error_does_not_strand_destination():
    reg = tj.JobRegistry()

    class NastyError(RuntimeError):
        def __str__(self):
            raise ValueError("this __str__ raises")

    def worker(emit, should_cancel, begin_commit):
        raise NastyError()

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.FAILED and snap["error"]
    jid2 = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"ok": True})
    assert _wait_terminal(reg, jid2, "sess:1")["state"] == tj.SUCCEEDED


# A foreign object's equality method could run during the empty-string check.
def test_empty_str_subclass_phase_is_rejected_not_treated_as_sentinel():
    reg = tj.JobRegistry()

    class Emptyish(str):
        pass

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, None)
        emit(Emptyish(""), 99, 100, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["phase"] == "download" and snap["completed"] == 5 and snap["total"] == 10


def test_phase_object_with_raising_eq_is_rejected_without_failing_the_job():
    reg = tj.JobRegistry()

    class RaisingEq:
        def __eq__(self, other):
            raise ValueError("__eq__ must never be consulted for a malformed phase")

    def worker(emit, should_cancel, begin_commit):
        emit("download", 5, 10, None)
        emit(RaisingEq(), 99, 100, None)
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.SUCCEEDED
    assert snap["phase"] == "download" and snap["completed"] == 5 and snap["total"] == 10


# A str subclass can raise when the message is formatted a second time.
def test_error_str_subclass_with_raising_str_does_not_strand():
    reg = tj.JobRegistry()

    class BadStr(str):
        def __str__(self):
            raise ValueError("second conversion raises")

    class NastyError(RuntimeError):
        def __str__(self):
            return BadStr("x")               # str(exc) succeeds, but the returned subclass re-raises later

    def worker(emit, should_cancel, begin_commit):
        raise NastyError()

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    snap = _wait_terminal(reg, jid, "sess:1")
    assert snap["state"] == tj.FAILED and snap["error"]
    jid2 = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"ok": True})
    assert _wait_terminal(reg, jid2, "sess:1")["state"] == tj.SUCCEEDED


def test_unprintable_launch_error_raises_joblauncherror(monkeypatch):
    reg = tj.JobRegistry()

    class UnprintableLaunch(RuntimeError):
        def __str__(self):
            raise ValueError("cannot render this launch error")

    def boom(self):
        raise UnprintableLaunch()

    monkeypatch.setattr(tj.threading.Thread, "start", boom)
    with pytest.raises(tj.JobLaunchError):
        reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"ok": True})
    monkeypatch.undo()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"ok": True})
    assert _wait_terminal(reg, jid, "sess:1")["state"] == tj.SUCCEEDED


@pytest.mark.parametrize("kwargs", [
    {"log_lines": None}, {"log_lines": 0}, {"log_lines": -1}, {"log_lines": True},
    {"max_terminal": None}, {"max_terminal": 0}, {"max_terminal": -5}, {"max_terminal": False},
])
def test_invalid_limits_are_rejected_at_construction(kwargs):
    with pytest.raises(ValueError):
        tj.JobRegistry(**kwargs)


def test_freshly_completed_long_job_is_retained_over_older_short_jobs():
    reg = tj.JobRegistry(max_terminal=2)
    hold = threading.Event()

    def slow_worker(emit, should_cancel, begin_commit):
        hold.wait(3.0)
        return {"status": "slow-done"}

    slow = reg.start("slow", "/tools/slow", "sess:1", slow_worker)

    short_ids = []
    for i in range(3):
        jid = reg.start("t", f"/tools/short{i}", "sess:1", lambda e, s, b: "ok")
        _wait_terminal(reg, jid, "sess:1")
        short_ids.append(jid)

    assert reg.get(slow, "sess:1")["active"] is True
    hold.set()
    slow_snap = _wait_terminal(reg, slow, "sess:1")

    # Retain by completion order so a client reconnecting after a long job can still read its
    # result.
    assert slow_snap["state"] == tj.SUCCEEDED
    assert reg.result(slow, "sess:1") == {"status": "slow-done"}
    assert reg.get(short_ids[1], "sess:1") is None
    assert reg.get(short_ids[2], "sess:1") is not None


def test_status_and_result_atomic_for_owned_success():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "sess:1", lambda e, s, b: {"path": "/x/bin"})
    _wait_terminal(reg, jid, "sess:1")
    bundle = reg.status_and_result(jid, "sess:1")
    assert bundle is not None
    assert bundle["is_success"] is True
    assert bundle["snapshot"]["state"] == tj.SUCCEEDED
    assert bundle["result"] == {"path": "/x/bin"}
    assert reg.status_and_result(jid, "sess:OTHER") is None  # Other owners get a 404.
    assert reg.status_and_result("no-such-job", "sess:1") is None


def test_status_and_result_non_success_has_no_result():
    reg = tj.JobRegistry()

    def worker(emit, should_cancel, begin_commit):
        raise RuntimeError("boom")

    jid = reg.start("t", "/tools/x", "sess:1", worker)
    _wait_terminal(reg, jid, "sess:1")
    bundle = reg.status_and_result(jid, "sess:1")
    assert bundle["is_success"] is False and bundle["result"] is None
    assert bundle["snapshot"]["state"] == tj.FAILED


def test_on_finish_runs_once_on_success():
    reg = tj.JobRegistry()
    calls = []
    jid = reg.start("t", "/tools/x", "s", lambda e, s, b: {"ok": True}, on_finish=lambda: calls.append(1))
    _wait_terminal(reg, jid, "s")
    time.sleep(0.02)
    assert calls == [1]


def test_on_finish_runs_once_on_failure():
    reg = tj.JobRegistry()
    calls = []

    def worker(emit, should_cancel, begin_commit):
        raise RuntimeError("boom")

    jid = reg.start("t", "/tools/x", "s", worker, on_finish=lambda: calls.append(1))
    _wait_terminal(reg, jid, "s")
    time.sleep(0.02)
    assert calls == [1]


def test_on_finish_runs_on_explicit_cancel():
    reg = tj.JobRegistry()
    calls = []
    started = threading.Event()

    def worker(emit, should_cancel, begin_commit):
        started.set()
        while not should_cancel():
            time.sleep(0.005)
        begin_commit()
        return {"ok": True}

    jid = reg.start("t", "/tools/x", "s", worker, on_finish=lambda: calls.append(1))
    assert started.wait(2.0)
    reg.cancel(jid, "s")
    assert _wait_terminal(reg, jid, "s")["state"] == tj.CANCELLED
    time.sleep(0.02)
    assert calls == [1]


def test_on_finish_runs_on_launch_failure(monkeypatch):
    reg = tj.JobRegistry()
    calls = []

    def boom(self):
        raise RuntimeError("cannot start new thread")

    monkeypatch.setattr(tj.threading.Thread, "start", boom)
    with pytest.raises(tj.JobLaunchError):
        reg.start("t", "/tools/x", "s", lambda e, s, b: {"ok": True}, on_finish=lambda: calls.append(1))
    assert calls == [1]


def test_on_finish_runs_on_cancel_before_the_worker_runs(monkeypatch):
    reg = tj.JobRegistry()
    calls = []
    monkeypatch.setattr(tj.threading.Thread, "start", lambda self: None)   # don't auto-run the worker
    jid = reg.start("t", "/tools/x", "s", lambda e, s, b: {"ok": True}, on_finish=lambda: calls.append(1))
    assert reg.cancel(jid, "s") is True
    monkeypatch.undo()
    reg._run(jid, lambda e, s, b: {"ok": True})
    assert reg.get(jid, "s")["state"] == tj.CANCELLED
    assert calls == [1]


def test_cleanup_failure_is_visible_without_relabelling_success():
    reg = tj.JobRegistry()

    def bad_finish():
        raise OSError("release failed and the destination is still reserved")

    jid = reg.start("t", "/tools/x", "s", lambda e, s, b: {"path": "/x"}, on_finish=bad_finish)
    snap = _wait_terminal(reg, jid, "s")
    assert snap["state"] == tj.SUCCEEDED and snap["error"] == ""
    assert reg.result(jid, "s") == {"path": "/x"}
    assert any("cleanup" in line for line in snap["log"])
    assert not any("release failed" in line for line in snap["log"])


def test_terminal_job_clears_the_spent_finalizer_reference():
    reg = tj.JobRegistry()
    jid = reg.start("t", "/tools/x", "s", lambda e, s, b: {"ok": True}, on_finish=lambda: None)
    _wait_terminal(reg, jid, "s")
    time.sleep(0.02)
    assert reg._jobs[jid].on_finish is None
