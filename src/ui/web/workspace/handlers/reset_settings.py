"""Restore ordinary choices after a local operator reviews their removal."""

from collections import deque

from flask import request as http_request

from src.config import settings

from ..kit.commands import ADMIN, ERASES, Need, Panel, Refused, Subject, Uncertain
from .machine_settings import MACHINE, Empty

panel = Panel("preferences", "reset", "Reset settings")
STALE = "Settings changed. Review the reset again."
REVIEW = (
    "Reset settings to defaults? Keep the WiGLE token, WDG Wars token, Wardrift key and "
    "reporting identity, RuView address and RuView token, scanner boards, receiver "
    "corrections, LoRa names and node ID, disclaimer acknowledgement. Keep your Bluetooth "
    "history storage choice, vault location, Nmap path, handheld log import folder, BlueJammer "
    "control-map path and settings this version does not recognise.\n\n"
    "Reset the GPS service address, tshark program, SDR program paths, Aircraft decoder "
    "folder, aircraft source and range, serial and flash choices, this computer's Wi-Fi and "
    "Bluetooth scan switches, LoRa country, networks and sending, LoRa transmit power, scanner "
    "country and bands, listening, display, alert sounds and drive logging. Clear My alerts, "
    "Silenced, muted categories, drive ignore list and interface mode acknowledgement. "
    "Automatic uploads turn off. Update checks turn on. Files and remote recordings stay.\n"
    "Reset the safety switches. ‘Confirm dangerous commands’ turns on. ‘Suppress all safety "
    "warnings’, ‘Connect boards when they arrive’ and ‘Identify boards as soon as they "
    "connect’ turn off.\n"
    "If encrypted macros exist, the app cannot check the files, or it has kept an unreadable "
    "settings file (settings.unreadable-*.json), ‘Encrypt saved macros’ applies until you "
    "choose again. Otherwise, Reset turns off encryption for new macros. Anyone with file "
    "access can read plain macros. Existing macros stay as they are."
)

# A second tab may already have seen a change. Keep the previous revision per
# document for the refusal message. The dispatcher verifies the decision itself.
_reviews: deque[tuple[str, Subject]] = deque(maxlen=256)


def _observe(call, state: bytes) -> Subject:
    revision = call.services.get(MACHINE).revision("settings.reset", state)
    return Subject("settings", "reset", (("revision", str(revision)),))


def _subjects(call, request):
    with settings._WRITE_LOCK:
        try:
            subject = _observe(call, settings.reset_state())
        except settings.SettingsHeld:
            raise Refused("unavailable", settings.RESET_HELD) from None
        if http_request.headers.get("X-Workspace-Decision"):
            last = next((s for doc, s in reversed(_reviews) if doc == call.document_id), None)
            if last is not None and last != subject:
                raise Refused("stale", STALE)
        return (subject,)


def _checked(call, subject):
    if subject.encode() not in call.subjects:
        raise Refused("stale", STALE)


def _review(call, request):
    with settings._WRITE_LOCK:
        subject, = _subjects(call, request)
        _checked(call, subject)
        _reviews.append((call.document_id, subject))
    return REVIEW


@panel.action("preferences.reset", ERASES, ADMIN, label="Reset settings", menu=("Tools", "Settings"),
              context=("document",), subjects=_subjects, review=_review, needs=(
                  Need("localOnly", "Open the app on this computer with remote access off."),
                  Need("madeHere", "Use Preferences on the computer running the app."),
              ))
def reset(call, request: Empty) -> str:
    service = call.services.get(MACHINE)
    try:
        settings.reset_settings(check=lambda state: _checked(call, _observe(call, state)))
    except Refused:
        raise
    except settings.SettingsHeld:
        raise Refused("unavailable", settings.RESET_HELD) from None
    except settings.ResetFailed:
        raise Refused("unavailable", "Could not save the reset. The previous settings still apply.") from None
    except Exception:
        service.follow_checks()
        raise Uncertain() from None
    service.follow_checks()
    return "Settings reset."
