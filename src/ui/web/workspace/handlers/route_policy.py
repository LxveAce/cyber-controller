"""Saved category policy and a bounded offline replay for Notifications."""

import hashlib
import json

from flask import abort
from werkzeug.exceptions import HTTPException

from src.config import settings as app_settings
from src.core.alerts.categories import load_categories
from src.core.alerts.classify import GRADES
from src.core.alerts.recon import _DEFAULT_CATEGORIES, _RECON_CATEGORIES, replay_policy
from src.ui.web import alerts_api

SAMPLE = (
    {"category": "flock", "confidence": "low", "label": "Camera hint"},
    {"category": "axon", "confidence": "medium", "label": "Body camera hint"},
    {"category": "drone", "confidence": "high", "label": "Aircraft hint"},
    {"category": "adult", "confidence": "low", "label": "Device hint"},
)


def _decode(value):
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        abort(400, "Check the notification preferences.")


def _selection(value, allowed):
    rows = _decode(value)
    if (not isinstance(rows, list) or len(rows) > len(allowed)
            or not all(isinstance(row, str) and row in allowed for row in rows)
            or len(rows) != len(set(rows))):
        abort(400, "Choose valid categories.")
    return rows


def _options(request):
    drive_allowed = {row["key"] for row in load_categories()}
    drive = _selection(request["drive"], drive_allowed)
    if not drive:
        abort(400, "Choose at least one Drive category.")
    recon = _selection(request["recon"], _RECON_CATEGORIES)
    display, notice = request["display"], request["notice"]
    if display not in GRADES or notice not in GRADES or "none" in (display, notice):
        abort(400, "Choose low, medium or high grades.")
    return drive, recon, display, notice


def _current(alerts):
    kinds = load_categories()
    drive = alerts.get("categories") or [row["key"] for row in kinds if row["default"]]
    recon = alerts.get("recon_categories", sorted(_DEFAULT_CATEGORIES))
    return {
        "drive": drive, "recon": recon,
        "display": alerts.get("recon_display_min", "low"),
        "notice": alerts.get("recon_alert_min", "medium"),
    }


def _view(options):
    drive, recon, display, notice = options
    result = replay_policy(SAMPLE, drive, recon, display, notice)
    return {"sample": list(SAMPLE), "drive": result["drive"],
            "recon_display": result["recon_display"], "recon_notice": result["recon_notice"]}


def _preferences(alerts):
    return {key: alerts.get(key, default) for key, default in alerts_api.DEFAULTS.items()}


def _changes(request):
    prefs = dict(request)
    for key in ("categories", "mute", "sounds"):
        prefs[key] = _decode(request[key])
    try:
        alerts_api._check_prefs(prefs)
    except HTTPException as error:
        if error.response is None:
            raise
        abort(error.response.status_code, error.response.get_json()["error"])
    if prefs["enabled"] and not prefs["categories"]:
        abort(400, "Choose a category or turn off Drive alerts.")
    return prefs


def _revision(values):
    encoded = json.dumps(values, sort_keys=True).encode()
    return ("alerts:" + hashlib.sha256(encoded).hexdigest(),)


def _write(field, call, changes, subjects):
    with app_settings._WRITE_LOCK:
        if subjects(call) != call.subjects:
            abort(409, "Settings changed. Reload before saving.")
        field.patch_settings({"alerts": changes})
        return app_settings.last_change_written()


def bind(services):
    def preferences(call):
        alerts = services.field.load_settings().get("alerts", {})
        return {"prefs": _preferences(alerts), "kinds": load_categories()}

    def preference_subjects(call):
        reading = app_settings.read_settings()
        prefs = _preferences(reading.values["alerts"])
        return ("alerts:" + alerts_api.review_digest(reading, prefs, prefs),)

    def classify_preferences(call):
        _changes(call.request)
        return {"WRITES"}, set()

    def save_preferences(call):
        written = _write(services.field, call, _changes(call.request), preference_subjects)
        return {"kind": "preferencesSaved", "written": written}

    save_preferences.classify = classify_preferences
    save_preferences.subjects = preference_subjects
    save_preferences.review = lambda call: "Apply notification preferences to future Drive and Recon sessions."

    def load(call):
        field = services.field
        settings = _current(field.load_settings().get("alerts", {}))
        options = settings["drive"], settings["recon"], settings["display"], settings["notice"]
        return {"kind": "policyLoaded", "settings": settings, "categories": [
            {"key": row["key"], "label": row["label"], "recon": row["key"] in _RECON_CATEGORIES}
            for row in load_categories()], "preview": _view(options)}

    def preview(call):
        return {"kind": "policyPreview", "preview": _view(_options(call.request))}

    def subjects(call):
        reading = app_settings.read_settings()
        keys = ("categories", "recon_categories", "recon_display_min", "recon_alert_min")
        return ("alerts:" + alerts_api.review_digest(reading, keys, _current(reading.values["alerts"])),)

    def review(call):
        drive, recon, display, notice = _options(call.request)
        return (f"Save {len(drive)} Drive categories and {len(recon)} Recon categories. "
                f"Display {display} and above; notice {notice} and above.")

    def save(call):
        drive, recon, display, notice = _options(call.request)
        field = services.field
        changes = {"categories": drive, "recon_categories": recon,
                   "recon_display_min": display, "recon_alert_min": notice}
        written = _write(field, call, changes, subjects)
        if written:
            field.audit("policy_saved")
        current = _current(field.load_settings().get("alerts", {}))
        return {"kind": "policySaved", "settings": current, "written": written,
                "preview": _view((drive, recon, display, notice))}

    def classify_preview(call):
        _options(call.request)
        return {"READ"}, set()

    def classify_save(call):
        _options(call.request)
        return {"WRITES"}, set()

    preview.classify = classify_preview
    save.classify = classify_save
    save.subjects = subjects
    save.review = review
    return {"notifications.load": preferences, "notifications.save": save_preferences,
            "policy.load": load, "policy.preview": preview, "policy.save": save}
