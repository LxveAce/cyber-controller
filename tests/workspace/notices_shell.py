"""Drive the signed-in status feed with in-memory events over standard input."""

import json
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4

from src.core import safety
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.notices import NoticeBook
from tests.test_notice_book import detection
from tests.workspace.bench import workspace_app
from tests.workspace.panel_shell import respond
from tests.workspace.test_dispatch import sign_in


def serve(app, root):
    client, _ = sign_in(app)
    field = app.extensions["cc_field"]
    sources = app.extensions["cc_workspace_status"]
    settings = field.load_settings()
    field.load_settings = lambda: settings
    book = field.notices = NoticeBook()
    watch = DriveWatch(field.hub, dict, root)
    field._services["alert_watch"] = watch
    watch.start("trip")
    notices = watch.notices
    failed = Mock(side_effect=OSError("unavailable"))
    warnings = {}
    flags = {}

    def tell(data):
        flags.update(data)
        if "running" in data:
            running = [{"port": "demo", "what": ["survey"]}] if data["running"] else []
            app.extensions["cc_safety_state"] = lambda: dict(sure=True, still_running=running, not_known=[])
        if "quiet" in data:
            watch.quiet(10 if data["quiet"] else 0)
        if "placement" in data:
            settings["alerts"] = {"placement": data["placement"]}
        if "role" in data:
            field.local_only = data["role"] == "operator"
        if "gate" in data:
            settings[safety.KEY_DISCLAIMER_ACK] = not data["gate"]
        if data.get("restart"):
            sources.instance = uuid4().hex
        if "fail" in data:
            sources.notices = failed if data["fail"] else book.rows
            watch.notices = failed if data["fail"] else notices
        if "drive" in data:
            watch.stop()
            watch.settle(data["drive"])
            if data.get("next"):
                watch.start("second")
        if "repeat" in data:
            watch._revise(watch._history.items()[data["repeat"]], time.time(), -30)
        book._clock = lambda: time.time() - data.get("age", 0)
        for kind in data.get("events", []):
            if kind in ("flock", "airtag"):
                watch._admit(detection(time.time() - 100, category=kind))
            elif kind == "board":
                book.board("private", here=False)
            elif kind in ("stop", "stop_all", "start_failed"):
                book.event(kind, "End drive")
            else:
                now = time.time()
                key, at = warnings.setdefault(kind, (uuid4().hex, now))
                label = {"save_failed": "Cannot save the recording.", "storage": "Storage low."}[kind]
                book.warning(key, kind, label, first=at, at=at, state=data.get("state", "new"))
        return True

    try:
        for line in sys.stdin:
            message = json.loads(line)
            if "tell" in message:
                result = tell(message["tell"])
            else:
                result = respond(client, message)
                if message["path"] == "/api/work/status":
                    if flags.get("denied"):
                        result["status"] = 403
                    if flags.get("stale"):
                        payload = json.loads(result["body"])
                        payload["alerts"]["at"] -= 60
                        result["body"] = json.dumps(payload)
            print(json.dumps(result), flush=True)
    finally:
        watch.stop()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, workspace_app(specimen=False, outcomes=False) as application:
        serve(application, Path(folder))
