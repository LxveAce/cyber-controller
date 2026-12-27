"""A controlled fetch and two test clocks let the scheduler wake and retry without contacting
GitHub.
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from src.core import update_checker as uc


def _release(tag, *, draft=False, prerelease=False, url=None):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease,
            "html_url": url or f"https://github.com/LxveAce/cyber-controller/releases/tag/{tag}"}


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class _FakeFetch:
    """Clear the gate to hold an outstanding request."""

    def __init__(self, result=None, error=None):
        self.calls = 0
        self.result = result if result is not None else []
        self.error = error
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()

    def __call__(self):
        self.calls += 1
        self.entered.set()
        if not self.gate.wait(3.0):
            raise AssertionError("fetch gate never released")
        if self.error is not None:
            raise self.error
        return self.result


def _wait_state(c, want, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if c.snapshot().state == want:
            return c.snapshot()
        time.sleep(0.005)
    raise AssertionError(f"state {want!r} not reached; got {c.snapshot().state!r}")


def _wait(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_initial_state_is_idle_no_thread_no_network():
    fetch = _FakeFetch()
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    snap = c.snapshot()
    assert snap.state == uc.IDLE and snap.revision == 0
    assert snap.enabled is True and snap.current == "2.0.1"
    assert snap.latest_tag is None and snap.latest_url is None and snap.checked_at is None
    assert snap.error_code is None and snap.retry_after_seconds == 0
    assert fetch.calls == 0


def test_to_dict_is_schema_version_1_with_explicit_nulls():
    c = uc.UpdateChecker("2.0.1", fetch=_FakeFetch())
    d = c.snapshot().to_dict()
    assert d["schema_version"] == 1
    for key in ("runtime_id", "revision", "enabled", "state", "current",
                "latest_tag", "latest_url", "checked_at", "retry_after_seconds", "error_code"):
        assert key in d
    assert d["latest_tag"] is None and d["checked_at"] is None and d["error_code"] is None


def test_start_runs_auto_check_up_to_date():
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    try:
        assert c.start() is True
        snap = _wait_state(c, uc.UP_TO_DATE)
        assert snap.checked_at is not None and snap.revision >= 1
        assert fetch.calls == 1
    finally:
        c.stop()


def test_available_when_a_published_release_is_ahead():
    fetch = _FakeFetch(result=[_release("v9.9.9")])
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    try:
        c.start()
        snap = _wait_state(c, uc.AVAILABLE)
        assert snap.latest_tag == "v9.9.9"
        assert snap.latest_url.endswith("/v9.9.9")
    finally:
        c.stop()


def test_a_running_beta_is_offered_its_published_final():
    state, tag, url = uc.classify_releases("2.0.0-beta", [_release("v2.0.0")])
    assert state == uc.AVAILABLE
    assert tag == "v2.0.0" and url.endswith("/v2.0.0")
    assert uc.classify_releases("2.0.0", [_release("v2.0.0")])[0] == uc.UP_TO_DATE


def test_a_running_beta_is_offered_its_later_beta():
    releases = [_release("v2.1.0-beta.2", prerelease=True)]
    assert uc.classify_releases("2.1.0-beta.1", releases)[:2] == (
        uc.AVAILABLE, "v2.1.0-beta.2")
    assert uc.classify_releases("2.1.0-beta.2", releases)[0] == uc.UP_TO_DATE
    assert uc.classify_releases("2.1.0", releases)[0] == uc.UP_TO_DATE


def test_an_old_bare_beta_tag_is_ordered_as_beta_zero():
    releases = [_release("v2.0.0-beta", prerelease=True)]
    assert uc.classify_releases("2.0.0-alpha.1", releases)[0] == uc.AVAILABLE
    assert uc.classify_releases("2.0.0-beta.0", releases)[0] == uc.UP_TO_DATE
    assert uc.classify_releases("2.0.0-beta.1", releases)[0] == uc.UP_TO_DATE


@pytest.mark.parametrize("running, releases", [
    ("not-a-version", [_release("v2.1.0")]),
    ("2.1.0", [_release("vbad")]),
    ("2.1.0", [{"tag_name": ""}]),
    ("2.1.0", [None]),
])
def test_ambiguous_release_data_is_an_error(running, releases):
    assert uc.classify_releases(running, releases)[0] == uc.ERROR


def test_short_valid_release_data_is_up_to_date():
    assert uc.classify_releases("2.1.0", [_release("v1.0.0")])[0] == uc.UP_TO_DATE


def test_prerelease_and_draft_are_not_offered():
    fetch = _FakeFetch(result=[_release("v9.9.9", prerelease=True), _release("v9.9.8", draft=True)])
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    try:
        c.start()
        snap = _wait_state(c, uc.UP_TO_DATE)
        assert snap.latest_tag is None
    finally:
        c.stop()


def test_offline_sets_state_and_finite_error_code():
    fetch = _FakeFetch(error=uc._FetchError(uc.ERR_OFFLINE))
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    try:
        c.start()
        snap = _wait_state(c, uc.OFFLINE)
        assert snap.error_code == uc.ERR_OFFLINE and snap.checked_at is not None
    finally:
        c.stop()


def test_disabled_does_not_auto_check_but_manual_works():
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch)
    try:
        c.start()
        time.sleep(0.05)
        assert fetch.calls == 0 and c.snapshot().state == uc.IDLE
        out = c.request_check()
        assert out.accepted and out.reason == "started"
        _wait_state(c, uc.UP_TO_DATE)
        assert fetch.calls == 1
    finally:
        c.stop()


def test_disable_stops_future_auto_checks():
    clock = _Clock()
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", interval_seconds=100, fetch=fetch, monotonic=clock)
    try:
        c.start()
        _wait_state(c, uc.UP_TO_DATE)
        assert fetch.calls == 1
        c.set_enabled(False)
        clock.advance(1000)
        c._wake.set()
        time.sleep(0.05)
        assert fetch.calls == 1
    finally:
        c.stop()


def test_reset_to_defaults_reenables_and_rechecks():
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch)
    try:
        c.start()
        time.sleep(0.05)
        assert fetch.calls == 0
        c.reset_to_defaults()
        _wait_state(c, uc.UP_TO_DATE)
        assert c.snapshot().enabled is True and fetch.calls == 1
    finally:
        c.stop()


def test_manual_callers_coalesce_into_one_in_flight_check():
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    fetch.gate.clear()
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch)
    try:
        c.start()
        assert c.request_check().reason == "started"
        assert fetch.entered.wait(2.0)
        for _ in range(5):
            assert c.request_check().reason == "coalesced"
        fetch.gate.set()
        _wait_state(c, uc.UP_TO_DATE)
        assert fetch.calls == 1
    finally:
        fetch.gate.set()
        c.stop()


def test_a_repeat_inside_the_cooldown_gets_the_finished_check_and_a_new_one_after_it():
    clock = _Clock()
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", enabled=False, manual_cooldown_seconds=60, fetch=fetch, monotonic=clock)
    try:
        c.start()
        c.request_check()
        _wait_state(c, uc.UP_TO_DATE)
        assert fetch.calls == 1
        again = c.request_check()
        assert again.accepted is True and again.reason == "recent"
        assert fetch.calls == 1
        clock.advance(61)
        assert c.request_check().reason == "started"
        assert _wait(lambda: fetch.calls == 2)
    finally:
        c.stop()


def test_start_is_idempotent_and_noop_after_close():
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    assert c.start() is True
    assert c.start() is False
    assert c.stop() is True
    assert c.start() is False


def test_close_during_fetch_drops_the_result():
    fetch = _FakeFetch(result=[_release("v9.9.9")])
    fetch.gate.clear()
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    c.start()
    assert fetch.entered.wait(2.0)
    completed = c.stop(timeout=0.2)
    assert completed is False
    fetch.gate.set()
    time.sleep(0.1)
    snap = c.snapshot()
    assert snap.state != uc.AVAILABLE
    assert snap.latest_tag is None


def test_constructor_failure_allows_clean_retry(monkeypatch):
    # Construction fails before any native thread can start, so retrying is safe.
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    real_thread = uc.threading.Thread

    def boom(*a, **k):
        raise RuntimeError("thread construction failed")

    monkeypatch.setattr(uc.threading, "Thread", boom)
    with pytest.raises(RuntimeError):
        c.start()
    monkeypatch.setattr(uc.threading, "Thread", real_thread)
    assert c.start() is True
    c.stop()


def test_start_error_retains_ownership_no_retry(monkeypatch):
    # A native thread can be starting while is_alive() still returns False. Keep ownership after
    # a start error to prevent duplicate schedulers.
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())

    def boom(self):
        raise RuntimeError("start reported an error")   # does not launch (simulates the ambiguous window)

    monkeypatch.setattr(uc.threading.Thread, "start", boom)
    with pytest.raises(RuntimeError):
        c.start()
    monkeypatch.undo()
    assert c._thread is not None
    assert c.start() is False
    # A failed start call leaves shutdown unconfirmed until the thread's state is known.
    assert c.stop() is False


def test_revision_stable_on_noop_enable():
    c = uc.UpdateChecker("2.0.1", enabled=True, fetch=_FakeFetch())
    r0 = c.snapshot().revision
    c.set_enabled(True)
    assert c.snapshot().revision == r0
    c.set_enabled(False)
    assert c.snapshot().revision == r0 + 1


def test_recent_persisted_timestamp_suppresses_the_launch_check():
    now = datetime(2026, 9, 6, 12, 0, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=1)).replace(microsecond=0).isoformat()
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", interval_seconds=24 * 3600, last_checked_at=recent,
                         fetch=fetch, wall_clock=lambda: now)
    try:
        assert c.snapshot().checked_at == recent
        c.start()
        time.sleep(0.05)
        assert fetch.calls == 0
    finally:
        c.stop()


def test_future_persisted_timestamp_is_not_trusted():
    now = datetime(2026, 9, 6, 12, 0, 0, tzinfo=timezone.utc)
    future = (now + timedelta(days=5)).replace(microsecond=0).isoformat()
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", last_checked_at=future, fetch=fetch, wall_clock=lambda: now)
    try:
        assert c.snapshot().checked_at is None
        c.start()
        _wait_state(c, uc.UP_TO_DATE)
        assert fetch.calls == 1
    finally:
        c.stop()


class _FakeResp:
    def __init__(self, body: bytes, chunk=None):
        self._body = body
        self._pos = 0
        self._chunk = chunk

    def read(self, n):
        step = min(self._chunk or n, n, len(self._body) - self._pos)
        out = self._body[self._pos:self._pos + step]
        self._pos += step
        return out

    read1 = read      # the reader prefers read1; expose the same bounded behavior

    def settimeout(self, t):   # the reader applies the remaining budget to the socket before each read
        pass

    def close(self):
        pass


@pytest.mark.parametrize("desktop", [True, False])
@pytest.mark.parametrize("last, newer", [("v1.0.0", False), ("v3.0.0", True)])
def test_release_pages_decide_whether_to_update(monkeypatch, desktop, last, newer):
    rows = [_release(f"v2.0.{n}") for n in reversed(range(30))]
    requests = []

    class Response(_FakeResp):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def open_page(req, timeout):
        requests.append(parse_qs(urlsplit(req.full_url).query))
        first = len(requests) == 1
        response = Response(json.dumps(rows if first else [_release(last)]).encode())
        response.headers = {"Link": '<https://api.github.com/releases?page=2>; rel="next"'} if first else {}
        return response

    monkeypatch.setattr(uc.flash_core._OPENER, "open", open_page)
    if desktop:
        status = uc.updater.check("2.0.29").status
        assert status == (uc.updater.NEWER if newer else uc.updater.UP_TO_DATE)
    else:
        status = uc.classify_releases("2.0.29", uc.fetch_releases_bounded())[0]
        assert status == (uc.AVAILABLE if newer else uc.UP_TO_DATE)
    assert requests == [{"per_page": ["30"], "page": [p]} for p in ("1", "2")]


class _FakeOpener:
    def __init__(self, resp):
        self._resp = resp

    def open(self, req, timeout=None):
        return self._resp


class _EofAdvancesClockResp:
    """Advance the clock past the deadline on EOF."""

    def __init__(self, chunks, clock, advance):
        self._chunks = list(chunks)
        self._clock = clock
        self._advance = advance

    def read1(self, n):
        if self._chunks:
            return self._chunks.pop(0)
        self._clock.advance(self._advance)
        return b""

    read = read1

    def settimeout(self, t):
        pass

    def close(self):
        pass


class _RaisingResp:
    def __init__(self, exc):
        self._exc = exc

    def read1(self, n):
        raise self._exc

    read = read1

    def settimeout(self, t):
        pass

    def close(self):
        pass


class _BudgetSock:
    def __init__(self):
        self.timeout = None
        self.applied = []

    def settimeout(self, t):
        self.timeout = t
        self.applied.append(t)


class _BudgetResp:
    """Each segment takes its scripted time unless the socket timeout expires first. This exposes
    reads that reuse the full timeout.
    """

    def __init__(self, segments, clock):
        self._segments = list(segments)   # (bytes, block_seconds)
        self._clock = clock
        self._sock = _BudgetSock()

        class _Raw:
            def __init__(self, sock):
                self._sock = sock

        class _Fp:
            def __init__(self, raw):
                self.raw = raw

        self.fp = _Fp(_Raw(self._sock))

    def read1(self, n):
        if not self._segments:
            return b""
        data, block = self._segments.pop(0)
        t = self._sock.timeout
        if t is not None and block > t:
            self._clock.advance(t)
            raise socket.timeout("timed out")
        self._clock.advance(block)
        return data

    read = read1

    def close(self):
        pass


class _ClosedAfterBodySock:
    """Setting the timeout on a closed socket raises."""

    def __init__(self):
        self.closed = False

    def settimeout(self, t):
        if self.closed:
            raise OSError(10038, "an operation was attempted on something that is not a socket")


class _FramedResp:
    """Like HTTPResponse, close the stream and socket as soon as the last bytes of a fixed-length
    or chunked response arrive.
    """

    def __init__(self, segments):
        self._segs = list(segments)
        self._sock = _ClosedAfterBodySock()

        class _Raw:
            def __init__(s, sock):
                s._sock = sock

        class _Fp:
            def __init__(s, raw):
                s.raw = raw

        self.fp = _Fp(_Raw(self._sock))

    def _close_body(self):
        self._sock.closed = True
        self.fp = None

    def read1(self, n):
        if not self._segs:
            self._close_body()
            return b""
        seg = self._segs.pop(0)
        if not self._segs:
            self._close_body()
        return seg

    read = read1

    def isclosed(self):
        return self.fp is None

    def close(self):
        pass


def test_constructor_thread_failure_allows_retry(monkeypatch):
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    real_thread = uc.threading.Thread

    def boom(*a, **k):
        raise RuntimeError("thread construction failed")

    monkeypatch.setattr(uc.threading, "Thread", boom)
    with pytest.raises(RuntimeError):
        c.start()
    monkeypatch.setattr(uc.threading, "Thread", real_thread)
    assert c.start() is True
    c.stop()


def test_start_then_raise_reraises_original_but_keeps_ownership(monkeypatch):
    # Propagate the launch error but keep ownership of the running worker until stop().
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch)
    real_start = uc.threading.Thread.start

    def start_then_raise(self):
        real_start(self)
        c._entered.wait(2.0)
        raise RuntimeError("start reported an error after the thread began")

    monkeypatch.setattr(uc.threading.Thread, "start", start_then_raise)
    with pytest.raises(RuntimeError):
        c.start()
    monkeypatch.undo()
    assert c._thread is not None
    assert c.stop() is True


def test_start_raise_before_entry_retains_ownership_and_reports_incomplete(monkeypatch):
    # The OS thread can be running before _run sets its entry flag. It still needs to be joined.
    gate = threading.Event()
    started_os = threading.Event()
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    orig_run = c._run

    def gated_run():
        started_os.set()
        gate.wait(2.0)  # Hold the thread before _run sets its entry flag.
        orig_run()

    monkeypatch.setattr(c, "_run", gated_run)
    real_start = uc.threading.Thread.start

    def start_then_control(self):
        real_start(self)
        started_os.wait(2.0)
        raise KeyboardInterrupt()

    monkeypatch.setattr(uc.threading.Thread, "start", start_then_control)
    with pytest.raises(KeyboardInterrupt):
        c.start()
    monkeypatch.undo()
    assert c._thread is not None
    assert c.stop(timeout=0.1) is False
    gate.set()
    assert c.stop() is True


def test_stop_does_not_join_an_unstarted_thread():
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    # Model the gap between recording a thread and launching it.
    c._thread = uc.threading.Thread(target=lambda: None, daemon=True)
    c._started = True
    c._thread_launched = False
    result = c.stop(timeout=0.1)
    assert result is False


def test_stop_reports_incomplete_for_launched_but_unstarted_thread():
    # During native startup, join() can raise before Python sets _started. An unstarted thread
    # reproduces that error. Neither case proves that shutdown finished.
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=_FakeFetch())
    c._thread = uc.threading.Thread(target=lambda: None, daemon=True)
    c._started = True
    c._thread_launched = True           # start() recorded a launch; the native thread may be bootstrapping
    assert c.stop(timeout=0.0) is False


def test_stop_while_fetch_blocked_reports_incomplete():
    fetch = _FakeFetch(result=[_release("v2.0.1")])
    fetch.gate.clear()
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    c.start()
    assert fetch.entered.wait(2.0)
    assert c.stop(timeout=0.0) is False
    fetch.gate.set()
    c.stop()


def test_post_deadline_eof_is_a_timeout(monkeypatch):
    clock = _Clock(0.0)
    resp = _EofAdvancesClockResp([b"[]"], clock, advance=100.0)   # EOF arrives after the 15s deadline
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(resp))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(15.0, monotonic=clock)
    assert ei.value.error_code == uc.ERR_TIMEOUT


def test_transport_timeout_maps_to_timeout_code(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_RaisingResp(TimeoutError("read timed out"))))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_TIMEOUT


def test_over_cap_item_count_is_rejected(monkeypatch):
    monkeypatch.setattr(uc, "MAX_RELEASE_ITEMS", 3)
    body = b'[{"tag_name":"a"},{"tag_name":"b"},{"tag_name":"c"},{"tag_name":"v9.9.9"}]'
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(body)))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_TOO_LARGE


@pytest.mark.parametrize("kwargs", [
    {"interval_seconds": 0},
    {"interval_seconds": -5},
    {"interval_seconds": float("nan")},
    {"interval_seconds": float("inf")},
    {"manual_cooldown_seconds": float("inf")},
    {"manual_cooldown_seconds": float("nan")},
    {"fetch_deadline_seconds": float("nan")},
    {"fetch_deadline_seconds": 0},
])
def test_constructor_rejects_bad_scheduling_inputs(kwargs):
    with pytest.raises(ValueError):
        uc.UpdateChecker("2.0.1", fetch=_FakeFetch(), **kwargs)


def test_constructor_accepts_zero_cooldown_for_tests():
    c = uc.UpdateChecker("2.0.1", manual_cooldown_seconds=0, fetch=_FakeFetch())
    assert c.snapshot().state == uc.IDLE


@pytest.mark.parametrize("bad_url", [
    "javascript:alert(1)",
    "https://evil.example.com/LxveAce/cyber-controller/releases/tag/v9.9.9",
    "https://github.com/someone-else/other-repo/releases/tag/v9.9.9",
    "http://github.com/LxveAce/cyber-controller/releases/tag/v9.9.9",
])
def test_classify_rejects_untrusted_release_url(bad_url):
    state, tag, url = uc.classify_releases("2.0.1", [_release("v9.9.9", url=bad_url)])
    assert state == uc.AVAILABLE and tag == "v9.9.9"
    assert url == uc.updater.RELEASES_PAGE


def test_classify_accepts_valid_repo_release_url():
    good = "https://github.com/LxveAce/cyber-controller/releases/tag/v9.9.9"
    state, tag, url = uc.classify_releases("2.0.1", [_release("v9.9.9", url=good)])
    assert state == uc.AVAILABLE and url == good


@pytest.mark.parametrize("bad_url", [
    "https://github.com/LxveAce/cyber-controller/issues/1",                              # not a release page
    "https://github.com/LxveAce/cyber-controller/../../other/project/releases/tag/v9",   # dot-segment escape
    "https://github.com:8443/LxveAce/cyber-controller/releases/tag/v9.9.9",              # unexpected port
    "https://user:pass@github.com/LxveAce/cyber-controller/releases/tag/v9.9.9",         # userinfo
])
def test_classify_rejects_non_release_or_spoofed_authority_urls(bad_url):
    state, tag, url = uc.classify_releases("2.0.1", [_release("v9.9.9", url=bad_url)])
    assert state == uc.AVAILABLE
    assert url == uc.updater.RELEASES_PAGE


def test_body_read_budget_is_applied_per_read(monkeypatch):
    clock = _Clock(0.0)
    # After a 14-second read only one second of the 15-second budget remains for the next read.
    resp = _BudgetResp([(b"[", 14.0), (b"]", 10.0)], clock)
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(resp))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(15.0, monotonic=clock)
    assert ei.value.error_code == uc.ERR_TIMEOUT
    assert clock.t <= 16.0
    assert resp._sock.applied[-1] <= 2.0


class _HttpErrorOpener:
    def __init__(self, status, headers):
        self._status, self._headers = status, headers

    def open(self, req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, self._status, "refused", self._headers, None)


@pytest.mark.parametrize("status, headers, expected", [
    (403, {"X-RateLimit-Remaining": "0"}, uc.ERR_RATE_LIMITED),   # primary limit, 60 an hour per address
    (403, {"Retry-After": "60"}, uc.ERR_RATE_LIMITED),            # secondary limit
    (429, {}, uc.ERR_RATE_LIMITED),
    (403, {"X-RateLimit-Remaining": "41"}, uc.ERR_HTTP),          # forbidden for another reason
    (404, {}, uc.ERR_HTTP),
    (500, {}, uc.ERR_HTTP),
])
def test_http_refusals_separate_a_rate_limit_from_other_errors(monkeypatch, status, headers, expected):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _HttpErrorOpener(status, headers))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == expected


def test_a_rate_limited_check_keeps_its_code_in_the_operation_result():
    c = uc.UpdateChecker("2.0.1", fetch=_FakeFetch(error=uc._FetchError(uc.ERR_RATE_LIMITED)))
    try:
        admitted = c.request_operation()
        c.start()
        view = c.wait_operation(admitted.view.runtime_id, admitted.view.operation_id, 5)
        assert view.result.state == uc.OFFLINE
        assert view.result.error_code == uc.ERR_RATE_LIMITED
    finally:
        c.stop()


def test_urlerror_wrapping_timeout_maps_to_timeout_code(monkeypatch):
    class _TimingOutOpener:
        def open(self, req, timeout=None):
            raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(uc.flash_core, "_OPENER", _TimingOutOpener())
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_TIMEOUT


def test_content_length_body_that_closes_the_socket_still_parses(monkeypatch):
    # The last read closes the socket. Setting another timeout could make a complete response
    # look like a network failure.
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FramedResp([b"[]"])))
    assert uc.fetch_releases_bounded(10.0) == []


def test_chunked_multi_segment_body_parses(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER",
                        _FakeOpener(_FramedResp([b'[{"tag_name":', b'"v2.0.1"}]'])))
    out = uc.fetch_releases_bounded(10.0)
    assert out == [{"tag_name": "v2.0.1"}]


def test_empty_body_that_closes_is_a_payload_error_not_a_crash(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FramedResp([])))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_PAYLOAD  # An empty body isn't a release list.


def test_persisted_offset_timestamp_is_normalized_to_utc():
    now = datetime(2026, 9, 6, 20, 0, 0, tzinfo=timezone.utc)
    offset = "2026-09-06T12:00:00-07:00"                 # same instant as 19:00:00Z
    c = uc.UpdateChecker("2.0.1", last_checked_at=offset, fetch=_FakeFetch(), wall_clock=lambda: now)
    assert c.snapshot().checked_at == "2026-09-06T19:00:00+00:00"


def test_persisted_naive_timestamp_is_rejected():
    now = datetime(2026, 9, 6, 20, 0, 0, tzinfo=timezone.utc)
    naive = "2026-09-06T12:00:00"                        # no offset
    c = uc.UpdateChecker("2.0.1", last_checked_at=naive, fetch=_FakeFetch(), wall_clock=lambda: now)
    assert c.snapshot().checked_at is None


def test_bounded_reader_parses_a_small_list(monkeypatch):
    body = b'[{"tag_name": "v2.0.1"}]'
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(body)))
    out = uc.fetch_releases_bounded(10.0)
    assert isinstance(out, list) and out[0]["tag_name"] == "v2.0.1"


def test_bounded_reader_rejects_oversized_body(monkeypatch):
    monkeypatch.setattr(uc, "MAX_JSON_BYTES", 64)
    body = b"[" + b" " * 200 + b"]"
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(body, chunk=32)))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_TOO_LARGE


def test_bounded_reader_enforces_deadline(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(b"[]")))
    ticks = iter([0.0, 100.0, 100.0])
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(15.0, monotonic=lambda: next(ticks))
    assert ei.value.error_code == uc.ERR_TIMEOUT


def test_bounded_reader_rejects_non_list_payload(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(b'{"not": "a list"}')))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_PAYLOAD


def test_bounded_reader_drip_feed_completes(monkeypatch):
    body = b'[{"tag_name": "v2.0.1"}, {"tag_name": "v2.0.0"}]'
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_FakeResp(body, chunk=4)))   # 4 bytes/read
    out = uc.fetch_releases_bounded(10.0)
    assert [r["tag_name"] for r in out] == ["v2.0.1", "v2.0.0"]


def test_worker_control_exit_retires_the_runtime():
    captured: list = []
    fetch = _FakeFetch(error=KeyboardInterrupt())
    c = uc.UpdateChecker("2.0.1", fetch=fetch)
    old_hook = threading.excepthook
    threading.excepthook = lambda args: captured.append(args.exc_value)
    try:
        c.start()
        assert _wait(lambda: c.snapshot().state == uc.ERROR)
        time.sleep(0.05)
    finally:
        threading.excepthook = old_hook
    snap = c.snapshot()
    assert snap.state == uc.ERROR and snap.error_code == uc.ERR_WORKER_EXIT
    assert c.request_check().reason == "closed"
    assert captured and isinstance(captured[0], KeyboardInterrupt)


class _IncompleteResp:
    """Declares more Content-Length than it serves; `length` stays > 0 after EOF (RFC 9112 §6.3)."""

    def __init__(self, body, declared):
        self._body = body
        self._served = False
        self.length = declared
        self._sock = _ClosedAfterBodySock()

        class _Raw:
            def __init__(s, sock):
                s._sock = sock

        class _Fp:
            def __init__(s, raw):
                s.raw = raw

        self.fp = _Fp(_Raw(self._sock))

    def read1(self, n):
        if self._served:
            return b""
        self._served = True
        self.length -= len(self._body)
        self._sock.closed = True
        self.fp = None
        return self._body

    read = read1

    def isclosed(self):
        return self.fp is None

    def close(self):
        pass


def test_incomplete_content_length_body_is_offline(monkeypatch):
    monkeypatch.setattr(uc.flash_core, "_OPENER", _FakeOpener(_IncompleteResp(b"[]", declared=3)))
    with pytest.raises(uc._FetchError) as ei:
        uc.fetch_releases_bounded(10.0)
    assert ei.value.error_code == uc.ERR_OFFLINE


def test_deadline_socket_rebounds_each_read():
    clock = _Clock(0.0)
    events = []

    class _Raw:
        def settimeout(self, t):
            events.append(("settimeout", round(t, 3)))

        def recv_into(self, buf):
            events.append(("recv", round(clock.t, 3)))
            return 0

    proxy = uc._DeadlineSocket(_Raw(), lambda: 15.0 - clock.t)
    proxy.recv_into(bytearray(4))
    clock.advance(14.0)
    proxy.recv_into(bytearray(4))
    timeouts = [t for (k, t) in events if k == "settimeout"]
    assert timeouts[0] == 15.0 and abs(timeouts[1] - 1.0) < 0.01


def test_deadline_socket_raises_when_budget_exhausted():
    clock = _Clock(0.0)

    class _Raw:
        def settimeout(self, t):
            pass

        def recv_into(self, buf):
            return 0

    proxy = uc._DeadlineSocket(_Raw(), lambda: 15.0 - clock.t)
    clock.advance(20.0)
    with pytest.raises(socket.timeout):
        proxy.recv_into(bytearray(4))


def _real_response(raw_bytes):
    import http.client
    s1, s2 = socket.socketpair()
    s2.sendall(raw_bytes)
    s2.close()
    resp = http.client.HTTPResponse(s1, method="GET")
    resp.begin()
    return resp, s1


def test_real_httpresponse_content_length_parses(monkeypatch):
    body = b'[{"tag_name": "v2.0.1"}]'
    raw = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    resp, s1 = _real_response(raw)

    class _Op:
        def open(self, req, timeout=None):
            return resp

    monkeypatch.setattr(uc.flash_core, "_OPENER", _Op())
    try:
        assert uc.fetch_releases_bounded(10.0) == [{"tag_name": "v2.0.1"}]
    finally:
        s1.close()


def test_real_httpresponse_chunked_parses(monkeypatch):
    body = b'[{"tag_name": "v2.0.1"}]'
    chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
    raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked
    resp, s1 = _real_response(raw)

    class _Op:
        def open(self, req, timeout=None):
            return resp

    monkeypatch.setattr(uc.flash_core, "_OPENER", _Op())
    try:
        assert uc.fetch_releases_bounded(10.0) == [{"tag_name": "v2.0.1"}]
    finally:
        s1.close()


@pytest.mark.parametrize("bad", [
    "https://github.com/LxveAce/cyber-controller/releases/%2e%2e/%2e%2e/other/project/releases/tag/v9",
    "https://github.com/LxveAce/cyber-controller/releases/..\\..\\other/project/releases/tag/v9",
    "https://github.com/LxveAce/cyber-controller/releases/%2E%2E/other/releases/tag/v9",
])
def test_classify_rejects_encoded_or_backslash_escapes(bad):
    state, tag, url = uc.classify_releases("2.0.1", [_release("v9.9.9", url=bad)])
    assert state == uc.AVAILABLE
    assert url == uc.updater.RELEASES_PAGE  # Browsers could resolve this outside the repo.


@pytest.mark.parametrize("error", [None, "offline", "timeout", "rate_limited", "http_error",
                                   "too_large", "payload"])
def test_window_and_admission_share_the_same_deadline(error):
    clock = _Clock()
    fetch = _FakeFetch([_release("v3.0.0")], uc._FetchError(error) if error else None)
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch, monotonic=clock)
    assert not c.window(None, None).ready
    try:
        c.start()
        view = c.request_operation().view
        pair = (view.runtime_id, view.operation_id)
        done = c.wait_operation(*pair, timeout=3)
        window = c.window(*pair)
        assert window.ready and window.active is None and window.runtime_id == c.runtime_id
        assert window.selected == window.terminal == done
        assert window.answered == (None if error else done)
        assert c.window("0" * 32, pair[1]).selected is None
        if error in ("offline", "timeout"):
            assert window.retry_seconds == 0
        else:
            assert window.retry_seconds == 60
            clock.advance(59.5)
            assert c.window(*pair).retry_seconds == 1
            assert c.request_operation().outcome.reason == "recent"
            assert fetch.calls == 1
            clock.advance(0.5)
            assert c.window(*pair).retry_seconds == 0
        assert c.request_operation().outcome.reason == "started"
    finally:
        c.stop()
    assert not c.window(*pair).ready


def test_window_selects_only_the_requested_check_after_automatic_checks():
    clock = _Clock()
    fetch = _FakeFetch([_release("v3.0.0")])
    c = uc.UpdateChecker("2.0.1", enabled=False, fetch=fetch, monotonic=clock)
    try:
        c.start()
        first = c.request_operation().view
        pair = (first.runtime_id, first.operation_id)
        done = c.wait_operation(*pair, timeout=3)
        fetch.error = uc._FetchError("timeout")
        fetch.entered.clear()
        fetch.gate.clear()
        c.reset_to_defaults()
        assert fetch.entered.wait(3)
        window = c.window(*pair)
        assert window.selected == done and window.active.operation_id != pair[1]
        fetch.gate.set()
        _wait_state(c, uc.OFFLINE)
        window = c.window(*pair)
        assert window.selected == window.answered == done != window.terminal
        assert c.window("0" * 32, pair[1]).selected is None
        fetch.error = None
        c.reset_to_defaults()
        _wait_state(c, uc.AVAILABLE)
        assert c.window(*pair).selected is None
    finally:
        fetch.gate.set()
        c.stop()
