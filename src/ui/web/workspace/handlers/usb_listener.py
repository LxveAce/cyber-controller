"""Choose a local USB receiver for standalone LoRa listening."""

import sys
from dataclasses import dataclass
from typing import Annotated, Literal

from src.config.settings_schema import rejected_in
from src.core.lora import radios, session
from src.ui.web import gate_api, lora_api

from ..kit.commands import (
    STOP,
    WRITES,
    Limit,
    Need,
    Offer,
    Panel,
    Refused,
    Shown,
    Subject,
    Text,
    Words,
)
from .meshradio import DOC, Empty, Ref, _key
from .wire_radios import _radio_id

panel = Panel("lora", "usb-listener", "USB listener", above="lo-ra-health", note=(
    "Listen on this computer. Stop before changing plans. Stopping clears received chat and "
    "cancels queued messages. It cannot recall bytes already sent. Names and messages are unverified."))
RUN = ("Run", "Devices", "LoRa")
LOCAL = (Need("local", "Use this computer with remote access off."),)
DRIVE = "Drive controls this radio. Stop the session in Drive."
CHANGED = "Radio changed or stopped. Refresh USB radios and choose again."


@dataclass(frozen=True)
class Device:
    id: str
    start: Offer


@dataclass(frozen=True)
class Inventory:
    status: str
    running: Annotated[bool, Shown(hidden=True)]
    preferences: str
    choices: Annotated[list[Device], Shown(hidden=True)]


@dataclass(frozen=True)
class Start:
    radio: Ref
    country: Annotated[Text, Limit(low=2, high=2), Shown(label="Country code (two letters)")]
    plan: Annotated[Literal["all", "longfast", "longturbo", "meshcore", "meshtastic"],
                    Words({"all": "All default channels", "longfast": "LongFast",
                           "longturbo": "LongTurbo", "meshcore": "MeshCore",
                           "meshtastic": "Meshtastic"})]
    lorawan: Annotated[bool, Shown(label="Include LoRaWAN (receive only)")]


@dataclass(frozen=True)
class State:
    phase: Annotated[str, Shown(hidden=True)]
    radio: Annotated[str, Shown(hidden=True)]
    reason: Annotated[str, Shown(hidden=True)]
    saved: Annotated[bool, Shown(hidden=True)]


def _service(call):
    service = call.services.field.service("lora")
    if service is None:
        raise Refused("unavailable", "LoRa is unavailable.")
    return service


def _choices(call, stops):
    try:
        devices = radios.list_radios()
    except OSError:
        raise Refused("unavailable", "Could not check USB radios.") from None
    for index, device in enumerate(devices):
        radio = _radio_id(device)
        name = device["product"] or device["kind"]
        label = f"{name} ({radio})"
        if not session._Selection.identify(device, devices):
            label += " · USB address only"
        for auto in ([True, False] if not index else [False]):
            key = _key(call, "listen", stops, device, auto)
            yield key, device, "Auto · " + label if auto else label


def _status(state):
    if state["session_id"] is not None:
        return DRIVE
    health = state["health"]
    if state["running"]:
        if health["phase"] == "paused":
            return f"Reception paused. Retry {health['attempts']} of {health['limit']}."
        return ("Resumed on " if health["resumes"] else "Listening on ") + state["radio_id"] + "."
    if health["phase"] == "selection":
        return "Reception lost. Select a radio again."
    return ""


@panel.query("lora.radios", label="Refresh USB radios", menu=("Tools", "Devices", "LoRa"),
             context=DOC, load="open")
def inventory(call, request: Empty) -> Inventory:
    service = _service(call)
    listing = list(_choices(call, service.stops))
    state = service.status()
    status = _status(state)
    choices = []
    if not state["running"] and state["session_id"] is None:
        if not listing:
            status = ("USB LoRa discovery requires Linux." if sys.platform == "win32"
                      else "No USB LoRa radio found.")
        elif call.access.role == "operator" and call.access.capabilities.get("local"):
            choices = [Device(key, listen.select(radio=key, label=label))
                       for key, _, label in listing]
        else:
            status = "A local operator can start listening."
    settings = call.services.field.load_settings()
    saved = lora_api._preferences(settings.get("lora", {}))
    prefs = "No listening plan saved."
    if rejected_in(settings, "lora.country", "lora.networks", "lora.lorawan"):
        prefs = "Saved options are damaged. Choose a new plan."
    elif saved["country"]:
        prefs = saved["country"] + " · " + (", ".join(saved["networks"]) or "default")
        if saved["lorawan"]:
            prefs += " · LoRaWAN"
    return Inventory(status or "Choose a radio and listening plan.", state["running"], prefs, choices)


def _selected(call, request):
    service = _service(call)
    state = service.status()
    if state["session_id"] is not None:
        raise Refused("conflict", DRIVE)
    if state["running"]:
        raise Refused("conflict", "Stop listening before changing the plan.")
    stops = service.stops
    for key, device, label in _choices(call, stops):
        if key == request.radio:
            return dict(device), label, stops
    raise Refused("stale", CHANGED)


def _options(request):
    try:
        return lora_api._listen_options(dict(country=request.country, networks=[request.plan],
                                             lorawan=request.lorawan))
    except ValueError as error:
        raise Refused("invalid", str(error)) from None


def _subjects(call, request):
    device, _, _ = _selected(call, request)
    return (Subject("radio", _radio_id(device), (("selection", request.radio),)),)


def _review(call, request):
    _, label, _ = _selected(call, request)
    options = _options(request)
    turns = session._turns(options)
    if request.lorawan and not any(t["network"] == "lorawan" for t in turns):
        raise Refused("invalid", "LoRaWAN is unavailable here.")
    profiles = ", ".join(f"{t['label']} {t['freq_hz'] / 1e6:g} MHz" for t in turns)
    return f"Start {label} in {options['country']} on {profiles} and save these listening options?"


@panel.action("lora.listen", WRITES, label="Listen", menu=RUN, shortcut="F5", context=DOC,
              needs=LOCAL, subjects=_subjects, review=_review,
              classify=lambda call, request: ({WRITES}, set()))
def listen(call, request: Start) -> State:
    field = call.services.field
    gate_api.asked_here(field.local_only, field.behind_proxy, "A LoRa radio can be opened")
    device, _, stops = _selected(call, request)
    radio = _radio_id(device)
    result, code = lora_api.start_listening(field, radio, _options(request), reviewed=device,
                                             stops=stops, stopped=call.stopped)
    if not result.get("running"):
        reason = result.get("error") or result.get("reason")
        words = {"denied": "Access to the USB radio was denied.", "busy": "USB radio is busy.",
                 "absent": "USB radio disconnected. Choose again."}
        raise Refused("conflict", words.get(reason, reason or "Could not start listening."))
    return State("listening", radio, result.get("error", f"Started {radio} and saved listening options."), code == 200)


@panel.action("lora.stop", STOP, label="Stop listening", menu=RUN, shortcut="Shift+F5", context=DOC)
def stop(call, request: Empty) -> State:
    result, code = lora_api.stop_listening(call.services.field)
    if code != 200:
        raise Refused("conflict", result["error"])
    return State("stopped", "", "Listener stopped.", False)
