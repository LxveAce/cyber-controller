"""Read reported capabilities, saved cellular observations and offline board references."""

import json
from base64 import b64decode
from dataclasses import asdict
from datetime import datetime

from src.core import qflipper_tool
from src.core.toolkit import board_sources, cell_review, expansion_cards, kalcard_board
from src.ui.web.workspace.kit.dispatch import Invocation
from src.ui.web.workspace.kit.registry import _unique_keys


def _flipper(call: Invocation) -> dict:
    tools = qflipper_tool.find_qflipper()
    return dict(present=tools.present, cli=bool(tools.cli), gui=bool(tools.gui),
                source=tools.source, can_provision=qflipper_tool.can_provision(),
                control_ops=[dict(op=op, **meta) for op, meta in qflipper_tool.CONTROL_OPS.items()])


def _saved_report(item: dict) -> cell_review.SavedReport:
    if (not isinstance(item, dict) or item.keys() != {"start", "end", "daemon_version", "data"}
            or not all(isinstance(value, str) for value in item.values()) or not item["data"]):
        raise ValueError("Invalid saved report")
    return cell_review.SavedReport(
        datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"]),
        item["daemon_version"], b64decode(item["data"], validate=True),
    )


def _review(call: Invocation) -> dict:
    try:
        items = json.loads(call.request["reports"], object_pairs_hook=_unique_keys)
        if not isinstance(items, list) or not items:
            raise ValueError("Missing reports")
        result = cell_review.summarize_reports(_saved_report(item) for item in items)
    except (ValueError, OverflowError, RecursionError):
        return {"error": "Choose a report and check that each UTC interval ends after it starts."}

    # Unsupported versions can contain arbitrary metadata in place of a number.
    for entry in result["timeline"]:
        if entry["kind"] == "report" and type(entry["report_version"]) is not int:
            entry["report_version"] = None
    return result


def _reference(call: Invocation) -> dict:
    data = call.request
    board, revision = data["board"], data["revision"]
    accessory, version = data["accessory"], data["accessoryRevision"]
    if board == "KALCARD":
        if accessory or version:
            return {"mismatch": "Choose a Cardputer host for an expansion card."}
        return {"kalcard": kalcard_board.kalcard_reference(revision)}
    if accessory or version:
        return asdict(expansion_cards.expansion_reference(accessory, board, revision, version))
    return asdict(board_sources.board_references("M5Stack", board, revision))


def _classify_offline(call: Invocation):
    # All text is report content or a key into static reference tables.
    return {"READ"}, set()


_review.classify = _classify_offline
_reference.classify = _classify_offline


def bind(services):
    def capabilities(call: Invocation) -> dict:
        devices = services.field.device_manager.list_devices()
        return {"devices": [
            {"port": device.port, "connected": device.connected,
             "runtime_capabilities": sorted(device.runtime_capabilities)}
            for device in devices
        ]}

    return {
        "accessories.flipper.status": _flipper,
        "accessories.capabilities": capabilities,
        "accessories.saved": _review,
        "accessories.reference": _reference,
    }
