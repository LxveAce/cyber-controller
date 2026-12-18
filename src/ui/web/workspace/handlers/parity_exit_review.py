"""Review tracked desktop work before asking the window to close."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass

from flask import abort, current_app, g, request

from src.config import settings
from src.core.redaction import Known, redact

from ..kit.dispatch import fixed_view

REVIEW = "preferences.reviewExit"
EXIT = "preferences.saveAndExit"
SCREEN = {
    "denied": "Screen wake lock denied.",
    "granted": "Screen wake lock permitted, but this review holds no lock.",
    "prompt": "Screen wake lock needs permission.",
    "unknown": "Screen wake lock permission unknown.",
}


@dataclass(frozen=True)
class Review:
    work: tuple[str, ...]
    blocked: tuple[str, ...]
    unsaved: tuple[str, ...]
    sleep: str

    def proof(self, document):
        data = json.dumps([document, asdict(self)], sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()


def _review(field, screen):
    runtime = current_app.extensions
    window = runtime["cc_close_hold"]
    status = window.status()
    blocked = []
    if not window.has_window:
        blocked.append("No desktop window is available.")
    if status.requested or status.waiting or status.may_close or status.error:
        blocked.append("Check the existing close request in the desktop window.")
    work = [
        f"{item.kind} {item.relation} {item.target} ({item.phase}). {item.consequence}"
        for item in status.work
    ]
    work.extend(item.label for item in runtime["cc_runtime_work"].snapshot()
                if not item.must_finish)
    # Inspect only services already in use. Building a service can start a device feed.
    for name, service in field._services.copy().items():
        running = getattr(service, "running", None)
        if not running:
            continue
        label = name.replace("_", " ").capitalize()
        try:
            if running():
                work.append(label + " is active.")
        except Exception:
            blocked.append(f"Could not check {label}. Check its status before closing.")
    macros = fixed_view(current_app, "api_macros", "/api/macros")
    if macros.status_code != 200:
        blocked.append("Macro recording status unknown. Check Macros.")
    elif macros.get_json()["recording"] is not None:
        work.append("Macro recording in progress. Save it in Macros first.")
    if not settings.last_change_written():
        blocked.append("The app could not confirm a settings save. Check Preferences.")
    scans = runtime["cc_recon"]
    # One snapshot of in-memory results. A disk listing can omit an unreadable scan.
    with scans._lock:
        unsaved = tuple(sorted(scans._unsaved))
        work.extend(f"Scan {key} is running." for key in scans._live)
    if work:
        blocked.append("Finish or save the running work, then review exit again.")
    sleep = SCREEN[screen] + " System sleep or power loss can still interrupt work."
    return Review(tuple(redact(line, Known()).text for line in work), tuple(blocked),
                  unsaved, sleep)


def _classify(call):
    if call.request["screen"] not in SCREEN:
        return set(), set()
    if call.command["id"] == REVIEW:
        return {"READ"}, set()
    if re.fullmatch("[0-9a-f]{64}", call.request["proof"]):
        return {"WRITES"}, set()
    return set(), set()


def bind(services):
    def preview(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "The desktop changed. Reopen Preferences before reviewing exit.")
        plan = _review(services.field, call.request["screen"])
        return dict(kind="exitReview", proof=plan.proof(call.document_id), **asdict(plan))

    def subjects(call):
        plan = _review(services.field, call.request["screen"])
        if plan.blocked or plan.proof(call.document_id) != call.request["proof"]:
            abort(409, "Work changed or a save is uncertain. Review exit again.")
        g.exit_review = plan
        return (call.request["proof"],)

    def consequences(_call):
        plan = g.exit_review
        scans = ("Retry saving " + ", ".join(plan.unsaved) + " before closing."
                 if plan.unsaved else "No scan saves are pending.")
        return "\n".join((plan.sleep, scans, "Close the desktop app if every save succeeds.",
                          "Save any edits in other windows first. Cancel to keep working."))

    def save_and_exit(call):
        if subjects(call) != call.subjects:
            abort(409, "Review exit again.")
        runtime = current_app.extensions
        saved, failed, unknown = [], [], []
        for key in g.exit_review.unsaved:
            try:
                scan = runtime["cc_recon"].save_again(key)
            except Exception:
                scan = None
            if scan is None:
                unknown.append(key)
            elif scan.saved:
                saved.append(key)
            else:
                failed.append(key)
        result = dict(kind="exitOutcome", saved=saved, failed=failed, unknown=unknown,
                      closing=False)
        if failed or unknown:
            return dict(result, message="Exit paused. Check storage and review exit again.")
        latest = _review(services.field, call.request["screen"])
        if latest.blocked or latest.unsaved:
            return dict(result, message="Work changed. Review exit again.", **asdict(latest))
        answer = runtime["cc_close_hold"].quit()
        if answer.may_close and not answer.error:
            return dict(result, closing=True, message="Close requested. Waiting for the window.")
        return dict(result, message="Close did not finish. Check the desktop close status.")

    preview.classify = save_and_exit.classify = _classify
    save_and_exit.subjects = subjects
    save_and_exit.review = consequences
    return {REVIEW: preview, EXIT: save_and_exit}
