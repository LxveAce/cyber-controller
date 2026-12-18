"""Saved category policy and a bounded offline replay for Notifications."""

import json

from flask import abort

from src.core.alerts.categories import load_categories
from src.core.alerts.classify import GRADES
from src.core.alerts.recon import _DEFAULT_CATEGORIES, _RECON_CATEGORIES, replay_policy


SAMPLE = (
    {"category": "flock", "confidence": "low", "label": "Camera hint"},
    {"category": "axon", "confidence": "medium", "label": "Body camera hint"},
    {"category": "drone", "confidence": "high", "label": "Aircraft hint"},
    {"category": "adult", "confidence": "low", "label": "Device hint"},
)


def _selection(value, allowed):
    try:
        rows = json.loads(value)
    except (ValueError, TypeError):
        abort(400, "Choose valid categories.")
    if (not isinstance(rows, list) or len(rows) != len(set(map(str, rows)))
            or not all(isinstance(row, str) and row in allowed for row in rows)):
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


def _current(field):
    alerts = field.load_settings().get("alerts", {})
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


def bind(services):
    def load(call):
        field = services.field
        settings = _current(field)
        options = settings["drive"], settings["recon"], settings["display"], settings["notice"]
        return {"settings": settings, "categories": [
            {"key": row["key"], "label": row["label"], "recon": row["key"] in _RECON_CATEGORIES}
            for row in load_categories()], "preview": _view(options)}

    def preview(call):
        return {"preview": _view(_options(call.request))}

    def subjects(call):
        _options(call.request)
        current = _current(services.field)
        return (json.dumps(current, sort_keys=True),)

    def review(call):
        drive, recon, display, notice = _options(call.request)
        return (f"Save {len(drive)} Drive categories and {len(recon)} Recon categories. "
                f"Display {display} and above; notice {notice} and above.")

    def save(call):
        drive, recon, display, notice = _options(call.request)
        field = services.field
        if subjects(call) != call.subjects:
            abort(409, "Settings changed. Reload before saving.")
        field.patch_settings({"alerts": {"categories": drive, "recon_categories": recon,
                                         "recon_display_min": display, "recon_alert_min": notice}})
        field.audit("policy_saved")
        return {"settings": _current(field), "preview": _view((drive, recon, display, notice))}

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
    return {"policy.load": load, "policy.preview": preview, "policy.save": save}
