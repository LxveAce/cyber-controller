"""The feed carries what a board said from a reader's thread to everything that listens. What a
board says of itself is handled on that thread. The rest waits in a bounded mailbox, so a slow
listener loses counted records and never holds a reader.

No test here sleeps. A handler that must be slow waits on an event the test sets.
"""
from __future__ import annotations

import dataclasses
import logging
import sys
import threading
import time
import weakref
from typing import Annotated

import pytest

from src.core.observe import feed as feed_module
from src.core.observe.feed import (
    AtClose,
    EventFeed,
    HandlerState,
    Heard,
    Link,
)
from src.protocols.events import (
    ApListed,
    ApSeen,
    BleReport,
    BleSeen,
    BoardSaid,
    ClientSeen,
    Event,
    Length,
    LineKind,
    Mac,
    ReportForm,
    RfidSeen,
    Sighting,
    TextLine,
    record,
)

#: Longer than anything here takes unless it is broken. Nothing waits this long when it works.
PATIENCE = 10.0


@record
class Ready(BoardSaid):
    """Something a board says of itself. No such record is declared outside the tests yet."""

    word: Annotated[str, Length(0, 32)]


@record
class Halted(BoardSaid):
    word: Annotated[str, Length(0, 32)]


def heard(session: int, seq: int) -> Heard:
    return Heard(session=session, seq=seq, port="PORT_A", firmware="marauder", link=Link.WIRED,
                 at=float(seq), wall=1000.0 + seq)


def seen() -> ApSeen:
    return ApSeen(address=Mac("AA:BB:CC:DD:EE:FF"), name="Secret Net", channel=6, rssi=-42,
                  auth="WPA2", band="", run=None, number=None)


def line() -> TextLine:
    return TextLine(text="Secret words", kind=LineKind.INFO)


def ready() -> Ready:
    return Ready(word="Secret state")


class Held:
    """A handler that stays inside its first call until the test frees it."""

    def __init__(self, error: Exception | None = None) -> None:
        self.entered = threading.Event()
        self.free = threading.Event()
        self.got: list[int] = []
        #: The line of each call, for a handler registered to be given it.
        self.lines: list[str | None] = []
        self.error = error

    def __call__(self, event: Event, heard: Heard, *line: str | None) -> None:
        self.got.append(heard.seq)
        self.lines.extend(line)
        self.entered.set()
        assert self.free.wait(PATIENCE), "the test never freed its handler"
        if self.error is not None:
            raise self.error


def nothing(event: Event, heard: Heard) -> None:
    pass


def state(**given) -> HandlerState:
    """A state with every count at nought but for what the test gives."""
    values = dict(waiting=0, waiting_bytes=0, dropped=0, raw_dropped=0, late=0, lost=0,
                  calls=0, failed=0, in_flight=0, slowest_ms=0.0, raw=False)
    return HandlerState(**{**values, **given})


def weighed(event: Event, raw: str | None = None) -> int:
    """The bytes a mailbox counts for one waiting record, with *raw* when its handler takes
    the line. A feed of its own says it, behind a call the test holds."""
    feed, slow = EventFeed(), Held()
    feed.open(1)
    box = feed.on(slow, name="scale", queue=2, at_close=AtClose.DROP, raw=raw is not None)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)
    feed.publish(event, heard(1, 2), raw or "")
    counted = box.state().waiting_bytes
    slow.free.set()
    assert feed.shutdown(deadline_s=1.0).wait(PATIENCE)
    return counted


def counts(listening) -> dict:
    """What a listening counts, without the time its slowest call took."""
    return {**dataclasses.asdict(listening.state()), "slowest_ms": 0.0}


@pytest.fixture
def feed():
    made = EventFeed()
    made.open(1)
    yield made
    assert made.shutdown(deadline_s=1.0).wait(PATIENCE), "a mailbox's thread outlived its test"


@pytest.fixture
def held(feed):
    """Makes handlers the test holds. Each is freed before the feed is shut down."""
    made: list[Held] = []

    def make(error: Exception | None = None) -> Held:
        made.append(Held(error))
        return made[-1]

    yield make
    for handler in made:
        handler.free.set()


@pytest.mark.parametrize("types", [(Event,), (Sighting,), (ApSeen,), (TextLine,), (object,), ()],
                         ids=["Event", "Sighting", "ApSeen", "TextLine", "object", "no types"])
def test_only_what_a_board_says_of_itself_is_handled_on_a_readers_thread(feed, types):
    with pytest.raises(ValueError, match="BoardSaid"):
        feed.on(nothing, *types, name="inline")

    assert feed.handlers() == ()


@pytest.mark.parametrize("types", [(Ready, ApSeen), (Ready, "Halted"), (Ready, None)],
                         ids=["a sighting among them", "a name", "None"])
def test_every_class_an_inline_handler_names_is_under_board_said(feed, types):
    with pytest.raises(ValueError, match="BoardSaid"):
        feed.on(nothing, *types, name="inline")


@pytest.mark.parametrize("queue", [0, 2])
def test_calls_count_dispatches_even_before_the_handler_returns(feed, held, queue):
    gate = held()
    listening = feed.on(gate, Ready, name="counted", queue=queue,
                        at_close=AtClose.DRAIN if queue else None)
    assert listening.state().calls == 0
    reader = threading.Thread(target=feed.publish, args=(ready(), heard(1, 1), ""))
    reader.start()
    try:
        assert gate.entered.wait(PATIENCE)
        assert listening.state().calls == 1
        closing = listening.close(0)
        assert closing.in_flight == 1 and listening.state().calls == 1
    finally:
        gate.free.set()
        reader.join(PATIENCE)
    assert closing.wait(PATIENCE)
    feed.publish(ready(), heard(1, 2), "")
    assert listening.state().calls == 1


def test_a_board_said_class_made_here_is_handled_inline(feed):
    got = []
    listening = feed.on(lambda event, heard: got.append((event, heard, threading.get_ident())),
                        Ready, name="said")
    said = ready()

    feed.publish(said, heard(1, 1), "the line")

    assert got == [(said, heard(1, 1), threading.get_ident())]
    assert listening.name == "said"
    assert listening.state() == dataclasses.replace(
        state(name="said", queue=0, at_close=None, calls=1), slowest_ms=listening.state().slowest_ms)


