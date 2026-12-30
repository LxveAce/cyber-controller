"""What a board printed and was asked, one record per connection.

A board prints names other devices chose: a scan's networks, what a portal's visitor typed. A
name can hold a line end, and then a piece of it is a whole line of the board's, written when
its sender chooses. A name from the air can write any line. It cannot make the app ask. So a
word of the board's that would make the app less careful counts only as the answer to a
question the app sent.

That is all the record holds, and it does not hold that the line is the board's. For a table
whose answer the air cannot write, a word is taken when it is the first line of its kind after
a question alone of its kind, asked on a line that was quiet for the table's quiet time, while
nothing the record knows of runs that prints what other devices send. A line printed inside
the question's wait by something the record does not know of, or by a name, is not kept out:
the first such line is taken, whoever wrote it. So a firmware that prints names from the air,
as they came, on the console it answers on must say ``air_writes`` in its table, and then the
record makes nothing it says sure.

Each firmware hands its table (:class:`Hears`) beside its parser. The parser of a connection
owns one :class:`Hearing`, so a new connection gets a new record. Nothing here is written out.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

# The first lines an ESP32's boot ROM prints as the chip starts, from the line's start: a classic
# ESP32's `ets Jun  8 2016 00:22:57`, a later chip's `ESP-ROM:esp32s2-rc4-20191025`, and on
# each `rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)` (arduino-esp32 2.0.11,
# libraries/WiFi/examples/WPS/README.md:11-13, FTM/FTM_Initiator/README.md:67-69).
_BOOT_ROM = re.compile(r"ets [A-Z][a-z]{2} [ \d]\d \d{4} |ESP-ROM:esp32|rst:0x[0-9a-f]+ \(")


class Standing(Enum):
    """Whether the app takes a word of a board's that would make it less careful. A word that
    makes it more careful is taken whatever its standing. The value of a doubted one is the
    word ``Device.not_taken`` keeps."""

    #: It answers no question of the app's.
    UNASKED = "unasked"
    #: It is the board's answer to the app's own question.
    TAKEN = "taken"
    #: Something that prints what other devices send may have written it.
    AIR = "air"
    #: The board was printing as it was asked.
    PRINTING = "printing"

    @property
    def doubted(self) -> bool:
        """Whether it came as an answer and is not taken. A member added later is a doubt until
        it is named here."""
        return self not in (Standing.UNASKED, Standing.TAKEN)


def standing_of(data: object) -> Standing:
    """The standing of an old event, from the fields :meth:`Hearing.doubt` marked its *data*
    with. A line's own ``key=value`` lands in the same dict and is always text, so an
    ``answer`` that is no dict is the line's and marks nothing."""
    answer = data.get("answer") if isinstance(data, Mapping) else None
    if type(answer) is not dict:
        return Standing.UNASKED
    if data.get("air"):
        return Standing.AIR
    return Standing.PRINTING if answer.get("printing") else Standing.TAKEN


@dataclass(frozen=True)
class Stop:
    """A line the app sends to end something the board runs."""

    #: What it ends, by name.
    ends: frozenset[str]
    #: Whether the firmware ends them for every such line it reads, so that writing it is
    #: enough. Otherwise they end when the board's answer to it is taken.
    by_writing: bool


