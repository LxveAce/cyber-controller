"""STOP ALL ends the receiver work asked for before it was pressed, and leaves what was asked for
after it, however late its own threads come to the services. End and close still end all of it."""
from __future__ import annotations

from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("flask")

from src.core.sdr import calibration, discovery, service
from src.core.sdr.owner import ReceiverOwner
from src.core.stop_order import StopOrder
from src.ui.web.field_wiring import FieldContext
from tests.test_sdr_api import STICK, radio  # noqa: F401
from tests.test_sdr_jobs import context as decoding  # noqa: F401
from tests.test_sdr_listen import radio as listening  # noqa: F401
from tests.test_stop_all_app_work import WAIT, context, settle
from tests.test_stop_all_refuses_a_receiver_start import LISTEN, RECEIVER, STARTS, web  # noqa: F401

OTHER = "rtlsdr:index7"


@pytest.fixture
def late(monkeypatch):
    """The threads of STOP ALL reach the services only once the test sets this."""
    go, cancel_one = Event(), FieldContext._cancel_one

    def held(name, cancel):
        assert go.wait(2 * WAIT)
        cancel_one(name, cancel)

    monkeypatch.setattr(FieldContext, "_cancel_one", staticmethod(held))
    try:
        yield go
    finally:
        go.set()


@pytest.fixture
def desk():
    owner = ReceiverOwner()
    return owner, context(receiver_owner=owner)


def test_the_owner_ends_the_claims_a_press_overtook():
    owner, order = ReceiverOwner(), StopOrder()
    older = owner.claim(STICK.id, "older", stopped=order.admit())
    order.ask()
    newer = owner.claim(OTHER, "newer", stopped=order.admit())
    owner.cancel_overtaken()
    assert older.cancel.is_set() and not newer.cancel.is_set()

    order.ask()
    owner.cancel_overtaken()
    assert newer.cancel.is_set()


def test_a_claim_made_for_no_request_is_ended_every_time():
    owner = ReceiverOwner()
    for job in ("first", "second"):
        claim = owner.claim(STICK.id, job)
        owner.cancel_overtaken()
        assert claim.cancel.is_set()
        owner.release(claim)


def test_a_sharing_claim_keeps_the_place_of_its_job():
    owner, order = ReceiverOwner(), StopOrder()
    first = owner.claim(STICK.id, "job", stopped=order.admit())
    order.ask()
    second = owner.claim(STICK.id, "job", share=True, stopped=order.admit())
    assert second.overtaken() and second.cancel is first.cancel
    owner.cancel_overtaken()
    assert second.cancel.is_set()


@pytest.mark.parametrize("ending", ["cancel_all", "close"])
def test_the_owner_still_ends_every_claim(ending):
    owner, order = ReceiverOwner(), StopOrder()
    claims = [owner.claim(STICK.id, "asked", stopped=order.admit()), owner.claim(OTHER, "unasked")]
    getattr(owner, ending)()
    assert all(claim.cancel.is_set() for claim in claims)


def test_a_late_stop_leaves_the_claim_made_after_the_press(desk, late):
    owner, ctx = desk
    older = owner.claim(STICK.id, "older", stopped=ctx.admit())
    ctx.ask_to_stop()
    newer = owner.claim(OTHER, "newer", stopped=ctx.admit())
    late.set()
    settle(ctx)
    assert older.cancel.is_set() and not newer.cancel.is_set()


def test_a_late_stop_still_ends_what_a_later_press_overtook(desk, late):
    owner, ctx = desk
    ctx.ask_to_stop()
    claim = owner.claim(STICK.id, "between", stopped=ctx.admit())
    ctx.ask_to_stop()
    late.set()
    settle(ctx)
    assert claim.cancel.is_set()


@pytest.mark.parametrize("ending", ["stop_all", "close_all"])
def test_end_and_close_reach_a_claim_made_after_the_press(desk, ending):
    owner, ctx = desk
    ctx.ask_to_stop()
    settle(ctx)
    claim = owner.claim(STICK.id, "after", stopped=ctx.admit())
    getattr(ctx, ending)()
    assert claim.cancel.is_set()


def joined(session):
    """Count the waits for the thread of *session*."""
    thread = session.thread
    session.thread = SimpleNamespace(join=Mock(side_effect=thread.join), is_alive=thread.is_alive)
    return session.thread.join


def test_listening_ends_and_waits_for_each_session_at_the_press_that_overtook_it(
        listening):  # noqa: F811
    listen, _, owner = listening
    order = StopOrder()
    older = listen.start(STICK.id, 100_000_000, "wfm", 0, "auto", stopped=order.admit())
    order.ask()
    newer = listen.start(OTHER, 101_000_000, "wfm", 0, "auto", stopped=order.admit())
    sessions = dict(listen._sessions)
    waits = {job: joined(session) for job, session in sessions.items()}

    listen.cancel_overtaken()

    waits[older].assert_called_once()
    waits[newer].assert_not_called()
    assert not sessions[older].thread.is_alive() and owner.owner_of(STICK.id) is None
    assert not listen.snapshot(newer).cancelled and owner.owner_of(OTHER) == newer

    order.ask()
    listen.cancel_overtaken()
    waits[newer].assert_called_once()
    assert listen.snapshot(newer).cancelled and owner.owner_of(OTHER) is None


