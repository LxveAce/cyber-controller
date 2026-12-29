"""Review changes to command warnings, automatic connections and new macro storage."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.config import settings
from src.core import safety
from src.security import access_gate, secure_store

from ..kit.commands import (
    ADMIN,
    WRITES,
    Key,
    Offer,
    Panel,
    Refused,
    Reply,
    Shown,
    Subject,
    Uncertain,
)

panel = Panel("preferences", "safety", "Safety", note=(
    "These choices hold for the older pages too. Change them at this computer, with the access "
    "gate unlocked if you use one."))
MENU = ("Tools", "Settings", "Safety")
BLOCKED = ("Set up the access gate first, on the older Settings page under Access Gate. "
           "Without it nothing can be encrypted.")
SILENT = ("These no longer ask: commands typed in the console, the terminal or the older pages, "
          "lines that restart, reset, update or join a board, sends from this window, macros, "
          "actions on a target, labeled Nmap scans, a flash from the older Flash page, and LoRa "
          "messages after the first. A broadcast needs no consent tick. An automatic rule also "
          "sends a dangerous command it was not armed for. A name that comes from the air is still "
          "checked. Board network scans still ask. This window still asks before it connects or "
          "disconnects a port, erases, shares, or changes files, settings or access.")


@dataclass(frozen=True)
class Option:
    label: str
    means: str


@dataclass(frozen=True)
class Switch:
    section: str
    key: str
    on: Option
    off: Option

    def option(self, state):
        return self.on if state == "on" else self.off


SWITCHES = {
    "confirm": Switch(
        "safety", "confirm_dangerous",
        Option("Ask before dangerous commands",
               "A command labeled lab-only or illegal to transmit asks before it is sent, "
               "unless warnings are suppressed below."),
        Option("Stop asking", SILENT)),
    "suppress": Switch(
        "safety", "suppress_all_warnings",
        Option("Suppress warnings",
               "Use at your own risk. Once the first-use notice is accepted: " + SILENT),
        Option("Stop suppressing",
               "Use at your own risk. “Confirm dangerous commands” decides.")),
    "arrival": Switch(
        "safety", "connect_on_arrival",
        Option("Connect on arrival",
               "A board is connected as soon as it is plugged in. Opening the port restarts some "
               "boards. Boards already present stay as they are."),
        Option("Stop connecting on arrival", "A board waits until you connect it.")),
    "identify": Switch(
        "safety", "identify_on_connect",
        Option("Identify on connect",
               "Connecting sends commands to the board. At a Dead Man's Switch prompt they can "
               "count as failed password attempts, so unlock such a board first."),
        Option("Stop identifying",
               "Connecting sends no commands to find out what the board runs.")),
    "macros": Switch(
        "security", "secure_container",
        Option("Encrypt new macros",
               "New macros are encrypted and open only while the access gate is unlocked. If you "
               "lose every way to open the gate, the recovery code included, they are gone for "
               "good. Macros saved before stay plain files. On the older Macros page “Save as new” "
               "makes an encrypted copy, and the plain one stays until you delete it. Logs, "
               "captures and exports are not encrypted. Bluetooth history kept on disk stops "
               "at the next start."),
        Option("Save new macros as plain files",
               "New macros are plain files that anyone who can read this account's files can read. "
               "Encrypted ones stay encrypted and stay in the list while the access gate is "
               "unlocked. Nothing is decrypted or deleted.")),
}


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Change:
    choice: Annotated[Key, re.compile("(" + "|".join(SWITCHES) + "):(on|off)"), Shown(hidden=True)]


@dataclass(frozen=True)
class Choice:
    now: str
    means: str
    on: Offer | None
    off: Offer | None


@dataclass(frozen=True)
class Safety:
    asking: Annotated[str, Shown(label="Dangerous commands")]
    file: Annotated[str | None, Shown(label="Settings file", empty="In order.")]
    confirm: Annotated[Choice, Shown(label="Confirm dangerous commands")]
    suppress: Annotated[Choice, Shown(label="Suppress all safety warnings")]
    arrival: Annotated[Choice, Shown(label="Connect boards when they arrive")]
    identify: Annotated[Choice, Shown(label="Identify boards as soon as they connect")]
    macros: Annotated[Choice, Shown(label="Encrypt saved macros")]


@dataclass(frozen=True)
class State:
    effective: str
    unknown: bool

    def already(self, wanted):
        return not self.unknown and self.effective == wanted


def _states(reading, outcome):
    run_only = outcome is not None and outcome["state"] == "run_only"
    states = {}
    for name, switch in SWITCHES.items():
        field = f"{switch.section}.{switch.key}"
        if name == "macros":
            policy = secure_store.policy(reading)
            states[name] = State("off" if policy == "off" else "on", policy == "unsure")
        else:
            # A default used during a refusal is still unknown. Offer both choices until
            # the operator selects one for this run.
            unknown = (not reading.rejected.isdisjoint((field, switch.section))
                       or (run_only and field not in reading.saved))
            value = reading.values[switch.section][switch.key]
            states[name] = State("on" if value is True else "off", unknown)
    return states


def _choice(name, state: State, operator):
    switch = SWITCHES[name]
    now = state.effective.capitalize() + "."
    if state.unknown:
        now = f"Unknown. Treated as {state.effective} until you choose."
    if name == "macros":
        count = secure_store.macro_files()
        if count == 1:
            now += " 1 encrypted macro is stored here."
        elif count:
            now += f" {count} encrypted macros are stored here."

    def offer(wanted):
        if not operator or state.already(wanted):
            return None
        blocked = name == "macros" and wanted == "on" and not secure_store.opened()
        return change.offer(choice=f"{name}:{wanted}", label=switch.option(wanted).label,
                            blocked=BLOCKED if blocked else "")

    return Choice(now, switch.option(state.effective).means, offer("on"), offer("off"))


@panel.query("safety.read", label="Reload", menu=MENU, load="open", context=("document",))
def read(call, request: Empty) -> Reply[Safety]:
    with settings._WRITE_LOCK:
        reading = settings.read_settings()
        outcome = settings.recovery_outcome()
        states = _states(reading, outcome)
    asks = safety.confirmation_required(safety.LAB_ONLY, reading.values)
    choices = {name: _choice(name, state, call.access.role == "operator")
               for name, state in states.items()}
    return Reply(Safety("Ask first." if asks else "Do not ask.",
                        outcome["message"] if outcome else None, **choices), again=2)


def _subject(request):
    name, wanted = request.choice.split(":")
    states = _states(settings.read_settings(), settings.recovery_outcome())
    if states[name].already(wanted):
        raise Refused("conflict", "This is already set. Nothing was changed.")
    facts = {key: state.effective for key, state in states.items()}
    facts["wanted"] = wanted
    facts["unknown"] = ",".join(key for key, state in states.items() if state.unknown)
    if request.choice == "macros:on":
        if not secure_store.opened():
            raise Refused("unavailable", BLOCKED)
        gate = access_gate.gate_state()
        facts["kept"] = "yes" if gate["vault_kept_open"] else "no"
        facts["wipe"] = str(gate["duress_threshold"] or "")
    return Subject("safety", name, tuple(facts.items()))


def _subjects(call, request):
    with settings._WRITE_LOCK:
        return (_subject(request),)


def _checked(call, request):
    subject = _subject(request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "The safety settings changed elsewhere. Nothing was changed here.")
    return subject


def _review(call, request):
    with settings._WRITE_LOCK:
        subject = _checked(call, request)
    facts = dict(subject.facts)
    option = SWITCHES[subject.key].option(facts["wanted"])
    lines = [option.label + "?", option.means]
    if request.choice == "confirm:on" and facts["suppress"] == "on":
        lines.append("Nothing asks yet. Warnings are still suppressed.")
    if request.choice == "suppress:off" and facts["confirm"] == "off":
        lines.append("Nothing asks yet. “Confirm dangerous commands” is still off.")
    if request.choice in ("confirm:on", "suppress:off"):
        lines.append("Automatic rules armed while warnings were off stay armed.")
    if facts.get("kept") == "yes":
        lines.append("The gate was removed, so the app opens encrypted macros by itself and only "
                     "this account's file permissions protect them.")
    if facts.get("wipe"):
        lines.append(f"After {facts['wipe']} wrong secrets in a row the wipe you set destroys "
                     "encrypted macros.")
    return "\n".join(lines)


@panel.action("safety.set", WRITES, ADMIN, label="Change", menu=MENU, context=("document",),
              subjects=_subjects, review=_review)
def change(call, request: Change) -> str:
    with settings._WRITE_LOCK:
        before = _checked(call, request)
        switch = SWITCHES[before.key]
        wanted = dict(before.facts)["wanted"] == "on"
        try:
            settings.patch_settings({switch.section: {switch.key: wanted}})
            written = settings.last_change_written()
        except Exception:
            try:
                unchanged = _subject(request) == before
            except Exception:
                raise Uncertain() from None
            if unchanged:
                raise Refused("unavailable", "The settings file could not be written. "
                              "The earlier choice holds.") from None
            raise Uncertain() from None
    if written:
        return "Saved."
    return "Only until the app closes. The settings file cannot be written."
