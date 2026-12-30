"""Inspect local image files against saved capacity observations without probing drives."""

import hashlib
import json
import re
import stat
from dataclasses import asdict

from flask import abort, current_app, session

from src.core import flash_badges, kept_files, local_paths, os_catalog
from src.core.storage import paths
from src.core.toolkit import disk_layout
from src.ui.web.os_api import _PREPARATION_ERRORS, _image_details
from src.ui.web.workspace.kit.dispatch import Invocation


def _stamp(call: Invocation) -> dict:
    # Live reads follow access changes, but file and drive selections belong to one revision.
    if call.request["atRevision"] != call.document.revision:
        abort(409, "The document changed. Reopen OS images.")
    return {"generation": call.request["generation"]}


def _ref(call, *values):
    identity = (call.user, call.document_id, call.document.revision, *values)
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _image_ref(call, path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or disk_layout._reparse(info)):
        return None
    return dict(name=path.name, size=info.st_size,
                ref=_ref(call, path.name, info.st_dev, info.st_ino, info.st_size,
                         info.st_mtime_ns, info.st_ctime_ns))


def _images(call):
    folder = paths.dir("os-images")
    if not local_paths.is_local_path(str(folder), folder=True):
        abort(403, "Choose a local image folder.")
    try:
        for directory in (*reversed(folder.parents), folder):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or disk_layout._reparse(info):
                abort(403, "The image folder must be outside links and junctions.")
        for path in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
            if (path.suffix.lower() not in {".img", ".iso"}
                    or not local_paths.is_local_filename(path.name)
                    or kept_files.is_device_name(path.name)):
                continue
            try:
                image = _image_ref(call, path)
            except FileNotFoundError:
                continue
            if image:
                yield path, image
    except FileNotFoundError:
        return
    except OSError:
        abort(409, "Cannot read the local image folder. Check access and try again.")


def _targets(call):
    work = current_app.extensions["cc_os_work"]
    with work._lock:
        disks = [disk for owner, disk in work._choices.values() if owner == session["csrf"]]
    disks.extend(disk for disk in session.get("sd_drives", ())
                 if disk.get("removable") and disk.get("fixed") is False)
    targets = {}
    for disk in disks:
        if work._valid_disk(disk):
            key = _ref(call, disk)
            targets[key] = dict(ref=key, name=disk["name"], size=disk["size"],
                                bus=disk["bus"], fixed=disk["fixed"])
    return list(targets.values())


def _choices(call):
    result = _stamp(call)
    work = current_app.extensions["cc_os_work"]
    with work._lock:
        ids = [key for key, job in work._jobs.items() if job.owner == session["csrf"]]
    sd_profiles = {name: path for name, path in current_app.extensions["cc_flash_profiles"].items()
                   if path.stem in {"pwnagotchi", "raspyjack"}}
    return dict(result,
                images=[image for _, image in _images(call)],
                targets=_targets(call), work=ids,
                catalog=[dict(_image_details(entry), name=entry.name, type=entry.image_type)
                         for entry in os_catalog.load_catalog()],
                profiles=[dict(id=row.id, name=row.name, danger=row.danger)
                          for row in flash_badges.rows(paths=sd_profiles)])


def _inspect(call):
    result = _stamp(call)
    data = call.request
    capacity = data["capacity"]
    if capacity < 0 or data["sectorSize"] not in (512, 4096):
        abort(400, "Check the byte capacity and sector size.")
    if data["target"] and not any(
        target["ref"] == data["target"] and target["size"] == capacity
        for target in _targets(call)
    ):
        abort(409, "The drive snapshot changed. List local images again.")
    selected = next(((path, image) for path, image in _images(call)
                     if image["ref"] == data["image"]), None)
    if selected is None:
        abort(409, "The image changed. List local images again.")
    path, image = selected
    try:
        layout = disk_layout.inspect_image(path, capacity_bytes=capacity or None,
                                           sector_size=data["sectorSize"])
        if _image_ref(call, path) != image:
            abort(409, "The image changed during inspection. List local images again.")
    except (OSError, ValueError):
        abort(409, "Cannot read the selected image. List local images again.")
    return dict(result, layout=asdict(layout), fits=layout.fits_capacity)


def _status(call):
    result = _stamp(call)
    try:
        status = current_app.extensions["cc_os_work"].status(call.request["work"], session["csrf"])
    except ValueError:
        abort(404, "OS work unavailable in this session.")
    if status["phase"] == "failure" and status["message"] in _PREPARATION_ERRORS.values():
        status["reason"] = status["message"]
    return dict(result, status=status)


def _classify_inspection(call):
    data = call.request
    if (re.fullmatch("[a-f0-9]{64}", data["image"])
            and (not data["target"] or re.fullmatch("[a-f0-9]{64}", data["target"]))):
        return {"READ"}, set()
    return set(), set()


def _classify_status(call):
    return ({"READ"} if re.fullmatch("[A-Za-z0-9_-]{24}", call.request["work"]) else set()), set()


_inspect.classify = _classify_inspection
_status.classify = _classify_status


def bind(services):
    return {"os-images.choices": _choices, "os-images.inspect": _inspect,
            "os-images.work-status": _status}
