"""Read the local catalogue or compare two manifests without opening a device."""

import json
from dataclasses import asdict

from flask import abort, current_app, request, session

from src.core.toolkit import board_match, skid_release
from src.ui.web import firmware_files_api

from ..kit.registry import _unique_keys
from .wire_reports import _report


def _manifest(text):
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
        if not isinstance(data, dict) or data.keys() - {"board_id", "revision", "display", "images"}:
            raise ValueError
        images = data.get("images", [])
        if not isinstance(images, list) or len(images) > 2:
            raise ValueError
        data["images"] = tuple(board_match.ProcessorImage(**image) for image in images)
        return board_match.BoardManifest(**data)
    except (TypeError, ValueError, RecursionError):
        abort(400, description="Check manifest fields, processor roles and full SHA-256 digests.")


def _classify(call):
    data = call.request
    source = data["source"]
    if source not in {"catalogue", "manifests", "skid", "dragon"}:
        abort(400)
    if source != "skid" and data["releaseUrl"]:
        abort(400)
    if source == "catalogue" and (data["reference"] or data["candidate"]):
        abort(400)
    # A comparison belongs to the open selection, even though live reads normally
    # tolerate a revision change. Reuse the signed-in document's command snapshot.
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The device selection changed. Reopen Firmware.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if snapshot.get("revision") != event["registryRevision"]:
        abort(409, description="The command list changed. Reopen Firmware.")
    return {"READ"}, set()


def _release(source, candidate, url):
    if source == "dragon":
        return {"unavailable": "The Dragon Detector release reader is not installed."}
    if source == "manifests":
        return {"unavailable": "No published release selected."}
    main = next((image for image in candidate.images if image.processor == "main"), None)
    if not main or not main.version or not main.chip or not candidate.board_id:
        return {"unavailable": "Supply the candidate board ID, chip and version."}
    profile = skid_release.skid_release_profile(
        main.chip, candidate.board_id, main.version,
        candidate={"firmware_urls": {main.version: url},
                   "firmware_sha256": {main.version: main.sha256}},
    )
    if isinstance(profile, skid_release.Unavailable):
        return {"unavailable": profile.reason}
    if main.release_id != profile["id"] or candidate.display != profile["boards"][0]["matrix"]:
        return {"unavailable": "The release ID or display does not match the published profile."}
    return {"profile": profile}


def _check(row):
    return {**asdict(row), "state": row.state}


def bind(services):
    catalogue = _report("api_firmware_list", "/api/firmware-list")

    def inspect(call):
        data = call.request
        source = data["source"]
        if source == "catalogue":
            return {"catalogue": catalogue(call), "coverage": firmware_files_api._offline_coverage()}

        reference = _manifest(data["reference"])
        candidate = _manifest(data["candidate"])
        report = board_match.match_board(reference, candidate)
        return {
            "verdict": report.verdict,
            "checks": [_check(row) for row in report.checks],
            "reported_versions": [_check(row) for row in report.reported_versions],
            "clock_consistent": report.clock_consistent,
            "release": _release(source, candidate, data["releaseUrl"]),
        }

    inspect.classify = _classify
    return {"firmware.boardFit": inspect}
