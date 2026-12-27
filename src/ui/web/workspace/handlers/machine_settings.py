"""Reviewed choices for this computer and its automatic release checks."""

import re
import threading
from dataclasses import dataclass
from typing import Annotated, Literal, get_args

from src.config import settings
from src.config.settings_schema import rejected_in

from ..kit.commands import ADMIN, WRITES, Key, Offer, Panel, Refused, Shown, Subject, Uncertain
from ..kit.listing import _natural
from ..kit.web_context import Service

machine = Panel("preferences", "machine", "This computer")
automatic = Panel("updates", "automatic", "Automatic checks", above="upkeep")
MENU = ("Tools", "Settings", "This computer")
UPDATES = ("Tools", "Settings", "Automatic checks")
OLDER = ("An earlier version saved every setting, chosen or not. Where a saved value equals the "
         "default, the app now follows the default. Switches stay as they were.")
ON = ("The app asks GitHub for new releases by itself, which shows GitHub your network address. "
      "It installs nothing.")
OFF = "Nothing is asked until you press Check releases."


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Port:
    id: str
    port: str
    name: str
    prefer: Annotated[Offer, Shown(label="Preferred port")]


@dataclass(frozen=True)
class Ports:
    state: Annotated[Literal["listed", "empty", "failed"], Shown(hidden=True)]
    message: Annotated[str, Shown(label="")]
    rows: Annotated[list[Port], Shown(label="ports", empty="")]


class Machine:
    def __init__(self, device_manager, named_port, availability=None):
        self.device_manager = device_manager
        self.named_port = named_port
        self.availability = availability
        self._checks = threading.Lock()
        self._observed = {}

    def revision(self, name, state) -> int:
        # Compare under the settings lock. Neither malformed text nor its digest belongs in the audit.
        before, revision = self._observed.get(name, (state, 0))
        if state != before:
            revision += 1
        self._observed[name] = state, revision
        return revision

    def follow_checks(self) -> bool:
        if self.availability is None:
            return False
        # A delayed notification must apply the newest choice, even after a reset.
        with self._checks:
            self.availability.checker.set_enabled(settings.read_settings().values["updates"]["enabled"])
        return True

    def ports(self) -> Ports:
        # A registered board can outlive its connection. Only a fresh scan confirms presence.
        found = {}
        try:
            for device in self.device_manager.scan_ports():
                port = device.port
                if not port or port != self.named_port(port) or port in found:
                    continue
                description = getattr(device, "description", "") or ""
                name = "".join(c if c.isprintable() else " " for c in description[:64]).strip()
                found[port] = Port(port, port, name, prefer.offer(preference=port, label="Set"))
        except Exception:
            return Ports("failed", "The ports could not be read.", [])
        if not found:
            return Ports("empty", "No serial port is plugged in.", [])
        rows = [found[port] for port in sorted(found, key=_natural)]
        message = "1 port found." if len(rows) == 1 else f"{len(rows)} ports found."
        return Ports("listed", message, rows)


MACHINE: Service[Machine] = Service("cc_machine", "computer settings")


@dataclass(frozen=True)
class Preference:
    preference: Annotated[Key, re.compile(r"[^\x00-\x1f\x7f]{0,64}"), Shown(hidden=True)]