@dataclass(frozen=True)
class Hears:
    """What a firmware is asked, and what it runs that prints what other devices send, by its
    own source. Values only. A question, a stop and a start are known by their first words.

    A firmware that prints names from the air, as they came, on the console it answers on must
    say ``air_writes``: no rule of quiet and waiting tells its answer from a name printed inside
    the wait. A table without it gets the strict record, which takes the first line of its kind
    after a question alone of its kind on a quiet line, while nothing it knows of prints from
    the air, whoever wrote that line.

    ``ValueError`` for a table whose answer the air cannot write with a stop that ends, by the
    board's answer, a thing that prints from the air: that thing could print the answer."""

    #: Each question, and the kind of line that answers it.
    questions: Mapping[tuple[str, ...], str]
    #: Each stop. A stop is a question too: the line that says it stopped answers it, and its
    #: kind is its words, joined by a space.
    stops: Mapping[tuple[str, ...], Stop]
    #: What prints what other devices send, at any time while it runs, by name.
    from_air: frozenset[str]
    #: Each command that starts such a thing once it is written, and the thing's name.
    starts: Mapping[tuple[str, ...], str]
    #: What is taken to run when a connection opens, before the app saw anything: a name, or "".
    at_connect: str
    #: How long the board must have sent nothing before a question, for its answer to count.
    quiet_s: float
    #: How long after a question a line can still answer it.
    wait_s: float
    #: Whether the firmware answers on the line on which it prints, as it came, what other
    #: devices send. Then no rule of when a line counts tells a name's line from the board's
    #: answer, and the app is never sure of a word of it that would make it less careful. Such a
    #: table keeps the looser record of :class:`Hearing`, which nothing it says is made sure by.
    air_writes: bool
    #: Each command that restarts the board once it is written.
    restarts: frozenset[tuple[str, ...]] = frozenset()

    def __post_init__(self) -> None:
        if self.air_writes:
            return
        # What a stop ends could print the line that answers the stop, so only its writing
        # can end it where the record takes an answer.
        for words, stop in self.stops.items():
            airborne = stop.ends & self.from_air
            if airborne and not stop.by_writing:
                raise ValueError(
                    f"The stop '{' '.join(words)}' ends, by the board's answer, what prints "
                    f"what other devices send ({', '.join(sorted(airborne))}), which could "
                    f"print that answer itself. On a table whose answer the air cannot write, "
                    f"such a stop has to end it by being written.")

    @property
    def stop_lines(self) -> dict[str, str]:
        """The line that stops each thing a stop ends, by the thing's name."""
        return {name: " ".join(words) for words, stop in self.stops.items()
                for name in stop.ends}


def _first(table: Collection[tuple[str, ...]], words: tuple[str, ...]):
    """The entry of *table* whose words *words* begin with, the longest of them, or None."""
    return max((key for key in table if words[:len(key)] == key), key=len, default=None)


@dataclass
class _Asked:
    """A line the app sent that asks the board something: a question, or a stop."""

    line: str
    at: float
    #: The question's words in the table, and the kind of line that answers it.
    entry: tuple[str, ...]
    kind: str
    #: A stop whose writing ended what it ends: its answer is never doubted.
    by_writing: bool
    #: The board had sent nothing for the quiet time before it, nor since a question still in
    #: its wait; where the air writes, or it came in a run of questions that began so.
    quiet: bool
    #: What the app's stops on this connection had ended by then.
    stopped: frozenset[str]
    #: What this line itself added to them.
    newly: frozenset[str]
    #: What its writing ended of what ran.
    ended: tuple[str, ...]
    #: No other question of its kind (where the air writes, of its words) was out beside it.
    #: With two out, no line can be told the answer to one and not the other.
    alone: bool = True
    #: What a stop that ends by its answer ends, as long as nothing of it was seen to start
    #: since: it counts as stopped for this stop's own answer only.
    pending: frozenset[str] = frozenset()


