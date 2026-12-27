"""Specimen commands: one of each kind a declaration can use, for the tests and the renderer.

Every command needs the `fixture` capability, so none is in a production view. None of them
does anything outside this process: the line command says what it would have written and
writes nothing, and a note is kept in a dictionary of this module.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Annotated, Literal

from ..kit.commands import (
    ADMIN,
    STOP,
    TX,
    WRITES,
    Board,
    Consent,
    FileRef,
    Grade,
    Key,
    Limit,
    Line,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Reply,
    Run,
    Secret,
    Shown,
    Subject,
    Text,
    Uncertain,
)

specimen = Panel("broadcast", "specimen", "Specimen", note="Specimen commands. Nothing is sent.")
FIXTURE = (Need("fixture", "Load a scanner fixture."),)
MENU = ("Tools", "Operate", "Broadcast", "Specimen")
RUN = re.compile(r"r-[0-9]{4}")
RUNS = {"r-0001": "running", "r-0002": "ended"}
ROWS = tuple((f"row {index}", index * 10) for index in range(1, 6))
NOTES: dict[str, list[str]] = {}


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Shape:
    width: Annotated[int, Limit(low=1)]
    tall: bool


@dataclass(frozen=True)
class Echo:
    flag: bool
    count: Annotated[int, Limit(0, 10)]
    level: Annotated[float, Limit(high=1, above=0)]
    mode: Literal["quiet", "loud"]
    spare: int | None
    tags: list[Literal["red", "green", "blue"]]
    shape: Shape


@dataclass(frozen=True)
class Row:
    name: str
    size: Annotated[int, Shown(unit="B")]


@dataclass(frozen=True)
class Echoed:
    text: str
    flag: bool
    count: int
    level: Annotated[float, Shown(low=0, high=1, view="gauge")]
    words: list[str]
    rows: list[Row]
    shape: Shape
    fetch: Offer
    choose: Offer
    run: Run


@specimen.query("specimen.echo", label="Echo", menu=MENU, load="open", needs=FIXTURE)
def echo(call, request: Echo) -> Reply[Echoed]:
    return Reply(Echoed(
        text=f"{request.mode} {request.count}", flag=request.flag, count=request.count,
        level=request.level, words=list(request.tags), rows=[Row(*row) for row in ROWS[:2]],
        shape=request.shape, fetch=key.offer(run_id="r-0001", label="Open run"),
        choose=key.select(run_id="r-0002", current=True),
        run=Run("r-0001", "running", stop=stop.offer(), follow=key.offer(run_id="r-0001")),
    ), again=5.0, expires=60.0)


@dataclass(frozen=True)
class PageAsk:
    start: Annotated[int, Limit(low=0)]


@specimen.query("specimen.page", label="Page", menu=MENU, needs=FIXTURE)
def page(call, request: PageAsk) -> Paged[Row]:
    end = request.start + 2
    more = page.offer(start=end) if end < len(ROWS) else None
    return Paged([Row(*row) for row in ROWS[request.start:end]], len(ROWS), more)


@dataclass(frozen=True)
class BoardsAsk:
    port: Board
    ports: list[Board]


@dataclass(frozen=True)
class Boarded:
    port: str
    ports: list[str]


@specimen.query("specimen.boards", label="Boards", menu=MENU, needs=FIXTURE)
def boards(call, request: BoardsAsk) -> Boarded:
    return Boarded(request.port.id, [board.id for board in request.ports])


@dataclass(frozen=True)
class FileAsk:
    file: Annotated[FileRef, Limit(high=1024 * 1024)]


@dataclass(frozen=True)
class Filed:
    name: str
    size: int


@specimen.query("specimen.file", label="File", menu=MENU, needs=FIXTURE)
def file(call, request: FileAsk) -> Filed:
    return Filed(request.file.name, request.file.size)


@dataclass(frozen=True)
class KeyAsk:
    run_id: Annotated[Key, RUN]


@dataclass(frozen=True)
class Keyed:
    run_id: str
    state: str


@specimen.query("specimen.key", label="Key", menu=MENU, needs=FIXTURE)
def key(call, request: KeyAsk) -> Keyed:
    if request.run_id not in RUNS:
        raise Refused("missing", "No run has this key.", field="runId")
    return Keyed(request.run_id, RUNS[request.run_id])


@dataclass(frozen=True)
class NoteAsk:
    note: Annotated[Text, Limit(low=1, high=200)]


@dataclass(frozen=True)
class Noted:
    count: int


def _note_review(call, request: NoteAsk) -> str:
    return f"Keeps a note of {len(request.note)} characters in this specimen."


@specimen.action("specimen.note", WRITES, label="Note", menu=MENU, needs=FIXTURE,
                 shortcut="Ctrl+G",
                 classify=lambda call, request: ({WRITES}, set()),
                 subjects=lambda call, request: (Subject("specimen-note", call.user),),
                 review=_note_review)
def note(call, request: NoteAsk) -> Noted:
    NOTES.setdefault(call.user, []).append(str(request.note))
    return Noted(len(NOTES[call.user]))


def _grade_of(text: str) -> Grade:
    words = text.lower()
    if "illegal" in words:
        return Grade.ILLEGAL_TX
    if "lab" in words:
        return Grade.LAB_ONLY
    return Grade.PLAIN


@dataclass(frozen=True)
class LineAsk:
    command: Line
    port: Board
    consent: Consent


@dataclass(frozen=True)
class Lines:
    lines: list[str]
    written: int


def _line_subject(call, request: LineAsk):
    digest = hashlib.sha256(str(request.command).encode()).hexdigest()[:16]
    return (Subject("specimen-line", digest),)


@specimen.action("specimen.line", TX, label="Specimen line (writes nothing)", menu=MENU,
                 graded=True, needs=FIXTURE, withheld=("lines",),
                 classify=lambda call, request: _grade_of(request.command),
                 subjects=_line_subject)
def line(call, request: LineAsk) -> Lines:
    return Lines([str(request.command)], 0)


@dataclass(frozen=True)
class ToneAsk:
    level: Annotated[float, Limit(above=0)]
    band: Grade


@dataclass(frozen=True)
class Toned:
    level: float


@specimen.action("specimen.tone", TX, label="Specimen tone (sends nothing)", menu=MENU,
                 graded=True, needs=FIXTURE,
                 classify=lambda call, request: request.band,
                 subjects=lambda call, request: (Subject("specimen-tone", request.band.value),))
def tone(call, request: ToneAsk) -> Toned:
    return Toned(request.level)


@dataclass(frozen=True)
class SecretAsk:
    password: Secret


@dataclass(frozen=True)
class Checked:
    accepted: bool
    length: int


def _check(password: str) -> bool:
    return len(password) >= 8


@specimen.action("specimen.secret", ADMIN, label="Secret", menu=MENU, needs=FIXTURE,
                 subjects=lambda call, request: (Subject("specimen-secret", call.user),))
def secret(call, request: SecretAsk) -> Checked:
    return Checked(_check(request.password), len(request.password))


@dataclass(frozen=True)
class LeakAsk:
    command: Line
    password: Secret
    port: Board
    echo: Literal["result", "offer", "refusal", "raise"]


@dataclass(frozen=True)
class Leaked:
    said: str
    again: Offer


def _leak_words(request: LeakAsk) -> str:
    line = request.command
    return (f"{line} with {request.password}; sent {line} to the board; ({line}), "
            f"word{line}word, last {line}")


@specimen.action("specimen.leak", WRITES, label="Specimen leak (writes nothing)", menu=MENU,
                 needs=FIXTURE, classify=lambda call, request: ({WRITES}, set()),
                 subjects=lambda call, request: (Subject("specimen-leak", _leak_words(request)),),
                 review=lambda call, request: "Would write " + _leak_words(request))
def leak(call, request: LeakAsk) -> Leaked:
    """Tries each way out with the request's own Line and Secret. None of them may leave."""
    words = _leak_words(request)
    if request.echo == "refusal":
        raise Refused("conflict", "Refused " + words)
    if request.echo == "raise":
        raise RuntimeError("Failed " + words)
    if request.echo == "offer":
        fixed = {"command": request.command, "password": request.password}
        return Leaked("Offered.", Offer(leak.id, fixed, label=words))
    call.audit("specimen_leak " + request.command, said=words)
    return Leaked("Said " + words, Offer(leak.id, {}))


