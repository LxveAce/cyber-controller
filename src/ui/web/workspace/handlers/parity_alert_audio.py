"""Review alert assignments and prepare local audio for the Notifications workspace."""

import base64
import hashlib
import io
import json
import wave
from uuid import uuid4

from flask import abort
from werkzeug.exceptions import HTTPException

from src.config import settings
from src.core.alerts.categories import load_categories
from src.core.drive.recorder import _BATTERY, _BATTERY_ERROR, _WRITE_ERROR
from src.core.field import files
from src.ui.web import alerts_api

_DEFAULT = {"flock": "caw", "axon": "siren", "glasses": "ping", "adult": "oolala"}
_VOLUME = {"off": 0, "low": 20, "medium": 45, "kinda": 70, "high": 100}
_LEVELS = (20, 35, 45, 70, 100)
_FAULTS = {_BATTERY: "hilo", _BATTERY_ERROR: "siren", _WRITE_ERROR: "siren"}


def _library():
    try:
        clips = {}
        for stem in alerts_api._clips():
            path = alerts_api._clip(stem)
            stat = path.stat()
            if stat.st_nlink == 1 and 0 < stat.st_size <= alerts_api.MAX_WAV:
                clips[stem] = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
        return clips
    except (OSError, HTTPException):
        abort(503, "Cannot read the local sound library.")


def _choices(field):
    prefs = field.load_settings().get("alerts", {})
    sounds = prefs.get("sounds", {})
    levels = prefs.get("audio_levels", {})
    speech = prefs.get("audio_speech", [])
    rows = []
    for item in load_categories():
        key = item["key"]
        choice = sounds.get(key, "speech" if key in speech else "")
        rows.append(dict(category=key, label=item["label"], choice=choice,
                         fallback=_DEFAULT.get(key, "blip"), muted=key in prefs.get("mute", []),
                         level=levels.get(key, 0)))
    return dict(categories=rows, enabled=prefs.get("tones", True),
                survey=prefs.get("survey_audio", False), volume=prefs.get("volume", "medium"))


def _state(field):
    state = _choices(field)
    clips = _library()
    state.update(levels=_LEVELS, tones=alerts_api.TONES, volumes=_VOLUME,
                 clips=[dict(clip=name, used=[row["label"] for row in state["categories"]
                                              if row["choice"] == "my:" + name]) for name in clips])
    state["stamp"] = hashlib.sha256(json.dumps([state, clips], sort_keys=True).encode()).hexdigest()
    return state


def _quiet(field):
    watch = field.service("alert_watch")
    return watch is None or watch.status()["quiet"]


def _cue(state, row, source, quiet):
    tone = row["choice"] or row["fallback"]
    level = row["level"] or _VOLUME[state["volume"]]
    reason = ""
    if quiet:
        reason = "Quiet mode is on or unavailable."
    elif not state["enabled"] or state["volume"] == "off":
        reason = "Shared sound is off."
    elif source == "Survey" and not state["survey"]:
        reason = "Survey audio is off."
    elif row["muted"]:
        reason = "Category muted."
    elif tone == "silent":
        reason = "Silence selected."
    return dict(label=source + " · " + row["label"], tone=tone, level=level, reason=reason,
                critical=False)


def _current(field):
    state = _choices(field)
    quiet = _quiet(field)
    rows = {row["category"]: row for row in state["categories"]}
    cues = []
    watch = field.service("alert_watch")
    recon = field.service("recon")
    for source, events in (("Drive", reversed(watch.feed().rows) if watch else ()),
                           ("Survey", recon.state()["history"] if recon else ())):
        seen = set()
        for event in events:
            key = event["category"]
            if event["state"] != "new" or key not in rows or key in seen:
                continue
            seen.add(key)
            cues.append(_cue(state, rows[key], source, quiet))
    drive = field.service("drive")
    active = drive._active if drive else None
    if active:
        for warning in active.recorder.warnings():
            if warning.text not in _FAULTS:
                continue
            row = dict(label=warning.text, choice=_FAULTS[warning.text],
                       muted=warning.acknowledged, level=0)
            cue = _cue(state, row, "Drive", quiet)
            if warning.acknowledged:
                cue["reason"] = "Acknowledged."
            cues.append(dict(cue, critical=True))
    return dict(kind="currentAudio", cues=cues)


def _upload(data):
    stem, suffix = data["filename"][:-4], data["filename"][-4:].lower()
    if suffix not in (".wav", ".mp3") or not alerts_api._valid_stem(stem) or not stem.isprintable():
        abort(400, "Choose a WAV or MP3 with a valid local name.")
    try:
        pcm = base64.b64decode(data["content"], validate=True)
    except ValueError:
        abort(400, "Invalid audio samples.")
    if not 1 <= len(pcm) <= 40000 or min(pcm) == max(pcm):
        abort(400, "Choose a short, audible clip.")
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams((1, 1, 8000, 0, "NONE", ""))
        target.writeframes(pcm)
    return stem, output.getvalue()