SerialRate = Literal["default", "9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]
SERIAL_BAUDS = tuple(int(rate) for rate in get_args(SerialRate) if rate != "default")


@dataclass(frozen=True)
class Serial:
    speed: Annotated[SerialRate, Shown(label="Serial speed")]


@dataclass(frozen=True)
class Flash:
    speed: Annotated[Literal["auto", "115200", "230400", "460800", "921600"], Shown(label="Flash speed")]


@dataclass(frozen=True)
class Checks:
    state: Annotated[Key, re.compile("on|off"), Shown(hidden=True)]


@dataclass(frozen=True)
class Choice:
    now: str
    means: str


@dataclass(frozen=True)
class Computer:
    file: Annotated[str, Shown(label="Settings file")]
    older: Annotated[list[str], Shown(label="", empty="")]
    port: Annotated[Choice, Shown(label="Preferred port")]
    clear: Offer | None
    serial: Annotated[Choice, Shown(label="Serial speed")]
    flash: Annotated[Choice, Shown(label="Flash speed")]


@dataclass(frozen=True)
class Automatic:
    now: str
    means: str
    change: Offer | None
    repair: Offer | None


@dataclass(frozen=True)
class Current:
    choice: Choice
    saved: bool
    value: str | int | bool | None
    damage: tuple[str, bytes] | None

    @property
    def rejected(self):
        return self.damage is not None


@dataclass(frozen=True)
class Setting:
    name: str
    label: str
    means: str

    def state(self, reading: settings.Reading, service: Machine) -> Current:
        section, key = self.name.split(".")
        value = reading.values[section][key]
        damage = None
        if rejected_in(reading.values, section, self.name):
            name = section if section in reading.rejected else self.name
            damage = name, reading.digests[name]
        elif self is PORT and value != service.named_port(value):
            # The schema accepts text, but a port must fit on one printable line.
            damage = self.name, value.encode("utf8", "surrogatepass")
        rejected = damage is not None
        saved = self.name in reading.saved
        if self is PORT:
            now = "The saved port could not be used. No preference." if rejected else value or "None."
        elif self is CHECKS:
            now = "On." if value else "Off."
            if rejected:
                now = "The saved switch could not be used. " + now
        elif rejected:
            now = ("The saved speed could not be used. "
                   f"{value or 'Auto'} is used until you choose.")
        elif value is None:
            now = "Auto."
        else:
            now = f"{value}, your choice." if saved else f"{value}, the default."
        return Current(Choice(now, self.explanation(value)), saved, value, damage)

    def explanation(self, value):
        if self is CHECKS:
            return ON if value else OFF
        return self.means


PORT = Setting("serial.default_port", "Preferred port",
               "Marked as preferred in the serial console you start from a terminal, and in the "
               "Health report. Nothing connects by itself, and the workspace does not choose a board for you.")
SERIAL = Setting("serial.default_baud", "Serial speed",
                 "Used when a board is connected from now on. Open connections keep theirs.")
FLASH = Setting("flash.flash_baud", "Flash speed",
                "Used for the next flash, backup and restore. Auto is each firmware's own speed, "
                "and 921600 for a backup or restore.")
CHECKS = Setting("updates.enabled", "Automatic checks", "")


def _wanted(request):
    if isinstance(request, Preference):
        return PORT, request.preference or None
    if isinstance(request, Checks):
        return CHECKS, request.state == "on"
    if isinstance(request, Serial):
        return SERIAL, None if request.speed == "default" else int(request.speed)
    return FLASH, None if request.speed == "auto" else int(request.speed)


def _subject(call, setting, wanted, reading):
    service = call.services.get(MACHINE)
    current = setting.state(reading, service)
    revision = service.revision(setting.name, current)
    if wanted is None:
        same = not current.saved and (settings.recovery_outcome() or {}).get("state") != "run_only"
    else:
        same = (current.saved or setting is CHECKS) and current.value == wanted
    if same and not current.rejected:
        raise Refused("conflict", "This is already set. Nothing was changed.")
    if wanted is None:
        target = {PORT: "No preference", FLASH: "Auto", SERIAL: "Default"}[setting]
    elif setting is CHECKS:
        target = "On" if wanted else "Off"
    else:
        target = str(wanted)
    return Subject("machine", setting.name, (
        ("now", current.choice.now), ("saved", str(current.saved)), ("rejected", str(current.rejected)),
        ("wanted", target), ("follow", str(wanted is None)), ("revision", str(revision)),
    ))


def _subjects(call, request):
    setting, wanted = _wanted(request)
    if setting is PORT and wanted and call.services.get(MACHINE).named_port(wanted) != wanted:
        raise Refused("invalid", "Choose a port from the list.")
    with settings._WRITE_LOCK:
        return (_subject(call, setting, wanted, settings.read_settings()),)


def _checked(call, setting, wanted, reading):
    before = _subject(call, setting, wanted, reading)
    if before.encode() not in call.subjects:
        raise Refused("stale", "This setting changed elsewhere. Nothing was changed here.")
    return before


def _review(call, request):
    setting, wanted = _wanted(request)
    with settings._WRITE_LOCK:
        facts = dict(_checked(call, setting, wanted, settings.read_settings()).facts)
    if facts["rejected"] == "True":
        line = f"{setting.label}: {facts['wanted']}. {facts['now']}"
    else:
        now = facts["now"]
        line = f"{setting.label}: {facts['wanted']} instead of {now}" + ("" if now.endswith(".") else ".")
    return line + " " + setting.explanation(wanted)


def _change(call, request):
    setting, wanted = _wanted(request)
    service = call.services.get(MACHINE)
    if setting is PORT and wanted:
        listing = service.ports()
        if listing.state == "failed":
            raise Refused("unavailable", "The ports could not be read. Nothing was changed.")
        if not any(row.port == wanted for row in listing.rows):
            raise Refused("unavailable", f"{wanted} is not plugged in now. Refresh the ports.")
    try:
        written = _save(call, setting, wanted)
    except Uncertain:
        # A replacement can have succeeded before its caller saw an error.
        if setting is CHECKS:
            service.follow_checks()
        raise
    message = "Saved." if written else "Only until the app closes. The settings file cannot be written."
    if setting is CHECKS and not service.follow_checks():
        message += " This start has no update checker."
    return message


def _save(call, setting, wanted):
    section, key = setting.name.split(".")
    with settings._WRITE_LOCK:
        reading = settings.read_settings()
        _checked(call, setting, wanted, reading)
        try:
            if wanted is None:
                # A malformed section has no members to remove. Restore its empty mapping.
                changes = {section: {}} if section in reading.rejected else {}
                settings.patch_settings(changes, follow=(setting.name,))
            else:
                settings.patch_settings({section: {key: wanted}})
            return settings.last_change_written()
        except settings.SettingsHeld:
            raise Refused("unavailable", "The settings file cannot be opened, so what it holds "
                          "is not known. Nothing was changed.") from None
        except Exception:
            try:
                after = settings.read_settings()
                service = call.services.get(MACHINE)
                unchanged = setting.state(reading, service) == setting.state(after, service)
            except Exception:
                raise Uncertain() from None
            if unchanged:
                raise Refused("unavailable", "The settings file could not be written. "
                              "The earlier choice holds.") from None
            raise Uncertain() from None


@machine.query("machine.read", label="Reload", menu=MENU, load="open", context=("document",))
def read(call, request: Empty) -> Computer:
    with settings._WRITE_LOCK:
        reading = settings.read_settings()
        outcome = settings.recovery_outcome()
    service = call.services.get(MACHINE)
    clear = prefer.offer(preference="", label="No preference") if call.access.role == "operator" else None
    return Computer(outcome["message"] if outcome else "In order.", [OLDER] if reading.older else [],
                    PORT.state(reading, service).choice, clear, SERIAL.state(reading, service).choice,
                    FLASH.state(reading, service).choice)


@machine.query("machine.ports", label="Refresh ports", menu=MENU,
               roles=("operator",), context=("document",))
def ports(call, request: Empty) -> Ports:
    return call.services.get(MACHINE).ports()


@machine.action("machine.port", WRITES, ADMIN, label="Prefer this port", menu=MENU,
                context=("document",), subjects=_subjects, review=_review)
def prefer(call, request: Preference) -> str:
    return _change(call, request)


@machine.action("machine.serial", WRITES, ADMIN, label="Change serial speed", menu=MENU,
                context=("document",), subjects=_subjects, review=_review)
def serial(call, request: Serial) -> str:
    return _change(call, request)


@machine.action("machine.flash", WRITES, ADMIN, label="Change flash speed", menu=MENU,
                context=("document",), subjects=_subjects, review=_review)
def flash(call, request: Flash) -> str:
    return _change(call, request)


@automatic.query("updateChecks.read", label="Reload", menu=UPDATES, load="open", context=("document",))
def checks(call, request: Empty) -> Automatic:
    reading = settings.read_settings()
    current = reading.values["updates"]["enabled"]
    state = CHECKS.state(reading, call.services.get(MACHINE))
    change = repair = None
    if call.access.role == "operator":
        change = switch.offer(state="off" if current else "on", label="Turn off" if current else "Turn on")
        if state.rejected:
            repair = switch.offer(state="on" if current else "off", label="Save as shown")
    return Automatic(state.choice.now, state.choice.means, change, repair)


@automatic.action("updateChecks.set", WRITES, ADMIN, label="Look for updates by itself",
                  menu=UPDATES, context=("document",), subjects=_subjects, review=_review)
def switch(call, request: Checks) -> str:
    return _change(call, request)
