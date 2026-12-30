"""Build one reviewed radio recording from local companion copies."""

import csv
import gzip
import io
import json
import re
import zlib
from base64 import b64decode
from dataclasses import dataclass
from hashlib import sha256
from stat import S_ISREG

from flask import abort, g, request

from src.core.aircraft import files as air
from src.core.drive import import_writer, session_files
from src.core.drive.front import Front, Home
from src.core.field import codec, streams
from src.core.field.source import FileKind, SourceRef
from src.core.kept_files import is_device_name
from src.core.lora import files as mesh
from src.core.redaction import Known, redact

PREVIEW = "library.previewRadio"
SAVE = "library.saveRadio"
LIMIT = 45 * 1024
EXPANDED = 1024 * 1024
PART = "json.part"
GZ = "json.gz"
NAME = re.compile(r"(\.?)([A-Za-z0-9_-]+)\.(aircraft|mesh)\.(csv|json\.gz|json\.part)")
KINDS = {"aircraft": (FileKind.AIRCRAFT_CSV, FileKind.AIRCRAFT_GZ),
         "mesh": (FileKind.MESH_CSV, FileKind.MESH_GZ)}


def _stage(items, *, saved=False):
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        raise ValueError("Select one group")
    files = {}
    base = None
    for item in items:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError("Invalid file")
        name, data = item
        match = NAME.fullmatch(codec.filename(name))
        if not match or not isinstance(data, bytes if saved else str):
            raise ValueError("Invalid file name or content")
        dot, stem, family, suffix = match.groups()
        if (is_device_name(stem) or (dot and suffix != PART) or suffix in files
                or base and base != (stem, family)):
            raise ValueError("Conflicting companions")
        base = stem, family
        files[suffix] = data if saved else b64decode(data, validate=True)
    if not all(files.values()) or not saved and sum(map(len, files.values())) > LIMIT:
        raise ValueError("Empty or oversized input")
    codec.filename(f"{stem}.{family}.{GZ}")
    return stem, family, files


def _journal(raw, field):
    """Only salvage whole entries of a final, interrupted array."""
    text = raw.decode("utf-8-sig")
    try:
        return json.loads(text), False
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    remaining = text.strip()
    if not remaining.startswith("{"):
        raise ValueError("Expected a journal")
    remaining = remaining[1:].lstrip()
    doc = {}
    while remaining:
        key, end = decoder.raw_decode(remaining)
        tail = remaining[end:].lstrip()
        if not isinstance(key, str) or key in doc or not tail.startswith(":"):
            raise ValueError("Invalid journal header")
        tail = tail[1:].lstrip()
        if key == field and tail.startswith("["):
            rows = doc[field] = []
            remaining = tail[1:].lstrip()
            while remaining and not remaining.startswith("]"):
                try:
                    row, end = decoder.raw_decode(remaining)
                except json.JSONDecodeError as exc:
                    if exc.pos < len(remaining) and not exc.msg.startswith("Unterminated string"):
                        raise
                    remaining = ""
                    break
                rows.append(row)
                remaining = remaining[end:].lstrip()
                if not remaining.startswith(","):
                    break
                remaining = remaining[1:].lstrip()
            if not rows or remaining not in ("", "]"):
                raise ValueError("No complete entries")
            return doc, True
        doc[key], end = decoder.raw_decode(tail)
        comma = tail[end:].lstrip()
        if not comma.startswith(","):
            break
        remaining = comma[1:].lstrip()
    raise ValueError("Missing entries")


def _history(doc):
    history = {}
    if "listened" in doc:
        labels = doc["listened"]
        if not isinstance(labels, list) or len(labels) > 512:
            raise ValueError("Invalid listening history")
        history["listened"] = [codec.identifier(label) for label in labels]
    if "periods" in doc:
        if not isinstance(doc["periods"], list) or len(doc["periods"]) > 512:
            raise ValueError("Invalid listening periods")
        history["periods"] = []
        for item in doc["periods"]:
            network = codec.choice("meshcore", "meshtastic")(item["network"])
            start, end = codec.epoch(item["start"]), codec.epoch(item["end"])
            if start >= end:
                raise ValueError("Invalid listening period")
            history["periods"].append(dict(network=network, start=start, end=end,
                                           heard=codec.integer(item["heard"])))
    return history


def _key(row):
    return row.icao if hasattr(row, "icao") else (row.network, row.node_id)


def _unique(rows):
    by_id = {}
    for row in rows:
        if by_id.setdefault(_key(row), row) != row:
            raise ValueError("Different records for one identity")
    return list(by_id.values())


