"""A second described panel for the Broadcast page, declared for the tests alone.

It shares a field name with the specimen panel, returns a list long enough for pages with a
press in every row, and an act whose result offers a press. It does nothing outside this
process.
"""

import re
from dataclasses import dataclass
from typing import Annotated

from src.ui.web.workspace.kit.commands import (
    WRITES,
    FileRef,
    Key,
    Limit,
    Offer,
    Paged,
    Panel,
    Reply,
    Shown,
    Sift,
    Subject,
    Text,
)
from src.ui.web.workspace.kit.listing import listed

second = Panel("broadcast", "second", "Second")
MENU = ("Tools", "Operate", "Broadcast", "Second")
TRACK = re.compile(r"t-[0-9]{3}")
ROWS = 120
SAVED: list[str] = []


@dataclass(frozen=True)
class Asked:
    track_id: Annotated[Key, TRACK]


@dataclass(frozen=True)
class Opened:
    track_id: str


@second.query("second.open", label="Open track", menu=MENU)
def open_track(call, request: Asked) -> Opened:
    return Opened(str(request.track_id))


@second.query("second.pick", label="Pick track", menu=MENU)
def pick(call, request: Asked) -> Reply[Opened]:
    return Reply(Opened(str(request.track_id)), again=1.0)


@dataclass(frozen=True)
class Which:
    current: Annotated[int, Limit(low=1, high=ROWS)] | None
    count: Annotated[int, Limit(low=1, high=ROWS)] | None


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    size: Annotated[int, Shown(unit="B")]
    open: Offer
    choose: Offer


@dataclass(frozen=True)
class Tracks:
    rows: list[Track]


@second.query("second.tracks", label="Tracks", menu=MENU)
def tracks(call, request: Which) -> Tracks:
    keys = [f"t-{number:03}" for number in range(1, (request.count or ROWS) + 1)]
    return Tracks([
        Track(key, f"Track {number}", number, open_track.offer(track_id=key, label="Open"),
              pick.select(track_id=key, label="Pick", current=number == request.current))
        for number, key in enumerate(keys, start=1)])


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class From:
    start: Annotated[int, Limit(low=0)]


@dataclass(frozen=True)
class Part:
    id: str
    level: Annotated[int, Shown(view="gauge")]
    open: Offer


@second.query("second.part", label="Part", menu=MENU)
def part(call, request: From) -> Paged[Part]:
    numbers = range(request.start + 1, request.start + 61)
    return Paged([Part(f"t-{number:03}", number, open_track.offer(track_id=f"t-{number:03}"))
                  for number in numbers], 230, part.offer(start=request.start + 60, label="More"))


@dataclass(frozen=True)
class Loose:
    id: str
    name: str
    open: Offer


@second.query("second.loose", label="Loose", menu=MENU)
def loose(call, request: From) -> Paged[Loose]:
    numbers = range(request.start + 1, request.start + 61)
    return Paged([Loose(f"t-{number:03}", f"Row {number}", open_track.offer(track_id=f"t-{number:03}"))
                  for number in numbers], 230, loose.offer(start=request.start + 60, label="More"))


@dataclass(frozen=True)
class Level:
    id: str
    level: Annotated[int, Shown(view="gauge")]


@second.query("second.levels", label="Levels", menu=MENU)
def levels(call, request: Empty) -> Paged[Level]:
    return Paged([Level(f"t-{number:03}", number) for number in (1, 2)], 2)


@dataclass(frozen=True)
class Note:
    note: Annotated[Text, Limit(low=1, high=200)]


@dataclass(frozen=True)
class Saved:
    count: int
    show: Offer


@second.action("second.save", WRITES, label="Save track", menu=MENU,
               classify=lambda call, request: ({WRITES}, set()),
               subjects=lambda call, request: (Subject("second-save", call.user),))
def save(call, request: Note) -> Saved:
    SAVED.append(str(request.note))
    return Saved(len(SAVED), open_track.offer(track_id="t-001", label="Show"))


@dataclass(frozen=True)
class Files:
    name: Annotated[Text, Limit(low=1)]
    files: list[FileRef]


@second.action("second.send", WRITES, label="Send files", menu=MENU,
               classify=lambda call, request: ({WRITES}, set()),
               subjects=lambda call, request: (Subject("second-send", call.user),))
def send(call, request: Files) -> Empty:
    return Empty()


@dataclass(frozen=True)
class Search:
    size: Annotated[int | None, Shown(unit="rows")]
    extra: Annotated[int | None, Shown(hidden=True)]
    sift: Sift | None


@dataclass(frozen=True)
class Found:
    id: str
    name: str
    size: Annotated[int, Shown(unit="B")]
    open: Offer


@second.query("second.search", label="Search", menu=MENU)
def search(call, request: Search) -> Paged[Found]:
    return listed([Found(str(i), f"Row {i}", i, open_track.select(track_id=f"t-{i % 1000:03}"))
                   for i in range(request.size or 3000)], request.sift)


@dataclass(frozen=True)
class Plain:
    id: str
    name: str


@dataclass(frozen=True)
class Many:
    rows: list[Plain]


@second.query("second.many", label="Many", menu=MENU)
def many(call, request: Empty) -> Many:
    return Many([Plain(str(i), f"Item {i}") for i in range(200)])


if __name__ == "__main__":
    from tests.workspace.panel_shell import serve, with_second

    serve(with_second, lambda rig, value: value)
