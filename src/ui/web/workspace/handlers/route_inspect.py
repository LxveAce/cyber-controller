"""Inspect selected bytes in the current local document."""

from base64 import b64decode

from flask import abort, request

from ...offline_metadata_api import MAX_INSPECTION_BYTES, inspect_capture


def bind(services):
    def inspect(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="Offline data changed. Choose the capture again.")
        encoded = call.request["data"]
        if not 0 < len(encoded) <= MAX_INSPECTION_BYTES * 4 // 3:
            abort(400, description="Choose a nonempty capture up to 45 KiB.")
        try:
            data = b64decode(encoded, validate=True)
        except ValueError:
            abort(400, description="Unreadable capture. Choose the file again.")
        return dict(kind="captureInspection", selection=call.request["selection"], **inspect_capture(data))

    inspect.classify = lambda call: ({"READ"}, set())
    return {"offline.inspect": inspect}