def test_a_sighting_never_reaches_an_inline_handler(feed):
    got = []
    feed.on(lambda event, heard: got.append(event), Ready, name="said")

    feed.publish(seen(), heard(1, 1), "")
    feed.publish(line(), heard(1, 2), "")
    feed.publish(Halted(word="other"), heard(1, 3), "")

    assert got == []


def test_a_mailbox_says_what_becomes_of_it_at_close(feed):
    with pytest.raises(ValueError, match="at_close"):
        feed.on(nothing, ApSeen, name="box", queue=4)
    with pytest.raises(ValueError, match="at_close"):
        feed.on(nothing, Ready, name="said", at_close=AtClose.DROP)
    with pytest.raises(ValueError, match="at_close"):
        feed.on(nothing, name="box", queue=4, at_close="drop")

    assert feed.handlers() == ()


@pytest.mark.parametrize("given", [
    dict(queue=-1), dict(queue=True), dict(queue=2.0), dict(name=""), dict(name=None),
], ids=repr)
def test_a_listening_has_a_name_and_a_whole_queue(feed, given):
    with pytest.raises(ValueError):
        feed.on(nothing, **{"name": "box", "queue": 4, "at_close": AtClose.DROP, **given})


def test_a_mailbox_names_records_or_nothing(feed):
    for wrong in (object, int, "ApSeen"):
        with pytest.raises(ValueError, match="Event"):
            feed.on(nothing, wrong, name="box", queue=4, at_close=AtClose.DROP)
    with pytest.raises(TypeError):
        feed.on("not a handler", name="box", queue=4, at_close=AtClose.DROP)

    every = feed.on(nothing, name="every", queue=4, at_close=AtClose.DROP)
    some = feed.on(nothing, Event, Ready, ApSeen, name="some", queue=4, at_close=AtClose.DRAIN)

    assert (every.state(), some.state()) == (
        state(name="every", queue=4, at_close=AtClose.DROP),
        state(name="some", queue=4, at_close=AtClose.DRAIN))


def test_inline_handlers_run_in_the_order_they_registered(feed):
    order = []
    for name in ("first", "second", "third"):
        feed.on(lambda event, heard, name=name: order.append(name), Ready, Halted, name=name)
    feed.on(lambda event, heard: order.append("another class"), Halted, name="halted")

    feed.publish(ready(), heard(1, 1), "")

    assert order == ["first", "second", "third"]
    assert [each.name for each in feed.handlers()] == ["first", "second", "third", "halted"]


def test_a_held_mailbox_never_holds_the_reader(feed, held):
    slow = held()
    said = []
    box = feed.on(slow, name="slow", queue=8, at_close=AtClose.DROP)
    feed.on(lambda event, heard: said.append(heard.seq), Ready, name="said")
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)
    done = threading.Event()
    sighting = seen()

    def reader():
        for seq in range(2, 10_001):
            feed.publish(sighting, heard(1, seq), "")
        feed.publish(ready(), heard(1, 10_001), "")
        done.set()

    threading.Thread(target=reader, name="a reader", daemon=True).start()

    assert done.wait(PATIENCE), "publish waited on a full mailbox"
    assert said == [10_001]
    assert box.state() == state(name="slow", queue=8, at_close=AtClose.DROP, waiting=8,
                                waiting_bytes=7 * weighed(seen()) + weighed(ready()),
                                dropped=10_001 - 1 - 8, calls=1, in_flight=1)
    assert slow.got == [1]


def test_a_held_inline_handler_on_one_session_does_not_delay_another(feed, held):
    feed.open(2)
    slow = held()
    got = []

    def handler(event, heard):
        got.append(heard.session)
        if heard.session == 1:
            slow(event, heard)

    said = feed.on(handler, Ready, name="said")
    first = threading.Thread(target=feed.publish, args=(ready(), heard(1, 1), ""), daemon=True)
    first.start()
    assert slow.entered.wait(PATIENCE)

    feed.publish(ready(), heard(2, 1), "")

    assert got == [1, 2] and first.is_alive()
    assert said.state().in_flight == 1
    slow.free.set()
    first.join(PATIENCE)
    assert said.state().in_flight == 0


def test_a_full_mailbox_lets_its_oldest_go_and_counts_it(feed, held):
    slow = held()
    box = feed.on(slow, ApSeen, name="slow", queue=3, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)

    for seq in range(2, 8):
        feed.publish(seen(), heard(1, seq), "")

    assert box.state() == state(name="slow", queue=3, at_close=AtClose.DRAIN, waiting=3,
                                waiting_bytes=3 * weighed(seen()), dropped=3, calls=1, in_flight=1)
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert slow.got == [1, 5, 6, 7]
    assert counts(box) == dataclasses.asdict(
        state(name="slow", queue=3, at_close=AtClose.DRAIN, dropped=3, calls=4))


def test_a_thread_can_ask_whether_it_is_inside_one_of_the_feeds_handlers(feed, held):
    other, slow, asked = EventFeed(), held(), {}
    feed.on(lambda event, heard: asked.update(inline=(feed.in_handler(), other.in_handler())),
            Ready, name="said")
    feed.on(lambda event, heard: asked.update(box=feed.in_handler()), Ready, name="box",
            queue=2, at_close=AtClose.DROP)
    feed.on(slow, ApSeen, name="slow", queue=2, at_close=AtClose.DROP)

    assert feed.in_handler() is False
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)
    assert feed.in_handler() is False, "another thread's call was taken for this one's"
    feed.publish(ready(), heard(1, 2), "")
    slow.free.set()
    assert feed.idle(PATIENCE)

    assert asked == {"inline": (True, False), "box": True}
    assert feed.in_handler() is False


def test_a_handler_whose_listening_closed_under_it_is_still_inside_its_call(feed):
    entered, go_on, asked = threading.Event(), threading.Event(), []

    def slow(event, heard):
        entered.set()
        assert go_on.wait(PATIENCE)
        asked.append(feed.in_handler())

    box = feed.on(slow, name="slow", queue=2, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert entered.wait(PATIENCE)

    closing = box.close()
    go_on.set()

    assert closing.wait(PATIENCE) and asked == [True]


def test_a_handler_inside_a_call_is_in_flight_before_any_close(feed, held):
    slow = held()
    box = feed.on(slow, name="slow", queue=2, at_close=AtClose.DROP)

    assert box.state().in_flight == 0
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)

    assert box.state().in_flight == 1
    assert [each.in_flight for each in feed.handlers()] == [1]
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert box.state().in_flight == 0


