"""Read existing authenticated reports without performing a device discovery."""

from flask import abort, current_app


def _report(endpoint):
    def read(call):
        view = current_app.view_functions.get(endpoint)
        if view is None:
            abort(503)
        response = current_app.make_response(view())
        if response.status_code != 200 or not response.is_json:
            abort(response.status_code if 400 <= response.status_code < 500 else 503)
        return response.get_json()

    return read


def bind(services):
    inventory = _report("inventory_health")
    return {
        "health.refresh": inventory,
        "health.refreshInventory": inventory,
        "lora.refresh": _report("lora_state"),
        "nodes.refresh": _report("api_nodes_status"),
    }
