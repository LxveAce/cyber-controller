import time
from dataclasses import dataclass
from typing import Annotated, Literal

from src.core.tail_detect import PersistenceTracker, TailHit, tail_label

from ..kit.commands import Limit, Paged, Panel
from ..kit.web_context import Call, Service

TRACKER: Service[PersistenceTracker] = Service("cc_tail_tracker", "tail tracker")
PAGE_SIZE = 128
panel = Panel("followers", "sightings", "Followers", drawn="page")


@dataclass(frozen=True)
class Read:
    min_persistence: Annotated[float, Limit(low=0, high=1)]
    offset: Annotated[int, Limit(low=0)]


@dataclass(frozen=True)
class Observation:
    device: str
    label: str
    persistence: float
    windows: int

    @classmethod
    def from_hit(cls, hit: TailHit) -> "Observation":
        return cls(hit.device, tail_label(hit), round(hit.persistence, 2), hit.windows)


@dataclass(frozen=True)
class Sightings:
    kind: Literal["tailSightings"]
    min_persistence: float
    offset: int
    num_windows: int
    window_seconds: int
    devices: Paged[Observation]


@panel.query("followers.refresh", label="Refresh sightings", menu=("Tools", "Analyze", "Followers"),
             context=("document",))
def read(call: Call, request: Read) -> Sightings:
    tracker = call.services.get(TRACKER)
    hits = tracker.tails(time.time(), min_persistence=request.min_persistence)
    end = request.offset + PAGE_SIZE
    rows = [Observation.from_hit(hit) for hit in hits[request.offset:end]]
    more = (read.offer(min_persistence=request.min_persistence, offset=end)
            if end < len(hits) else None)
    return Sightings("tailSightings", request.min_persistence, request.offset,
                     tracker.num_windows, tracker.window_seconds, Paged(rows, len(hits), more))