def test_a_record_published_after_its_session_closed_reaches_nobody(feed):
    got = []
    said = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="said")
    every = feed.on(lambda event, heard: got.append(heard.seq), name="every", queue=4,
                    at_close=AtClose.DRAIN)
    sightings = feed.on(lambda event, heard: got.append(heard.seq), ApSeen, name="sightings",
                        queue=4, at_close=AtClose.DROP)

    feed.close(1)
    feed.publish(ready(), heard(1, 1), "")
    assert feed.idle(PATIENCE)

    assert got == []
    assert (said.state().late, every.state().late, sightings.state().late) == (1, 1, 0)
    feed.publish(seen(), heard(77, 1), "")
    assert feed.idle(PATIENCE)
    assert got == [], "a session that never opened publishes nothing"
    assert (said.state().late, every.state().late, sightings.state().late) == (1, 2, 1)


def test_closing_a_session_twice_or_one_never_opened_does_nothing(feed):
    closings = [feed.close(1), feed.close(1), feed.close(42)]

    for closing in closings:
        assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (
            0, 0, True, ())
        assert closing.wait(0) is True
    feed.open(2)
    got = []
    feed.on(lambda event, heard: got.append(heard.session), Ready, name="said")
    feed.publish(ready(), heard(2, 1), "")
    assert got == [2]


def test_a_session_number_is_never_used_twice(feed):
    feed.open(5)

    for number in (5, 4, 1, 0, -3):
        with pytest.raises(ValueError, match="above"):
            feed.open(number)
    feed.close(5)
    with pytest.raises(ValueError, match="above"):
        feed.open(5)
    for wrong in (True, 6.0, "6", None):
        with pytest.raises(TypeError):
            feed.open(wrong)
    feed.open(6)


def closed_from_another_thread(feed, session):
    """What closing *session* gives. A thread of its own makes the call, so a close that
    waits fails its test and does not hold it."""
    given = []
    closer = threading.Thread(target=lambda: given.append(feed.close(session)), daemon=True)
    closer.start()
    closer.join(0.5)
    assert given, "the close waited for a handler"
    return given[0]


def test_closing_a_session_waits_for_nothing_and_what_it_gives_follows_the_running_call(
        feed, held):
    inline, boxed = held(), held()
    feed.on(inline, Ready, name="said")
    feed.on(boxed, ApSeen, name="box", queue=4, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert boxed.entered.wait(PATIENCE)
    threading.Thread(target=feed.publish, args=(ready(), heard(1, 2), ""), daemon=True).start()
    assert inline.entered.wait(PATIENCE)

    closing = closed_from_another_thread(feed, 1)
    again = feed.close(1)

    for each in (closing, again):
        assert (each.lost, each.in_flight, each.resolved, each.names) == (0, 1, False, ("said",))
        assert each.wait(0.01) is False
    inline.free.set()
    assert closing.wait(PATIENCE) is True, "the wait took a mailbox's call for the handler's"
    assert again.wait(PATIENCE) is True
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (0, 0, True, ())
    assert not boxed.free.is_set()


def test_from_a_sessions_close_on_no_record_is_admitted_for_it_though_a_call_still_runs(
        feed, held):
    first, got = held(), []
    feed.on(first, Ready, name="first")
    second = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="second")
    box = feed.on(lambda event, heard: got.append(heard.seq), name="box", queue=4,
                  at_close=AtClose.DRAIN)
    reader = threading.Thread(target=feed.publish, args=(ready(), heard(1, 1), ""), daemon=True)
    reader.start()
    assert first.entered.wait(PATIENCE)

    closing = closed_from_another_thread(feed, 1)
    feed.publish(ready(), heard(1, 2), "")
    first.free.set()
    reader.join(PATIENCE)

    assert closing.wait(PATIENCE) and feed.idle(PATIENCE)
    assert first.got == [1] and got == [], "a record went further after its session had closed"
    assert (second.state().late, box.state().late) == (2, 2)


def test_a_sessions_close_follows_no_call_made_for_another_session(feed, held):
    inline = held()
    feed.on(inline, Ready, name="said")
    feed.open(2)
    threading.Thread(target=feed.publish, args=(ready(), heard(2, 1), ""), daemon=True).start()
    assert inline.entered.wait(PATIENCE)

    closing = feed.close(1)

    assert (closing.in_flight, closing.resolved, closing.names) == (0, True, ())
    assert closing.wait(0) is True


def test_an_inline_handler_may_close_its_own_session_and_is_not_kept_waiting_for_itself(feed):
    got, waited = [], []

    def closer(event, heard):
        closing = feed.close(heard.session)
        waited.append((closing.wait(PATIENCE), closing.resolved, closing.names))

    feed.on(closer, Ready, name="closer")
    after = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="after")
    box = feed.on(lambda event, heard: got.append(heard.seq), name="box", queue=2,
                  at_close=AtClose.DROP)

    feed.publish(ready(), heard(1, 1), "")
    assert feed.idle(PATIENCE)

    assert waited == [(True, False, ("closer",))], (
        "a handler that closed its own session waited for its own call to end")
    assert got == [], "a handler ran for a session after its close returned"
    assert (after.state().late, box.state().late) == (1, 1)


def test_what_waits_for_a_closed_session_is_dropped_or_drained_as_its_mailbox_says(feed, held):
    drop_gate, drain_gate = held(), held()
    dropping = feed.on(drop_gate, name="drops", queue=8, at_close=AtClose.DROP)
    draining = feed.on(drain_gate, name="drains", queue=8, at_close=AtClose.DRAIN)
    feed.open(2)
    feed.publish(seen(), heard(2, 100), "")
    assert drop_gate.entered.wait(PATIENCE) and drain_gate.entered.wait(PATIENCE)
    for seq in (1, 2, 3):
        feed.publish(seen(), heard(1, seq), "")

    feed.close(1)
    drop_gate.free.set()
    drain_gate.free.set()
    assert feed.idle(PATIENCE)

    assert drop_gate.got == [100] and dropping.state().late == 3
    assert drain_gate.got == [100, 1, 2, 3] and draining.state().late == 0