class Hearing:
    """What one connection's board printed and was asked: when the board last sent bytes, the
    questions out and until when an answer may come, and what is known to run that prints what
    other devices send, each with whether the app sent its stop. A record with no table asks
    nothing and proves nothing.

    There are two kinds of table. For a table whose line the air can write (``air_writes``)
    nothing the board says is made sure, and the record keeps a looser bookkeeping: questions
    asked one after another on a quiet line are a run, each of them quiet, while the app sends
    nothing else; a question is out once by its words; a stop counts as sent from its writing.
    Every other table gets the strict record:

    - A question is quiet only when the board sent nothing for the quiet time before it, and
      nothing since a question still in its wait. There is no run of questions.
    - A question of a kind is out once: a second of its kind within the first one's wait leaves
      neither an answer, whatever words each was asked by.
    - A stop that does not end by being written ends nothing until its own answer is taken.
      Such a stop ends nothing that prints from the air, which could print that answer: a
      table that says so is refused (:class:`Hears`). A stop of such a thing ends it as it is
      written, and its answer is never doubted, since nothing hangs on it.
    """

    def __init__(self, table: Hears | None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.table = table
        self._clock = clock
        self._lock = threading.Lock()
        # The connection's start counts as heard: what the board sent before it is not known.
        self._heard_at = clock()
        self._stamp: Callable[[], float | None] = lambda: None
        self._asked: list[_Asked] = []
        # The end of the wait of the last question in a run that began on a quiet line, while
        # the app has sent nothing but questions.
        self._run_until: float | None = None
        # When the questions still in their wait were sent, answered or not.
        self._asked_at: list[float] = []
        # What the app's stops ended on this connection, each since it was last seen to start.
        self._stopped: frozenset[str] = frozenset()
        # What is known to run that prints what other devices send, in the order learnt.
        self._running: tuple[str, ...] = ()
        # What the board itself said it started, on this connection, since the last sign that it
        # restarted, and was not seen to end since. Only these are named.
        self._shown: frozenset[str] = frozenset()

    def seed(self, running: Iterable[str], stamp: Callable[[], float | None]) -> None:
        """Begin the record of a connection: *running*, what the app knew to run on the board
        before, and *stamp*, which gives when the connection last brought bytes (None before
        any came). The table's ``at_connect`` is taken to run too."""
        with self._lock:
            self._stamp = stamp
            if self.table is None:
                return
            for name in running:
                if name in self.table.from_air:
                    self._run(name)
            if self.table.at_connect:
                self._run(self.table.at_connect)

    def _run(self, name: str) -> None:
        if name not in self._running:
            self._running += (name,)

    def _heard(self) -> float:
        stamp = self._stamp()
        return self._heard_at if stamp is None else max(self._heard_at, stamp)

    def note(self, line: str, words: Sequence[str]) -> None:
        """The app is about to write *line*, which the board splits into *words*. Called before
        the write: the answer can be read before the write returns."""
        table = self.table
        if table is None:
            return
        words = tuple(words)
        question, stop = _first(table.questions, words), _first(table.stops, words)
        now = self._clock()
        with self._lock:
            if question is None and stop is None:
                # Anything else can print what other devices chose.
                self._run_until = None
                started = _first(table.starts, words)
                if started is not None:
                    # Taken back or not: a start the app may have written counts.
                    self._started(table.starts[started])
                if _first(table.restarts, words) is not None:
                    self._shown = frozenset()
                return
            heard = self._heard()
            if table.air_writes:
                quiet = (now - heard >= table.quiet_s
                         or (self._run_until is not None and now <= self._run_until))
                self._run_until = now + table.wait_s if quiet else None
            else:
                self._asked_at = [at for at in self._asked_at if now - at <= table.wait_s]
                # A line read at a question's own moment counts as after it, as it may answer it.
                quiet = (now - heard >= table.quiet_s
                         and not any(heard >= at for at in self._asked_at))
                self._asked_at.append(now)
            ends = table.stops[stop] if stop is not None else Stop(frozenset(), False)
            counted = ends.ends if table.air_writes or ends.by_writing else frozenset()
            newly = counted - self._stopped
            self._stopped |= newly
            ended: tuple[str, ...] = ()
            if ends.by_writing:
                ended = tuple(name for name in self._running if name in ends.ends)
                self._end(ends.ends)
            entry = question if question is not None else stop
            kind = table.questions[question] if question is not None else " ".join(stop)
            asked = _Asked(line, now, entry, kind, ends.by_writing, quiet, self._stopped, newly,
                           ended, pending=ends.ends - counted)
            # A question whose wait is over takes no answer: it goes as the next one is noted,
            # so that a board that never answers keeps no list of what it was asked.
            self._asked = [other for other in self._asked if now - other.at <= table.wait_s]
            # A question of its kind (where the air writes, of its words) still out, unanswered
            # and in its wait, takes no answer now, and neither does this one, though one of the
            # two was not written after all.
            for other in self._asked:
                if other.entry == entry if table.air_writes else other.kind == kind:
                    other.alone = asked.alone = False
            self._asked.append(asked)

    def _end(self, names: frozenset[str]) -> None:
        self._running = tuple(name for name in self._running if name not in names)
        self._shown -= names

    def forget(self, line: str) -> None:
        """Take back the newest note of *line*: it was not written after all. A question it kept
        from taking an answer still takes none. A note whose answer was already read, or whose
        wait is over, is gone and is not taken back: what that answer ended stays ended. What a
        restart's note left unnamed, or a stop's note ended, is not named again."""
        with self._lock:
            self._run_until = None
            for at in range(len(self._asked) - 1, -1, -1):
                if self._asked[at].line == line:
                    asked = self._asked.pop(at)
                    self._stopped -= asked.newly
                    for name in asked.ended:
                        self._run(name)
                    return

    def started(self, name: str) -> None:
        """The board said it started *name*. That is taken from any line: it makes the app
        more careful."""
        with self._lock:
            self._started(name)
            self._shown |= {name}

    def _started(self, name: str) -> None:
        self._stopped -= {name}
        for asked in self._asked:
            asked.pending -= {name}
        if self.table is not None and name in self.table.from_air:
            self._run(name)

    def heard(self, line: str) -> None:
        """A line of the board's, *line*, was read now. The ingestor says so of every line,
        before its parser reads it. A parser marks a line it reads by :meth:`doubt`. A line
        that an ESP32's boot ROM prints as the chip starts is a sign that the board restarted,
        whoever wrote it."""
        now = self._clock()
        restarted = _BOOT_ROM.match(line) is not None
        with self._lock:
            self._heard_at = now
            if restarted:
                self._shown = frozenset()

    def doubt(self, kind: str | None, now: float) -> dict | None:
        """A line of the board's was read at *now*, and it answers a question of *kind* (None:
        of no kind). Both are noted in one step, so that a question written meanwhile finds the
        line heard, and a question written after *now* is not this line's.

        What the record knows of the line: None when no such question is out, which then
        changes nothing. Otherwise the line uses up the newest such question, and this gives
        the fields its event carries: ``answer``,
        with ``printing`` when the board sent bytes within the quiet time before the question
        and ``stopped``, what the app's stops on this connection had ended by then and that
        was not seen to start since; and ``air``, what runs that prints what other devices send
        and that the app's stops had not ended before the question (as the class says, by
        the table's kind), or that started after it.
        :func:`standing_of` reads them. The answer to a stop that ends by being written is never
        doubted: what it ends does not hang on it. A record with no table notes no question,
        so no line answers one.

        This uses up the question, and so does :meth:`standing`: a parser calls one of the two
        for a line, never both."""
        table = self.table
        with self._lock:
            self._heard_at = now
            self._asked = [asked for asked in self._asked if now - asked.at <= table.wait_s]
            at = next((at for at in range(len(self._asked) - 1, -1, -1)
                       if self._asked[at].kind == kind and self._asked[at].at <= now), None)
            if at is None:
                return None
            # One question takes one answer: a line after it in the same wait, which a name
            # from the air can be, answers nothing.
            asked = self._asked.pop(at)
            if not asked.alone:
                return None
            stopped = asked.stopped & self._stopped | asked.pending
            answer: dict = {}
            if not asked.quiet and not asked.by_writing:
                answer["printing"] = True
            if stopped:
                answer["stopped"] = sorted(stopped)
            fields = {"answer": answer}
            air = () if asked.by_writing else tuple(
                name for name in self._running if name not in stopped)
            if air:
                fields["air"] = list(air)
            elif "printing" not in answer and asked.entry in table.stops:
                # The board's own answer to the app's stop: what it ends no longer runs.
                self._end(table.stops[asked.entry].ends)
                self._stopped |= asked.pending
            return fields

    def standing(self, kind: str | None, now: float) -> Standing:
        """:meth:`doubt` for a parser that builds records: the standing of a line read at *now*
        that answers a question of *kind*. This uses up the question, and so does
        :meth:`doubt`: a parser calls one of the two for a line, never both."""
        return standing_of(self.doubt(kind, now))

    def prints_from_air(self) -> tuple[str, ...] | None:
        """What the board itself said it started, on this connection, since the last sign that
        it restarted, that prints what other devices send and was not seen to end since, by
        name. Empty when nothing such is known to run.

        None when that is not known: the record knows of something such that runs, and the
        board showed none of it start in that time. That is a name seeded from what ran before
        the connection or taken to run at connect, a start learnt only from the app's own
        write, which the board may have refused, and whatever was named before a sign of a
        restart: the app's write of a command the table says restarts the board, or a line of
        an ESP32's boot ROM. A name from the air can write such a line, and then this says only
        "not known". None too for a record with no table.

        None of this changes what :meth:`doubt` holds: all of those still doubt every answer."""
        if self.table is None:
            return None
        with self._lock:
            named = tuple(name for name in self._running if name in self._shown)
            return named if named or not self._running else None
