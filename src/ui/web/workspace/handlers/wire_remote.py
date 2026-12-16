"""Read authorized device status without probing or opening a connection."""

from flask import abort, request, session

from src.core.device_readiness import DeviceStatusFacts, explain_readiness

from ..kit.providers import _digest


def bind(services):
    def view(call):
        # Live reads normally follow changes. Never retarget an open device view.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The device list changed. Reopen Remote.")
        refs = session["workspace"][call.document_id][2]
        allowed = call.document.objects
        if "device" in refs:
            if refs["device"] not in allowed:
                abort(403)
            allowed = (refs["device"],)

        inventory = services.document(call.user, "inventory", {})
        if not inventory or not inventory.table:
            abort(403)
        rows = {row["id"]: row for row in inventory.table.rows}
        if not set(allowed).issubset(rows):
            abort(403)

        manager = services.field.device_manager
        facts = {}
        for identity in allowed:
            row = rows[identity]
            port = row["port"]
            with manager.firmware_choice(port):
                device = manager.get_device(port)
                choice = manager.stop_selection(port)
                if (device is None or choice is None
                        or _digest([port, choice.generation]) != identity
                        or device.connected != row["connected"] or choice.firmware != row["firmware"]):
                    abort(409, description="The device changed. Reopen Remote.")
                facts[identity] = DeviceStatusFacts(
                    connected=device.connected, health=device.health,
                    firmware=choice.firmware, driver_type=device.driver_type,
                )

        operator = call.access.role == "operator"
        devices = []
        for identity, status in facts.items():
            report = explain_readiness(status)
            devices.append(dict(id=identity, firmware=status.firmware, connected=status.connected,
                                port=rows[identity]["port"] if operator else None,
                                readiness=dict(state=report.state.value, label=report.label,
                                               summary=report.summary)))
        return dict(role=call.access.role, readOnly=True, devices=devices,
                    withheld=[] if operator else ["port"])

    return {"remote.view": view}
