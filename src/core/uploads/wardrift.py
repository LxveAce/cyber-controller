"""Wardrift delivery for finished survey, aircraft, and mesh files."""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
import time
import uuid
import zlib
from datetime import UTC, datetime
from hashlib import sha256

from src.config.settings import patch_settings
from src.core import wardrive_upload
from src.core.uploads import keys
from src.core.uploads.ledger import AUTH, DONE, DUPLICATE, NOTHING, REJECTED, RETRY

_BASE = "https://wardrift.net/v1/ingest/"
_MAX_FILE = 64 * 1024 * 1024
_AIRCRAFT_WINDOW = 3 * 86400
_IDS = {"meshtastic": re.compile(r"[0-9a-f]{8}\Z"), "meshcore": re.compile(r"[0-9a-f]{16}\Z")}
_KEY = re.compile(r"[0-9a-f]{64}\Z")
_MC_ROLES = {"COMPANION", "REPEATER", "ROOM_SERVER", "SENSOR"}


def _answer(state, detail, ref="", sent=None):
    result = {"state": state, "detail": detail, "ref": ref}
    if sent is not None:
        result["sent"] = sent
    return result


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _stamp(value, timespec="milliseconds"):
    return datetime.fromtimestamp(value, UTC).isoformat(timespec=timespec).replace("+00:00", "Z")


def _aircraft_document(path):
    try:
        with gzip.open(path, "rb") as stream:
            plain = stream.read(_MAX_FILE + 1)
        if len(plain) > _MAX_FILE:
            raise ValueError
        doc = json.loads(plain)
        if not isinstance(doc, dict) or not isinstance(doc.get("aircraft"), list):
            raise ValueError
        return doc
    except (OSError, ValueError, EOFError, zlib.error, RecursionError) as exc:
        raise ValueError("The aircraft file cannot be read") from exc


def _aircraft_age(doc, now):
    snapshot = _number(doc.get("now"))
    cutoff = now - _AIRCRAFT_WINDOW
    newest = None
    current = old = undated = 0
    for row in doc["aircraft"]:
        seen = _number(row.get("seen")) if isinstance(row, dict) else None
        if snapshot is None or seen is None or seen < 0 or not 0 < snapshot - seen <= now:
            undated += 1
            continue
        observed = snapshot - seen
        if newest is None or observed > newest:
            newest = observed
        if observed < cutoff:
            old += 1
        else:
            current += 1
    summary = (f"{current} current, {old} old, {undated} undated. "
               f"Only observations before {_stamp(cutoff, 'auto')} are over 3 days old.")
    if newest is None:
        return f"{summary} No dated observations."
    warning = "Warning. The newest observation is over 3 days old. " if newest < cutoff else ""
    return (f"{warning}{summary} Newest observation at {_stamp(newest, 'auto')}. "
            f"It reaches 72 hours at {_stamp(newest + _AIRCRAFT_WINDOW, 'auto')}.")


def _mesh_row(row, now):
    if not isinstance(row, dict):
        return None
    network, node_id = row.get("network"), row.get("node_id")
    if network not in _IDS or not isinstance(node_id, str) or not _IDS[network].fullmatch(node_id):
        return None
    public_key = row.get("public_key")
    if network == "meshcore" and (not isinstance(public_key, str) or not _KEY.fullmatch(public_key) or not public_key.startswith(node_id)):
        return None
    last = _number(row.get("last_seen"))
    if last is None or last < wardrive_upload.EARLIEST_SIGHTING:
        return None
    role = str(row.get("role") or "").upper()
    if network == "meshcore":
        role = role if role in _MC_ROLES else "REPEATER"
    elif role in {"ROUTER", "ROUTER_LATE", "ROUTER_CLIENT", "REPEATER"}:
        role = "REPEATER"
    elif role in {"SENSOR", "LOST_AND_FOUND"}:
        role = "SENSOR"
    else:
        role = "COMPANION"
    name_chars = []
    units = 0
    for char in str(row.get("name") or ""):
        if not char.isprintable():
            continue
        width = 2 if ord(char) > 0xFFFF else 1
        if len(name_chars) == 80 or units + width > 80:
            break
        name_chars.append(char)
        units += width
    name = "".join(name_chars)
    result = {"network": network, "node_id": node_id, "node_type": role,
              "name": name or node_id, "last_heard": _stamp(min(last, now))}
    if network == "meshcore":
        result["public_key"] = public_key
    reported = row.get("reported")
    if isinstance(reported, dict):
        lat, lon = _number(reported.get("lat")), _number(reported.get("lon"))
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            result.update(lat=round(lat, 6), lon=round(lon, 6))
    best = row.get("best") if isinstance(row.get("best"), dict) else {}
    snr = _number(row.get("snr", best.get("snr")))
    if snr is not None and -100 <= snr <= 100:
        result["snr"] = snr
    hops = row.get("hops", best.get("hops"))
    if isinstance(hops, int) and not isinstance(hops, bool) and 0 <= hops <= 255:
        result["hops"] = hops
    return result


