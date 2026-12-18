"""Local-time quiet windows for Drive notifications and the settings preview."""

import re
from datetime import datetime

DEFAULT_HOURS = dict(enabled=False, start="22:00", end="06:00", days=list(range(7)))
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


def validate(hours):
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


def timing(hours, now):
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


def held(settings, temporary_until, clock):
    now = clock()
    if now < temporary_until:
        return True
    hours = settings.get("quiet_hours")
    if not hours:
        return False
    try:
        schedule = validate(hours)
    except ValueError:
        # Invalid saved preferences must not silently suppress notifications.
        return False
    return _active(schedule, datetime.fromtimestamp(now))
