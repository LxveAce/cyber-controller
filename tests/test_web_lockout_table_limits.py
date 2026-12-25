"""Every address that has not signed in before shares one count of failed sign-ins, so a guesser
on any number of addresses gets one address's allowance. An address that signed in before, and
this computer, keep counts of their own and are never refused for the guesser."""
from __future__ import annotations

import ipaddress

import pytest

from src.security import physical_key as pk
from src.security import web_lockout, win_acl

OWNER = "192.168.4.10"
DAY = 86400


@pytest.fixture
def clock(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    now = [1_700_000_000.0]
    monkeypatch.setattr(pk, "_now", lambda: now[0])
    return now


def strangers():
    """A new address on every call, none of which signed in."""
    for n in range(1, 2 ** 24):
        yield str(ipaddress.IPv4Address(0x0A000000 + n))


def lock(address: str) -> None:
    while not web_lockout.status(address)["locked"]:
        web_lockout.take_attempt(address)


def test_failures_from_different_new_addresses_add_up(clock):
    fresh = strangers()
    for _ in range(pk._LOCKOUT_AFTER):
        assert web_lockout.take_attempt(next(fresh))["locked"] is False

    assert web_lockout.status(next(fresh))["locked"] is True


def test_a_guesser_on_every_address_gets_one_allowance_a_day(clock):
    fresh, made, end = strangers(), 0, clock[0] + DAY
    while clock[0] < end:
        taken = web_lockout.take_attempt(next(fresh))
        if taken["locked"]:
            clock[0] += taken["remaining_secs"]
        else:
            made += 1

    # One address that keeps guessing gets five, then one at the end of each cooldown,
    # which doubles from 30 seconds to an hour: 5 + 7 + 22 in a day.
    assert made <= 34


def test_a_known_address_signs_in_while_the_shared_count_is_locked(clock):
    web_lockout.record_success(OWNER)
    lock("10.0.0.1")

    assert web_lockout.status("10.0.0.2")["locked"] is True
    assert web_lockout.status(OWNER)["locked"] is False
    assert web_lockout.take_attempt(OWNER)["locked"] is False


@pytest.mark.parametrize("here", ["127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"])
def test_this_computer_signs_in_while_the_shared_count_is_locked(clock, here):
    lock("10.0.0.1")

    assert web_lockout.status(here)["locked"] is False


def test_this_computer_has_one_count_of_its_own(clock):
    lock("127.0.0.1")

    assert web_lockout.status("::1")["locked"] is True
    assert web_lockout.status("10.0.0.1")["locked"] is False


def test_a_known_address_that_guesses_wrong_locks_only_itself(clock):
    web_lockout.record_success(OWNER)
    lock(OWNER)

    assert web_lockout.status("10.0.0.1")["locked"] is False


def test_an_ipv6_network_that_signed_in_is_known_across_its_addresses(clock):
    web_lockout.record_success("2001:db8:1:2::1")
    lock("2001:db8:9::1")

    assert web_lockout.status("2001:db8:1:2::ffff")["locked"] is False
    assert web_lockout.status("2001:db8:1:3::1")["locked"] is True


def test_only_the_last_known_addresses_are_kept(clock, monkeypatch):
    monkeypatch.setattr(web_lockout, "_MAX_KNOWN", 2)
    for address in ("10.1.0.1", "10.1.0.2", "10.1.0.3"):
        web_lockout.record_success(address)
    lock("10.0.0.1")

    assert web_lockout.status("10.1.0.1")["locked"] is True
    assert web_lockout.status("10.1.0.3")["locked"] is False


def test_a_right_answer_from_a_new_address_gives_its_attempt_back(clock):
    for _ in range(pk._LOCKOUT_AFTER - 1):
        web_lockout.take_attempt("10.0.0.1")

    web_lockout.take_attempt("10.0.0.2")
    web_lockout.record_success("10.0.0.2")

    assert web_lockout.status("10.0.0.3")["failed_attempts"] == pk._LOCKOUT_AFTER - 1


def test_a_quiet_shared_count_is_forgotten_after_a_day(clock):
    lock("10.0.0.1")

    clock[0] += web_lockout._RETAIN_SECS - 1
    assert web_lockout.status("10.0.0.2")["failed_attempts"] == pk._LOCKOUT_AFTER
    clock[0] += 2

    assert web_lockout.status("10.0.0.2") == {"failed_attempts": 0, "locked": False,
                                              "remaining_secs": 0, "shared": True}
