"""Inspect an in-memory image or compare two locally authorized backup records."""

import base64
import hashlib
import json
import re
from dataclasses import asdict
from threading import Lock
from time import monotonic

from flask import abort, current_app, request

from src.core import backup
from src.core.toolkit import backup_diff, image_ranges

INSPECT = "firmware-files.inspect"
LIST = "firmware-files.backups"
COMPARE = "firmware-files.compare"
CHUNK = 45 * 1024
MAX_IMAGE = 2 * 1024 * 1024
MAX_BACKUP = 32 * 1024 * 1024
MAX_RANGES = 16384

# The existing string fields carry a numbered upload fragment or a saved selection
# and its operator-supplied board ID. Neither is a filename.
_FRAGMENT = re.compile(r"[0-9]{1,10}:[0-9]{1,7}:[0-9]{1,7}:[A-Za-z0-9+/]+={0,2}")
_SELECTION = re.compile(r"[0-9]{1,10}:[a-f0-9]{64}:[A-Za-z0-9_.:-]{1,80}")


def _classify(call):
    pattern = _FRAGMENT if call.command["id"] == INSPECT else _SELECTION
    if all(pattern.fullmatch(value) for value in call.request.values()):
        return {"READ"}, set()
    return set(), set()


def _inspect(data):
    try:
        parsed = (image_ranges.parse_intel_hex(data) if data.startswith(b":")
                  else image_ranges.parse_uf2(data))
    except image_ranges.ImageError as error:
        return dict(error=str(error), record=error.record)
    if len(parsed.ranges) > MAX_RANGES:
        return {"error": "The image has more than 16,384 ranges. No partial map is shown."}
    return dict(format=parsed.kind, familyId=parsed.family_id,
                ranges=[dict(start=r.start, end=r.end) for r in parsed.ranges],
                withheldBytes=sum(len(r.data) for r in parsed.ranges))


def _backups(call):
    # Keep the original Host and forwarding headers for the view's made-here check.
    response = current_app.make_response(current_app.view_functions["api_backups"]())
    if response.status_code != 200:
        abort(403, description="Cannot list local backups.")
    choices = {}
    for row in response.get_json()["backups"]:
        identity = [call.document_id, call.document.revision, row]
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        choices[key] = row
    return choices


def _read(row, board):
    path = backup.path_of(row["name"])
    if not path:
        abort(409, description="Backup unavailable. Refresh the list.")
    try:
        with open(path, "rb") as source:
            data = source.read(MAX_BACKUP + 1)
    except OSError:
        abort(409, description="Backup unreadable. Refresh the list.")
    if len(data) > MAX_BACKUP:
        abort(413, description="Choose backups of up to 32 MiB each.")
    try:
        size = int(row["flash_size"], 0)
    except ValueError:
        size = 0
    digest = row["sha256"]
    extent = backup_diff.BackupExtent(0, size, digest)
    manifest = backup_diff.BackupManifest("raw", row["chip"], board, size,
                                          row["size_detected"], digest, (extent,))
    return manifest, data


def _check_range_limit(left, right):
    # Alternating bytes can make the engine allocate millions of ByteRange objects.
    count = 0
    previous = False
    for start in range(0, len(left), 65536):
        a, b = left[start:start + 65536], right[start:start + 65536]
        diff = (int.from_bytes(a) ^ int.from_bytes(b)).to_bytes(len(a))
        if previous and diff[0]:
            count -= 1
        for _ in re.finditer(rb"[^\0]+", diff):
            count += 1
            if count > MAX_RANGES:
                abort(413, description="More than 16,384 changed ranges. No partial result.")
        previous = bool(diff[-1])


def _compare(call, choices):
    selection, left, a = call.request["name"].split(":", 2)
    other, right, b = call.request["ref"].split(":", 2)
    if selection != other or left == right or left not in choices or right not in choices:
        abort(409, description="Refresh the list and choose two different saved backups.")
    before, first = _read(choices[left], a)
    after, second = _read(choices[right], b)
    if (len(first) > 2 * MAX_RANGES
            and before.board_id == after.board_id and before.chip == after.chip
            and before.size_detected and after.size_detected
            and before.flash_size == after.flash_size == len(first) == len(second)
            and hashlib.sha256(first).hexdigest() == before.image_sha256.lower()
            and hashlib.sha256(second).hexdigest() == after.image_sha256.lower()):
        _check_range_limit(first, second)
    result = backup_diff.compare_backups(before, first, after, second)
    return dict(kind="backup-comparison", selection=selection, comparison=asdict(result),
                withheldBytes=len(first) + len(second))


def bind(services):
    pending = {}
    lock = Lock()

    def upload(call):
        selection, offset, size, encoded = call.request["ref"].split(":")
        offset, size = int(offset), int(size)
        if size > MAX_IMAGE or len(encoded) > CHUNK * 4 // 3:
            abort(413)
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except ValueError:
            abort(400)
        key = (call.user, call.document_id, call.document.revision, selection, size)
        with lock:
            now = monotonic()
            for expired, (deadline, _) in list(pending.items()):
                if deadline <= now:
                    del pending[expired]
            if offset and key not in pending:
                abort(409, description="Upload expired. Choose the image again.")
            data = pending[key][1] if offset else bytearray()
            if offset != len(data) or len(chunk) != min(CHUNK, size - offset):
                abort(409, description="Incomplete image. Choose the image again.")
            data.extend(chunk)
            if len(data) < size:
                if key not in pending and len(pending) >= 4:
                    abort(409, description="Uploads busy. Images expire after two idle minutes.")
                pending[key] = (now + 120, data)
                return dict(kind="image-map", selection=selection, received=len(data))
            pending.pop(key, None)
        return dict(kind="image-map", selection=selection, **_inspect(bytes(data)))

    def read(call):
        if call.access.role != "operator" or not call.access.capabilities["local"]:
            abort(403)
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The firmware document changed. Reopen the page.")
        if call.command["id"] == INSPECT:
            return upload(call)
        choices = _backups(call)
        if call.command["id"] == LIST:
            return dict(kind="backup-list", backups=[
                dict(key=key, label=row["label"], size=row["size"], detected=row["size_detected"],
                     taken=row["taken"] if re.fullmatch(r"\d{8}_\d{6}", row["taken"]) else None)
                for key, row in choices.items()
            ])
        return _compare(call, choices)

    read.classify = _classify
    return {INSPECT: read, LIST: read, COMPARE: read}
