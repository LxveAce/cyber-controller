"""Reviewed Drive notification lists and local quiet hours.

Store future fields beside quiet_hours. An unknown key inside it makes the
schedule unreadable to this build.
"""

import hashlib
import json
from contextlib import nullcontext
from datetime import datetime

from flask import abort

from src.config import settings
from src.core.alerts import quiet_hours
from src.core.alerts.drive_watch import MAC
from src.ui.web import alerts_api
from src.ui.web.workspace.handlers import route_policy

LISTS = alerts_api.PERSONAL_LISTS
WEEK = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HOURS_NOTICE = ("An alert held during quiet hours is announced the next time that device is heard "
                "after they end.")


def _now():
    return datetime.now()


def _stored_hours(field):
    return field.load_settings().get("alerts", {}).get("quiet_hours", quiet_hours.DEFAULT_HOURS)


def _requested_hours(call):
    data = call.request
    try:
        days = json.loads(data["days"])
    except (ValueError, RecursionError):
        abort(400, "Choose the days when quiet hours start.")
    try:
        return quiet_hours.validate(dict(enabled=data["enabled"], start=data["start"],
                                         end=data["end"], days=days))
    except ValueError as error:
        abort(400, str(error))


def _hours_result(value):
    hours, unreadable = quiet_hours.saved(value)
    now = _now()
    active, change = quiet_hours.timing(hours, now)
    return dict(kind="quietHours", hours=hours, active=active, nextChange=change,
                nextChangeLocal=quiet_hours.local_label(change, now),
                checkedAt=now.isoformat(timespec="minutes"), notice=HOURS_NOTICE,
                unreadable=unreadable, revision=route_policy._revision(value)[0])


def _entries(key, entries):
    _, limit, width = LISTS[key]
    try:
        return alerts_api.checked_entries(entries, limit, width)
    except ValueError as error:
        abort(400, str(error))


def _lists(field):
    view = field.load_settings()
    if isinstance(view, settings.UnconfirmedSettings):
        abort(409, view.message)
    alerts = view.get("alerts", {})
    return {key: alerts.get(key, []) for key in LISTS}


def _subjects(values):
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    return ("notification-lists:" + digest,)


def _type(key, entry):
    if MAC.fullmatch(entry.replace("-", ":")):
        return "Address"
    if key == "watch" and ("*" in entry or "?" in entry):
        return "Pattern"
    return "Name"


def _edit(call, values):
    key = call.request["list"]
    title, limit, _ = LISTS[key]
    rows = values[key]
    entry = _entries(key, [call.request["entry"]])[0]
    action = call.command["id"]
    if action == "notifications.remove":
        if entry not in rows:
            abort(409, "This entry changed. Reload preferences.")
        updated = [value for value in rows if value != entry]
    elif action == "notifications.replace":
        if key != "skip" or len(rows) != limit or rows[-1] != call.request["oldest"]:
            abort(409, "The oldest silenced entry changed. Reload preferences.")
        if entry.casefold() == rows[-1].casefold():
            abort(400, "This entry is already silenced.")
        updated = [entry, *rows[:-1]]
    else:
        if len(rows) == limit:
            abort(409, f"{title} is full. Review the list before adding another entry.")
        updated = [entry, *rows]
    return {**values, key: _entries(key, updated)}


def bind(services):
    def load_hours(call):
        return _hours_result(_stored_hours(services.field))

    def hours_subjects(call):
        revision = route_policy._revision(_stored_hours(services.field))
        if revision[0] != call.request["revision"]:
            abort(409, "Quiet hours changed. Reload quiet hours and review your choices.")
        return revision

    def classify_hours(call):
        _requested_hours(call)
        return {"WRITES"}, set()

    def review_hours(call):
        hours = _requested_hours(call)
        days = ", ".join(WEEK[day] for day in hours["days"])
        state = "Enable" if hours["enabled"] else "Disable"
        overnight = " the next day" if hours["start"] > hours["end"] else ""
        return (f"{state} quiet hours from {hours['start']} to {hours['end']}{overnight} "
                f"in local time, starting on {days}. {HOURS_NOTICE} "
                "Temporary quiet mode stays unchanged.")

    def save_hours(call):
        hours = _requested_hours(call)
        field = services.field
        watch = field.service("alert_watch")
        with watch.edit_preferences() if watch is not None else nullcontext():
            changes = {"quiet_hours": hours}
            written = route_policy._write(field, call, changes, hours_subjects)
            if watch is not None:
                watch.set_quiet_hours(hours)
        return dict(_hours_result(hours), written=written)

    save_hours.classify = classify_hours
    save_hours.subjects = hours_subjects
    save_hours.review = review_hours

    def classify(call):
        if call.scope != "notifications" or not call.access.capabilities.get("local"):
            abort(403, "Edit notification lists on this computer.")
        if call.request["list"] not in LISTS:
            abort(400, "Choose My alerts or Silenced.")
        return ({"WRITES"} if call.command["id"] == "notifications.add" else {"ERASES"}), set()

    def subjects(call):
        return _subjects(_lists(services.field))

    def review(call):
        key = call.request["list"]
        title, limit, _ = LISTS[key]
        raw = _lists(services.field)
        if _subjects(raw) != call.subjects:
            abort(409, "The lists changed. Reload preferences.")
        values, unreadable = alerts_api.saved_lists(raw)
        warning = (f"{title} could not be read and will be replaced starting from an empty list. "
                   if key in unreadable else "")
        _edit(call, values)
        action = call.command["id"]
        entry = call.request["entry"].strip()
        kind = _type(key, entry).lower()
        if action == "notifications.replace":
            return (f"{warning}Replace the oldest silenced entry with this {kind}. "
                    "The old entry can trigger notices again. Survey records stay unchanged.")
        if action == "notifications.remove":
            position = values[key].index(entry) + 1
            return (f"{warning}Remove the {kind} in row {position} from {title}. "
                    "Survey records stay unchanged.")
        return f"{warning}Add this {kind} to {title}. This uses {len(values[key]) + 1} of {limit} places."

    def save(call):
        watch = services.field.service("alert_watch")
        if watch is None or watch.patch_settings is None:
            abort(503, "Drive alert settings are unavailable.")
        # DriveWatch also takes its lock before reading or patching settings.
        with watch.edit_preferences(), settings._WRITE_LOCK:
            current = _lists(services.field)
            if _subjects(current) != call.subjects:
                abort(409, "The lists changed. Reload preferences.")
            values, _ = alerts_api.saved_lists(current)
            updated = _edit(call, values)
            key = call.request["list"]
            watch.set_lists(**{key: updated[key]})
            written = settings.last_change_written()
        return {"kind": "notificationLists", "list": key, "written": written,
                "type": _type(key, call.request["entry"].strip()), "count": len(updated[key]),
                "watch": updated["watch"], "skip": updated["skip"]}

    save.subjects = subjects
    save.classify = classify
    save.review = review
    return {"notifications.add": save, "notifications.replace": save,
            "notifications.remove": save, "notifications.hours": load_hours,
            "notifications.saveHours": save_hours}
