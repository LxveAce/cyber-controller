"""Local BLE history preferences through the application's storage policy."""

import json

from flask import abort, current_app

from src.config import settings
from src.core.ble_history_policy import MODE_DISABLED, MODE_MEMORY, MODE_PERSISTENT

from ..kit.dispatch import fixed_view

PATH = "/api/ble-history/storage"
MODES = (MODE_DISABLED, MODE_MEMORY, MODE_PERSISTENT)
ACK = "I understand persistent BLE reports are stored as plaintext."


def _selection():
    section = settings.load_settings().get("ble_history")
    if isinstance(section, dict) and section.get("mode") in MODES:
        return section["mode"], section.get("plaintext_ack") is True
    return None, False


def bind(services):
    def read(call):
        response = fixed_view(current_app, "api_ble_history_storage", PATH)
        if response.status_code not in (200, 503):
            abort(response)
        status = response.get_json().get("status", {})
        return dict(selected=_selection()[0] or status.get("requested_mode"),
                    active=status.get("effective_mode"), available=status.get("available", False),
                    full=status.get("full", False))

    def subjects(call):
        mode, ack = _selection()
        return (f"ble-history:{mode}:{ack}",)

    def classify(call):
        mode = call.request["mode"]
        if mode not in MODES:
            abort(400, description="Choose a history storage mode.")
        if mode == MODE_PERSISTENT and not call.request["plaintext_ack"]:
            abort(409, description="Acknowledge plaintext storage before saving persistent history.")
        return {"WRITES"}, set()

    def save(call):
        response = fixed_view(current_app, "api_ble_history_storage_choice", PATH,
                              body=json.dumps(call.request).encode())
        if response.status_code == 409:
            abort(409, description="The current storage policy does not allow this choice.")
        if response.status_code != 200:
            abort(response)
        return response.get_json()

    def describe(call):
        words = "Storage changes take effect after restarting CC."
        return ACK + "\n" + words if call.request["mode"] == MODE_PERSISTENT else words

    save.subjects = subjects
    save.classify = classify
    save.review = describe
    return {"preferences.bleStorage": read, "preferences.bleSave": save}