def _check(field, data):
    state = _state(field)
    if state["stamp"] != data["stamp"]:
        abort(409, "Audio choices changed. Load alert audio again.")
    clips = {item["clip"]: item for item in state["clips"]}
    if "filename" in data:
        stem, _ = _upload(data)
        names = alerts_api._clips()
        if len(names) >= 20 or any(name.casefold() == stem.casefold() for name in names):
            abort(409, "The library is full or that name already exists.")
    elif "clip" in data:
        if data["clip"] not in clips:
            abort(409, "Clip unavailable. Load alert audio again.")
    else:
        choices = {"", "silent", "speech", *alerts_api.TONES, *("my:" + name for name in clips)}
        if (not any(row["category"] == data["category"] for row in state["categories"])
                or data["choice"] not in choices or data["level"] not in (0, *_LEVELS)
                or data["volume"] not in _VOLUME or data.get("source", "Drive") not in ("Drive", "Survey")):
            abort(400, "Check the category, sound and volume.")
    return state


def _publish(stem, wav):
    target = alerts_api._clip(stem)
    pending = target.with_name(uuid4().hex + ".part")
    try:
        files.atomic_write_private(pending, wav)
        try:
            files.promote(pending, target)
        except OSError:
            files.remove_file(pending, reason="Discard the unpublished audio copy")
            raise
    except OSError:
        abort(409, "Cannot add this clip. No existing clip was replaced.")


def _remove(field, clip, sounds):
    path = alerts_api._clip(clip)
    remaining = {key: tone for key, tone in sounds.items() if tone != "my:" + clip}
    try:
        if remaining != sounds:
            field.patch_settings({"alerts": {"sounds": remaining}})
            if not settings.last_change_written():
                raise OSError
        files.remove_file(path, reason="Confirmed removal of a local alert clip")
    except OSError:
        if remaining != sounds:
            field.patch_settings({"alerts": {"sounds": sounds}})
        abort(409, "Cannot remove the clip. Reload to check assignments.")


def bind(services):
    def load(call):
        return dict(kind="audioSettings", **_state(services.field))

    def notices(call):
        return _current(services.field)

    def preview(call):
        data = call.request
        state = _check(services.field, data)
        row = next(row for row in state["categories"] if row["category"] == data["category"])
        cue = _cue(state | data, row | data, data["source"], _quiet(services.field))
        return dict(kind="audioPreview", cues=[cue])

    def subjects(call):
        state = _check(services.field, call.request)
        refs = ["alert-audio:" + state["stamp"]]
        if "clip" in call.request:
            path = alerts_api._clip(call.request["clip"])
            refs.append("clip:" + hashlib.sha256(path.read_bytes()).hexdigest())
        return tuple(refs)

    def review(call):
        data = call.request
        state = _check(services.field, data)
        if "filename" in data:
            stem, wav = _upload(data)
            return f"Save {stem}.wav as mono audio ({(len(wav) - 44) / 8000:.2f} seconds). Keep the original."
        if "clip" in data:
            item = next(item for item in state["clips"] if item["clip"] == data["clip"])
            usage = "Restore defaults for " + ", ".join(item["used"]) if item["used"] else "No assignments"
            return f"Remove {item['clip']}.wav from the library. {usage}."
        label = next(row["label"] for row in state["categories"] if row["category"] == data["category"])
        return f"Change {label} for Drive and Survey. Shared volume and sound switches affect all categories."

    def change(call):
        field, data = services.field, call.request
        with settings._WRITE_LOCK:
            if subjects(call) != call.subjects:
                abort(409, "The sound library changed. Review again.")
            prefs = field.load_settings().get("alerts", {})
            sounds = dict(prefs.get("sounds", {}))
            if "filename" in data:
                _publish(*_upload(data))
                return dict(load(call), message="Local clip added.")
            if "clip" in data:
                _remove(field, data["clip"], sounds)
                return dict(load(call), message="Clip removed. Affected categories use defaults.")
            key, choice = data["category"], data["choice"]
            levels = dict(prefs.get("audio_levels", {}))
            levels[key] = data["level"]
            speech = set(prefs.get("audio_speech", [])) - {key}
            muted = set(prefs.get("mute", [])) - {key}
            if data["muted"]:
                muted.add(key)
            sounds.pop(key, None)
            if choice == "speech":
                speech.add(key)
            elif choice:
                sounds[key] = choice
            field.patch_settings({"alerts": dict(tones=data["enabled"], volume=data["volume"],
                                                 survey_audio=data["survey"], sounds=sounds,
                                                 mute=sorted(muted), audio_levels=levels,
                                                 audio_speech=sorted(speech))})
            message = "Audio choices saved." if settings.last_change_written() else "Changes apply until exit."
            return dict(load(call), message=message)

    def classify(call):
        _check(services.field, call.request)
        return {"ERASES" if "clip" in call.request else "WRITES"}, set()

    preview.classify = lambda call: ({"READ"}, set())
    change.classify = classify
    change.subjects = subjects
    change.review = review
    return {"alertAudio.load": load, "alertAudio.notices": notices, "alertAudio.preview": preview,
            "alertAudio.save": change, "alertAudio.add": change, "alertAudio.remove": change}
