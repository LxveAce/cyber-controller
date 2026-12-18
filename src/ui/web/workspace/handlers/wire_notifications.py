"""Reviewed Drive notification lists and local quiet hours."""

import hashlib
import json
import re
from datetime import datetime

from flask import abort
from werkzeug.exceptions import HTTPException

from src.config import settings
from src.core.alerts.drive_watch import MAC
from src.ui.web import alerts_api
from src.ui.web.workspace.handlers import route_policy

# Both lists are committed together by DriveWatch.set_lists.
LISTS = {"watch": ("My alerts", 8, 32), "skip": ("Silenced", 32, 64)}
WEEK = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DEFAULT_HOURS = dict(enabled=False, start="22:00", end="06:00", days=list(range(7)))
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
HOURS_NOTICE = "Drive can save this schedule but does not silence alerts automatically yet."


def _validate(hours):
    if (not isinstance(hours, dict) or hours.keys() != DEFAULT_HOURS.keys()
            or type(hours["enabled"]) is not bool):
        raise ValueError("Check the quiet hours settings.")
    for key in ("start", "end"):
        value = hours[key]
        if not isinstance(value, str) or not TIME.fullmatch(value):
            raise ValueError("Use 24-hour times from 00:00 through 23:59.")
    if hours["start"] == hours["end"]:
        raise ValueError("Choose different start and end times.")
    days = hours["days"]
    if (not isinstance(days, list) or not 1 <= len(days) <= 7
            or any(type(day) is not int or not 0 <= day <= 6 for day in days)
            or len(days) != len(set(days))):
        raise ValueError("Choose one or more different start days.")
    return dict(hours, days=sorted(days))


def _active(hours, local):
    if not hours["enabled"]:
        return False
    day = local.weekday()
    minute = f"{local.hour:02}:{local.minute:02}"
    start, end = hours["start"], hours["end"]
    if start < end:
        return day in hours["days"] and start <= minute < end
    return ((minute >= start and day in hours["days"])
            or (minute < end and (day - 1) % 7 in hours["days"]))


def _now():
    return datetime.now()


def _timing(hours, now):
    if not hours["enabled"]:
        return False, None
    active = _active(hours, now)
    # Walk elapsed minutes so both folds of a repeated hour are real candidates.
    # A skipped window can leave the next occurrence a second week away.
    minute = int(now.timestamp() // 60)
    for delta in range(1, 15 * 24 * 60 + 1):
        local = datetime.fromtimestamp((minute + delta) * 60, now.tzinfo)
        if _active(hours, local) != active:
            if local.tzinfo is None:
                local = local.astimezone()
            return active, local.isoformat(timespec="minutes")
    return active, None


def _stored_hours(field):
    value = field.load_settings().get("alerts", {}).get("quiet_hours", DEFAULT_HOURS)
    try:
        return _validate(value)
    except ValueError:
        abort(409, "The saved quiet hours are invalid. Check notification settings.")


def _requested_hours(call):
    data = call.request
    try:
        days = json.loads(data["days"])
    except (ValueError, RecursionError):
        abort(400, "Choose the days when quiet hours start.")
    try:
        return _validate(dict(enabled=data["enabled"], start=data["start"],
                              end=data["end"], days=days))
    except ValueError as error:
        abort(400, str(error))


def _hours_result(hours):
    now = _now()
    active, change = _timing(hours, now)
    return dict(kind="quietHours", hours=hours, active=active, nextChange=change,
                checkedAt=now.isoformat(timespec="minutes"), notice=HOURS_NOTICE,
                revision=route_policy._revision(hours)[0])


def _entries(key, entries):
    _, limit, width = LISTS[key]
    try:
        return alerts_api._entries(entries, limit, width)
    except HTTPException as error:
        if error.response is None:
            raise
        abort(error.response.status_code, error.response.get_json()["error"])


def _lists(field):
    alerts = field.load_settings().get("alerts", {})
    values = {key: alerts.get(key, []) for key in LISTS}
    for key, rows in values.items():
        if rows != _entries(key, rows):
            abort(409, "Check the saved lists before editing.")
    return values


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
        written = route_policy._write(services.field, call, {"quiet_hours": hours}, hours_subjects)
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
        values = _lists(services.field)
        if _subjects(values) != call.subjects:
            abort(409, "The lists changed. Reload preferences.")
        _edit(call, values)
        action = call.command["id"]
        entry = call.request["entry"].strip()
        kind = _type(key, entry).lower()
        if action == "notifications.replace":
            return (f"Replace the oldest silenced entry with this {kind}. "
                    "The old entry can trigger notices again. Survey records stay unchanged.")
        if action == "notifications.remove":
            position = values[key].index(entry) + 1
            return (f"Remove the {kind} in row {position} from {title}. "
                    "Survey records stay unchanged.")
        return f"Add this {kind} to {title}. This uses {len(values[key]) + 1} of {limit} places."

    def save(call):
        watch = services.field.service("alert_watch")
        if watch is None or watch.patch_settings is None:
            abort(503, "Drive alert settings are unavailable.")
        # DriveWatch also takes its lock before reading or patching settings.
        with watch._lock, settings._WRITE_LOCK:
            current = _lists(services.field)
            if _subjects(current) != call.subjects:
                abort(409, "The lists changed. Reload preferences.")
            updated = _edit(call, current)
            saved = watch.set_lists(updated["watch"], updated["skip"])
            written = settings.last_change_written()
        key = call.request["list"]
        return {"kind": "notificationLists", "list": key, "written": written,
                "type": _type(key, call.request["entry"].strip()), "count": len(saved[key]),
                "watch": saved["watch"], "skip": saved["skip"]}

    save.subjects = subjects
    save.classify = classify
    save.review = review
    return {"notifications.add": save, "notifications.replace": save,
            "notifications.remove": save, "notifications.hours": load_hours,
            "notifications.saveHours": save_hours}
