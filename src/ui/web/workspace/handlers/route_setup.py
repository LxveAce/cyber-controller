"""Prepare only the local review covered by the workspace decision."""

import json

from flask import abort, request

from src.core import install, suicide_setup
from src.ui.web import setup_bundle_api as bundles


def bind(services):
    def require_local(call):
        if not call.access.capabilities.get("local"):
            abort(403, "Open Protection on this computer with remote access off.")

    def steps(call):
        require_local(call)
        return dict(**suicide_setup.setup_choices(), steps=(
            "For boards you own. Check the chip and flash size against the board specifications. "
            "Select the firmware layout, then review compatibility before saving."
        ))

    def classify(call):
        require_local(call)
        # The dispatcher rechecks a decision under the start guard. Probe the host once
        # per HTTP request, outside that guard, and save exactly the bytes it approved.
        if "cc.setup_bundle" not in request.environ:
            try:
                target = suicide_setup.SetupTarget(**call.request)
            except ValueError as error:
                abort(400, str(error))
            try:
                request.environ["cc.setup_bundle"] = bundles.review(target)
            except RuntimeError:
                abort(503, "Protection runtime unavailable. Check the host provisioner, "
                      "NVS generator and partition tables in this installation.")
            except OSError:
                abort(503, "Cannot read the installed partition table. Check the installation.")
        return {"ADMIN", "WRITES"}, set()

    def review(call):
        data = json.loads(request.environ["cc.setup_bundle"])
        return (f"{data['compatibility']}\n{data['warning']}\n"
                "Save a local review only. No board write or installation.\n"
                "Provisioning requires separate approval.")

    def prepare(call):
        with services.field.starting() as ready:
            if not ready:
                abort(503, "The app is closing.")
            return bundles.prepare(request.environ["cc.setup_bundle"],
                                   services.storage or install.config_dir())

    prepare.classify = classify
    prepare.subjects = lambda call: (
        "protection-review:" + bundles.digest(request.environ["cc.setup_bundle"]),)
    prepare.review = review
    return {"protection.steps": steps, "protection.prepareReview": prepare}