def test_listening_cancel_all_ends_the_sessions_on_either_side(listening):  # noqa: F811
    listen, _, owner = listening
    order = StopOrder()
    jobs = [listen.start(STICK.id, 100_000_000, "wfm", 0, "auto", stopped=order.admit())]
    order.ask()
    jobs.append(listen.start(OTHER, 101_000_000, "wfm", 0, "auto", stopped=order.admit()))
    listen.cancel_all()
    assert all(listen.snapshot(job).cancelled for job in jobs) and not owner.leases()


def decoders(context, monkeypatch):
    """The decoder service with a job on either side of a press, and the order of presses."""
    monkeypatch.setattr(discovery, "list_receivers",
                        lambda: [replace(STICK, id=key) for key in (STICK.id, OTHER)])
    context.work_dispatch = Mock()
    sdr, order = service.build(context), StopOrder()
    older = sdr.start("rtl_433", STICK.id, {}, stopped=order.admit()).id
    order.ask()
    newer = sdr.start("rtl_433", OTHER, {}, stopped=order.admit()).id
    return sdr, order, older, newer


def test_decoders_stop_each_job_at_the_press_that_overtook_it(decoding, monkeypatch):  # noqa: F811
    sdr, order, older, newer = decoders(decoding, monkeypatch)
    sdr.cancel_overtaken()
    assert (sdr.job(older).state, sdr.job(newer).state) == ("stopping", "starting")
    assert not sdr._claims[newer].cancel.is_set()

    order.ask()
    sdr.cancel_overtaken()
    assert sdr.job(newer).state == "stopping" and sdr._claims[newer].cancel.is_set()


def test_decoders_cancel_all_stops_the_jobs_on_either_side(decoding, monkeypatch):  # noqa: F811
    sdr, _, *jobs = decoders(decoding, monkeypatch)
    sdr.cancel_all()
    assert [sdr.job(job).state for job in jobs] == ["stopping", "stopping"]
    assert all(sdr._claims[job].cancel.is_set() for job in jobs)


@pytest.fixture
def pressed(web, late):  # noqa: F811
    """The older radio pages right after STOP ALL, before any service heard of it. ``arrive``
    lets the services hear of it and waits until each did."""
    assert web.ctx.service("listen") and web.ctx.service("sdr")
    web.ctx.ask_to_stop()

    def arrive():
        late.set()
        settle(web.ctx)

    web.arrive = arrive
    return web


def test_a_session_started_after_the_press_plays_until_the_next_one(pressed):
    begun = pressed.client.post(LISTEN, json=STARTS["listening session"][1])
    assert begun.status_code == 200, begun.json
    pressed.ran.get(timeout=WAIT)
    pressed.arrive()
    session = pressed.ctx.service("listen").snapshot(begun.json["id"])
    assert not session.cancelled and not session.ended
    assert pressed.owner.owner_of(STICK.id) == begun.json["id"]

    pressed.ctx.ask_to_stop()
    pressed.arrive()
    assert pressed.ctx.service("listen").snapshot(begun.json["id"]).ended


@pytest.mark.parametrize("path,module,name", [("check", discovery, "check"),
                                             ("calibrate", calibration, "measure")])
def test_a_receiver_check_sent_after_the_press_gives_its_report(
        pressed, monkeypatch, path, module, name):
    look = getattr(module, name)

    def during(*args, **kwargs):
        pressed.arrive()
        return look(*args, **kwargs)

    monkeypatch.setattr(module, name, during)
    answer = pressed.client.post(f"{RECEIVER}/{path}")
    assert answer.status_code == 200, answer.json
    assert answer.json["detail"] == "Stable."


def test_a_decoder_started_after_the_press_runs_until_the_next_one(pressed):
    path, body, program = STARTS["sensor decoder"]
    begun = pressed.client.post(path, json=body)
    assert begun.status_code == 202, begun.json
    assert pressed.ran.get(timeout=WAIT) == program
    job = f"{path}/{begun.json['id']}"
    pressed.arrive()
    assert pressed.client.get(job).json["state"] == "starting"

    pressed.ctx.ask_to_stop()
    pressed.arrive()
    assert pressed.client.get(job).json["state"] == "stopping"


def test_a_second_press_tells_the_owner_while_its_first_stop_is_still_at_work(desk, monkeypatch):
    owner, ctx = desk
    looked, go, told, cancel_one = Event(), Event(), [], FieldContext._cancel_one

    def slow(name, cancel):
        cancel_one(name, cancel)
        told.append(name)
        looked.set()
        assert go.wait(2 * WAIT)

    monkeypatch.setattr(FieldContext, "_cancel_one", staticmethod(slow))
    try:
        ctx.ask_to_stop()
        assert looked.wait(WAIT)
        claim = owner.claim(STICK.id, "between", stopped=ctx.admit())
        ctx.ask_to_stop()
        assert claim.cancel.wait(WAIT)
    finally:
        go.set()
    settle(ctx)
    assert told == ["receiver_owner"] * 2
