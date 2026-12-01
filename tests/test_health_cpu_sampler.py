"""Readers share one sampler because the first psutil reading on a new thread can be a false zero.
Only a successful sample counts as fresh.
"""

from __future__ import annotations

import threading
import time

import pytest

from src.core import health_monitor as hm

_SAMPLER_PARK = threading.Event()


@pytest.fixture(autouse=True)
def _reap_cpu_samplers(monkeypatch):
    """Depend on monkeypatch so parked samplers wake and exit before teardown restores the real
    psutil. Otherwise they can keep running in later tests.
    """
    _SAMPLER_PARK.clear()
    yield
    with hm._cpu_lock:
        hm._cpu_gen += 1
    _SAMPLER_PARK.set()
    for t in list(threading.enumerate()):
        if t.name == "cpu-sampler":
            t.join(timeout=5.0)


def _reset_sampler(monkeypatch):
    # Never restore an earlier generation. A sampler still measuring CPU usage could write its
    # result into this test's cache.
    with hm._cpu_lock:
        hm._cpu_gen += 1
    monkeypatch.setattr(hm, "_cpu_value", 0.0, raising=False)
    monkeypatch.setattr(hm, "_cpu_ts", 0.0, raising=False)
    monkeypatch.setattr(hm, "_cpu_launching", False, raising=False)


def _slow_cpu(value=37.0):
    def fake(interval=None):
        if interval and interval >= 2:
            _SAMPLER_PARK.wait(30)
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
    # The first read seeds the cache on the calling thread.
    assert hm._cpu_percent_nonblocking() == 37.0

    results: list[float] = []

    def worker():
        results.append(hm._cpu_percent_nonblocking())

    t = threading.Thread(target=worker, name="reader-xyz")
    t.start()
    t.join()
    assert results == [37.0]
    assert "reader-xyz" not in caller_threads


def test_repeated_stale_reads_start_only_one_replacement(monkeypatch):
    _reset_sampler(monkeypatch)
    starts = {"n": 0}
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu())
    monkeypatch.setattr(hm.threading, "Thread", _counting_threads(starts))
    monkeypatch.setattr(hm, "_cpu_ts", time.monotonic() - hm._CPU_STALE_SECONDS - 5, raising=False)
    for _ in range(5):
        value, stale = hm._cpu_sample()
        assert stale is True
    assert starts["n"] == 1


def test_failed_seed_stays_stale_not_fresh_zero(monkeypatch):
    _reset_sampler(monkeypatch)

    def failing(interval=None):
        raise RuntimeError("psutil unavailable")

    monkeypatch.setattr(hm.psutil, "cpu_percent", failing)
    value, stale = hm._cpu_sample()
    assert value == 0.0 and stale is True


def test_first_read_gives_an_immediate_value(monkeypatch):
    _reset_sampler(monkeypatch)
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu(55.0))
    value, stale = hm._cpu_sample()
    assert value == 55.0 and stale is False


def test_health_dict_exposes_cpu_stale(monkeypatch):
    _reset_sampler(monkeypatch)
    monkeypatch.setattr(hm.psutil, "cpu_percent", _slow_cpu(20.0))
    h = hm.HealthMonitor.get_system_health()
    assert "cpu_stale" in h and h["cpu_stale"] is False
