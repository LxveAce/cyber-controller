"""Exercise category policy through the authenticated workspace command route."""

import json

from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import opened
from src.ui.web.workspace.kit.routes import discover


PAGE = "/work/settings/notifications"


def test_save_reopen_preview_and_refusals(tmp_path):
    with opened(tmp_path) as (client, headers, field, _):
        saved = {"alerts": {"categories": ["flock"], "recon_categories": ["drone"],
                            "recon_display_min": "low", "recon_alert_min": "high"}}
        field.load_settings = lambda: saved
        field.patch_settings = lambda change: saved["alerts"].update(change["alerts"])
        field.audit = lambda *_, **__: None
        _, boot, _ = bootstrap(client, PAGE)
        module = next(item for item in discover() if item["slug"] == "notifications")
        assert any(path.endswith("/policy.js") for path in module["extensions"])
        assert client.get("/work/assets/pages/settings/notifications/policy.js").status_code == 200

        def send(name, request):
            event = {"id": "policy." + name, "documentId": boot["documentId"],
                     "revision": boot["revision"],
                     "registryRevision": client.get(COMMANDS).json["revision"],
                     "request": request}
            return client.post(INVOKE, json=event, headers=headers), event

        loaded, _ = send("load", {})
        assert loaded.status_code == 200
        assert loaded.json["result"]["settings"]["recon"] == ["drone"]
        options = {"drive": json.dumps(["flock", "adult"]),
                   "recon": json.dumps(["axon", "drone"]),
                   "display": "low", "notice": "high"}
        preview, _ = send("preview", options)
        assert preview.status_code == 200
        shown = preview.json["result"]["preview"]
        assert [row["category"] for row in shown["drive"]] == ["flock", "adult"]
        assert len(shown["recon_display"]) == 2 and len(shown["recon_notice"]) == 1
        review, event = send("save", options)
        assert review.status_code == 428
        confirmed = client.post(INVOKE, json=event, headers=headers | {
            "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
        assert confirmed.status_code == 200, confirmed.json
        reopened, _ = send("load", {})
        assert reopened.json["result"]["settings"] == {
            "drive": ["flock", "adult"], "recon": ["axon", "drone"],
            "display": "low", "notice": "high"}
        bad, _ = send("preview", options | {"recon": json.dumps(["unknown"])})
        assert bad.status_code == 400
        stale, stale_event = send("save", options | {"notice": "medium"})
        assert stale.status_code == 428
        saved["alerts"]["recon_categories"] = ["flock"]
        refused = client.post(INVOKE, json=stale_event, headers=headers | {
            "X-Workspace-Decision": stale.json["decision"], "X-Workspace-Confirm": "true"})
        assert refused.status_code in (403, 409)
