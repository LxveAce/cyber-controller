"""A02 + R05: CPU utilisation is served from ONE dedicated sampler's cache (no cold-thread false 0), with
generation + launch-guard so stale reads start at most one replacement, a failed seed stays stale (not a
fabricated fresh 0), and freshness advances only after a successful sample."""

from __future__ import annotations

import threading
import time

import pytest

from src.core import health_monitor as hm

# Set by the teardown reaper to release a sampler parked in a fake blocking sample (below), so a
# superseded daemon wakes, sees the newer generation and exits instead of leaking into later tests.
_SAMPLER_PARK = threading.Event()


@pytest.fixture(autouse=True)
def _reap_cpu_samplers(monkeypatch):
    """Each test forces a fresh module-global ``cpu-sampler`` daemon (``_reset_sampler`` + a read)
    but nothing stopped it, so real-psutil samplers leaked into later, unrelated tests. When an
    earlier module already primed the real sampler, the leaked daemons inherit its generation and
    never exit; five were live in the Windows CI ``test_tool_bundle`` run when a worker GC-d inside
    native PBKDF2 and the process took a fatal 0x80000003 (the 30 s fake park is only the
    accumulation window). Depends on ``monkeypatch`` so it tears down BEFORE real ``psutil`` is
    restored: it supersedes the generation, wakes any parked sampler and joins it, so the woken
    daemon exits through the still-fake fast path."""
    _SAMPLER_PARK.clear()
    yield
    with hm._cpu_lock:
        hm._cpu_gen += 1              # supersede any running sampler
    _SAMPLER_PARK.set()              # release a parked sampler so it re-checks the generation
    for t in list(threading.enumerate()):
        if t.name == "cpu-sampler":
            t.join(timeout=5.0)


def _reset_sampler(monkeypatch):
    # A generation past every sampler started before this test, which may still be measuring
    # the machine: one whose generation the test gave again wrote its measure into the cache.
    # A generation is never given twice, so it is not put back afterwards.
    with hm._cpu_lock:
        hm._cpu_gen += 1
    monkeypatch.setattr(hm, "_cpu_value", 0.0, raising=False)
    monkeypatch.setattr(hm, "_cpu_ts", 0.0, raising=False)
    monkeypatch.setattr(hm, "_cpu_launching", False, raising=False)


def _slow_cpu(value=37.0):
    def fake(interval=None):
        if interval and interval >= 2:
            _SAMPLER_PARK.wait(30)   # interruptible park; teardown wakes it to reap the daemon
        return value
    return fake


def _counting_threads(starts):
    real = hm.threading.Thread

    def counting(*args, **kwargs):
        if kwargs.get("name") == "cpu-sampler":
            starts["n"] += 1
        return real(*args, **kwargs)
    return counting


def test_reader_never_samples_psutil_itself(monkeypatch):
    _reset_sampler(monkeypatch)
    caller_threads: set[str] = set()

    def fake_cpu_percent(interval=None):
        caller_threads.add(threading.current_thread().name)
        if interval and interval >= 2:
            _SAMPLER_PARK.wait(30)
        return 37.0

    monkeypatch.setattr(hm.psutil, "cpu_percent", fake_cpu_percent)
    assert hm._cpu_percent_nonblocking() == 37.0   # first read seeds on THIS thread + launches the sampler

    results: list[float] = []

    def worker():
        results.append(hm._cpu_percent_nonblocking())

    t = threading.Thread(target=worker, name="reader-xyz")
    t.start()
    t.join()
    assert results == [37.0]
    assert "reader-xyz" not in caller_threads   # the reader thread never sampled psutil


def test_repeated_stale_reads_start_only_one_replacement(monkeypatch):
    _reset_sampler(monkeypatch)
    starts = {"n": 0}
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu())
    monkeypatch.setattr(hm.threading, "Thread", _counting_threads(starts))
    # simulate a dead sampler: a stale timestamp, nothing launching
    monkeypatch.setattr(hm, "_cpu_ts", time.monotonic() - hm._CPU_STALE_SECONDS - 5, raising=False)
    for _ in range(5):
        value, stale = hm._cpu_sample()
        assert stale is True            # the old value is surfaced stale on every read
    assert starts["n"] == 1             # ...but only ONE replacement worker was launched


def test_failed_seed_stays_stale_not_fresh_zero(monkeypatch):
    _reset_sampler(monkeypatch)

    def failing(interval=None):
        raise RuntimeError("psutil unavailable")

    monkeypatch.setattr(hm.psutil, "cpu_percent", failing)
    value, stale = hm._cpu_sample()
    assert value == 0.0 and stale is True   # a failed sampler is stale/unavailable, not a fresh 0%


def test_first_read_gives_an_immediate_value(monkeypatch):
    _reset_sampler(monkeypatch)
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu(55.0))
    value, stale = hm._cpu_sample()
    assert value == 55.0 and stale is False   # first-start seed gives a real, fresh value


def test_health_dict_exposes_cpu_stale(monkeypatch):
    _reset_sampler(monkeypatch)
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu(20.0))
    h = hm.HealthMonitor.get_system_health()
    assert "cpu_stale" in h and h["cpu_stale"] is False