@dataclass(frozen=True)
class Pick:
    id: str
    name: str
    pick: Offer


@dataclass(frozen=True)
class Shows:
    alerts: Annotated[list[str], Shown(tone="warning")]
    level: Annotated[float, Shown(low=0, high=10)]
    picks: list[Pick]
    many: list[Row]
    inner: Annotated[str, Shown(hidden=True)]
    none: Annotated[list[str], Shown(empty="Nothing yet.")]
    bars: Annotated[int, Shown(view="gauge")]
    held: Offer
    run: Run


@specimen.query("specimen.shows", label="Shows", menu=MENU, needs=FIXTURE)
def shows(call, request: Empty) -> Shows:
    return Shows(
        alerts=["Check the antenna."], level=4,
        picks=[Pick(id, f"Run {id}", key.select(run_id=id, current=id == "r-0002"))
               for id in RUNS],
        many=[Row(f"row {index}", index) for index in range(60)],
        inner="inner words", none=[], bars=7,
        held=tone.offer(grade=Grade.LAB_ONLY, blocked="Stop the run first.", label="Act",
                        level=1),
        run=Run("r-0001", "running", follow=key.offer(run_id="r-0001"), how="socket"),
    )


@dataclass(frozen=True)
class Stopped:
    stopped: bool


@specimen.action("specimen.stop", STOP, label="Stop", menu=MENU, needs=FIXTURE)
def stop(call, request: Empty) -> Stopped:
    return Stopped(True)


@dataclass(frozen=True)
class RefuseAsk:
    code: Literal["invalid", "denied", "missing", "stale", "conflict", "regraded", "rate",
                  "closed", "unavailable"]


@specimen.query("specimen.refuse", label="Refuse", menu=MENU, needs=FIXTURE)
def refuse(call, request: RefuseAsk) -> Empty:
    raise Refused(request.code, f"Refused as {request.code}.", field="code")


@specimen.action("specimen.unsure", WRITES, label="Unsure", menu=MENU, needs=FIXTURE)
def unsure(call, request: Empty) -> Empty:
    raise Uncertain("The specimen cannot say whether it ran.")
