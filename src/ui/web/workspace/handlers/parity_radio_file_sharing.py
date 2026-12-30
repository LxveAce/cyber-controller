"""Review saved radio summaries against the upload queue's retained receipts."""

import json
import re
import stat
import time
import zlib
from dataclasses import dataclass, replace
from hashlib import sha256

from flask import abort, g, request

from src.core import local_paths
from src.core import wardrive_upload as wars
from src.core.aircraft.files import STEM
from src.core.drive.front import Front
from src.core.field import codec
from src.core.kept_files import is_device_name
from src.core.uploads import ledger, wardrift
from src.core.uploads.queue import UploadFile, kind_of
from src.ui.web.workspace.kit.registry import _unique_keys

LIST = "sharing.radioFiles"
REVIEW = "sharing.radioReview"
QUEUE = "sharing.radioQueue"
DESTINATIONS = {"wdgwars": "WDG Wars", "wardrift": "Wardrift"}
KINDS = {"aircraft_gz": "Aircraft", "mesh_gz": "Mesh"}
AIR_FIELDS = {
    "hex": codec.pattern(r"[0-9A-Fa-f]{6}"), "flight": codec.text,
    "squawk": codec.pattern(r"[0-7]{4}"), "category": codec.text,
    "alt_baro": codec.number, "rssi": codec.number, "gs": codec.nonnegative,
    "lat": codec.latitude, "lon": codec.longitude, "track": codec.heading,
    "seen": codec.nonnegative, "seen_pos": codec.nonnegative,
}


@dataclass(frozen=True)
class Summary:
    upload: UploadFile
    recording: str
    front: Front
    revision: object
    digest: str = ""
    size: int | None = None

    @property
    def id(self):
        return sha256(f"{self.upload.key}/{self.revision}".encode()).hexdigest()

    def read(self, destination):
        path = self.upload.path
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > wars.MAX_UPLOAD_BYTES
                or self.size is not None and info.st_size != self.size):
            raise ValueError
        if self.digest:
            data = self.front.read_file(self.recording, "originals", path.name)
        else:
            with path.open("rb") as stream:
                data = stream.read(info.st_size + 1)
        if self.front.revision(self.recording) != self.revision:
            raise ValueError("Recording changed.")
        digest = sha256(data).hexdigest()
        if len(data) != info.st_size or self.digest and self.digest != digest:
            raise ValueError
        # The aircraft archive goes intact. Reject extra gzip metadata and appended members.
        if destination == "wdgwars" and self.upload.kind == "aircraft_gz" and (len(data) < 10 or data[3]):
            raise ValueError
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(data, wars.MAX_UPLOAD_BYTES + 1)
        if not decoder.eof or decoder.unused_data or len(raw) > wars.MAX_UPLOAD_BYTES:
            raise ValueError
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        if not isinstance(doc, dict):
            raise ValueError
        return digest, doc


def _summaries(front):
    root = front.folders.root
    if root.is_symlink() or root.is_junction():
        raise ValueError
    for session in front.sessions():
        if session.state != "stopped":
            continue
        revision = front.revision(session.id)
        folder = front.folders.folder(session.id)
        originals = folder / "originals"
        if originals.is_symlink() or originals.is_junction():
            raise ValueError("Linked originals folder.")
        for item in session.files:
            if (item.kind not in KINDS or is_device_name(item.name)
                    or not local_paths.is_local_filename(item.name)
                    or not item.name.lower().endswith(".json.gz")):
                continue
            path = originals / item.name
            if kind_of(path) == item.kind:
                yield _summary(front, session.id, revision, path, item.kind.value,
                               item.sha256.lower(), item.bytes)
        if session.origin == "import":
            continue
        exports = folder / "exports"
        if exports.is_symlink() or exports.is_junction() or not exports.is_dir():
            continue
        for path in sorted(exports.iterdir()):
            if (re.fullmatch(STEM + r"\.aircraft\.json\.gz", path.name)
                    or re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]+\.mesh\.json\.gz", path.name)):
                yield _summary(front, session.id, revision, path, kind_of(path))


def _summary(front, recording, revision, path, kind, digest="", size=None):
    # Preserve the drive ledger identity without sending the local filename.
    file = UploadFile(f"{recording}/{path.name}", path, KINDS[kind].lower() + ".json.gz", kind)
    return Summary(file, recording, front, revision, digest, size)


