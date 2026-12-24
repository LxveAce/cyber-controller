"""Read local captures through temporary, document-scoped indexes."""

import hashlib
import json
import logging
import math
from base64 import b64decode
from collections import OrderedDict
from dataclasses import dataclass, field
from io import BytesIO
from itertools import islice
from pathlib import Path
from re import ASCII, fullmatch
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Condition, Lock
from time import monotonic

from flask import abort, request

from src.core.toolkit.block_file import SECTION, BlockFileError
from src.core.toolkit.capture_flow import block_frames, classic_frames
from src.core.toolkit.classic_file import ClassicFileError
from src.core.toolkit.field_registry import DispatchKey, FieldRegistry, Opaque
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.packet_index import PacketIndex
from src.core.toolkit.packet_session import PacketSession

from ..kit.query import MAX_TABLE_ROWS, Table, table_fits

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 32768
CHUNK = 45 * 1024
PAGE = 20
WINDOW = 4096
CACHE_SIZE = 4
UPLOAD_IDLE_SECONDS = 120
VIEW_IDLE_SECONDS = 30 * 60
FRAME_FIELDS = (
    ("frame.number", "Frame", "number", False), ("frame.section", "Section", "number", False),
    ("frame.interface", "Interface", "number", False),
    ("frame.link_type", "Link type", "number", False), ("frame.time", "Time (s)", "string", True),
    ("frame.offset", "Record offset", "number", True),
    ("frame.cap_len", "Captured bytes", "number", False),
    ("frame.len", "Original bytes", "number", False),
    ("frame.protocols", "Protocols", "string", False),
)
KINDS = {bool: "boolean", int: "number", float: "number", str: "string", bytes: "string"}


def decoded(frame, registry):
    return registry.decode(DispatchKey("link", frame.link_type), frame.captured)


def _typed_values(tree):
    """Decoded field values in tree order, the protocol stack and each field's value kind."""
    values, kinds, stack = {}, {}, []

    def visit(node):
        if isinstance(node, Opaque):
            return
        stack.append(node.protocol)
        for item in node.fields:
            name = f"{node.protocol}.{item.name}"
            value = item.value.hex() if isinstance(item.value, bytes) else item.value
            finite = type(value) is not float or math.isfinite(value)
            kinds.setdefault(name, set()).add(KINDS[type(item.value)] if finite else None)
            values.setdefault(name, []).append(value)
        for child in node.children:
            visit(child)

    visit(tree)
    return values, kinds, ":".join(stack)


