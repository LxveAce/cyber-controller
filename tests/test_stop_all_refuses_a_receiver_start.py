"""A receiver, a listener or a recording asked for before STOP ALL does not begin after it."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from src.core.sdr import owner as receivers
from tests.test_sdr_api import STICK
from tests.test_stop_all_app_work import WAIT, context, settle


def sentence(what):
    return f"STOP ALL was pressed before this {what} could start. It was not started and sent nothing."


def press(ctx):
    ctx.ask_to_stop()
    settle(ctx)


@pytest.fixture
def desk():
    owner = receivers.ReceiverOwner()
    return owner, context(receiver_owner=owner)


def test_a_claim_asked_for_before_stop_all_is_refused(desk):
    owner, ctx = desk
    before = ctx.admit()
    press(ctx)
    with pytest.raises(receivers.Overtaken) as refused:
        owner.claim(STICK.id, "late", stopped=before, what="receiver check")
    assert str(refused.value) == sentence("receiver check")
    assert not owner.leases() and owner.owner_of(STICK.id) is None

    claim = owner.claim(STICK.id, "after", stopped=ctx.admit())
    with pytest.raises(receivers.Overtaken):
        owner.claim(STICK.id, "late", stopped=before)
    with pytest.raises(receivers.Busy, match="in use"):
        owner.claim(STICK.id, "another", stopped=ctx.admit())
    owner.claim("hackrf:1", "unasked")
    press(ctx)
    assert claim.cancel.is_set()

    owner.close()
    with pytest.raises(receivers.Busy, match="closed"):
        owner.claim("other:1", "late", stopped=before)


@pytest.mark.parametrize("let_in", [False, True])
def test_a_press_never_waits_for_a_claim_and_one_of_them_sees_the_other(desk, let_in):
    owner, ctx = desk
    admission = ctx.admit()
    asked, go = Event(), Event()

    def stopped():
        early = admission()
        asked.set()
        assert go.wait(WAIT)
        return early if let_in else admission()

    with ThreadPoolExecutor(2) as pool:
        claim = pool.submit(owner.claim, STICK.id, "job", stopped=stopped)
        try:
            assert asked.wait(WAIT)
            pool.submit(ctx.ask_to_stop).result(WAIT)
            stop, = ctx._stopping["receiver_owner"]
            assert stop.name == "stop-receiver_owner" and stop.is_alive()
        finally:
            go.set()
        if let_in:
            held = claim.result(WAIT)
            settle(ctx)
            assert held.cancel.is_set()
        else:
            with pytest.raises(receivers.Overtaken):
                claim.result(WAIT)
            settle(ctx)
            assert not owner.leases()
