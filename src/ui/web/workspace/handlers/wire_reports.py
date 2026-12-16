"""Read existing authenticated reports without performing a device discovery."""

from flask import abort, current_app

from ..kit.dispatch import fixed_view, redact


def _report(endpoint, path):
    def read(call):
        view = current_app.view_functions.get(endpoint)
        if view is None:
            abort(503)
        response = fixed_view(current_app, endpoint, path)
        if 400 <= response.status_code < 600:
            data = response.get_json(silent=True)
            reason = data.get("error") if isinstance(data, dict) else None
            abort(response.status_code, description=reason if isinstance(reason, str) else None)
        if response.status_code != 200 or not response.is_json:
            abort(503)
        report = response.get_json()
        if endpoint == "inventory_health":
            return redact(report, {"serial_number"})
        return report

    return read


def bind(services):
    inventory = _report("inventory_health", "/api/health/inventory")
    return {
        "health.refresh": inventory,
        "health.refreshInventory": inventory,
        "lora.refresh": _report("lora_state", "/api/lora/state"),
        "nodes.refresh": _report("api_nodes_status", "/api/nodes-status"),
    }