def _mesh_files(peers, now, history):
    nodes = [mesh._entry(peer) for peer in peers]
    doc = dict(app="CC", format=mesh._FORMAT, now=now, nodes=nodes, **history)
    raw = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
    lines = [",".join(mesh.MESH_HEADER), *map(mesh._summary, nodes)]
    return {"csv": ("\n".join(lines) + "\n").encode(), GZ: gzip.compress(raw, mtime=0)}


@dataclass
class Pair:
    base: str
    family: str
    files: dict[str, bytes]
    rows: list
    review: dict

    def save(self, front: Front, *, home=Home.FOLDER) -> str:
        source = SourceRef("import", self.review["proof"][:16], via="radio")
        name = self.family.capitalize() + " radio logs"
        note = "Radio preview SHA-256 " + self.review["proof"] + "."
        with import_writer.begin(front, home, name, (source,)) as writer:
            for suffix, kind in zip(("csv", GZ), KINDS[self.family], strict=True):
                data = self.files[suffix]
                file = import_writer.companion(self.base + suffix, kind, data, len(self.rows), note)
                if file.sha256 != self.review["hashes"][suffix]:
                    raise OSError("The radio file changed after preview.")
                writer.original(file, data)
            table = streams.AIRCRAFT if self.family == "aircraft" else streams.MESH_NODES
            writer.snapshot(table, self.rows)
            return writer.finish((), {"rows": 0, self.family: len(self.rows)}).id


def _plan(stem, family, inputs):
    base = stem + "." + family + "."
    aircraft = family == "aircraft"
    field = "aircraft" if aircraft else "nodes"
    read_csv = air.read_aircraft_csv if aircraft else mesh.read_mesh_csv
    read_gz = air.read_aircraft_gz if aircraft else mesh.read_mesh_gz
    history = {}
    torn = False
    rejected = 0
    csv_rows = []
    if "csv" in inputs:
        text = inputs["csv"].decode("utf-8-sig")
        csv_rows = read_csv(text)
        if len(csv_rows) != sum(1 for _ in csv.reader(io.StringIO(text))) - 1:
            raise ValueError("Unreadable CSV rows")
    if PART in inputs or GZ in inputs:
        if GZ in inputs:
            with gzip.GzipFile(fileobj=io.BytesIO(inputs[GZ])) as stream:
                raw = stream.read(EXPANDED + 1)
            if len(raw) > EXPANDED:
                raise ValueError("Summary too large")
            doc = json.loads(raw)
        else:
            doc, torn = _journal(inputs[PART], field)
        if (not isinstance(doc, dict) or doc.get("name", base + GZ) != base + GZ
                or not isinstance(doc.get(field), list) or len(doc[field]) > 2000):
            raise ValueError("Invalid summary")
        now = codec.epoch(doc["now"])
        if not aircraft:
            if doc.get("format", mesh._FORMAT) != mesh._FORMAT:
                raise ValueError("Invalid mesh format")
            history = _history(doc)
        if GZ in inputs:
            rows = read_gz(inputs[GZ])
            if len(rows) != len(doc[field]):
                raise ValueError("Invalid compressed rows")
        else:
            rows = []
            for entry in doc[field]:
                try:
                    if aircraft and isinstance(entry, list):
                        rows.append(air._plane(entry))
                    elif not aircraft and isinstance(entry, dict) and isinstance(entry.get("node_id"), str):
                        rows.append(mesh._peer(entry))
                    else:
                        rejected += 1
                except (TypeError, ValueError, KeyError, OverflowError):
                    rejected += 1
    else:
        rows = csv_rows
        now = max(row.last_seen for row in rows)

    records = _unique(rows)
    if not records and (rejected or not any(history.values())):
        raise ValueError("No complete records")
    if aircraft:
        encoded = air._encode(records, stem if re.fullmatch(air.STEM, stem) else "", now)
        files = {name.split(".aircraft.")[1]: data for name, data in encoded.items()}
    else:
        files = _mesh_files(records, now, history)
    if GZ in inputs:
        files[GZ] = inputs[GZ]
    if "csv" in inputs:
        if GZ in inputs:
            if {_key(row) for row in csv_rows} != {_key(row) for row in records}:
                raise ValueError("Mismatched companions")
        elif PART in inputs:
            expected = {_key(row): row for row in read_csv(files["csv"].decode())}
            if any(expected.get(_key(row)) != row for row in csv_rows):
                raise ValueError("CSV disagrees with journal")
        if PART not in inputs or GZ in inputs:
            files["csv"] = inputs["csv"]
    if (any(len(data) > EXPANDED for data in files.values())
            or len(read_csv(files["csv"].decode())) != len(records)
            or len(read_gz(files[GZ])) != len(records)):
        raise ValueError("Cannot reopen both companions")

    review = dict(kind="radioPreview", family=family, count=len(records), torn=torn,
                  rejected=rejected, duplicates=len(rows) - len(records),
                  missing=[suffix for suffix in files if suffix not in inputs],
                  journal=PART in inputs and GZ not in inputs,
                  skippedJournal=PART in inputs and GZ in inputs,
                  hashes={key: sha256(data).hexdigest() for key, data in files.items()})
    if aircraft:
        first = (csv_rows or records)[0]
        review.update(closest=first.closest.distance_km if first.closest else None,
                      furthest=first.furthest.distance_km if first.furthest else None,
                      strongest=first.rssi_strongest, weakest=first.rssi_weakest)
    else:
        review.update(observed=sorted({peer.network for peer in records}),
                      listened=[redact(label, Known()).text for label in history.get("listened", [])],
                      periods=history.get("periods", []))
    hashes = {key: sha256(data).hexdigest() for key, data in inputs.items()}
    proof = json.dumps([base, hashes, review], sort_keys=True).encode()
    review["proof"] = sha256(proof).hexdigest()
    return Pair(base, family, files, records, review)


