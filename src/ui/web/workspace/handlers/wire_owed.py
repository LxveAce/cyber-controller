"""Withdraw one waiting STOP ALL through the existing, authenticated board endpoint."""
import json

from flask import abort, current_app

from ..kit.dispatch import fixed_view


def bind(services):
    def subjects(call):
        for stop in services.field.device_manager.owed_stops():
            if (stop["state"] == "owed" and stop["port"] == call.request["port"]
                    and stop["owed_id"] == call.request["owed_id"]):
                return (f'owed:{stop["owed_id"]}',)
        abort(409, description="This STOP ALL is no longer waiting.")

    def withdraw(call):
        response = fixed_view(current_app, "api_broadcast_owed_withdraw",
                              "/api/broadcast/owed/withdraw", body=json.dumps(call.request).encode())
        if response.status_code not in (200, 409):
            abort(response)
        return dict(status=response.status_code, body=response.get_json())

    withdraw.subjects = subjects
    withdraw.review = lambda call: "This removes the pending request. The board may keep transmitting."
    return {"withdraw": withdraw}
