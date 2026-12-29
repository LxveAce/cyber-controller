"""Local Drive preferences and a Bluetooth replay on the listening clock."""

import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace

from flask import abort

from src.config import settings
from src.core.alerts.categories import load_categories
from src.core.alerts.classify import Verdict, tracker_name
from src.core.alerts.drive_watch import DriveWatch, _matches
from src.core.drive.recorder import IgnoreList
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.ui.web.alerts_api import DEFAULTS, UNREADABLE_LIST, review_digest

_EXAMPLE = Observation.ble(
    address="C2:00:00:00:00:01", address_type="random", name="Axon example",
    rssi=-68, mfgr_id=0x034D, heard_at=100, received_at=100, source=SourceRef("import", "example"),
)
_TONES = {"axon": "siren", "flock": "caw", "glasses": "ping", "adult": "oolala"}


def _defaults():
    return dict(categories=[row["key"] for row in load_categories() if row["default"]],
                tones=DEFAULTS["tones"], sounds=DEFAULTS["sounds"], mute=DEFAULTS["mute"])


def _summary(prefs):
    categories = prefs.get("categories") or _defaults()["categories"]
    return dict(minimum=prefs.get("min", "medium"), floor=prefs.get("floor", -100),
                again=prefs.get("again", 0), enabled=prefs.get("enabled", True),
                categories=[row["label"] for row in load_categories() if row["key"] in categories],
                tones=prefs.get("tones", True), overrides=len(prefs.get("sounds", {})),
                muted=len(prefs.get("mute", [])))


def _limits(data):
    if (data["minimum"] not in ("low", "medium", "high") or not -127 <= data["floor"] <= 0
            or not 0 <= data["again"] <= 86400):
        abort(400, "Check confidence, signal floor and repeat seconds.")
    return {"min": data["minimum"], "floor": data["floor"], "again": data["again"]}


def _verdict(notice):
    # The notice retains its verdict but not the original advertisement.
    return Verdict(notice["category"], notice["label"], notice["confidence"], "")


def _replay(prefs, drive, elapsed, pause, notice=None):
    if not 1 <= elapsed <= 86400 or not -1 <= pause <= elapsed:
        abort(400, "Unobserved time cannot exceed the interval between sightings.")
    observed = None if pause == -1 else elapsed - pause
    history = ["0 s · First Bluetooth sighting"]
    if observed is None:
        history.append("Listening interrupted · Unobserved time unknown")
    elif pause:
        history.append(f"{pause} s unobserved · Bluetooth paused")
    else:
        history.append("Continuous listening")

    # Feed only listening time into the repeat gate. Keep wall time on the history.
    watch = DriveWatch(FieldHub(), lambda: {}, ".")
    watch._settings = prefs
    watch._drive_settings = drive
    evidence = []
    watch._evidence = evidence
    recorder_filter = IgnoreList(drive.get("ignore", []))
    count = 0
    for offset in ([0] if observed is None else [0, observed]):
        at = _EXAMPLE.heard_at + offset
        sighting = replace(_EXAMPLE, heard_at=at, received_at=at)
        if notice:
            sighting = replace(sighting, kind=notice["transport"], name=notice["name"],
                               address=notice["key"], rssi=notice["rssi_peak"], mfgr_id=None)
            watch._consider(sighting.kind, sighting.address, sighting.name, sighting.rssi,
                            at, None, [_verdict(notice)], None, "")
        else:
            watch._process("observation", sighting)
        count += int(not recorder_filter.matches(sighting))
    notices = len(watch.feed().rows)
    if observed is None:
        history.append(f"{elapsed} s · Return unknown. Only the first sighting was evaluated.")
    elif notices == 2:
        history.append(f"{elapsed} s · Returned after {observed} s of listening")
    elif notices:
        history.append(f"{elapsed} s · No repeat after {observed} s of listening")
    else:
        history.append(f"{elapsed} s · No notice after {observed} s of listening")
    return dict(history=history, notices=notices, evidence=len(evidence), admitted=count,
                observed=observed, suppressed=sum(hit.state == "silenced" for hit in evidence))


def _preview(prefs, drive, data, rows):
    options = prefs | _limits(data)
    if data["defaults"]:
        options.update(_defaults())
    cases = {}
    for mode in ("effective", "silenced", "excluded"):
        alerts, recording = options, drive
        if mode == "silenced":
            alerts = options | {"skip": [_EXAMPLE.address]}
        if mode == "excluded":
            recording = drive | {"ignore": [_EXAMPLE.address]}
        cases[mode] = _replay(alerts, recording, data["elapsed"], data["pause"])
    result = dict(kind="driveAlertPreview", draft=data, policy=_summary(options), cases=cases)
    if data["notice"]:
        row = _find(rows, data["notice"])
        if row["transport"] in ("ble", "bt") and not row["incident"] and not row["key"].startswith("flood:"):
            result["selected"] = dict(
                confidence=row["confidence"], peak=row["rssi_peak"],
                replay=_replay(options, drive, data["elapsed"], data["pause"], row))
    if data["defaults"]:
        result["fallbacks"] = [f'{row["label"]} · {_TONES.get(row["key"], "blip")}'
                               for row in load_categories()]
    return result


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _notice(watch, row, prefs):
    key = row["key"]
    current = watch.lists()["skip"]
    saved = prefs.get("skip", [])
    reason = ""
    if (not key or key.startswith("flood:") or row["incident"] or row["state"] == "dismissed"
            or row["session_id"] != watch._session):
        reason = "This notice cannot be silenced individually."
    elif watch._silenced.get(key) is not None:
        reason = "Already silenced for this drive."
    elif any(entry != key and _matches(entry, key, row["name"]) for entry in current + saved):
        reason = "A Silenced list entry already covers this notice."
    elif key not in current and len(current) >= 32:
        reason = "The current Silenced list is full."
    duration = "saved" if key in saved else "session" if key in current else "off"
    label = tracker_name(_verdict(row)) or next(
        (item["label"] for item in load_categories() if item["key"] == row["category"]),
        "Drive notice")
    return dict(notice=row["id"], label=label, duration=duration, reason=reason,
                transport=row["transport"], at=row["time_utc"])