@dataclass
class Capture:
    folder: TemporaryDirectory
    format: str
    frames: tuple[FramePacket, ...]
    registry: FieldRegistry
    drops: int | None
    digest: str
    row: int = 1
    byte_offset: int = 0
    last_used: float = 0
    fields_unavailable: str = ""
    stop_reason: str = ""
    _typed: tuple | None = field(default=None, repr=False)

    @classmethod
    def build(cls, data):
        stream = BytesIO(data)
        drops = []
        damage = []
        block = data.startswith(SECTION.to_bytes(4))
        if block:
            records = block_frames(stream, on_loss=drops.append, on_damage=damage.append)
        else:
            records = classic_frames(stream, on_damage=damage.append)
        frames = tuple(islice(records, MAX_ROWS + 1))
        if len(frames) > MAX_ROWS:
            raise ValueError("Too many frames")
        if damage:
            logging.getLogger(__name__).warning("Capture stopped at a %s", damage[0])
        folder = TemporaryDirectory()
        root = Path(folder.name)
        source = root / "capture"
        source.write_bytes(data)
        with PacketSession.from_frames(source, root / "index", frames) as capture:
            return cls(folder, "PCAPNG" if block else "PCAP", frames, capture.registry,
                       sum(drops) if drops else None, hashlib.sha256(data).hexdigest(),
                       stop_reason=damage[0] if damage else "")

    def table(self, ref):
        """One row per frame with its index columns and every decoded field the registry typed.

        A field that changes kind between frames, or holds a non-finite number, is left out.
        """
        if self._typed is None:
            rows, kinds = [], {}
            for number, frame in enumerate(self.frames, 1):
                values, seen, stack = _typed_values(decoded(frame, self.registry))
                for name, kind in seen.items():
                    kinds.setdefault(name, set()).update(kind)
                time = None
                if frame.timestamp_ticks is not None:
                    time = str(frame.timestamp_ticks * frame.timestamp_scale)
                rows.append({
                    "frame.number": number, "frame.section": frame.section,
                    "frame.interface": frame.interface, "frame.link_type": frame.link_type,
                    "frame.time": time, "frame.offset": frame.source_offset,
                    "frame.cap_len": frame.captured_length, "frame.len": frame.original_length,
                    "frame.protocols": stack, **values,
                })
            fields = [dict(id=key, label=label, type=kind, unit=None, cardinality="one",
                           nullable=nullable) for key, label, kind, nullable in FRAME_FIELDS]
            for name in sorted(kinds):
                kind = kinds[name]
                if (len(kind) == 1 and None not in kind
                        and fullmatch(r"[a-zA-Z_]\w*(?:\.\w+)*", name, ASCII)):
                    fields.append(dict(id=name, label=name, type=kind.pop(), unit=None,
                                       cardinality="many", nullable=True))
            kept = {item["id"] for item in fields}
            self._typed = fields, [{k: v for k, v in row.items() if k in kept} for row in rows]
        fields, rows = self._typed
        revision = int(hashlib.sha256(json.dumps([ref, self.digest]).encode()).hexdigest()[:13], 16)
        return Table(1, revision, "frame.number", fields, rows, filter_limit_message=(
            "This filter exceeds the limit for this capture. Simplify it or clear it."))

    def select(self, ref, row, byte_offset):
        if not 1 <= row <= max(1, len(self.frames)):
            abort(409)
        length = self.frames[row - 1].captured_length if self.frames else 0
        if not 0 <= byte_offset < max(length, 1):
            abort(409)
        root = Path(self.folder.name)
        index = PacketIndex.open(root / "index", root / "capture")
        start = (row - 1) // PAGE * PAGE
        with PacketSession(index, self.frames, self.registry, {}) as capture:
            rows = capture.page(start, limit=PAGE)
            detail = capture.jump(row)
            data = detail.captured[byte_offset:byte_offset + WINDOW] if detail else b""
            self.row, self.byte_offset = row, byte_offset
            self.last_used = monotonic()
            label = self.format
            if self.stop_reason:
                label += f" · Showing complete frames before a {self.stop_reason}"
            return dict(
                kind="capture", readOnly=True, fileRef=ref, format=label,
                total=capture.count(), fieldsUnavailable=self.fields_unavailable,
                reportedDrops=None if self.drops is None else str(self.drops),
                selected=row if detail else None, byteOffset=byte_offset,
                capturedHex=data.hex(), remaining=length - byte_offset - len(data),
                frames=[
                    dict(id=r.row_id, offset=r.source_offset, section=r.section,
                         interface=r.interface, link=r.link_type, captured=r.captured_length,
                         original=r.original_length,
                         time=None if r.timestamp is None else str(r.timestamp))
                    for r in rows
                ],
            )


class Captures:
    """Temporary capture views, each owned by the user, document and revision that opened it."""

    def __init__(self):
        self.lock = Lock()
        self.ready = Condition(self.lock)
        self.building = set()
        self.views = OrderedDict()
        self.pending = {}

    def expire(self, now):
        for key, (expires, _) in list(self.pending.items()):
            if expires <= now:
                del self.pending[key]
        for key, capture in list(self.views.items()):
            if now - capture.last_used >= VIEW_IDLE_SECONDS:
                del self.views[key]

    def find(self, user, ref):
        """Look up the opener without renewing a view that may no longer be authorized."""
        with self.lock:
            self.expire(monotonic())
            for (owner, key), capture in self.views.items():
                if owner[0] == user and key == ref:
                    return owner, capture
        return None

    def renew(self, owner, ref):
        with self.lock:
            now = monotonic()
            self.expire(now)
            capture = self.views.get((owner, ref))
            if capture is not None:
                capture.last_used = now
            return capture


def classify(call):
    if call.command["id"] == "packets.view":
        return {"READ"}, set()
    # Neither the opaque lookup key nor the encoded bytes select an operation.
    ref = call.request["fileRef"]
    if ref and not fullmatch(r"[A-Za-z0-9_-]{24}", ref):
        return set(), set()
    if not fullmatch(r"[A-Za-z0-9+/]*={0,2}", call.request["data"]):
        abort(400)
    return {"READ"}, set()