class WardriftProvider:
    def __init__(self, load_settings, *, patch=patch_settings, transport=wardrive_upload.https_request):
        self._load_settings = load_settings
        self._patch = patch
        self._transport = transport
        self._lock = threading.Lock()

    def _settings(self):
        section = (self._load_settings() or {}).get("uploads")
        return section if isinstance(section, dict) else {}

    def _key(self):
        return keys.key("wardrift")

    def describe(self):
        key = self._key()
        return {"label": "Wardrift", "configured": bool(key), "key": wardrive_upload.mask_key(key)}

    def key_stamp(self):
        return sha256(self._key().encode()).hexdigest()

    def eligible(self, file):
        if file.kind not in {"wigle", "aircraft_gz", "mesh_gz"}:
            return {"eligible": False, "reason": "Wardrift does not take this kind of file"}
        if wardrive_upload._key_problem("Wardrift", self._key()):
            locked = keys.kept("wardrift").state == "closed"
            return {"eligible": False,
                    "reason": keys.LOCKED if locked else "No usable Wardrift key is saved"}
        if not file.path.is_file():
            return {"eligible": False, "reason": "The file is no longer there"}
        limit = 10 * 1024 * 1024 if file.kind == "wigle" else _MAX_FILE
        if file.path.stat().st_size > limit:
            return {"eligible": False, "reason": "The file is too large"}
        if file.kind == "aircraft_gz":
            try:
                doc = _aircraft_document(file.path)
            except ValueError as exc:
                return {"eligible": False, "reason": str(exc)}
            return {"eligible": True, "reason": _aircraft_age(doc, time.time())}
        return {"eligible": True, "reason": ""}

    def _post(self, endpoint, body, content_type, name="", timeout=180, *, check_stop=None):
        key = self._key()
        headers = {"X-API-Key": key, "Content-Type": content_type, "Accept": "application/json",
                   "User-Agent": "Mozilla/5.0 CyberController/3"}
        if name:
            headers["X-File-Name"] = "".join(c for c in name if " " <= c <= "~" and c not in "\r\n")[:200]
        if check_stop is not None:
            check_stop()
        try:
            status, raw = self._transport("POST", _BASE + endpoint, headers, body, timeout)
        except (OSError, ValueError):
            return 0, {}
        try:
            answer = json.loads(raw[:wardrive_upload.REPLY_LIMIT].replace(key, ""))
        except (ValueError, TypeError):
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    @staticmethod
    def _result(status, answer, *, batch_id="", sent=None):
        if status == 0 or status in (408, 425, 429) or status >= 500:
            return _answer(RETRY, "Wardrift could not complete the upload", sent=sent)
        if status == 409 and answer.get("error") == "sequence_conflict":
            return _answer(RETRY, "Wardrift sequence needs another try", sent=sent)
        if status == 403 and not answer:
            return _answer(RETRY, "Wardrift returned an empty refusal", sent=sent)
        if status in (401, 403):
            return _answer(AUTH if status == 401 else REJECTED,
                           "Wardrift refused the key" if status == 401 else "Wardrift refused this batch; a node key may be required", sent=sent)
        if status == 413:
            return _answer(REJECTED, "Wardrift says the batch is too large", sent=sent)
        if not 200 <= status < 300:
            return _answer(REJECTED, f"Wardrift refused the batch (HTTP {status})", sent=sent)
        if batch_id:
            receipt = answer.get("receipt_id")
            if answer.get("ok") is not True or answer.get("batch_id") != batch_id or not isinstance(receipt, str) or not receipt.strip():
                return _answer(REJECTED, "Wardrift did not confirm the batch", sent=sent)
            return _answer(DONE, "Wardrift confirmed the batch", receipt[:64], sent)
        if answer.get("duplicate") is True:
            return _answer(DUPLICATE, "Wardrift already has this file")
        if not isinstance(answer.get("item_count"), int) or answer["item_count"] < 0:
            return _answer(REJECTED, "Wardrift did not confirm the file")
        return _answer(DONE, f"Wardrift accepted {answer['item_count']} items")

    def _identity(self):
        with self._lock:
            settings = self._settings()
            try:
                reporter = str(uuid.UUID(str(settings.get("wardrift_reporter"))))
                if uuid.UUID(reporter).int == 0:
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                reporter = str(uuid.uuid4())
            previous = settings.get("wardrift_sequence")
            if not isinstance(previous, int) or isinstance(previous, bool) or not 0 <= previous < 2**53 - 1:
                previous = 0
            sequence = max(int(time.time()), previous + 1)
            self._patch({"uploads": {"wardrift_reporter": reporter, "wardrift_sequence": sequence}})
            return reporter, sequence

    def _mesh(self, file, progress):
        try:
            with gzip.open(file.path, "rb") as stream:
                plain = stream.read(_MAX_FILE + 1)
            if len(plain) > _MAX_FILE:
                raise ValueError
            doc = json.loads(plain)
            if not isinstance(doc, dict) or not isinstance(doc.get("nodes"), list):
                raise ValueError
            now = time.time()
            rows = [converted for row in doc["nodes"] if (converted := _mesh_row(row, now)) is not None]
        except (OSError, ValueError, TypeError, EOFError):
            return _answer(REJECTED, "The mesh file cannot be read")
        if not rows:
            return _answer(NOTHING, "No eligible mesh nodes")
        sent = min(file.sent if isinstance(file.sent, int) and file.sent >= 0 else 0, len(rows))
        receipt = ""
        while sent < len(rows):
            reporter, sequence = self._identity()
            batch_id = str(uuid.uuid4())
            envelope = {"now": _stamp(now), "nodes": [], "batch_id": batch_id,
                        "reporter_id": reporter, "sequence_no": sequence}
            end = sent
            while end < len(rows) and end - sent < 100:
                envelope["nodes"].append(rows[end])
                encoded = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()
                if len(encoded) + 24 > 2_000_000 and end > sent:
                    envelope["nodes"].pop()
                    break
                if len(encoded) + 24 > 2_000_000:
                    return _answer(REJECTED, "A mesh node is too large", sent=sent)
                end += 1
            body = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()
            status, answer = self._post("mesh", body, "application/json", timeout=90,
                                        check_stop=file.check_stop)
            result = self._result(status, answer, batch_id=batch_id, sent=sent)
            if result["state"] != DONE:
                return result
            sent = end
            receipt = result["ref"]
            if progress:
                progress(sent, len(rows))
        return _answer(DONE, f"Wardrift confirmed {sent} mesh nodes", receipt, sent)

    def send(self, file, *, progress=None):
        problem = wardrive_upload._key_problem("Wardrift", self._key())
        if problem:
            return _answer(AUTH, problem)
        if file.kind == "mesh_gz":
            return self._mesh(file, progress)
        if file.kind not in {"wigle", "aircraft_gz"}:
            return _answer(NOTHING, "Wardrift does not take this kind of file")
        try:
            data = file.path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError:
            return _answer(RETRY, "The file could not be read")
        if len(data) > (10 * 1024 * 1024 if file.kind == "wigle" else _MAX_FILE):
            return _answer(REJECTED, "The file is too large")
        if file.kind == "wigle" and not wardrive_upload.has_data_row(data[:wardrive_upload.CSV_HEAD]):
            return _answer(NOTHING, "The file has no rows")
        if file.kind == "aircraft_gz":
            try:
                doc = _aircraft_document(file.path)
            except ValueError as exc:
                return _answer(REJECTED, str(exc))
            aircraft = doc["aircraft"]
            if not aircraft:
                return _answer(NOTHING, "No aircraft to send")
            sent = min(max(file.sent, 0), len(aircraft))
            while sent < len(aircraft):
                now = time.time()
                batch = []
                for row in aircraft[sent:sent + 5000]:
                    if not isinstance(row, dict):
                        return _answer(REJECTED, "The aircraft file cannot be read", sent=sent)
                    updated = dict(row)
                    seen = _number(updated.get("seen"))
                    if seen is not None:
                        updated["seen"] = max(0, round(seen + now - float(doc.get("now", now)), 1))
                    batch.append(updated)
                body = gzip.compress(json.dumps({"now": now, "aircraft": batch}, separators=(",", ":")).encode())
                status, answer = self._post("signals", body, "application/gzip", file.name,
                                            check_stop=file.check_stop)
                result = self._result(status, answer, sent=sent)
                if result["state"] not in (DONE, DUPLICATE):
                    return result
                sent += len(batch)
                if progress:
                    progress(sent, len(aircraft))
            return _answer(DONE, f"Wardrift accepted {sent} aircraft", sent=sent)
        status, answer = self._post("signals", data, "text/csv", file.name, check_stop=file.check_stop)
        return self._result(status, answer)

    def test_key(self):
        if wardrive_upload._key_problem("Wardrift", self._key()):
            return {"ok": False, "state": AUTH, "detail": "No usable Wardrift key is saved"}
        return {"ok": False, "state": "unavailable",
                "detail": "Wardrift has no documented upload key check; a confirmed upload verifies it"}