def _find(rows, notice):
    row = next((item for item in rows if item["id"] == notice), None)
    if not row:
        abort(409, "Notice no longer available. Reload drive alerts.")
    return row


def _change(watch, prefs, rows, data):
    row = _find(rows, data["notice"])
    item = _notice(watch, row, prefs)
    duration = data["duration"]
    if item["reason"] or duration not in ("session", "saved"):
        abort(400, item["reason"] or "Choose a silence duration.")
    if item["duration"] != (duration if data["undo"] else "off"):
        abort(409, "Silence changed. Reload drive alerts.")
    key = row["key"]

    def updated(entries):
        if data["undo"]:
            return [value for value in entries if value != key]
        if len(entries) >= 32:
            abort(409, "Silenced list full. No entry was replaced.")
        return [key, *entries]

    current = updated(watch.lists()["skip"])
    changes = {"skip": updated(prefs.get("skip", []))} if duration == "saved" else {}
    return current, changes


def bind(services):
    def run(call, *, review=False):
        field = services.field
        watch = field.service("alert_watch")
        action = call.command["id"].split(".")[1]
        data = call.request
        # DriveWatch.start and set_lists take the watch lock before the settings lock.
        with watch._lock if watch else nullcontext(), settings._WRITE_LOCK:
            reading = settings.read_settings()
            local = reading.values
            if action == "silence" and data["duration"] == "saved":
                if isinstance(local, settings.UnconfirmedSettings):
                    abort(409, local.message)
                if not reading.rejected.isdisjoint(("alerts", "alerts.skip")):
                    abort(409, UNREADABLE_LIST)
            prefs = local.get("alerts", {})
            drive = local.get("drive", {})
            running = watch is not None and watch.running()
            active = watch._settings if running else None
            rows = list(reversed(watch.feed().rows)) if running else []

            def version():
                return _digest([prefs, drive.get("ignore", []), watch._session if running else None,
                                watch._settings if running else None, _defaults()])

            if action != "load" and version() != data["versionKey"]:
                abort(409, "Drive preferences changed. Reload drive alerts.")
            if action == "preview":
                if "drive.ignore" in reading.rejected:
                    abort(409, "Saved Drive exclusions could not be read. Check settings and try again.")
                return _preview(prefs, drive, data, rows)
            current = None
            changes = {}
            if action == "save":
                changes = _limits(data)
            elif action == "reset":
                changes = _defaults()
            elif action == "silence":
                current, changes = _change(watch, prefs, rows, data)
            if action != "load":
                subjects = ("drive-alerts:" + review_digest(reading, prefs, [version(), data, current]),)
                if review:
                    return subjects
                if call.subjects != subjects:
                    abort(409, "Selection changed. Reload drive alerts.")
            if changes:
                prefs = field.patch_settings({"alerts": changes})["alerts"]
            if current is not None:
                # The watch snapshots settings at start. Only a saved exception crosses drives.
                watch._settings = {**active, "skip": current}
            state = watch.status() if watch else {}
            return dict(kind="driveAlertPolicy", action=action, versionKey=version(),
                        local=_summary(prefs), written=settings.last_change_written(),
                        active=_summary(active) if running else None,
                        excluded=len(drive.get("ignore", [])), saved=len(prefs.get("skip", [])),
                        watchAvailable=watch is not None, dropped=state.get("dropped", 0),
                        errors=state.get("errors", 0), quiet=state.get("quiet", False),
                        notices=[_notice(watch, row, prefs) for row in rows])

    def notes(call):
        data = call.request
        if call.command["id"] == "driveAlerts.reset":
            choices = _summary(_defaults())["categories"]
            return ("Restore " + ", ".join(choices) + ". Enable sounds, use every default tone "
                    "and unmute all categories. Keep saved clips, exceptions and past evidence.")
        if call.command["id"] == "driveAlerts.save":
            again = data["again"]
            timing = f"repeat after at least {max(600, again)} seconds" if again else "no repeats"
            return f'Future drives · {data["minimum"]} confidence or higher, {data["floor"]} dBm, {timing}.'
        verb = "Undo silence for" if data["undo"] else "Silence"
        duration = "this drive only" if data["duration"] == "session" else "this and future drives"
        return f'{verb} the address of notice {data["notice"]} for {duration}. Keep evidence.'

    def write(call):
        return run(call)

    def preview(call):
        return run(call)

    write.classify = lambda call: ({"WRITES"}, set())
    write.subjects = lambda call: run(call, review=True)
    write.review = notes
    preview.classify = lambda call: ({"READ"}, set())
    return {"driveAlerts.load": run, "driveAlerts.preview": preview,
            "driveAlerts.save": write, "driveAlerts.reset": write, "driveAlerts.silence": write}