def _aircraft(doc, destination, now):
    rows = doc["aircraft"]
    if not isinstance(rows, list) or doc.keys() - {"aircraft", "now", "messages"}:
        raise ValueError
    snapshot = codec.epoch(doc["now"])
    codec.integer(doc.get("messages", 0))
    old = undated = missing = 0
    fields = set()
    for row in rows:
        if not isinstance(row, dict) or "hex" not in row or ("lat" in row) != ("lon" in row):
            raise ValueError
        for key, value in row.items():
            if key != "seen" or value is not None:
                AIR_FIELDS[key](value)
        fields.update(row)
        missing += "lat" not in row
        seen = row.get("seen")
        if seen is None or not 0 < snapshot - seen <= now:
            undated += 1
        elif snapshot - seen < now - wardrift._AIRCRAFT_WINDOW:
            old += 1
    fields.add("now")
    if destination == "wdgwars" and "messages" in doc:
        fields.add("messages")
    return dict(eligible=len(rows), excluded=0, missing=missing, old=old, undated=undated,
                fields=sorted(fields), batchSize=5000 if destination == "wardrift" else len(rows))


def _mesh(doc, destination, now):
    nodes = doc["nodes"]
    if not isinstance(nodes, list):
        raise ValueError
    fields = set()
    missing = eligible = unplaced = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if destination == "wardrift":
            record = wardrift._mesh_row(node, now)
            if record and "lat" not in record:
                missing += 1
        else:
            record = wars._mesh_record(node)
            if not record:
                reported = node.get("reported")
                if not isinstance(reported, dict) or not {"lat", "lon"} <= reported.keys():
                    unplaced += 1
        if record:
            fields.update(record)
            eligible += 1
    return dict(eligible=eligible, excluded=len(nodes) - eligible, missing=missing,
                unplaced=unplaced, fields=sorted(fields),
                batchSize=100 if destination == "wardrift" else wars.MESH_BATCH)


def _mesh_counts(entry):
    # The retained tally combines imports and merges. Never display free-form provider text.
    detail = entry.get("detail", "")
    match = re.fullmatch(r"WDG Wars took (\d+) new(?:, (\d+) already seen)?"
                         r"(?:, (\d+) refused(?: \([^)]*\))?)?(?:\. \d+ gave no position)?", detail)
    if match and entry["state"] == ledger.DONE:
        new, seen, refused = map(int, match.groups("0"))
        return dict(new=new, seen=seen, refused=refused)
    match = re.fullmatch(r"WDG Wars already had the (\d+) nodes", detail)
    if match and entry["state"] == ledger.DUPLICATE:
        return dict(new=0, seen=int(match[1]), refused=0)
    match = re.fullmatch(r"WDG Wars refused all (\d+) nodes(?: \([^)]*\))?", detail)
    if match and entry["state"] == ledger.REJECTED:
        return dict(new=0, seen=0, refused=int(match[1]))
    return None


def _receipt_file(book, file, destination, digest):
    # Manual uploads use the basename. A drive recording has its own ledger key.
    for label in (file.key, file.path.name):
        key, state = book.match(label, destination, digest)
        if state in ledger.STATES:
            return replace(file, key=label)
    return file


def _progress(queue, file, destination, digest, total):
    book = queue._ledger
    key, state = book.match(file.key, destination, digest)
    entry = book.get(key).get(destination, {})
    confirmed = entry.get("sent", 0) if destination == "wardrift" else None
    reason = ""
    if book._aside or queue._failures or confirmed is not None and confirmed > total:
        confirmed = None
        reason = "Receipt progress is uncertain. Check Queue and receipts."
    elif not total:
        reason = "No eligible records in this summary."
    elif state in ledger.SETTLED or confirmed == total:
        if "sent" not in entry:
            confirmed = None
        reason = "This file already has a final receipt. Check Queue and receipts."
    elif state in ("conflict", "unknown") or destination not in queue._providers:
        reason = "Cannot verify the receipt or destination."
    elif queue._closed or queue.running() or destination in queue._blocked:
        reason = "The upload queue is busy or the destination is on hold. Review again later."
    counts = _mesh_counts(entry) if destination == "wdgwars" and file.kind == "mesh_gz" else None
    return dict(receipt=state, confirmed=confirmed, remaining=total - confirmed if confirmed is not None else None,
                counts=counts, reason=reason, tries=entry.get("tries", 0), recorded=entry.get("time"))


