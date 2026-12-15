"""Manage builds kept for offline flashing and check GitHub for newer releases. Each flashed build
has a record beside it. At 2 GB the store refuses further downloads until someone makes room.
Use names only. Never accept or return paths. All routes require sign-in, and deletion and
update checks also need the request token.
"""
from __future__ import annotations

from typing import Callable

from flask import jsonify, session

from src.core import downloads, flash_core, kept_files, releases


def _row(name: str, record: downloads.Record) -> dict:
    """A kept download as a page or a script is told of it: its name, what its record says it
    is, its size, and when it was kept, in ISO 8601 and UTC."""
    when = downloads.kept_on(record)
    return {"name": name, "firmware": record.firmware, "release": record.release,
            "build": record.build, "chip": record.chip, "label": record.label,
            "size": record.size, "when": "" if when is None else releases.iso(when.timestamp())}


def _beside_latest(firmware: str, kept: set) -> tuple[str, bool]:
    """Compare kept builds with the latest GitHub release and return the explanation and whether
    all match. Only a GitHub answer can establish that a build is current. Use the same lookup
    as flash and --check-firmware-updates. Make at most one request to the profile's address,
    none while rate-limited or within the picker's ten-minute cache window.
    """
    try:
        core = flash_core.get_profile(firmware)
    except KeyError:
        return "The app has no profile of it any more.", False
    try:
        with releases.asking(releases.PICKER_SECONDS) as asked:
            tag, _assets = core.latest_release()
    except Exception as exc:  # noqa: BLE001 - each reason is said in its own words
        return releases.why_no_release(exc).reason(firmware), False
    if asked.not_asked is not None:
        return asked.not_asked.reason(firmware), False
    if asked.answer is None:
        return f"The app pins its release ({tag}), so GitHub was not asked.", False
    when = releases.given_at(asked.answer.given)
    if kept == {tag}:
        return f"That is GitHub's latest release, asked {when}.", True
    return f"GitHub's latest release is {tag}, asked {when}.", False


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None]) -> None:

    @app.route("/api/downloads")
    @requires_auth
    def api_downloads():
        """The kept downloads, the newest first."""
        listed, waiting = downloads.kept_and_waiting()
        rows = [_row(name, record) for name, record in listed]
        answer = {"downloads": sorted(rows, key=lambda row: (row["when"], row["name"]),
                                      reverse=True)}
        if waiting:
            answer["storage_warning"] = " ".join(
                f"{why} Check this computer's storage, then refresh this list. Keep the saved "
                "copy and record if the problem remains." for why in waiting.values())
        return jsonify(answer)

    @app.route("/api/downloads/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_download_delete(name: str):
        """Remove one kept download and its record. One that a flash is using, or that the
        system does not let go of, stays, and the answer says why."""
        try:
            deleted = flash_core.delete_download(name)
        except kept_files.NotDeleted as why:
            return jsonify({"error": str(why)}), 409
        if not deleted:
            return jsonify({"error": f"There is no kept download called {name}."}), 404
        audit("kept_download_delete", user=session.get("user"), name=name)
        return jsonify({"deleted": name})

    @app.route("/api/firmware-updates", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_firmware_updates():
        """Ask GitHub for the latest release of each firmware a download is kept of. A kept
        download whose record names no firmware is named, and is not checked."""
        kept: dict[str, set] = {}
        unknown = []
        for name, record in downloads.kept():
            if record.firmware:
                kept.setdefault(record.firmware, set()).add(record.release)
            else:
                unknown.append(name)
        firmwares = []
        for firmware in sorted(kept):
            said, current = _beside_latest(firmware, kept[firmware])
            firmwares.append({"firmware": firmware, "kept": sorted(kept[firmware]),
                              "said": said, "current": current})
        return jsonify({"firmwares": firmwares, "unknown": sorted(unknown)})