def bind(services):
    unshared = Captures()

    def prepare(index, owner, req, now):
        captures, pending = index.views, index.pending
        ref = req["fileRef"]
        if not req["data"]:
            if not ref:
                return {"error": "Choose a local capture first."}
            key = (owner, ref)
            if key not in captures:
                abort(403)
            if req["offset"] or not req["final"]:
                abort(409)
            result = captures[key].select(ref, req["row"], req["byteOffset"])
            captures.move_to_end(key)
            return result

        if req["row"] != 1 or req["byteOffset"]:
            abort(409)
        try:
            chunk = b64decode(req["data"], validate=True)
        except ValueError:
            abort(400)
        ref = ref or token_urlsafe(18)
        transfer = (owner, ref, req["selectionId"])
        if req["fileRef"]:
            if transfer not in pending:
                abort(403)
            _, data = pending[transfer]
        else:
            data = bytearray()
        if req["offset"] != len(data):
            abort(409)
        if len(chunk) > CHUNK or len(data) + len(chunk) > MAX_BYTES:
            abort(413)
        # Each document needs a slot for its latest selection, even during an upload.
        owners = {identity for identity, _ in captures} | index.building
        owners.update(identity for identity, _, _ in pending)
        if len(owners | {owner}) > CACHE_SIZE:
            return {"error": "The capture viewer is full. Open the file in a tab already showing "
                             "a capture. Otherwise, retry after an unfinished upload has been "
                             "idle for 2 minutes or a view has been idle for 30 minutes."}
        if not req["final"]:
            if len(chunk) != CHUNK:
                abort(400)
            if not req["fileRef"] and len(pending) >= CACHE_SIZE:
                return {"error": "The upload queue is full. Try again when a file finishes "
                                 "or after two minutes of inactivity."}
            data.extend(chunk)
            pending[transfer] = (now + UPLOAD_IDLE_SECONDS, data)
            return dict(fileRef=ref, received=len(data))
        pending.pop(transfer, None)
        data.extend(chunk)
        return ref, data

    def finish(index, owner, ref, data):
        try:
            capture = Capture.build(data)
        except (ClassicFileError, BlockFileError) as error:
            return {"error": f"Cannot open this capture. {error}."}
        except ValueError:
            return {"error": "Check the capture format and the 32,768-frame limit."}
        if len(capture.frames) > MAX_TABLE_ROWS:
            capture.fields_unavailable = (
                f"Decoded tables support up to {MAX_TABLE_ROWS:,} frames. "
                "You can still page through the frames and bytes here.")
        elif not table_fits(capture.table(ref)):
            capture.fields_unavailable = (
                "The decoded fields exceed the table limits. "
                "You can still page through the frames and bytes here.")
        result = capture.select(ref, 1, 0)
        with index.lock:
            index.expire(monotonic())
            if len(index.views) >= CACHE_SIZE:
                current = {identity: file_ref for identity, file_ref in index.views}
                current.pop(owner, None)
                previous = next(key for key in index.views if key not in current.items())
                del index.views[previous]
            index.views[owner, ref] = capture
        return result

    def open_capture(index, owner, req):
        with index.ready:
            # Serialize final uploads for one document while others can still read or open.
            if req["data"] and req["final"]:
                index.ready.wait_for(lambda: owner not in index.building)
            now = monotonic()
            index.expire(now)
            staged = prepare(index, owner, req, now)
            if isinstance(staged, dict):
                return staged
            index.building.add(owner)
        try:
            return finish(index, owner, *staged)
        finally:
            with index.ready:
                index.building.remove(owner)
                index.ready.notify_all()

    def read(call):
        if call.access.role != "operator" or not call.access.capabilities["local"]:
            abort(403)
        # The live READ dispatcher supplies the current revision, even for an older selection.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The capture document changed. Reopen the page.")
        owner = (call.user, call.document_id, call.document.revision)
        index = services.captures or unshared
        if call.command["id"] == "packets.open":
            result = open_capture(index, owner, call.request)
            return dict(result, kind="capture", selectionId=call.request["selectionId"])
        with index.lock:
            index.expire(monotonic())
            for (identity, ref), capture in reversed(index.views.items()):
                if identity == owner:
                    return capture.select(ref, capture.row, capture.byte_offset)
            return {"error": "Choose a local capture and open it first."}

    read.classify = classify
    return {"packets.open": read, "packets.view": read}
