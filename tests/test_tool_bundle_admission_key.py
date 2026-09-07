"""Windows realpath can return the same destination with or without the extended path prefix.
Both spellings need one reservation key and a lease that works with the captured path. No
tools run.
"""
from __future__ import annotations

import os

import pytest

from src.core import tool_bundle as tb

_BS = chr(92)
_EXT = _BS * 2 + "?" + _BS
_UNC = _EXT + "UNC" + _BS
_DRIVE_PLAIN = "C:" + _BS + "fixture" + _BS + "destination"
_DRIVE_EXT = _EXT + _DRIVE_PLAIN
_UNC_PLAIN = _BS * 2 + "fixture.invalid" + _BS + "share" + _BS + "destination"
_UNC_EXT = _UNC + "fixture.invalid" + _BS + "share" + _BS + "destination"
_PAIRS = [(_DRIVE_PLAIN, _DRIVE_EXT), (_UNC_PLAIN, _UNC_EXT)]
_IDS = ["drive", "unc"]
_win_only = pytest.mark.skipif(os.name != "nt", reason="the extended-length prefix is a Windows path form")


def _pin_resolver(monkeypatch, *literals):
    """Preserve literal spellings independently of the host filesystem."""
    real = os.path.realpath
    keep = set(literals)
    monkeypatch.setattr(os.path, "realpath", lambda p: str(p) if str(p) in keep else real(p))


@_win_only
@pytest.mark.parametrize("plain,extended", _PAIRS, ids=_IDS)
def test_equivalent_spelling_is_one_key_and_one_reservation(monkeypatch, plain, extended):
    _pin_resolver(monkeypatch, plain, extended)
    assert tb.canonical_dest(plain) == tb.canonical_dest(extended)
    first = tb.acquire_destination(plain)
    try:
        with pytest.raises(tb.DestinationBusy):
            tb.acquire_destination(extended)
    finally:
        tb.release_destination(first)


@_win_only
@pytest.mark.parametrize("plain,extended", _PAIRS, ids=_IDS)
def test_extended_spelling_lease_is_borrowable_via_its_path(monkeypatch, plain, extended):
    _pin_resolver(monkeypatch, plain, extended)
    lease = tb.acquire_destination(extended)
    try:
        with tb._admission(lease.path, lease) as borrowed:
            assert borrowed is lease
    finally:
        tb.release_destination(lease)


def test_key_and_captured_path_never_diverge_under_a_changing_resolver(monkeypatch):
    # Resolve once. A second lookup could give the key and the operation different destinations.
    alias = "C:" + _BS + "fixture" + _BS + "alias"
    a = "C:" + _BS + "fixture" + _BS + "a"
    b = "C:" + _BS + "fixture" + _BS + "b"
    real = os.path.realpath
    seen = {"n": 0}

    def resolve(p):
        if str(p) == alias:
            seen["n"] += 1
            return a if seen["n"] == 1 else b
        if str(p) in (a, b):
            return str(p)
        return real(p)

    monkeypatch.setattr(os.path, "realpath", resolve)
    lease = tb.acquire_destination(alias)
    try:
        assert seen["n"] == 1, "acquire resolved the alias more than once"
        assert tb.canonical_dest(lease.path) == lease.dest
        with pytest.raises(tb.DestinationBusy):
            tb.acquire_destination(lease.path)
    finally:
        tb.release_destination(lease)


@_win_only
def test_real_extended_local_path_borrows_its_lease(tmp_path):
    plain = str(tmp_path / "destination")
    extended = _EXT + plain
    lease = tb.acquire_destination(extended)
    try:
        with tb._admission(lease.path, lease) as borrowed:
            assert borrowed is lease
    finally:
        tb.release_destination(lease)


def test_distinct_destinations_stay_separate_with_deferred_and_stale_release(tmp_path):
    a = tb.acquire_destination(str(tmp_path / "a"))
    b = tb.acquire_destination(str(tmp_path / "b"))
    try:
        assert a.path != b.path
        with tb.borrow_destination(a):
            assert tb.release_destination(a) is False
            with pytest.raises(tb.DestinationBusy):
                tb.acquire_destination(a.path)
        again = tb.acquire_destination(a.path)
        assert tb.release_destination(a) is False
        assert tb.release_destination(again) is True
    finally:
        tb.release_destination(a)
        tb.release_destination(b)