def _consequence(plan):
    lines = [
        f"Queue {plan['family']} for {DESTINATIONS[plan['destination']]}.",
        f"Recording {plan['recording']} · SHA-256", plan["sha256"],
        f"{plan['eligible']} eligible · {plan['excluded']} excluded.",
    ]
    if plan["destination"] == "wardrift":
        lines.append(f"{plan['confirmed']} confirmed · {plan['remaining']} remaining · "
                     f"{plan['missing']} without positions.")
        if plan["family"] == "Aircraft":
            lines.append(f"{plan['old']} older than 72 hours · {plan['undated']} undated.")
    if plan["receipt"] == ledger.UNCONFIRMED:
        lines.append(f"{DESTINATIONS[plan['destination']]} answered without confirming. "
                     "Check your uploads there. Sending again can make a second copy.")
    lines.append("Identifiers and locations may be retained by the destination. You cannot recall an upload.")
    return "\n".join(lines)


def _classify(call):
    data = call.request
    if data["destination"] not in DESTINATIONS or not re.fullmatch("[a-f0-9]{64}", data["summary"]):
        abort(400, "Choose a saved radio summary and a supported destination.")
    if call.command["id"] == QUEUE:
        return {"SHARES"}, set()
    return {"READ"}, set()


def bind(services):
    def run(call, *, submit=False):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Sharing changed. Reopen the page.")
        front = services.field.service("survey")
        queue = services.field.service("uploads")
        if front is None or queue is None:
            abort(503, "Recording storage or upload history is unavailable.")
        data = call.request
        try:
            with front.folders.writer_locked():
                summaries = {item.id: item for item in _summaries(front)}
                if call.command["id"] == LIST:
                    return dict(kind="radioFiles", summaries={
                        key: dict(recording=item.recording, family=KINDS[item.upload.kind])
                        for key, item in summaries.items()})
                item = summaries[data["summary"]]
                file = item.upload
                destination = data["destination"]
                digest, doc = item.read(destination)
                project = _aircraft if file.kind == "aircraft_gz" else _mesh
                plan = project(doc, destination, time.time())
                with queue._lock:
                    file = _receipt_file(queue._ledger, file, destination, digest)
                    plan.update(_progress(queue, file, destination, digest, plan["eligible"]))
                    plan.update(summary=item.id, destination=destination, sha256=digest,
                                family=KINDS[file.kind], recording=item.recording)
                    # STOP ALL invalidates the review even before confirmation reaches this handler.
                    asked_at = queue.admit()
                    proof = sha256(json.dumps([file.key, item.revision, plan, asked_at],
                                              sort_keys=True).encode()).hexdigest()
                    if call.command["id"] == REVIEW:
                        return dict(plan, kind="radioReview", proof=proof)
                    if proof != data["proof"] or plan["reason"]:
                        abort(409, "The summary or receipt changed. Review it again.")
                    if not submit:
                        g.radio_share = _consequence(plan)
                        return (proof,)
                    if call.subjects != (proof,):
                        abort(409, "Review the summary again.")
                    if not queue._eligible(destination, file)["eligible"]:
                        abort(409, "The destination cannot take this file. Check provider access.")
                    # Register the reviewed digest, never a later read of a changed file.
                    if queue._queue_one(file, destination, digest, asked_at, automatic=False,
                                        again=plan["receipt"] == ledger.UNCONFIRMED):
                        abort(409, "Could not queue this version. Check its receipt.")
                    queue._note("uploads_queue", user=call.user, files=1, services=[destination], queued=1)
                    queue._wake(asked_at)
                    if queue.admit() != asked_at:
                        abort(409, "STOP ALL interrupted queueing. Review the receipt before trying again.")
                    return dict(plan, kind="radioQueued")
        except (OSError, ValueError, KeyError, OverflowError, RecursionError, TypeError, zlib.error):
            abort(409, "The saved summary is unavailable, invalid or changed. List summaries again.")

    def submit(call):
        return run(call, submit=True)

    run.classify = submit.classify = _classify
    submit.subjects = run
    submit.review = lambda call: g.radio_share
    return {LIST: run, REVIEW: run, QUEUE: submit}