def _read_saved(front, session, item):
    match = NAME.fullmatch(item.name)
    if (not match or is_device_name(match[2]) or item.bytes > EXPANDED
            or session.state != "stopped"):
        raise ValueError("Invalid saved file")
    folder = front.folders.folder(session.id) / "originals"
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("Linked storage")
    info = (folder / item.name).lstat()
    if not S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid file size or type")
    return session_files.open_original(folder, item)


def _reopen(front, key):
    session = front.session(key)
    if len(session.files) != 2:
        raise ValueError("Expected one pair")
    items = [(item.name, _read_saved(front, session, item)) for item in session.files]
    stem, family, inputs = _stage(items, saved=True)
    if inputs.keys() != {"csv", GZ}:
        raise ValueError("Incomplete pair")
    return _plan(stem, family, inputs)


def _existing(front, pair):
    for session in front.sessions():
        saved = {item.name: item for item in session.files}
        if all(pair.base + ext in saved for ext in pair.files):
            for ext, data in pair.files.items():
                item = saved[pair.base + ext]
                if item.bytes != len(data) or _read_saved(front, session, item) != data:
                    raise ValueError("Saved companions differ")
            return session.id
    return None


def _classify(call):
    fields = call.request
    if call.command["id"] == PREVIEW:
        key = fields["recording"]
        if (key and key in call.document.objects and not fields["copies"]) or (not key and fields["copies"]):
            return {"READ"}, set()
    elif fields["copies"] and re.fullmatch("[a-f0-9]{64}", fields["proof"]):
        return {"WRITES"}, set()
    return set(), set()


def bind(services):
    def run(call, *, commit=False):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Library changed. Reopen the page.")
        front = services.field.service("survey")
        if front is None:
            store = services.field.service("drive_store")
            if store is None or services.field.service_error("survey"):
                abort(503, "Recording storage is unavailable.")
            front = import_writer.as_front(store)
        fields = call.request
        try:
            key = fields.get("recording")
            if not key:
                pair = _plan(*_stage(json.loads(fields["copies"])))
            with front.folders.writer_locked():
                root = front.folders.root
                if root.is_symlink() or root.is_junction():
                    raise ValueError("Linked storage")
                if key:
                    pair = _reopen(front, key)
                    return dict(pair.review, selection=fields["selection"], existing=key)
                review = pair.review
                existing = _existing(front, pair)
                if call.command["id"] == PREVIEW:
                    return dict(review, selection=fields["selection"], existing=existing)
                if existing or fields["proof"] != review["proof"] or not review["missing"]:
                    abort(409, "The pair changed or is already complete. Preview again.")
                if not commit:
                    g.radio_review = (f"Save {len(pair.rows)} {pair.family} records as CSV and compressed "
                                      "JSON in a new local recording. Files may include locations. "
                                      "Originals stay unchanged. "
                                      f"Excluded {review['rejected']} invalid and "
                                      f"{review['duplicates']} repeated rows."
                                      + (" Skipped an interrupted tail." if review["torn"] else ""))
                    return (review["proof"],)
                if call.subjects != (review["proof"],):
                    abort(409, "Review changed. Preview again.")
                return dict(kind="radioSaved", selection=fields["selection"], session=pair.save(front),
                            count=len(pair.rows), hashes=review["hashes"])
        except (ValueError, TypeError, OSError, OverflowError, RecursionError, EOFError,
                KeyError, csv.Error, zlib.error):
            if commit:
                return dict(kind="radioSaved", selection=fields["selection"], interrupted=True)
            abort(409, "Check the radio files for incomplete records or conflicting companions.")

    def save(call):
        return run(call, commit=True)

    run.classify = save.classify = _classify
    save.subjects = run
    save.review = lambda call: g.radio_review
    return {PREVIEW: run, SAVE: save}
