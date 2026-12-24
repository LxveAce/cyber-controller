"""The table of per-address counts has a size, and both ends of how it forgets hold: a table
filled with locked guessers still lets an address that signed in before sign in again, and an
address that keeps below the lockout and waits to be forgotten gets no more guesses in a day
than one locked address does."""
from __future__ import annotations

import pytest

from src.security import physical_key as pk
from src.security import web_lockout, win_acl

OWNER = "192.168.4.10"
ROTATOR = "10.8.8.8"
DAY = 86400


@pytest.fixture
def clock(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    monkeypatch.setattr(web_lockout, "_MAX_CLIENTS", 4)
    now = [1_700_000_000.0]
    monkeypatch.setattr(pk, "_now", lambda: now[0])
    return now


def lock(address: str) -> None:
    while not web_lockout.status(address)["locked"]:
        web_lockout.record_failure(address)


def test_a_table_of_locked_guessers_still_lets_a_known_address_sign_in(clock):
    web_lockout.record_success(OWNER)
    for n in range(web_lockout._MAX_CLIENTS):
        lock(f"10.0.0.{n + 1}")
    lock("10.0.9.9")            # past the table: the shared count, now locked too

    assert web_lockout.status("10.0.9.10")["locked"] is True
    assert web_lockout.status(OWNER)["locked"] is False


def test_a_known_address_that_guesses_wrong_locks_only_itself(clock):
    web_lockout.record_success(OWNER)
    for n in range(web_lockout._MAX_CLIENTS):
        lock(f"10.0.0.{n + 1}")

    lock(OWNER)

    assert web_lockout.status("10.0.9.9")["locked"] is False


def test_a_quiet_locked_table_and_shared_count_are_forgotten(clock):
    for n in range(web_lockout._MAX_CLIENTS):
        lock(f"10.0.0.{n + 1}")
    lock("10.0.9.9")

    clock[0] += web_lockout._RETAIN_SECS + 1

    assert web_lockout.status("10.0.9.10") == {"failed_attempts": 0, "locked": False,
                                               "remaining_secs": 0}
    web_lockout.record_failure("10.0.9.10")
    assert web_lockout.status("10.0.9.10")["failed_attempts"] == 1


def guesses_of_a_locked_address(clock, seconds: int) -> int:
    """How many guesses one address that keeps guessing makes in *seconds*: every time it is
    not locked, it guesses."""
    end, made = clock[0] + seconds, 0
    while clock[0] < end:
        left = web_lockout.status("10.9.9.9")["remaining_secs"]
        if left:
            clock[0] += left
            continue
        web_lockout.record_failure("10.9.9.9")
        made += 1
    return made


def guesses_kept_below_the_lockout(clock, seconds: int) -> int:
    """How many guesses one address makes in *seconds* by staying one short of the lockout:
    it guesses, fills the rest of the table from other addresses, waits an hour, and has one
    more address fail so that the table makes room by dropping old counts, its own among them."""
    end, made, filler = clock[0] + seconds, 0, 0

    def another() -> None:
        nonlocal filler
        filler += 1
        web_lockout.record_failure(f"10.1.{filler // 250}.{filler % 250 + 1}")
    while clock[0] < end:
        while web_lockout.status(ROTATOR)["failed_attempts"] < pk._LOCKOUT_AFTER - 1:
            web_lockout.record_failure(ROTATOR)
            made += 1
        for _ in range(web_lockout._MAX_CLIENTS - 1):
            another()
        clock[0] += 3600 + 1
        another()
    return made


def test_staying_below_the_lockout_gets_no_more_guesses_than_being_locked(clock, tmp_path):
    locked = guesses_of_a_locked_address(clock, DAY)
    (tmp_path / "web_lockout.json").unlink()

    below = guesses_kept_below_the_lockout(clock, DAY)

    assert below <= locked, f"{below} guesses in a day below the lockout, {locked} locked"
