"""Authenticated local routes for prepared Software OS writes."""

from __future__ import annotations

import secrets
from pathlib import Path

from flask import jsonify, request, session

from src.core import local_paths, os_catalog
from src.core.field import files
from src.core.os_work import OSWorkService, _Job
from src.ui.web import gate_api


_PREPARATION_ERRORS = {
    "download": "The pinned image could not be downloaded or verified.",
    "copy": "Could not copy the local image. Check its path, size and free space.",
    "verification": "The image could not be verified against the pinned release.",
    "capacity": "The image is empty or will not fit on the selected drive.",
    "drive": "The selected drive is no longer available or has changed.",
}


def _image_details(entry: os_catalog.OSImage) -> dict:
    signature = "none"
    if entry.gpg_fingerprint:
        if entry.pinned.get("sig_url"):
            signature = "image"
        elif entry.pinned.get("checksums_url"):
            signature = "checksums"
    return {"id": entry.id, "version": entry.pinned.get("version"),
            "has_hash": bool(entry.pinned.get("sha256")), "signature": signature}


def _local_image(value: object, entry: os_catalog.OSImage) -> Path:
    if not isinstance(value, str) or "\0" in value or local_paths.refusal(value):
        raise ValueError("Choose an image on this computer using its full path.")
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts or
            any(":" in part for part in path.parts[1:]) or
            path.suffix.lower() != f".{entry.image_type}"):
        raise ValueError(f"Choose a local .{entry.image_type} image for this OS.")
    return path


def _stage_local_image(path: Path, job: _Job) -> str:
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or part.is_junction():
            raise ValueError("Choose the image directly, outside links or junctions.")
    if not path.is_file():
        raise ValueError("Choose a regular image file.")
    size = path.stat().st_size
    if not 0 < size <= job.disk["size"]:
        raise ValueError("Image is empty or too large for this drive.")
    target = Path(job.folder) / path.name
    copied = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            if job.stop.is_set() or copied + len(chunk) > size:
                raise ValueError("Image copy interrupted.")
            copied += files.append_bytes(target, chunk)
    if copied != size:
        raise ValueError("Incomplete image copy.")
    return str(target)


class _WorkspaceImages(OSWorkService):
    def __init__(self, on_event):
        super().__init__(on_event)
        self._pinned: dict[str, Path | None] = {}

    def start_pinned(self, image_id: str, selection: str, owner: str, path: Path | None) -> str:
        with self._lock:
            work_id = self.start(image_id, selection, owner)
            self._pinned[work_id] = path
            return work_id

    def _prepare(self, job: _Job, entry: os_catalog.OSImage) -> None:
        with self._lock:
            pinned = job.work_id in self._pinned
            path = self._pinned.pop(job.work_id, None)
        if not pinned:
            return super()._prepare(job, entry)

        failure = "download"
        try:
            local = None
            if path is not None:
                failure = "copy"
                self._stage(job, "fetch")
                local = _stage_local_image(path, job)
                failure = "verification"
            prepared = os_catalog.prepare_os_image(
                entry, job.folder, lambda _line: None, online=False, local_image=local,
                on_phase=lambda phase: self._stage(job, phase), require_complete=True,
                cancelled=job.stop.is_set)
            image = Path(prepared.image_path).resolve()
            if (image.parent != Path(job.folder).resolve() or
                    image.suffix.lower() != f".{entry.image_type}"):
                raise ValueError("Unexpected image file.")
            if local:
                prepared.resolved.source = "local"
            failure = "capacity"
            self._capacity(prepared, job.disk)
            failure = "drive"
            self._fresh_disk(job.disk)
            with self._lock:
                if self._closing:
                    raise ValueError("Application is closing.")
                job.prepared = prepared
                job.confirmation = secrets.token_urlsafe(24)
                job.question = os_catalog.build_erase_question(
                    job.disk, entry.name, prepared.resolved.version, prepared.digest)
                if job.previous_unfinished:
                    job.question += (" A write to this drive was not seen to end."
                                     " The medium must be written again.")
                job.phase = "ready"
                job.ready_at = self._clock()
                self._event(job)
        except Exception:
            self._finish(job, "failure", _PREPARATION_ERRORS[failure])
        finally:
            if self._closing and job.terminal:
                job.scratch.cleanup()


def register(app, socketio, *, requires_auth, requires_csrf, body, local_only, behind_proxy):
    work = _WorkspaceImages(lambda event: socketio.emit("os_work", event))

    def local_request():
        gate_api.asked_here(local_only, behind_proxy, "The OS writer is used")

    @app.route("/api/os/choices")
    @requires_auth
    @gate_api.refusals
    def os_choices():
        local_request()
        drives = work.choices(session["csrf"])
        if request.args.get("details") == "1":
            images = [_image_details(entry) for entry in os_catalog.load_catalog()]
            return jsonify(drives=drives, images=images)
        return jsonify(drives)

    @app.route("/api/os/work", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_start():
        local_request()
        data = body()
        if not isinstance(data.get("image_id"), str) or not isinstance(data.get("selection"), str):
            return jsonify({"error": "choose an OS and a drive from the current list"}), 400
        source = data.get("source", "resolved")
        if source not in ("local", "pinned", "resolved") or (
                source != "local" and "local_image" in data):
            return jsonify({"error": "choose a valid image source"}), 400
        image_id, selection = data["image_id"], data["selection"]
        try:
            if source == "resolved":
                work_id = work.start(image_id, selection, session["csrf"])
            else:
                path = (_local_image(data.get("local_image"), os_catalog.get_image(image_id))
                        if source == "local" else None)
                work_id = work.start_pinned(image_id, selection, session["csrf"], path)
        except KeyError:
            return jsonify({"error": "unknown OS image"}), 404
        except ValueError as exc:
            code = 409 if "busy" in str(exc) else 400
            return jsonify({"error": str(exc)}), code
        return jsonify({"work_id": work_id}), 202

    @app.route("/api/os/work/status")
    @requires_auth
    @gate_api.refusals
    def os_status():
        local_request()
        try:
            status = work.status(request.args.get("work_id", ""), session["csrf"])
            if (status.get("phase") == "failure"
                    and status.get("message") in _PREPARATION_ERRORS.values()):
                status["reason"] = status["message"]
            return jsonify(status)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/os/work/confirm", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_confirm():
        local_request()
        data = body()
        if any(not isinstance(data.get(key), str)
               for key in ("work_id", "confirmation", "erase_question")):
            return jsonify({"error": "confirmation is incomplete"}), 400
        try:
            work.confirm(data.get("work_id"), session["csrf"], data.get("confirmation", ""),
                         data.get("erase_question", ""), data.get("ack_unverified") is True)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        return jsonify({"status": "writing"}), 202

    @app.route("/api/os/work/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_cancel():
        local_request()
        data = body()
        if not isinstance(data.get("work_id"), str):
            return jsonify({"error": "OS work id is required"}), 400
        try:
            work.cancel(data["work_id"], session["csrf"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        return jsonify({"status": "cancelled"}), 200

    return work