def test_a_draining_close_hands_a_willing_reader_everything_that_waits(feed, held):
    gate = held()
    box = feed.on(gate, name="drains", queue=16, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    for seq in range(2, 8):
        feed.publish(seen(), heard(1, seq), "")
    gate.free.set()

    closing = box.close(deadline_s=PATIENCE)

    assert gate.got == [1, 2, 3, 4, 5, 6, 7]
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (0, 0, True, ())
    assert feed.handlers() == ()
    feed.publish(seen(), heard(1, 8), "")
    assert gate.got[-1] == 7, "a closed listening was given a record"
    assert counts(box) == dataclasses.asdict(state(name="drains", queue=16, calls=7,
                                                   at_close=AtClose.DRAIN))


def test_a_close_cannot_wait_out_a_reader_held_inside_a_call(feed, held):
    gate = held()
    box = feed.on(gate, name="held", queue=16, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    for seq in range(2, 6):
        feed.publish(seen(), heard(1, seq), "")
    began = time.monotonic()

    closing = box.close(deadline_s=0.2)

    assert time.monotonic() - began < PATIENCE / 2
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (
        4, 1, False, ("held",))
    assert feed.handlers() == (state(name="held", queue=16, at_close=AtClose.DRAIN, lost=4, calls=1,
                                     in_flight=1),)
    assert closing.wait(0.01) is False
    assert box.close() is closing

    gate.free.set()

    assert closing.wait(PATIENCE) is True
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (4, 0, True, ())
    assert gate.got == [1]
    assert feed.handlers() == ()
    assert counts(box) == dataclasses.asdict(
        state(name="held", queue=16, at_close=AtClose.DRAIN, lost=4, calls=1))


def test_a_freed_call_that_raises_is_counted_as_failed(feed, held):
    gate = held(error=RuntimeError("the handler's own fault"))
    box = feed.on(gate, name="held", queue=4, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    closing = box.close(deadline_s=0.1)
    assert (closing.in_flight, closing.resolved, box.state().failed) == (1, False, 0)

    gate.free.set()

    assert closing.wait(PATIENCE) is True
    assert (closing.lost, closing.in_flight, box.state().failed) == (0, 0, 1)


def test_a_dropping_close_returns_at_once_with_what_never_started(feed, held):
    gate = held()
    box = feed.on(gate, name="drops", queue=16, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    for seq in range(2, 5):
        feed.publish(seen(), heard(1, seq), "")
    began = time.monotonic()

    closing = box.close(deadline_s=PATIENCE)

    assert time.monotonic() - began < PATIENCE / 2, "a dropping close waited for its reader"
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (
        3, 1, False, ("drops",))
    gate.free.set()
    assert closing.wait(PATIENCE) is True
    assert gate.got == [1] and closing.lost == 3


def test_closing_a_quiet_listening_resolves_as_it_returns(feed):
    got = []
    said = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="said")
    drops = feed.on(nothing, name="drops", queue=4, at_close=AtClose.DROP)
    drains = feed.on(nothing, name="drains", queue=4, at_close=AtClose.DRAIN)

    for listening in (said, drops, drains):
        closing = listening.close()
        assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (
            0, 0, True, ())
        assert listening.close() is closing

    assert feed.handlers() == ()
    feed.publish(ready(), heard(1, 1), "")
    assert got == []


def test_a_deadline_that_is_no_number_closes_nothing(feed):
    got = []
    box = feed.on(lambda event, heard: got.append(heard.seq), name="box", queue=2,
                  at_close=AtClose.DRAIN)

    with pytest.raises(TypeError):
        box.close(deadline_s="soon")
    with pytest.raises(TypeError):
        feed.shutdown(deadline_s=None)

    feed.open(2)
    feed.publish(seen(), heard(2, 1), "")
    assert feed.idle(PATIENCE)
    assert got == [1] and [each.name for each in feed.handlers()] == ["box"]


def test_a_handler_cannot_close_its_own_listening_from_inside_its_call(feed):
    refused = []
    mine = {}

    def handler(event, heard):
        try:
            mine[heard.seq].close()
        except RuntimeError as error:
            refused.append(str(error))

    mine[1] = feed.on(handler, Ready, name="said")
    mine[2] = feed.on(handler, ApSeen, name="box", queue=2, at_close=AtClose.DROP)
    feed.publish(ready(), heard(1, 1), "")
    feed.publish(seen(), heard(1, 2), "")
    assert feed.idle(PATIENCE)

    assert len(refused) == 2 and all("its own call" in said for said in refused)
    assert [each.name for each in feed.handlers()] == ["said", "box"]


def test_a_handler_cannot_shut_the_feed_down_or_wait_for_it_from_inside_its_call(feed):
    refused = []

    def handler(event, heard):
        for act in (feed.shutdown, feed.idle):
            try:
                act()
            except RuntimeError as error:
                refused.append(str(error))

    feed.on(handler, name="box", queue=2, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert feed.idle(PATIENCE)

    assert len(refused) == 2 and all("its own call" in said for said in refused)
    feed.open(2)


def test_shutdown_drains_every_mailbox_at_once_under_one_deadline(feed, held):
    gates = [held() for _ in range(4)]
    boxes = [feed.on(gate, name=f"drain {at}", queue=4, at_close=AtClose.DRAIN)
             for at, gate in enumerate(gates)]
    feed.publish(seen(), heard(1, 1), "")
    assert all(gate.entered.wait(PATIENCE) for gate in gates)
    feed.publish(seen(), heard(1, 2), "")
    began = time.monotonic()

    closing = feed.shutdown(deadline_s=0.3)

    took = time.monotonic() - began
    assert took < 0.6, f"four drains took {took:.2f} s under a deadline of 0.3 s"
    assert (closing.lost, closing.in_flight, closing.resolved) == (4, 4, False)
    assert closing.names == ("drain 0", "drain 1", "drain 2", "drain 3")
    assert [each.name for each in feed.handlers()] == list(closing.names)
    assert feed.shutdown() is closing
    assert [box.close().lost for box in boxes] == [1, 1, 1, 1]

    for gate in gates:
        gate.free.set()

    assert closing.wait(PATIENCE) is True
    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (4, 0, True, ())
    assert [gate.got for gate in gates] == [[1]] * 4


def test_after_shutdown_nothing_registers_opens_or_publishes(feed):
    got = []
    said = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="said")
    box = feed.on(lambda event, heard: got.append(heard.seq), name="box", queue=4,
                  at_close=AtClose.DRAIN)

    closing = feed.shutdown()

    assert (closing.lost, closing.in_flight, closing.resolved, closing.names) == (0, 0, True, ())
    with pytest.raises(RuntimeError, match="shut down"):
        feed.on(nothing, Ready, name="late")
    with pytest.raises(RuntimeError, match="shut down"):
        feed.open(2)
    feed.publish(ready(), heard(1, 1), "")
    feed.publish(ready(), heard(9, 1), "")
    assert got == [] and feed.handlers() == ()
    assert (said.state().late, box.state().late) == (0, 0)
    assert feed.idle(0) is True
    feed.close(1)


def test_shutdown_hands_a_willing_drain_what_waits_and_drops_the_rest(feed, held):
    drain_gate, drop_gate = held(), held()
    feed.on(drain_gate, name="drains", queue=8, at_close=AtClose.DRAIN)
    feed.on(drop_gate, name="drops", queue=8, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert drain_gate.entered.wait(PATIENCE) and drop_gate.entered.wait(PATIENCE)
    for seq in (2, 3, 4):
        feed.publish(seen(), heard(1, seq), "")
    drain_gate.free.set()

    closing = feed.shutdown(deadline_s=PATIENCE)

    assert (closing.lost, closing.in_flight, closing.names) == (3, 1, ("drops",))
    assert drain_gate.got == [1, 2, 3, 4]
    drop_gate.free.set()
    assert closing.wait(PATIENCE) is True
    assert drop_gate.got == [1] and closing.lost == 3


def test_what_one_reader_receives_from_one_session_never_goes_back(feed):
    got = []
    feed.on(lambda event, heard: got.append(heard.seq), name="every", queue=512,
            at_close=AtClose.DRAIN)

    for seq in range(1, 301):
        feed.publish(seen() if seq % 2 else ready(), heard(1, seq), "")
    assert feed.idle(PATIENCE)

    assert len(got) == 300 and all(before < after for before, after in zip(got, got[1:]))


def test_port_selection_cannot_run_subscriber_code_on_the_reader(feed, held):
    gate = held(RuntimeError("broken"))
    other = []
    feed.on(lambda event, where: other.append(where.seq), name="all", queue=2,
            at_close=AtClose.DRAIN)
    with pytest.raises(TypeError, match="ports"):
        feed.on(nothing, name="bad", queue=1, at_close=AtClose.DROP, ports=gate)

    class SlowSet(frozenset):
        def __contains__(self, value):
            gate(None, heard(1, 0))

    with pytest.raises(TypeError, match="ports"):
        feed.on(nothing, name="slow", queue=1, at_close=AtClose.DROP, ports=SlowSet())

    class Port(str):
        def __hash__(self):
            raise RuntimeError("unexpected hash")

    chosen = feed.on(nothing, name="chosen", queue=1, at_close=AtClose.DRAIN,
                     ports=frozenset({"PORT_A"}))
    feed.publish(seen(), dataclasses.replace(heard(1, 1), port=Port("PORT_A")), "")
    feed.publish(seen(), dataclasses.replace(heard(1, 2), port="PORT_B"), "")
    assert feed.idle(PATIENCE)
    assert other == [1, 2] and chosen.state().calls == 1
    assert not gate.entered.is_set()


def test_a_reader_of_one_class_sees_gaps_in_seq_and_has_lost_nothing(feed):
    got = []
    box = feed.on(lambda event, heard: got.append((type(event), heard.seq)), ApSeen,
                  name="sightings", queue=64, at_close=AtClose.DRAIN)

    for seq in range(1, 41):
        feed.publish(line() if seq % 3 == 0 else seen(), heard(1, seq), "")
    assert feed.idle(PATIENCE)

    assert {kind for kind, _ in got} == {ApSeen}
    assert [seq for _, seq in got] == [seq for seq in range(1, 41) if seq % 3]
    assert (box.state().dropped, box.state().late, box.state().lost) == (0, 0, 0)


def test_a_feed_with_no_mailbox_starts_no_thread():
    before = set(threading.enumerate())
    feed = EventFeed()
    feed.open(1)
    got = []
    feed.on(lambda event, heard: got.append(heard.seq), Ready, name="said")
    feed.publish(ready(), heard(1, 1), "")
    feed.publish(seen(), heard(1, 2), "")

    assert got == [1]
    assert set(threading.enumerate()) - before == set()
    assert feed.shutdown().resolved is True
    assert set(threading.enumerate()) - before == set()


def test_a_mailbox_has_one_daemon_thread_named_for_it_that_ends_with_its_close(feed):
    before = set(threading.enumerate())

    box = feed.on(nothing, name="slow reader", queue=2, at_close=AtClose.DROP)

    (thread,) = set(threading.enumerate()) - before
    assert thread.name == "feed slow reader" and thread.daemon
    assert box.close().wait(PATIENCE) is True
    thread.join(PATIENCE)
    assert not thread.is_alive()


def test_two_listenings_that_share_a_name_each_give_their_own_state(feed, held):
    gate = held()
    done = threading.Event()
    first = feed.on(gate, ApSeen, name="same", queue=2, at_close=AtClose.DROP)
    second = feed.on(lambda event, heard: done.set(), TextLine, name="same", queue=2,
                     at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    for seq in range(2, 6):
        feed.publish(seen(), heard(1, seq), "")
    feed.publish(line(), heard(1, 6), "")
    assert done.wait(PATIENCE)

    assert first.state() == state(name="same", queue=2, at_close=AtClose.DROP, waiting=2,
                                  waiting_bytes=2 * weighed(seen()), dropped=2, calls=1, in_flight=1)
    assert (second.state().at_close, second.state().waiting, second.state().dropped) == (
        AtClose.DRAIN, 0, 0)
    assert [each.name for each in feed.handlers()] == ["same", "same"]
    assert second.close(deadline_s=PATIENCE).resolved is True
    assert second.state().at_close is AtClose.DRAIN, "a closed listening still gives its state"
    assert [each.at_close for each in feed.handlers()] == [AtClose.DROP]


def test_idle_waits_for_every_mailbox_to_empty_and_every_call_to_end(feed, held):
    assert feed.idle(0) is True
    gate = held()
    feed.on(gate, name="held", queue=4, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)

    assert feed.idle(0) is False, "idle with a handler inside a call"
    feed.publish(seen(), heard(1, 2), "")
    assert feed.idle(0.05) is False
    gate.free.set()

    assert feed.idle(PATIENCE) is True
    assert gate.got == [1, 2]


def test_idle_counts_a_handler_on_a_readers_thread(feed, held):
    gate = held()
    feed.on(gate, Ready, name="said")
    reader = threading.Thread(target=feed.publish, args=(ready(), heard(1, 1), ""), daemon=True)
    reader.start()
    assert gate.entered.wait(PATIENCE)

    assert feed.idle(0) is False
    gate.free.set()
    assert feed.idle(PATIENCE) is True
    reader.join(PATIENCE)


def test_a_handler_that_raises_is_logged_by_name_counted_and_stops_no_other(feed, caplog):
    got = []

    def broken(event, heard):
        raise RuntimeError("the handler's own fault")

    said = feed.on(broken, Ready, name="broken said")
    after = feed.on(lambda event, heard: got.append(heard.seq), Ready, name="after")
    box = feed.on(broken, name="broken box", queue=4, at_close=AtClose.DRAIN)

    with caplog.at_level(logging.ERROR, logger=feed_module.__name__):
        feed.publish(ready(), heard(1, 1), "a Secret line")
        feed.publish(ready(), heard(1, 2), "a Secret line")
        assert feed.idle(PATIENCE)

    assert got == [1, 2]
    assert (said.state().failed, after.state().failed, box.state().failed) == (2, 0, 2)
    logged = [entry for entry in caplog.records if entry.name == feed_module.__name__]
    assert sorted(entry.args[:2] for entry in logged) == [
        ("broken box", "RuntimeError"), ("broken box", "RuntimeError"),
        ("broken said", "RuntimeError"), ("broken said", "RuntimeError")]
    assert all(entry.levelno == logging.ERROR for entry in logged)
    assert "Secret" not in caplog.text and "PORT_A" not in caplog.text


def test_what_is_logged_of_a_failed_call_holds_none_of_the_handlers_own_words(feed, caplog):
    def quoting(event, heard, raw):
        try:
            raise KeyError(f"first fault with {event.name} in {raw}")
        except KeyError as first:
            said = f"cannot keep {event.name} read from {raw} on {heard.port}"
            raise LookupError(said) from first

    feed.on(quoting, name="quoting box", queue=4, at_close=AtClose.DRAIN, raw=True)

    with caplog.at_level(logging.DEBUG):
        feed.publish(seen(), heard(1, 1), "a line that says Hidden Words")
        assert feed.idle(PATIENCE)

    for private in ("Secret Net", "Hidden Words", "PORT_A", "first fault", "cannot keep"):
        assert private not in caplog.text
    (entry,) = [each for each in caplog.records if each.name == feed_module.__name__]
    assert entry.exc_info is None and entry.levelno == logging.ERROR
    assert entry.getMessage().startswith(
        "feed handler quoting box raised LookupError at test_event_feed.py:")
    assert entry.getMessage().endswith(" in quoting")


def test_a_raw_handler_is_called_with_the_line(feed):
    inline, boxed, plain = [], [], []
    feed.on(lambda event, heard, raw: inline.append(raw), Ready, name="said", raw=True)
    box = feed.on(lambda event, heard, raw: boxed.append(raw), name="box", queue=2,
                  at_close=AtClose.DRAIN, raw=True)
    feed.on(lambda *given: plain.append(len(given)), Ready, name="plain")

    feed.publish(ready(), heard(1, 1), "the line as read")
    assert feed.idle(PATIENCE)

    assert (inline, boxed, plain) == (["the line as read"], ["the line as read"], [2])
    assert box.state().raw is True


class Watched(str):
    """A line a test can see let go of, which a plain str gives no way to."""


class Weightless(str):
    """A line that says it takes no memory."""

    def __sizeof__(self) -> int:
        return 0


def test_a_mailbox_that_did_not_ask_for_the_line_keeps_none(feed, held):
    slow = held()
    box = feed.on(slow, name="slow", queue=4, at_close=AtClose.DROP)
    read = Watched("the line as read")
    kept = weakref.ref(read)

    feed.publish(seen(), heard(1, 1), read)
    feed.publish(seen(), heard(1, 2), read)
    assert slow.entered.wait(PATIENCE)
    del read

    assert (box.state().waiting, box.state().in_flight) == (1, 1)
    assert kept() is None, "a mailbox whose handler takes no line still held one"
    assert box.state().raw_dropped == 0


def test_a_line_handed_over_is_let_go_of_when_its_call_ends(feed):
    got = []
    feed.on(lambda event, heard, raw: got.append(len(raw)), name="box", queue=4,
            at_close=AtClose.DRAIN, raw=True)
    read = Watched("the line as read")
    kept = weakref.ref(read)

    feed.publish(seen(), heard(1, 1), read)
    assert feed.idle(PATIENCE)
    del read

    assert got == [16]
    assert kept() is None, "an idle mailbox still held the last line it handed over"


def test_a_line_that_came_too_late_for_its_session_is_let_go_of_with_its_record(feed, held):
    slow = held()
    box = feed.on(slow, name="slow", queue=4, at_close=AtClose.DROP, raw=True)
    read = Watched("the line as read")
    kept = weakref.ref(read)
    feed.publish(seen(), heard(1, 1), "first")
    assert slow.entered.wait(PATIENCE)

    feed.publish(seen(), heard(1, 2), read)
    feed.close(1)
    slow.free.set()
    assert feed.idle(PATIENCE)
    del read

    assert (slow.lines, box.state().late) == (["first"], 1)
    assert kept() is None, "an idle mailbox still held the line of a record it never handed over"


@pytest.mark.parametrize("kind", [str, Weightless])
def test_a_line_that_one_mailbox_has_no_room_for_is_left_out_and_counted(feed, kind):
    got = []
    box = feed.on(lambda event, heard, raw: got.append((heard.seq, raw)), name="box", queue=4,
                  at_close=AtClose.DRAIN, raw=True)
    # What is left for the text of a line beside its record. The text of a class under str
    # takes a little more than a str of the same length.
    room = EventFeed.MAILBOX_BYTES - weighed(seen()) - str.__sizeof__(kind(""))
    most, over = kind("x" * room), kind("x" * (room + 1))

    for seq, read in enumerate((most, over, "a short line"), start=1):
        feed.publish(seen(), heard(1, seq), read)
        assert feed.idle(PATIENCE)

    assert [seq for seq, _ in got] == [1, 2, 3], "the record is handed over with or without"
    assert got[0][1] is most and got[1][1] is None and got[2][1] == "a short line"
    assert counts(box) == dataclasses.asdict(
        state(name="box", queue=4, at_close=AtClose.DRAIN, raw=True, raw_dropped=1, calls=3))


def test_lines_and_records_wait_within_one_bound_and_a_line_gives_way_first(
        feed, held, monkeypatch):
    long = "x" * 65_536
    one, both = weighed(seen()), weighed(seen(), long)
    assert EventFeed.MAILBOX_BYTES // both > 100, "the bound holds many lines of the longest"
    monkeypatch.setattr(EventFeed, "MAILBOX_BYTES", 10 * both + 5 * one)
    slow = held()
    box = feed.on(slow, name="slow", queue=100, at_close=AtClose.DRAIN, raw=True)
    feed.publish(seen(), heard(1, 1), "first")
    assert slow.entered.wait(PATIENCE)

    for seq in range(2, 17):
        feed.publish(seen(), heard(1, seq), long)

    assert box.state() == state(name="slow", queue=100, at_close=AtClose.DRAIN, raw=True,
                                waiting=15, waiting_bytes=10 * both + 5 * one, raw_dropped=5, calls=1,
                                in_flight=1)
    feed.publish(seen(), heard(1, 17), long)
    assert box.state() == state(name="slow", queue=100, at_close=AtClose.DRAIN, raw=True,
                                waiting=15, waiting_bytes=10 * both + 5 * one, dropped=1,
                                raw_dropped=5, calls=1, in_flight=1), "no record went to make room"
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert slow.got == [1, *range(3, 18)]
    assert slow.lines == ["first", *[long] * 9, *[None] * 5, long]
    assert box.state().waiting_bytes == 0


def test_a_record_pushed_out_of_a_full_mailbox_gives_back_the_room_of_its_line(feed, held):
    slow = held()
    box = feed.on(slow, name="slow", queue=2, at_close=AtClose.DRAIN, raw=True)
    feed.publish(seen(), heard(1, 1), "first")
    assert slow.entered.wait(PATIENCE)
    big = "x" * (EventFeed.MAILBOX_BYTES * 2 // 3)

    for seq in (2, 3, 4):
        feed.publish(seen(), heard(1, seq), big)

    assert box.state() == state(name="slow", queue=2, at_close=AtClose.DRAIN, raw=True,
                                waiting=2, waiting_bytes=weighed(seen()) + weighed(seen(), big),
                                dropped=1, raw_dropped=1, calls=1, in_flight=1)
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert list(zip(slow.got, slow.lines, strict=True)) == [(1, "first"), (3, None), (4, big)]


def test_what_waits_is_weighed_with_its_heard_and_counted_in_each_mailbox_it_waits_in(
        feed, held):
    slow, other = held(), held()
    box = feed.on(slow, name="slow", queue=8, at_close=AtClose.DROP)
    with_line = feed.on(other, name="other", queue=8, at_close=AtClose.DROP, raw=True)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE) and other.entered.wait(PATIENCE)
    assert (box.state().waiting_bytes, with_line.state().waiting_bytes) == (0, 0)
    short, long, read = seen(), long_line(), "a line as it was read"
    where = heard(1, 2)

    feed.publish(short, where, read)
    feed.publish(long, heard(1, 3), read)

    assert sys.getsizeof(short) + sys.getsizeof(where) < weighed(short) < 2_000
    assert box.state().waiting_bytes == weighed(short) + weighed(long)
    assert weighed(long) - weighed(short) > 59_000, "a record's text is no part of its weight"
    assert with_line.state().waiting_bytes == weighed(short, read) + weighed(long, read)
    assert weighed(short, read) == weighed(short) + sys.getsizeof(read)
    for handler in (slow, other):
        handler.free.set()
    assert feed.idle(PATIENCE)
    assert (box.state().waiting_bytes, with_line.state().waiting_bytes) == (0, 0)


def test_what_a_close_finds_waiting_is_no_longer_counted(feed, held):
    slow = held()
    box = feed.on(slow, name="slow", queue=8, at_close=AtClose.DROP)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)
    feed.publish(long_line(), heard(1, 2), "")
    assert box.state().waiting_bytes > 60_000

    box.close(deadline_s=0.0)

    assert (box.state().lost, box.state().waiting, box.state().waiting_bytes) == (1, 0, 0)


WIDE = "\U0001F4E1"
MOST = 999_999_999
ADDRESS = Mac("AA:BB:CC:DD:EE:FF")
#: Each sighting the first readers take, at every bound its class states and in characters
#: of four bytes.
HEAVIEST = [
    ApSeen(address=ADDRESS, name=WIDE * 64, name_incomplete=True, channel=MOST, rssi=-128,
           auth=WIDE * 160, band=WIDE * 32, rogue=True, run=MOST, number=MOST),
    ApListed(run=MOST, number=MOST, name=WIDE * 64, name_incomplete=True,
             said_address=WIDE * 32, channel=MOST, rssi=-128),
    ClientSeen(address=ADDRESS, ap=ADDRESS, channel=MOST, rssi=-128, run=MOST, number=MOST),
    BleSeen(address=ADDRESS, address_type=WIDE * 32, name=WIDE * 64, name_incomplete=True,
            label=WIDE * 64, label_incomplete=True, rssi=-128, company=65535, appearance=65535,
            name_hex="ff" * 64, seen_as=WIDE * 32, tracker=True),
    BleReport(label=WIDE * 256, rssi=-128, form=ReportForm.LIST, run=MOST, number=MOST,
              label_truncated=True),
]


@pytest.mark.parametrize("heaviest", HEAVIEST, ids=lambda made: type(made).__name__)
def test_the_largest_mailbox_of_the_heaviest_sightings_meets_its_item_bound_first(heaviest):
    assert 4096 * weighed(heaviest) <= EventFeed.MAILBOX_BYTES


def test_a_mailbox_has_room_for_several_of_the_heaviest_record_any_class_allows():
    whole = WIDE * 65_536
    heaviest = RfidSeen(serial=whole, tag_type=WIDE * 64, contents=whole)

    assert 8 * weighed(heaviest, whole) <= EventFeed.MAILBOX_BYTES


def long_line() -> TextLine:
    """A record of some 60,000 bytes, so three wait within 200,000 and a fourth does not."""
    return TextLine(text="x" * 60_000, kind=LineKind.INFO)


def test_a_mailbox_at_its_bytes_lets_its_oldest_records_go_and_counts_them(
        feed, held, monkeypatch):
    monkeypatch.setattr(EventFeed, "MAILBOX_BYTES", 200_000, raising=False)
    slow = held()
    box = feed.on(slow, name="slow", queue=100, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)

    for seq in range(2, 8):
        feed.publish(long_line(), heard(1, seq), "")

    assert (box.state().waiting, box.state().dropped) == (3, 3), "records waited past the bytes"
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert slow.got == [1, 5, 6, 7], "the oldest are the ones let go"


def test_a_record_heavier_than_a_whole_mailbox_is_counted_and_lets_nothing_go(
        feed, held, monkeypatch):
    monkeypatch.setattr(EventFeed, "MAILBOX_BYTES", 50_000, raising=False)
    slow = held()
    box = feed.on(slow, name="slow", queue=100, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert slow.entered.wait(PATIENCE)

    feed.publish(seen(), heard(1, 2), "")
    feed.publish(long_line(), heard(1, 3), "")
    feed.publish(seen(), heard(1, 4), "")

    assert (box.state().waiting, box.state().dropped) == (2, 1)
    slow.free.set()
    assert feed.idle(PATIENCE)
    assert slow.got == [1, 2, 4], "what waited was let go for a record no room could be made for"


def test_a_handler_on_the_readers_thread_gets_the_whole_line_whatever_its_length(feed):
    got = []
    said = feed.on(lambda event, heard, raw: got.append(raw), Ready, name="said", raw=True)
    long = "x" * (EventFeed.MAILBOX_BYTES + 1)

    feed.publish(ready(), heard(1, 1), long)

    assert got == [long] and got[0] is long
    assert said.state().raw_dropped == 0


@pytest.mark.parametrize("read", [None, b"a line", 5, ["a line"]], ids=repr)
def test_publish_takes_the_line_as_text_and_reaches_nobody_with_anything_else(feed, read):
    got = []
    feed.on(lambda *given: got.append(given), Ready, name="said", raw=True)
    box = feed.on(lambda *given: got.append(given), name="box", queue=2, at_close=AtClose.DRAIN,
                  raw=True)

    with pytest.raises(TypeError):
        feed.publish(ready(), heard(1, 1), read)

    assert feed.idle(PATIENCE)
    assert got == [] and box.state().waiting == 0


def test_two_sessions_inside_one_handler_are_two_calls_in_flight(feed):
    feed.open(2)
    inside, free = threading.Semaphore(0), threading.Event()

    def handler(event, heard):
        inside.release()
        free.wait(PATIENCE)

    said = feed.on(handler, Ready, name="said")
    readers = [threading.Thread(target=feed.publish, args=(ready(), heard(session, 1), ""))
               for session in (1, 2)]
    for reader in readers:
        reader.start()
    try:
        assert inside.acquire(timeout=PATIENCE) and inside.acquire(timeout=PATIENCE)
        assert said.state().in_flight == 2
    finally:
        free.set()
        for reader in readers:
            reader.join(PATIENCE)

    assert not any(reader.is_alive() for reader in readers)
    assert counts(said) == dataclasses.asdict(state(name="said", queue=0, at_close=None, calls=2))


def test_the_slowest_call_is_kept(feed, held):
    gate = held()
    inside = []

    def handler(event, heard):
        began = time.perf_counter()
        if heard.seq == 1:
            gate(event, heard)
        inside.append((time.perf_counter() - began) * 1000.0)

    box = feed.on(handler, name="box", queue=4, at_close=AtClose.DRAIN)
    feed.publish(seen(), heard(1, 1), "")
    assert gate.entered.wait(PATIENCE)
    assert box.state().slowest_ms == 0.0, "a call that has not ended has no length yet"
    gate.free.set()
    assert feed.idle(PATIENCE)
    after_one = box.state().slowest_ms
    feed.publish(seen(), heard(1, 2), "")
    assert feed.idle(PATIENCE)

    assert after_one >= inside[0] > 0.0
    assert box.state().slowest_ms >= max(after_one, inside[1])


def test_publish_takes_a_record_and_its_heard(feed):
    for event, where in ((object(), heard(1, 1)), ("ap_found", heard(1, 1)), (seen(), None),
                         (seen(), {"session": 1})):
        with pytest.raises(TypeError):
            feed.publish(event, where, "")


def test_a_heard_and_a_state_cannot_be_changed_and_hold_no_dict():
    where = heard(1, 1)

    with pytest.raises(TypeError):
        Heard(1, 1, "PORT_A", "marauder", Link.WIRED, 0.0, 0.0)
    for made, name in ((where, "seq"), (state(name="x", queue=0, at_close=None), "dropped")):
        assert not hasattr(made, "__dict__")
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(made, name, 9)
    assert [field.name for field in dataclasses.fields(Heard)] == [
        "session", "seq", "port", "firmware", "link", "at", "wall"]
    assert [field.name for field in dataclasses.fields(HandlerState)] == [
        "name", "queue", "at_close", "raw", "waiting", "waiting_bytes", "dropped",
        "raw_dropped", "late", "lost", "calls", "failed", "in_flight", "slowest_ms"]
    assert [(kind.name, kind.value) for kind in (*Link, *AtClose)] == [
        ("WIRED", "wired"), ("NODE", "node"), ("DRAIN", "drain"), ("DROP", "drop")]


def test_the_module_gives_these_names_and_no_other():
    public = {name for name, value in vars(feed_module).items()
              if not name.startswith("_") and getattr(value, "__module__", None)
              == feed_module.__name__}

    assert public == set(feed_module.__all__) == {
        "AtClose", "Closing", "EventFeed", "HandlerState", "Heard", "Link", "Listening"}
