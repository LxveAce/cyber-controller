"""Look for one address in every saved drive, once a person switched that on."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Annotated, Literal

from src.config import settings
from src.core.drive.history import ROWS, DriveGone, history
from src.core.field.streams import OBSERVATIONS

from ..kit.commands import (
    ADMIN,
    READ,
    WRITES,
    Key,
    Limit,
    Offer,
    Panel,
    Refused,
    Shown,
    Subject,
    Text,
    Uncertain,
    Words,
)
from .drivefiles import RECORDING, _clean, _name, _store
from .finder import ADDRESS, NOT_AN_ADDRESS

panel = Panel("library", "devicepast", "Device history", above="archive")
MENU = ("File", "Capture", "Library", "Device history")
MOST = 500
MADE_UP = ("A device makes this address up. The same device can appear under others, and another "
           "can reuse it.")
LABELS = {"on": "Link devices across drives", "off": "Stop linking"}

_searching = Lock()


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Switch:
    choice: Annotated[Key, re.compile("on|off"), Shown(hidden=True)]


@dataclass(frozen=True)
class Linking:
    now: Annotated[str, Shown(label="Link devices across drives")]
    change: Offer | None


@dataclass(frozen=True)
class Device:
    kind: Annotated[Literal["wifi", "ble", "bt"],
                    Words({"wifi": "Wi-Fi", "ble": "Bluetooth LE", "bt": "Bluetooth"})]
    address: Annotated[Text, Limit(low=1, high=64)]
    older: Annotated[Key | None, re.compile(RECORDING), Shown(hidden=True)]


@dataclass(frozen=True)
class Heard:
    id: str
    drive: str
    heard: str
    name: Annotated[str, Shown(empty="No name")]
    signal: Annotated[int | None, Shown(unit="dBm", empty="Not known")]
    position: str


@dataclass(frozen=True)
class Found:
    heard: Annotated[list[Heard], Shown(label="", empty="Not heard in the drives that were read.")]
    notes: Annotated[list[str], Shown(label="")]
    older: Offer | None


def _linked() -> tuple[str, bool]:
    """The switch as it applies, and whether the file's own choice is unknown."""
    reading = settings.read_settings()
    outcome = settings.recovery_outcome()
    unknown = (not reading.rejected.isdisjoint(("drive", "drive.link_devices"))
               or (outcome is not None and outcome["state"] == "run_only"
                   and "drive.link_devices" not in reading.saved))
    return "on" if reading.values["drive"]["link_devices"] is True else "off", unknown


@panel.query("devicePast.read", label="Reload", menu=MENU, load="open", context=("grid",))
def read(call, request: Empty) -> Linking:
    state, unknown = _linked()
    now = "On." if state == "on" else "Off. Each drive is read alone."
    if unknown:
        now = f"Unknown. Treated as {state} until you choose."
    wanted = "off" if state == "on" else "on"
    return Linking(now, link.offer(choice=wanted, label=LABELS[wanted])
                   if call.access.role == "operator" else None)


def _subject(request):
    state, unknown = _linked()
    if state == request.choice and not unknown:
        raise Refused("conflict", "This is already set. Nothing was changed.")
    return Subject("drive-link", "switch", (
        ("wanted", request.choice), ("now", "unknown" if unknown else state)))


def _review(call, request):
    if request.choice == "off":
        return "Stop linking. Nothing is deleted."
    return ("Link devices across drives. A search then reads saved drives for one address, newest "
            f"first, until it has passed {ROWS:,} rows, and shows when and where it was heard. "
            "Nothing new is stored and nothing leaves this computer.")


@panel.action("devicePast.link", WRITES, ADMIN, label="Change", menu=MENU, context=("grid",),
              subjects=lambda call, request: (_subject(request),), review=_review)
def link(call, request: Switch) -> str:
    with settings._WRITE_LOCK:
        if _subject(request).encode() not in call.subjects:
            raise Refused("stale", "This setting changed elsewhere. Nothing was changed here.")
        before = _linked()
        try:
            settings.patch_settings({"drive": {"link_devices": request.choice == "on"}})
            written = settings.last_change_written()
        except Exception:
            try:
                unchanged = _linked() == before
            except Exception:
                raise Uncertain() from None
            if unchanged:
                raise Refused("unavailable", "The settings file could not be written. "
                              "The earlier choice holds.") from None
            raise Uncertain() from None
    if written:
        return "Saved."
    return "Only until the app closes. The settings file cannot be written."


def _heard(one, names) -> Heard:
    row = one.row
    lat, lon = row.get("lat"), row.get("lon")
    when = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=one.at)
    return Heard(
        id=f"{one.session}/{one.ord}", drive=names.get(one.session, one.session),
        heard=when.isoformat(timespec="seconds"), name=_clean(row.get("name") or ""),
        signal=row.get("rssi"),
        position="No position" if lat is None or lon is None else f"{lat:.5f}, {lon:.5f}")


@panel.query("devicePast.find", label="Search", menu=MENU, context=("grid",),
             roles=("operator",), classify=lambda call, request: ({READ}, set()))
def find(call, request: Device) -> Found:
    if _linked()[0] != "on":
        raise Refused("conflict", "Linking devices across drives is off.")
    typed = request.address.strip()
    if not ADDRESS.fullmatch(typed):
        raise Refused("invalid", NOT_AN_ADDRESS, field="address")
    digits = re.sub("[^0-9A-F]", "", typed.upper())
    address = ":".join(digits[at:at + 2] for at in range(0, 12, 2))
    store = _store(call)
    if not _searching.acquire(blocking=False):
        raise Refused("conflict", "A search is running.")
    try:
        # One more than is shown tells a list that was cut from one that ends there.
        past = history(store, OBSERVATIONS, f"{request.kind}:{address}", limit=MOST + 1,
                       older=request.older)
        drives = {session.id: session for session in store.catalogue()[0]}
    except DriveGone:
        raise Refused("stale", "The saved drives changed. Search again.") from None
    finally:
        _searching.release()
    names = {id: _name(session) for id, session in drives.items()}
    notes = []
    if int(digits[:2], 16) & 2 or any(one.row.get("address_type") == "random"
                                      for one in past.seen):
        notes.append(MADE_UP)
    if len(past.seen) > MOST:
        notes.append(f"Only the newest {MOST} are shown.")
    read = [names.get(id, id) for id in past.drives]
    if not read:
        notes.append("No drive was read.")
    elif len(read) == 1:
        notes.append(f"Read 1 drive, {read[0]}.")
    else:
        notes.append(f"Read {len(read)} drives, {read[0]} back to {read[-1]}.")
    unread = [f"{names.get(id, id)}: {why}" for id, why in past.unread if why != "not reached"]
    if unread:
        notes.append(f"Not read: {'; '.join(unread)}.")
    if past.damaged_rows:
        notes.append("1 line that names this address could not be read." if past.damaged_rows == 1
                     else f"{past.damaged_rows} lines that name this address could not be read.")
    older = None
    left = [id for id, why in past.unread if why == "not reached"]
    later = next((id for id in left if id in drives), None)
    if left and later is None:
        notes.append("The saved drives changed. Search again.")
    elif left:
        notes.append("Older drives were not reached. Search older drives to go on.")
        older = find.offer(kind=request.kind, address=address, older=later,
                           label="Search older drives")
    return Found([_heard(one, names) for one in past.seen[:MOST]], notes, older)
